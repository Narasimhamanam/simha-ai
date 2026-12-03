"""Runs only durable, expressly approved outreach batches, using Mongo leases."""
import logging
import secrets
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from database import _get_db
from services import send_queue
from services.campaign_state import campaign_delivery_paused, campaign_mutating, campaign_revision, get_active_campaign

log = logging.getLogger(__name__)
LEASE = timedelta(minutes=3)
PASS_LIMIT = 8
PACE_MIN_SECONDS = 120
PACE_MAX_SECONDS = 300


def _now():
    return datetime.now(timezone.utc)


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def _result(item, status, **detail):
    return {"draftId": item["draftId"], "company": item["company"], "status": status, **detail}


async def _acquire_owner(db, uid, token):
    now = _now()
    try:
        await db.agent_outreach_locks.update_one(
            {"_id": uid}, {"$setOnInsert": {"leaseUntil": now - LEASE}}, upsert=True)
    except DuplicateKeyError:
        pass
    return await db.agent_outreach_locks.find_one_and_update(
        {"_id": uid, "leaseUntil": {"$lte": now}},
        {"$set": {"leaseToken": token, "leaseUntil": now + LEASE}},
        return_document=ReturnDocument.AFTER)


async def _heartbeat(db, batch, token):
    now = _now()
    if _utc(batch["executeBefore"]) <= now:
        return False
    campaign = await get_active_campaign(db, batch["userId"], batch["campaignId"])
    if (not campaign or campaign_delivery_paused(campaign) or campaign_mutating(campaign, now)
            or campaign_revision(campaign) != int(batch.get("campaignRevision") or 0)):
        return False
    owner = await db.agent_outreach_locks.update_one(
        {"_id": batch["userId"], "leaseToken": token, "leaseUntil": {"$gt": now}},
        {"$set": {"leaseUntil": now + LEASE}})
    if not owner.matched_count:
        return False
    updated = await db.agent_outreach_batches.update_one(
        {"_id": batch["_id"], "userId": batch["userId"], "status": "running",
         "leaseToken": token, "leaseUntil": {"$gt": now}, "executeBefore": {"$gt": now},
         "resumeRevoked": {"$ne": True}, "stopRequestedAt": None},
        {"$set": {"leaseUntil": now + LEASE}})
    return bool(updated.matched_count)


def _is_auto(batch: dict) -> bool:
    return batch.get("outreachMode") == "auto_send"


async def _owner_next_send_at(db, uid: str):
    state = await db.agent_outreach_locks.find_one({"_id": uid}, {"nextSendAt": 1})
    return _utc((state or {}).get("nextSendAt"))


async def _reserve_pacing_slot(db, batch: dict, token: str):
    now = _now()
    next_send = await _owner_next_send_at(db, batch["userId"])
    if next_send and next_send > now:
        return False
    delay = PACE_MIN_SECONDS + secrets.randbelow(PACE_MAX_SECONDS - PACE_MIN_SECONDS + 1)
    next_send = now + timedelta(seconds=delay)
    state = await db.agent_outreach_locks.update_one(
        {"_id": batch["userId"], "leaseToken": token, "leaseUntil": {"$gt": now}},
        {"$set": {"nextSendAt": next_send}},
    )
    if not state.matched_count:
        return False
    updated = await db.agent_outreach_batches.update_one(
        {"_id": batch["_id"], "userId": batch["userId"], "leaseToken": token,
         "status": "running", "resumeRevoked": {"$ne": True}, "executeBefore": {"$gt": now},
         "stopRequestedAt": None},
        {"$set": {"nextSendAt": next_send}},
    )
    return bool(updated.matched_count)


