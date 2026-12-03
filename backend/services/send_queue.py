"""Durable sending queue with idempotency, rate limits, suppression, and retry handling.

Queue items have visible statuses:
  - queued:    Awaiting immediate send
  - scheduled: Approved message awaiting scheduledFor timestamp
  - sending:   In-flight attempt (atomic claim)
  - sent:      Successfully delivered
  - failed:    Terminal failure (after retries or non-retryable rejection)
  - review:    Uncertain outcome — requires manual review (prevents duplicates)

Idempotency: each queue item has a unique idempotencyKey per user.
Shared daily limit: 20 sends per IST day (Asia/Kolkata) enforced atomically in MongoDB
across outreach immediate sends and scheduled automation jobs.
Uncertain provider outcomes (timeouts, network errors, 5xx) transition
to 'review' rather than auto-retrying so retries cannot send duplicates.
"""
import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from database import _get_db

MAX_SENDS_PER_HOUR = int(os.getenv("AGENT_MAX_SENDS_PER_HOUR", "5"))
DAILY_SEND_LIMIT = int(os.getenv("AGENT_DAILY_SEND_LIMIT", "20"))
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


def _in_rolling_hour(doc, now: datetime) -> list[datetime]:
    window = now - timedelta(hours=1)
    return [at for at in (doc or {}).get("attempts", [])
            if (at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at) >= window]


async def reserve_hourly_attempt(uid: str) -> None:
    """CAS a per-user rolling counter shared by manual, scheduled and batch delivery."""
    caps = _db_or_503().agent_hourly_caps
    now = datetime.now(timezone.utc)
    try:
        await caps.update_one({"_id": uid}, {"$setOnInsert": {"version": 0, "attempts": []}}, upsert=True)
    except DuplicateKeyError:
        pass
    for _ in range(8):
        doc = await caps.find_one({"_id": uid})
        attempts = _in_rolling_hour(doc, now)
        if len(attempts) >= MAX_SENDS_PER_HOUR:
            break
        if doc:
            updated = await caps.update_one(
                {"_id": uid, "version": doc["version"]},
                {"$set": {"attempts": [*attempts, now], "expiresAt": now + timedelta(hours=2)},
                 "$inc": {"version": 1}})
            if updated.modified_count:
                return
    raise HTTPException(429, f"Send limit reached ({MAX_SENDS_PER_HOUR}/hour). Wait and retry.")


