"""Durable sending queue with idempotency, rate limits, suppression, and retry handling.

Queue items have visible statuses:
  - queued:    Awaiting immediate send
  - scheduled: Approved message awaiting scheduledFor timestamp
  - sending:   In-flight attempt (atomic claim)
  - sent:      Successfully delivered
  - failed:    Terminal failure (after retries or non-retryable rejection)
  - review:    Uncertain outcome — requires manual review (prevents duplicates)

Idempotency: each queue item has a unique idempotencyKey per user.
Shared daily limit: 25 sends per IST day (Asia/Kolkata) enforced atomically in MongoDB
across outreach immediate sends and scheduled automation jobs.
Uncertain provider outcomes (timeouts, network errors, 5xx) transition
to 'review' rather than auto-retrying so retries cannot send duplicates.
"""
import hashlib
import os
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from database import _get_db

MAX_SENDS_PER_HOUR = int(os.getenv("AGENT_MAX_SENDS_PER_HOUR", "5"))
DAILY_SEND_LIMIT = int(os.getenv("AGENT_DAILY_SEND_LIMIT", "25"))
MAX_RETRIES = 2
IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _db_or_503():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Queue storage unavailable.")
    return db


def _col():
    return _db_or_503().agent_send_queue


def current_ist_day(now: datetime | None = None) -> str:
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return ref.astimezone(IST_TZ).strftime("%Y-%m-%d")


async def is_suppressed(uid: str, email: str) -> bool:
    col = _db_or_503().agent_suppressions
    doc = await col.find_one({"userId": uid, "email": email.strip().lower()}, {"_id": 1})
    return doc is not None


async def reserve_daily_ist_cap(uid: str, now: datetime | None = None) -> str:
    """Atomically increment daily IST counter if count < DAILY_SEND_LIMIT."""
    db = _db_or_503()
    caps = db.agent_daily_caps
    ist_day = current_ist_day(now)
    doc_id = f"{uid}:{ist_day}"
    ts = now or datetime.now(timezone.utc)
    try:
        await caps.update_one(
            {"_id": doc_id},
            {"$setOnInsert": {"userId": uid, "istDate": ist_day, "count": 0, "createdAt": ts}},
            upsert=True,
        )
    except DuplicateKeyError:
        pass
    claimed = await caps.find_one_and_update(
        {"_id": doc_id, "count": {"$lt": DAILY_SEND_LIMIT}},
        {"$inc": {"count": 1}, "$set": {"updatedAt": ts}},
        return_document=ReturnDocument.AFTER,
    )
    if not claimed:
        raise HTTPException(429, f"Daily IST send limit reached ({DAILY_SEND_LIMIT}/day). Try again tomorrow IST.")
    return ist_day


async def release_daily_ist_cap(uid: str, ist_day: str) -> None:
    db = _db_or_503()
    await db.agent_daily_caps.update_one(
        {"_id": f"{uid}:{ist_day}", "count": {"$gt": 0}},
        {"$inc": {"count": -1}, "$set": {"updatedAt": datetime.now(timezone.utc)}},
    )


async def get_daily_cap_status(uid: str, now: datetime | None = None) -> dict:
    db = _db_or_503()
    ist_day = current_ist_day(now)
    doc = await db.agent_daily_caps.find_one({"_id": f"{uid}:{ist_day}"})
    used = int((doc or {}).get("count", 0))
    return {"istDate": ist_day, "used": used, "limit": DAILY_SEND_LIMIT, "remaining": max(0, DAILY_SEND_LIMIT - used)}


async def enqueue(
    uid: str,
    *,
    draft_id: str,
    campaign_id: str,
    channel: Literal["email", "calendar"],
    recipient: str,
    subject: str,
    body: str,
    idempotency_key: str | None = None,
    metadata: dict | None = None,
    scheduled_for: datetime | None = None,
) -> dict:
    """Add a send or scheduled task to the queue. Rejects duplicates and suppressed recipients."""
    col = _col()
    now = datetime.now(timezone.utc)
    normalized_recipient = recipient.strip().lower()
    if await is_suppressed(uid, normalized_recipient):
        raise HTTPException(422, f"Recipient {normalized_recipient} is on your suppression list.")

    key = idempotency_key or uuid4().hex
    existing = await col.find_one({"idempotencyKey": key, "userId": uid})
    if existing:
        return {
            "id": existing["_id"],
            "status": existing["status"],
            "duplicate": True,
        }

    if scheduled_for is None:
        window = now - timedelta(hours=1)
        recent = await col.count_documents({
            "userId": uid,
            "status": {"$in": ["sent", "sending", "queued", "review"]},
            "createdAt": {"$gte": window},
        })
        if recent >= MAX_SENDS_PER_HOUR:
            raise HTTPException(429, f"Send limit reached ({MAX_SENDS_PER_HOUR}/hour). Wait and retry.")

    initial_status = "scheduled" if scheduled_for is not None else "queued"
    # A stable primary key protects concurrent calls even on existing databases.
    item_id = hashlib.sha256(f"{uid}:{key}".encode()).hexdigest() if idempotency_key else uuid4().hex
    item = {
        "_id": item_id,
        "userId": uid,
        "draftId": draft_id,
        "campaignId": campaign_id,
        "channel": channel,
        "recipient": recipient.strip(),
        "subject": subject,
        "body": body,
        "idempotencyKey": key,
        "status": initial_status,
        "scheduledFor": scheduled_for,
        "attempts": 0,
        "maxRetries": MAX_RETRIES,
        "lastError": None,
        "providerMessageId": None,
        "metadata": metadata or {},
        "createdAt": now,
        "updatedAt": now,
    }
    try:
        await col.insert_one(item)
    except DuplicateKeyError:
        previous = await col.find_one({"_id": item_id, "userId": uid})
        if not previous:
            raise
        return {"id": item_id, "status": previous["status"], "duplicate": True}
    return {"id": item["_id"], "status": initial_status, "duplicate": False}