async def _expire_interrupted(db, batch):
    """Recover only untouched approved work; hold prior in-flight attempts for review."""
    now = _now()
    claim = await db.agent_outreach_batches.find_one_and_update(
        {"_id": batch["_id"], "userId": batch["userId"], "status": batch["status"],
         "leaseUntil" if batch["status"] in ("running", "recovering") else "executeBefore": {"$lte": now}},
        {"$set": {"status": "recovering", "leaseUntil": now + LEASE, "recoveryToken": uuid4().hex}},
        return_document=ReturnDocument.AFTER)
    if not claim:
        return None
    known = {r["draftId"]: r for r in claim.get("results", [])}
    stopping = bool(claim.get("stopRequestedAt"))
    can_resume = (not stopping and not claim.get("resumeRevoked")
                  and _utc(claim["executeBefore"]) > now)
    for item in claim["items"]:
        delivery = await db.agent_send_queue.find_one({
            "outreachBatchId": batch["_id"], "draftId": item["draftId"], "userId": batch["userId"]})
        state = (delivery or {}).get("status")
        if state == "sending" or (state == "queued" and not can_resume):
            new_state = "review" if state == "sending" else "failed"
            detail = ("Delivery outcome uncertain after worker interruption. Check Gmail Sent."
                      if new_state == "review" else "Batch interrupted before delivery started.")
            change = await db.agent_send_queue.update_one(
                {"_id": delivery["_id"], "userId": batch["userId"], "status": state,
                 "outreachBatchId": batch["_id"]},
                {"$set": {"status": new_state, "lastError": detail, "updatedAt": now}})
            if change.matched_count:
                state = new_state
            else:
                delivery = await db.agent_send_queue.find_one({"_id": delivery["_id"], "userId": batch["userId"]})
                state = (delivery or {}).get("status")
        if state == "sent":
            known[item["draftId"]] = _result(item, "sent", id=delivery["_id"])
        elif state in ("review", "sending"):
            known[item["draftId"]] = _result(item, "review", id=delivery["_id"], error="Delivery unconfirmed. Check Gmail Sent.")
        elif state == "failed" and item["draftId"] not in known:
            known[item["draftId"]] = _result(item, "failed", id=delivery["_id"],
                                             error=delivery.get("lastError") or "Delivery was blocked.")
        elif not can_resume and item["draftId"] not in known:
            known[item["draftId"]] = _result(item, "blocked", error="Approval expired or worker interrupted. Review again.")
    results = list(known.values())
    if can_resume and len(results) < len(claim["items"]):
        next_send = await _owner_next_send_at(db, batch["userId"]) if _is_auto(claim) else None
        status = "approved"
        fields = {"status": status, "results": results, "nextSendAt": next_send}
    else:
        # Never replay an uncertain attempt, including if a user later
        # reports that the mailbox did not show it.
        status = "cancelled" if stopping else "interrupted"
        fields = {"status": status, "results": results, "nextSendAt": None, "finishedAt": _now()}
    recovery_key = {"_id": batch["_id"], "userId": batch["userId"], "status": "recovering",
                    "recoveryToken": claim["recoveryToken"]}
    updated = await db.agent_outreach_batches.update_one(
        {**recovery_key, "stopRequestedAt": claim.get("stopRequestedAt")}, {"$set": fields})
    if not updated.matched_count:
        # A stop raced with recovery. Release this recovery claim for immediate
        # reprocessing without promoting remaining work back to approved.
        await db.agent_outreach_batches.update_one(recovery_key, {"$set": {"leaseUntil": _now()}})
        return None
    return {"id": batch["_id"], "status": status, "results": results}