async def get_hourly_remaining(uid: str, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    recent = await _col().count_documents({
        "userId": uid, "status": {"$in": ["sent", "sending", "queued", "review"]},
        "createdAt": {"$gte": now - timedelta(hours=1)},
    })
    current = await _db_or_503().agent_hourly_caps.find_one({"_id": uid})
    return max(0, MAX_SENDS_PER_HOUR - max(recent, len(_in_rolling_hour(current, now))))


_PROTECTED_DELIVERY_STATES = ["queued", "scheduled", "sending", "sent", "review"]


def discovered_role_key(draft: dict) -> str:
    # Official job boards can be shared by many unrelated employers. Fall back
    # to the verified employer mailbox, never the job-board host itself.
    mailbox_domain = str(draft.get("recipient") or "").rpartition("@")[2]
    domain = str(draft.get("companyDomain") or mailbox_domain).casefold().strip().rstrip(".")
    role = " ".join(re.findall(r"[^\W_]+", str(draft.get("listingTitle") or "").casefold()))
    return f"{domain}:{role}" if domain and role else ""


def _is_discovered_delivery(row: dict) -> bool:
    return bool(row.get("outreachBatchId") or str(row.get("idempotencyKey", "")).startswith(
        ("discovery:", "outreach-opening:")))


async def find_discovered_duplicate(uid: str, recipient_key: str, role_key: str, own_delivery_id: str):
    """Reject another discovered send for the same mailbox or employer/domain role.

    Called under the owner dispatch lease. An uncertain result remains protected
    even if an operator classifies it as not found in Sent. Manual composer
    entries cannot suppress a separate resume application or follow-up.
    """
    scope = {"userId": uid, "_id": {"$ne": own_delivery_id}}
    col = _col()
    for state in ({"status": {"$in": _PROTECTED_DELIVERY_STATES}},
                  {"status": "failed", "resolvedAt": {"$ne": None}}):
        base = {**scope, **state}
        for field, key in (("discoveredRecipientKey", recipient_key), ("discoveredRoleKey", role_key)):
            if key and await col.find_one({**base, field: key}, {"_id": 1}):
                return True
        # Compatibility with older discovery rows before normalized keys were written.
        legacy = {**base, "idempotencyKey": {"$regex": r"^(?:discovery:|outreach-opening:)"}}
        if recipient_key:
            historic = await col.find({**legacy, "recipient": recipient_key, "discoveredRecipientKey": None},
                                      {"outreachBatchId": 1, "idempotencyKey": 1}).to_list(None)
            if any(_is_discovered_delivery(row) for row in historic):
                return True
        if role_key:
            historic = await col.find({**legacy, "discoveredRoleKey": None},
                                      {"outreachBatchId": 1, "idempotencyKey": 1, "draftId": 1}).to_list(None)
            for row in historic:
                if not _is_discovered_delivery(row) or not row.get("draftId"):
                    continue
                draft = await _db_or_503().agent_drafts.find_one(
                    {"_id": row["draftId"], "userId": uid}, {"listingTitle": 1, "companyDomain": 1, "recipient": 1})
                if draft and discovered_role_key(draft) == role_key:
                    return True
    return False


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
    outreach_batch_id: str | None = None,
    discovered_role_key: str = "",
) -> dict:
    """Add a send or scheduled task to the queue. Rejects duplicates and suppressed recipients."""
    col = _col()
    now = datetime.now(timezone.utc)
    # Owner-bound approval/scheduled rows carry a revision. A stale direct or
    # scheduled request cannot park itself while a campaign is paused.
    if metadata and "campaignRevision" in metadata:
        from services.campaign_state import require_active_campaign, require_campaign_delivery
        campaign = await require_active_campaign(_db_or_503(), uid, campaign_id, int(metadata["campaignRevision"] or 0))
        require_campaign_delivery(campaign)
    normalized_recipient = recipient.strip().lower()
    if await is_suppressed(uid, normalized_recipient):
        raise HTTPException(422, f"Recipient {normalized_recipient} is on your suppression list.")

    key = idempotency_key or uuid4().hex
    existing = await col.find_one({"idempotencyKey": key, "userId": uid})
    reopen = bool(existing and outreach_batch_id and existing.get("outreachBatchId")
                  and existing["outreachBatchId"] != outreach_batch_id
                  and ((existing["status"] == "failed" and not existing.get("resolvedAt"))
                       or (existing["status"] == "cancelled" and existing.get("cancelledBeforeProvider") is True)))
    if existing and not reopen:
        return {
            "id": existing["_id"],
            "status": existing["status"],
            "duplicate": True,
            "sameBatch": bool(outreach_batch_id and existing.get("outreachBatchId") == outreach_batch_id),
        }

    # A persisted queue identity also belongs to a single owner.
    item_id = hashlib.sha256(f"{uid}:{key}".encode()).hexdigest() if idempotency_key else uuid4().hex
    if outreach_batch_id and await find_discovered_duplicate(
        uid, normalized_recipient, discovered_role_key, item_id,
    ):
        raise HTTPException(409, "This hiring address or company role already has a queued or delivered application.")
    if scheduled_for is None and await get_hourly_remaining(uid, now) == 0:
        raise HTTPException(429, f"Send limit reached ({MAX_SENDS_PER_HOUR}/hour). Wait and retry.")

    initial_status = "scheduled" if scheduled_for is not None else "queued"
    item = {
        "_id": item_id,
        "userId": uid,
        "draftId": draft_id,
        "campaignId": campaign_id,
        "channel": channel,
        "recipient": recipient.strip(),
        "subject": "" if outreach_batch_id else subject,
        "body": "" if outreach_batch_id else body,
        "idempotencyKey": key,
        "status": initial_status,
        "scheduledFor": scheduled_for,
        "attempts": 0,
        "maxRetries": MAX_RETRIES,
        "lastError": None,
        "providerMessageId": None,
        "cancelledBeforeProvider": False,
        "metadata": metadata or {},
        "createdAt": now,
        "updatedAt": now,
    }
    if outreach_batch_id:
        item.update(outreachBatchId=outreach_batch_id, resumeVersion=(metadata or {}).get("resumeVersion"),
                    discoveredRecipientKey=normalized_recipient, discoveredRoleKey=discovered_role_key)
    if reopen:
        guard = {"cancelledBeforeProvider": True} if existing["status"] == "cancelled" else {"resolvedAt": None}
        replaced = await col.find_one_and_update(
            {"_id": item_id, "userId": uid, "status": existing["status"],
             "outreachBatchId": existing["outreachBatchId"], **guard},
            {"$set": {k: v for k, v in item.items() if k != "_id"}},
            return_document=ReturnDocument.AFTER,
        )
        if not replaced:
            return {"id": item_id, "status": "review", "duplicate": True}
        return {"id": item_id, "status": initial_status, "duplicate": False}
    try:
        await col.insert_one(item)
    except DuplicateKeyError:
        previous = await col.find_one({"_id": item_id, "userId": uid})
        if not previous:
            raise
        return {"id": item_id, "status": previous["status"], "duplicate": True}
    return {"id": item["_id"], "status": initial_status, "duplicate": False}