async def _deliver_claimed(item: dict, send_fn) -> dict:
    col = _col()
    item_id = item["_id"]
    uid = item["userId"]

    if await is_suppressed(uid, item["recipient"]):
        await col.update_one(
            {"_id": item_id},
            {"$set": {
                "status": "failed",
                "lastError": "Recipient is on your suppression list.",
                "updatedAt": datetime.now(timezone.utc),
            }},
        )
        return {"id": item_id, "status": "failed", "error": "Recipient is on your suppression list."}

    ist_day = None
    try:
        ist_day = await reserve_daily_ist_cap(uid)
    except HTTPException as exc:
        await col.update_one(
            {"_id": item_id},
            {"$set": {"status": "failed", "lastError": str(exc.detail), "updatedAt": datetime.now(timezone.utc)}},
        )
        return {"id": item_id, "status": "failed", "error": str(exc.detail)}

    try:
        metadata = item.get("metadata") or {}
        if metadata.get("resumeVersion"):
            from services.gmail_oauth import send_email
            from services.resume import get_resume_attachment
            draft = await _db_or_503().agent_drafts.find_one({
                "_id": item["draftId"], "userId": uid, "status": "Approved",
                "revision": metadata["revision"], "recipientVerified": True,
                "approvedRecipient": item["recipient"], "approvedSubject": item["subject"],
                "approvedBody": item["body"], "resumeVersion": metadata["resumeVersion"],
            })
            if not draft:
                raise HTTPException(409, "The reviewed draft changed. No message was sent.")
            # Also check on retries: a tracker lead alone is never enough to address a résumé.
            from services.company_discovery import has_current_application_address, search_companies
            campaign = await _db_or_503().agent_campaigns.find_one({"_id": draft["campaign"], "userId": uid})
            if not campaign:
                raise HTTPException(409, "The application campaign no longer exists.")
            found = await search_companies(role=campaign["role"], locations=campaign["locations"], goal=campaign["goal"])
            if not has_current_application_address(found["companies"], draft):
                raise HTTPException(409, "Could not reconfirm this opening and address from the employer.")
            attachment = await get_resume_attachment(uid, metadata["resumeVersion"])
            result = await send_email(uid, item["recipient"], item["subject"], item["body"],
                                      attachment=attachment, expected_sender=metadata["senderEmail"])
        else:
            result = await send_fn(item["recipient"], item["subject"], item["body"])
        done_at = datetime.now(timezone.utc)
        await col.update_one(
            {"_id": item_id},
            {"$set": {
                "status": "sent",
                "providerMessageId": result.get("messageId", ""),
                "lastError": None,
                "sentAt": done_at,
                "updatedAt": done_at,
            }},
        )
        if item.get("draftId"):
            await _db_or_503().agent_drafts.update_one(
                {"_id": item["draftId"], "userId": uid},
                {"$set": {"status": "Sent", "sentAt": done_at}},
            )
        return {"id": item_id, "status": "sent", "messageId": result.get("messageId", "")}

    except HTTPException as exc:
        # Definite 4xx rejection from provider/auth — release daily cap & mark queued/failed
        if ist_day:
            await release_daily_ist_cap(uid, ist_day)
        attempts = item["attempts"]
        retryable = exc.status_code == 429 and attempts < item["maxRetries"]
        status = "queued" if retryable else "failed"
        await col.update_one(
            {"_id": item_id},
            {"$set": {
                "status": status,
                "lastError": str(exc.detail),
                "updatedAt": datetime.now(timezone.utc),
            }},
        )
        return {"id": item_id, "status": status, "error": str(exc.detail)}

    except Exception:
        # Uncertain outcome (timeout, network error, 5xx) — keep cap counted & require review
        await col.update_one(
            {"_id": item_id},
            {"$set": {
                "status": "review",
                "lastError": "Uncertain provider outcome — verify before retrying.",
                "updatedAt": datetime.now(timezone.utc),
            }},
        )
        return {
            "id": item_id,
            "status": "review",
            "message": "Delivery uncertain. Check Sent Mail before resolving.",
        }


