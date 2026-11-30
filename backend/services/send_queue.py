"""Durable sending queue with idempotency, rate limits, and retry handling.

Queue items have visible statuses:
  - queued:    Awaiting send
  - sending:   In-flight attempt (atomic claim)
  - sent:      Successfully delivered
  - failed:    Terminal failure (after retries or non-retryable rejection)
  - review:    Uncertain outcome — requires manual review (prevents duplicates)

Idempotency: each queue item has a unique idempotencyKey per user.
Uncertain provider outcomes (timeouts, network errors, 5xx) transition
to 'review' rather than auto-retrying so retries cannot send duplicates.
"""
import os
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument

from database import _get_db

MAX_SENDS_PER_HOUR = int(os.getenv("AGENT_MAX_SENDS_PER_HOUR", "5"))
MAX_RETRIES = 2


def _col():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Queue storage unavailable.")
    return db.agent_send_queue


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
) -> dict:
    """Add a send task to the queue. Rejects duplicate idempotency keys."""
    col = _col()
    now = datetime.now(timezone.utc)
    key = idempotency_key or uuid4().hex

    existing = await col.find_one({"idempotencyKey": key, "userId": uid})
    if existing:
        return {
            "id": existing["_id"],
            "status": existing["status"],
            "duplicate": True,
        }

    window = now - timedelta(hours=1)
    recent = await col.count_documents({
        "userId": uid,
        "status": {"$in": ["sent", "sending", "queued", "review"]},
        "createdAt": {"$gte": window},
    })
    if recent >= MAX_SENDS_PER_HOUR:
        raise HTTPException(429, f"Send limit reached ({MAX_SENDS_PER_HOUR}/hour). Wait and retry.")

    item = {
        "_id": uuid4().hex,
        "userId": uid,
        "draftId": draft_id,
        "campaignId": campaign_id,
        "channel": channel,
        "recipient": recipient,
        "subject": subject,
        "body": body,
        "idempotencyKey": key,
        "status": "queued",
        "attempts": 0,
        "maxRetries": MAX_RETRIES,
        "lastError": None,
        "providerMessageId": None,
        "metadata": metadata or {},
        "createdAt": now,
        "updatedAt": now,
    }
    await col.insert_one(item)
    return {"id": item["_id"], "status": "queued", "duplicate": False}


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

    try:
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
        return {"id": item_id, "status": "sent", "messageId": result.get("messageId", "")}

    except HTTPException as exc:
        # Definite 4xx rejection from provider/auth — safe to mark queued/failed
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
        # Uncertain outcome (timeout, network error, 5xx) — require review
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