async def _deliver_claimed(item: dict, send_fn, batch_guard=None, batch_snapshot=None, pace_guard=None) -> dict:
    col = _col()
    item_id = item["_id"]
    uid = item["userId"]
    snapshot = batch_snapshot if batch_snapshot is not None else item
    subject, body = snapshot["subject"], snapshot["body"]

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
            draft_filter = {
                "_id": item["draftId"], "userId": uid, "revision": metadata["revision"],
                "recipientVerified": True, "resumeVersion": metadata["resumeVersion"],
            }
            if item.get("outreachBatchId"):
                draft_filter.update({
                    "status": {"$in": ["Drafted", "Approved"]}, "recipient": item["recipient"],
                    "subject": subject, "body": body, "campaign": item["campaignId"],
                    "publishedApplication": True,
                })
                if not batch_guard or batch_snapshot is None:
                    raise HTTPException(409, "This delivery needs an approved batch.")
            else:
                draft_filter.update(status="Approved", approvedRecipient=item["recipient"],
                                    approvedSubject=subject, approvedBody=body)
            draft = await _db_or_503().agent_drafts.find_one(draft_filter)
            if not draft or (batch_snapshot is not None and any(
                draft.get(key, "") != batch_snapshot.get(key, "")
                for key in ("company", "source", "listingUrl", "listingTitle", "outreachKey")
            )):
                raise HTTPException(409, "The reviewed draft changed. No message was sent.")
            from services import company_discovery
            from services.campaign_state import (
                campaign_revision, campaign_write_guard, require_campaign_delivery, require_current_draft_campaign,
            )
            campaign = await require_current_draft_campaign(_db_or_503(), draft)
            require_campaign_delivery(campaign)
            if campaign_revision(campaign) != int(metadata.get("campaignRevision") or 0):
                raise HTTPException(409, "The reviewed campaign changed. Prepare a new batch.")
            if item.get("outreachBatchId"):
                reconfirmed = await company_discovery.check_current_application_address(
                    campaign["role"], campaign["locations"], campaign["goal"], draft)
            else:
                found = await company_discovery.search_companies(
                    role=campaign["role"], locations=campaign["locations"], goal=campaign["goal"])
                reconfirmed = company_discovery.has_current_application_address(found["companies"], draft)
            if not reconfirmed:
                raise HTTPException(409, "Could not reconfirm this opening and address from the employer.")
            if batch_guard and not await batch_guard():
                raise HTTPException(409, "The approval window ended or the batch changed. No message was started.")
            if item.get("outreachBatchId") and (
                not await _db_or_503().agent_drafts.find_one(draft_filter, {"_id": 1})
                or await is_suppressed(uid, item["recipient"])
            ):
                raise HTTPException(409, "The draft or recipient approval changed; no message was started.")
            attachment = await get_resume_attachment(uid, metadata["resumeVersion"])
            await reserve_hourly_attempt(uid)
            if batch_guard and not await batch_guard():
                raise HTTPException(409, "The approval window ended or the batch changed. No message was started.")
            if pace_guard and not await pace_guard():
                raise HTTPException(409, "The pacing slot could not be confirmed. No message was started.")
            async with campaign_write_guard(_db_or_503(), uid, item["campaignId"],
                                            campaign_revision(campaign), purpose="batch_send"):
                if batch_guard and not await batch_guard():
                    raise HTTPException(409, "The approval window ended or the batch changed. No message was started.")
                result = await send_email(uid, item["recipient"], subject, body,
                                          attachment=attachment, expected_sender=metadata["senderEmail"])
        else:
            await reserve_hourly_attempt(uid)
            if metadata.get("privacyResumeVersion"):
                from services.resume import get_resume_meta
                resume = await get_resume_meta(uid)
                if not resume or resume.get("attachmentVersion") != metadata["privacyResumeVersion"]:
                    raise HTTPException(409, "The résumé used to prepare this draft was removed or replaced. Review a new draft.")
            from services.campaign_state import campaign_write_guard
            existing_draft = await _db_or_503().agent_drafts.find_one(
                {"_id": item.get("draftId"), "userId": uid, "campaign": item.get("campaignId")})
            owner_campaign = await _db_or_503().agent_campaigns.find_one(
                {"_id": item.get("campaignId"), "userId": uid}, {"_id": 1})
            if existing_draft or owner_campaign or "campaignRevision" in metadata:
                # Missing revision on older owner-bound rows means revision zero;
                # a pause and resume cannot make that legacy approval valid again.
                expected = int(metadata.get("campaignRevision") or 0)
                # Hold the same short lease over the provider call so edits don't
                # return successfully while an older manual send is in flight.
                async with campaign_write_guard(_db_or_503(), uid, item["campaignId"], expected, purpose="manual_send"):
                    result = await send_fn(item["recipient"], subject, body)
            else:
                result = await send_fn(item["recipient"], subject, body)
        done_at = datetime.now(timezone.utc)
        persisted = await col.update_one(
            {"_id": item_id, "userId": uid, "status": "sending"},
            {"$set": {
                "status": "sent",
                "providerMessageId": result.get("messageId", ""),
                "lastError": None,
                "sentAt": done_at,
                "updatedAt": done_at,
            }},
        )
        if not persisted.matched_count:
            return {"id": item_id, "status": "review", "error": "Worker lease ended while sending; check Gmail Sent."}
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
        retryable = not item.get("outreachBatchId") and exc.status_code == 429 and attempts < item["maxRetries"]
        status = "queued" if retryable else "failed"
        await col.update_one(
            {"_id": item_id, "userId": uid, "status": "sending"},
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
            {"_id": item_id, "userId": uid, "status": "sending"},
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


async def process_item(item_id: str, uid: str, send_fn, *, outreach_batch_id=None, batch_guard=None, batch_snapshot=None, pace_guard=None) -> dict:
    """Atomically claim a queued item and attempt delivery."""
    col = _col()
    now = datetime.now(timezone.utc)

    # Atomic claim prevents concurrent double-send
    item = await col.find_one_and_update(
        {"_id": item_id, "userId": uid, "status": "queued", "outreachBatchId": outreach_batch_id},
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
    return await _deliver_claimed(item, send_fn, batch_guard, batch_snapshot, pace_guard)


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
        if candidate.get("outreachBatchId") or (candidate.get("metadata") or {}).get("resumeVersion"):
            continue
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
    if item.get("outreachBatchId") or (item.get("metadata") or {}).get("resumeVersion"):
        raise HTTPException(409, "Review the draft in a new batch; this delivery cannot be retried from the queue.")
    if item["status"] in ("sent", "review", "sending", "cancelled"):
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
    row = await col.find_one_and_update(
        {"_id": item_id, "userId": uid, "status": "review"},
        {"$set": {
            "status": resolution,
            "resolvedAt": datetime.now(timezone.utc),
            "updatedAt": datetime.now(timezone.utc),
        }},
        return_document=ReturnDocument.AFTER,
    )
    if not row:
        raise HTTPException(409, "Item is not in review status.")
    if resolution == "sent" and row.get("draftId"):
        await _db_or_503().agent_drafts.update_one(
            {"_id": row["draftId"], "userId": uid},
            {"$set": {"status": "Sent", "sentAt": row["resolvedAt"]}})
    if row.get("outreachBatchId"):
        await _db_or_503().agent_outreach_batches.update_one(
            {"_id": row["outreachBatchId"], "userId": uid, "results.draftId": row["draftId"]},
            {"$set": {"results.$.status": resolution, "results.$.error": None,
                      "results.$.resolvedAt": row["resolvedAt"]}})
    return {"id": item_id, "status": resolution}