async def process_item(item_id: str, uid: str, send_fn) -> dict:
    """Atomically claim a queued item and attempt delivery."""
    col = _col()
    now = datetime.now(timezone.utc)

    # Atomic claim prevents concurrent double-send
    item = await col.find_one_and_update(
        {"_id": item_id, "userId": uid, "status": "queued"},
        {"$set": {"status": "sending", "updatedAt": now}, "$inc": {"attempts": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if not item:
        existing = await col.find_one({"_id": item_id, "userId": uid})
        if not existing:
            raise HTTPException(404, "Queue item not found.")
        return {
            "id": item_id,
            "status": existing["status"],
            "message": "Item is not in queued state.",
        }
    return await _deliver_claimed(item, send_fn)


async def process_due_jobs(send_fn=None, uid: str | None = None) -> list[dict]:
    """Worker pass: claim and process due 'scheduled' and 'queued' jobs atomically."""
    col = _col()
    db = _db_or_503()
    now = datetime.now(timezone.utc)
    if send_fn is None:
        from services.gmail_oauth import send_email as default_send
    else:
        default_send = send_fn

    base = {"userId": uid} if uid else {}
    due_scheduled = await col.find(
        {**base, "status": "scheduled", "scheduledFor": {"$lte": now}},
    ).sort("scheduledFor", 1).to_list(25)
    queued_items = await col.find({**base, "status": "queued"}).sort("createdAt", 1).to_list(25)

    results = []
    for candidate in due_scheduled + queued_items:
        claimed = await col.find_one_and_update(
            {"_id": candidate["_id"], "status": candidate["status"]},
            {"$set": {"status": "sending", "updatedAt": now}, "$inc": {"attempts": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if not claimed:
            continue
        if claimed.get("draftId"):
            draft = await db.agent_drafts.find_one({
                "_id": claimed["draftId"], "userId": claimed["userId"],
            })
            if not draft or draft.get("status") != "Approved" or not draft.get("recipientVerified"):
                await col.update_one(
                    {"_id": claimed["_id"]},
                    {"$set": {
                        "status": "failed",
                        "lastError": "Draft must remain verified and approved to send.",
                        "updatedAt": datetime.now(timezone.utc),
                    }},
                )
                results.append({"id": claimed["_id"], "status": "failed"})
                continue

        async def _send_for_user(to: str, subj: str, body: str, _uid: str = claimed["userId"]):
            return await default_send(_uid, to, subj, body)

        results.append(await _deliver_claimed(claimed, _send_for_user))
    return results


async def retry_item(item_id: str, uid: str, send_fn) -> dict:
    """Retry a queued or retryable failed item (never 'sent' or 'review')."""
    col = _col()
    item = await col.find_one({"_id": item_id, "userId": uid})
    if not item:
        raise HTTPException(404, "Queue item not found.")
    if item["status"] in ("sent", "review", "sending"):
        raise HTTPException(409, f"Cannot retry item in '{item['status']}' state.")
    if item["attempts"] >= item["maxRetries"]:
        raise HTTPException(409, "Max retries reached for this queue item.")
    if item["status"] == "failed":
        await col.update_one(
            {"_id": item_id, "userId": uid, "status": "failed"},
            {"$set": {"status": "queued", "updatedAt": datetime.now(timezone.utc)}},
        )
    return await process_item(item_id, uid, send_fn)


async def get_queue(uid: str, campaign_id: str | None = None) -> list[dict]:
    """Return queue items for the user, optionally filtered by campaign."""
    col = _col()
    query = {"userId": uid}
    if campaign_id:
        query["campaignId"] = campaign_id
    items = await col.find(query, {"body": 0}).sort("createdAt", -1).to_list(200)
    for item in items:
        item["id"] = item.pop("_id")
    return items


async def resolve_review(item_id: str, uid: str, resolution: Literal["sent", "failed"]) -> dict:
    """Manually resolve a 'review' status item."""
    col = _col()
    result = await col.update_one(
        {"_id": item_id, "userId": uid, "status": "review"},
        {"$set": {
            "status": resolution,
            "resolvedAt": datetime.now(timezone.utc),
            "updatedAt": datetime.now(timezone.utc),
        }},
    )
    if not result.modified_count:
        raise HTTPException(409, "Item is not in review status.")
    return {"id": item_id, "status": resolution}