async def _run_approved(db, candidate):
    uid, identifier, token = candidate["userId"], candidate["_id"], uuid4().hex
    campaign = await get_active_campaign(db, uid, candidate["campaignId"])
    if campaign and campaign_mutating(campaign):
        return None
    if not await _acquire_owner(db, uid, token):
        return None
    try:
        now = _now()
        batch = await db.agent_outreach_batches.find_one_and_update(
            {"_id": identifier, "userId": uid, "status": "approved", "executeBefore": {"$gt": now},
             "stopRequestedAt": None},
            {"$set": {"status": "running", "leaseToken": token, "leaseUntil": now + LEASE,
                      "startedAt": candidate.get("startedAt") or now}},
            return_document=ReturnDocument.AFTER)
        if not batch:
            return None

        async def live():
            return await _heartbeat(db, batch, token)

        async def pace():
            return await live() and await _reserve_pacing_slot(db, batch, token)

        results = list(batch.get("results", []))
        finished = {result["draftId"] for result in results}
        for item in batch["items"]:
            if item["draftId"] in finished:
                continue
            current = await db.agent_outreach_batches.find_one(
                {"_id": identifier, "userId": uid}, {"stopRequestedAt": 1})
            if (current or {}).get("stopRequestedAt"):
                recorded = {result["draftId"] for result in results}
                results.extend(_result(remaining, "blocked", error="Cancelled before delivery.")
                               for remaining in batch["items"] if remaining["draftId"] not in recorded)
                break
            if _is_auto(batch):
                next_send = await _owner_next_send_at(db, uid)
                if next_send and next_send > _now() and next_send < _utc(batch["executeBefore"]):
                    parked = await db.agent_outreach_batches.update_one(
                        {"_id": identifier, "userId": uid, "status": "running", "leaseToken": token,
                         "stopRequestedAt": None},
                        {"$set": {"status": "approved", "nextSendAt": next_send, "results": results}})
                    if parked.matched_count:
                        return {"id": identifier, "status": "approved", "nextSendAt": next_send, "results": results}
                    # If a stop arrived while parking, the send guard below
                    # blocks this item, then the next iteration records the rest.
                if next_send and next_send >= _utc(batch["executeBefore"]):
                    results.append(_result(item, "blocked", error="The pacing window exceeds this batch’s approval. Review again."))
                    continue
            if not await live():
                results.append(_result(item, "blocked", error="The campaign changed or approval expired. Review again."))
                continue
            try:
                legacy_key = "discovery:" + item["outreachKey"]
                scoped_key = "outreach-opening:" + sha256(
                    f'{item["company"].casefold()}:{item.get("listingUrl", "")}:{item.get("listingTitle", "").casefold()}'.encode()
                ).hexdigest() if item.get("listingUrl") and item.get("listingTitle") else legacy_key
                if scoped_key != legacy_key and await db.agent_send_queue.find_one({
                    "userId": uid, "idempotencyKey": legacy_key, "status": {"$in": ["sent", "sending", "queued", "review"]},
                }):
                    raise HTTPException(409, "An earlier send is already recorded for this application.")
                queued = await send_queue.enqueue(
                    uid, draft_id=item["draftId"], campaign_id=batch["campaignId"], channel="email",
                    recipient=item["recipient"], subject=item["subject"], body=item["body"],
                    idempotency_key=scoped_key, outreach_batch_id=identifier, discovered_role_key=send_queue.discovered_role_key(item),
                    metadata={"revision": item["revision"], "resumeVersion": batch["resumeVersion"],
                              "campaignRevision": int(batch.get("campaignRevision") or 0),
                              "senderEmail": batch["senderEmail"], "company": item["company"],
                              "listingTitle": item.get("listingTitle", ""), "listingUrl": item.get("listingUrl", "")})
                same_pending = queued.get("sameBatch") and queued["status"] == "queued"
                if queued.get("duplicate") and not same_pending:
                    result = {**queued, "status": "blocked",
                              "error": "An earlier application already used this opening. No new email was started."}
                else:
                    # A worker-bound row can only enter the provider call through this guarded path.
                    result = await send_queue.process_item(
                        queued["id"], uid, None, outreach_batch_id=identifier, batch_guard=live,
                        batch_snapshot=item, pace_guard=pace if _is_auto(batch) else None)
                detail = {k: result[k] for k in ("id", "error", "duplicate") if k in result}
                status = "review" if result["status"] in ("review", "sending") else result["status"]
                results.append(_result(item, status, **detail))
            except HTTPException as exc:
                results.append(_result(item, "blocked", error=str(exc.detail)))
            updated = await db.agent_outreach_batches.update_one(
                {"_id": identifier, "userId": uid, "status": "running", "leaseToken": token},
                {"$set": {"results": results}})
            if not updated.matched_count:
                return None

        sent = sum(result["status"] == "sent" for result in results)
        status = "completed" if sent == len(results) else "partial" if sent or any(
            r["status"] == "review" for r in results) else "blocked"
        job = {"_id": identifier, "userId": uid, "status": "running", "leaseToken": token}
        fields = {"status": status, "results": results, "nextSendAt": None, "finishedAt": _now()}
        done = await db.agent_outreach_batches.update_one(
            {**job, "stopRequestedAt": None}, {"$set": fields})
        if not done.matched_count:
            # If every provider request was already accepted, do not represent
            # those messages as cancelled. Otherwise retain the actual results.
            status = "completed" if sent == len(results) else "cancelled"
            done = await db.agent_outreach_batches.update_one(
                {**job, "stopRequestedAt": {"$ne": None}}, {"$set": {**fields, "status": status}})
            if done.matched_count:
                await db.agent_send_queue.update_many(
                    {"userId": uid, "outreachBatchId": identifier, "status": "queued"},
                    {"$set": {"status": "failed", "lastError": "Cancelled before delivery.", "updatedAt": _now()}},
                )
        return {"id": identifier, "status": status, "results": results} if done.matched_count else None
    finally:
        await db.agent_outreach_locks.update_one({"_id": uid, "leaseToken": token}, {"$set": {"leaseUntil": _now()}})


async def process_outreach_batches(*, uid=None) -> list[dict]:
    """Recover expired leases and process a bounded set of approvals. No live service setup."""
    db = _get_db()
    if db is None:
        return []
    owners = {"userId": uid} if uid else {}
    now = _now()
    batches = db.agent_outreach_batches
    expired = await batches.find({
        **owners, "status": {"$in": ["running", "recovering"]}, "leaseUntil": {"$lte": now},
    }).to_list(PASS_LIMIT)
    expired += await batches.find({
        **owners, "status": {"$in": ["approved", "paused"]}, "executeBefore": {"$lte": now},
    }).to_list(PASS_LIMIT)
    approved = {**owners, "status": "approved", "executeBefore": {"$gt": now}}
    ready = await batches.find({**approved, "nextSendAt": {"$lte": now}}).sort("approvedAt", 1).to_list(PASS_LIMIT)
    if len(ready) < PASS_LIMIT:
        ready += await batches.find({**approved, "nextSendAt": None}).sort("approvedAt", 1).to_list(PASS_LIMIT - len(ready))
    results = []
    for action, candidates in ((_expire_interrupted, expired), (_run_approved, ready)):
        for batch in candidates:
            try:
                result = await action(db, batch)
                if result:
                    results.append(result)
            except Exception as exc:
                # DB exceptions may carry full records. Log only the exception type.
                log.warning("Outreach worker pass failed, awaiting lease recovery (%s)", type(exc).__name__)
    return results
