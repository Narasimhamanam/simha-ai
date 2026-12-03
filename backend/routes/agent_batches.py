"""Owner-scoped, durable previews and explicit approvals for Agent Mode outreach."""

import hashlib
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from database import _get_db
from outreach_worker_main import inprocess_worker_ready
from routes.agent_mode import BatchSendInput, agent_user
from services.campaign_state import (
    campaign_revision, campaign_write_guard, confirm_campaign_write_guard, require_active_campaign,
    require_campaign_delivery,
)

router = APIRouter(prefix="/api/agent", tags=["Agent Mode"])
PREVIEW_MINUTES = 15
DISPATCH_MINUTES = 10
PACED_DISPATCH_MINUTES = 90
# Keep opaque worker state and private bodies out of batch-history responses.
_PUBLIC_FIELDS = (
    "campaignId", "status", "previewHash", "expiresAt", "items", "results", "senderEmail",
    "resumeFileName", "resumeVersion", "selectedCount", "deferredCount", "capacity",
    "createdAt", "approvedAt", "startedAt", "finishedAt", "outreachMode", "nextSendAt", "minMatchScore",
    "pausedAt", "resumedAt", "stopRequestedAt",
)


def delivery_enabled() -> bool:
    return os.getenv("AGENT_OUTREACH_WORKER_ENABLED", "").strip().lower() in {"true", "1", "yes"}


def worker_mode() -> str:
    return os.getenv("AGENT_OUTREACH_WORKER_MODE", "inprocess").strip().lower()


async def delivery_readiness(db) -> dict:
    """A paused or absent dispatch process must not accept approvals."""
    unavailable = {"deliveryAvailable": False}
    if not delivery_enabled():
        return {**unavailable, "deliveryReason": "Email delivery is paused on the server. Drafts can be reviewed but cannot be queued."}
    mode = worker_mode()
    if mode == "inprocess":
        if db is not None and inprocess_worker_ready():
            return {"deliveryAvailable": True, "deliveryReason": ""}
        return {**unavailable, "deliveryReason": "Email delivery is not ready. Its worker has not completed a recent check. Your drafts are saved; check delivery again shortly."}
    if mode == "standalone":
        heartbeat = None
        if db is not None:
            try:
                heartbeat = await db.agent_outreach_runtime.find_one({"_id": "standalone"}, {"seenAt": 1})
            except PyMongoError:
                pass
        seen_at = (heartbeat or {}).get("seenAt")
        if isinstance(seen_at, datetime) and _aware(seen_at) > datetime.now(timezone.utc) - timedelta(minutes=6):
            return {"deliveryAvailable": True, "deliveryReason": ""}
        return {**unavailable, "deliveryReason": "The separate email delivery worker is not reachable. Drafts remain saved; try again when it is back."}
    return {**unavailable, "deliveryReason": "The email delivery worker is not correctly configured. Drafts remain saved."}


class ApproveBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    previewHash: str = Field(pattern=r"^[a-f0-9]{64}$")


def _present(batch: dict, *, history: bool = False) -> dict:
    response = {"id": batch["_id"], **{k: batch[k] for k in _PUBLIC_FIELDS if k in batch}}
    for key in ("expiresAt", "createdAt", "approvedAt", "startedAt", "finishedAt", "nextSendAt",
                "pausedAt", "resumedAt", "stopRequestedAt"):
        if isinstance(response.get(key), datetime):
            response[key] = _aware(response[key])
    # Only bounded, known audit event names/timestamps are serialized, never bodies or tokens.
    history_events = [{"event": event, "at": response[field]}
                      for event, field in (("previewed", "createdAt"), ("approved", "approvedAt"),
                                           ("started", "startedAt"), ("finished", "finishedAt"))
                      if isinstance(response.get(field), datetime)]
    for entry in batch.get("deliveryAudit", [])[-20:]:
        if entry.get("event") in ("paused", "resumed", "stop_requested") and isinstance(entry.get("at"), datetime):
            history_events.append({"event": entry["event"], "at": _aware(entry["at"])})
    response["audit"] = sorted(history_events, key=lambda event: event["at"])
    if response["status"] == "recovering":
        response["status"] = "running"
    if history:
        response.pop("items", None)
        response.pop("previewHash", None)
        response["itemCount"] = batch.get("selectedCount", 0) - batch.get("deferredCount", 0)
    return response


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _hash(batch: dict) -> str:
    value = {
        key: batch[key] for key in (
            "_id", "userId", "campaignId", "senderEmail", "resumeVersion", "resumeFileName",
            "items", "selectedCount", "deferredCount",
        )
    }
    for key in ("campaignRevision", "outreachMode", "minMatchScore"):
        if key in batch:
            value[key] = batch[key]
    value["expiresAt"] = _aware(batch["expiresAt"]).isoformat()
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


async def batch_capacity(uid: str, *, daily: dict | None = None) -> dict:
    from services.send_queue import MAX_SENDS_PER_HOUR, get_daily_cap_status, get_hourly_remaining

    daily = daily if daily is not None else await get_daily_cap_status(uid)
    hourly = await get_hourly_remaining(uid)
    return {"remaining": min(hourly, daily["remaining"]), "hourlyRemaining": hourly,
            "dailyRemaining": daily["remaining"], "hourlyLimit": MAX_SENDS_PER_HOUR, "dailyLimit": daily["limit"]}


async def _assert_sender_and_resume(uid: str, sender: str, version: str) -> dict:
    from services.gmail_oauth import get_connection_status
    from services.resume import get_resume_meta

    gmail = await get_connection_status(uid)
    if not gmail.get("connected") or not gmail.get("email") or gmail["email"] != sender:
        raise HTTPException(409, "Gmail isn’t connected to the reviewed sender. Check Agent Mode connections.")
    meta = await get_resume_meta(uid)
    if not meta or meta.get("attachmentVersion") != version:
        raise HTTPException(409, "Your résumé changed. Prepare and review new drafts.")
    return meta


def _snapshot(draft: dict) -> dict:
    return {
        "draftId": draft["_id"],
        **{key: draft.get(key, "") for key in (
            "revision", "company", "recipient", "subject", "body", "source",
            "listingUrl", "listingTitle", "outreachKey",
        )},
        **{key: draft[key] for key in ("companyDomain", "matchScore", "matchedSkills", "outreachChannel") if key in draft},
    }


async def _draft_for_batch(db, *, uid, campaign, draft_id, version, revision, campaign_version):
    draft = await db.agent_drafts.find_one({"_id": draft_id, "userId": uid, "campaign": campaign})
    if (
        not draft or not draft.get("publishedApplication") or not draft.get("recipientVerified")
        or draft.get("resumeVersion") != version or draft.get("revision") != revision
        or int(draft.get("campaignRevision") or 0) != campaign_version
        or draft.get("status") not in ("Drafted", "Approved") or not draft.get("body") or not draft.get("subject")
    ):
        raise HTTPException(409, "A draft changed or was already sent. Refresh and review the batch again.")
    return draft


@router.post("/campaigns/{campaign}/batches/preview", status_code=201)
async def preview_batch(campaign: str, data: BatchSendInput, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    active = await require_active_campaign(db, uid, campaign)
    campaign_version = campaign_revision(active)
    mode = active.get("outreach_mode", "draft_only")
    floor = active.get("min_match_score", 50)
    if len({entry.id for entry in data.drafts}) != len(data.drafts):
        raise HTTPException(422, "Select distinct drafts.")
    meta = await _assert_sender_and_resume(uid, data.senderEmail, data.resumeVersion)
    snapshots = []
    for entry in data.drafts:
        snapshots.append(_snapshot(await _draft_for_batch(
            db, uid=uid, campaign=campaign, draft_id=entry.id, version=data.resumeVersion,
            revision=entry.revision, campaign_version=campaign_version,
        )))
    if len({draft["recipient"].lower() for draft in snapshots}) != len(snapshots):
        raise HTTPException(422, "Two selected drafts use the same application email. Select only one.")
    if mode == "auto_send":
        if meta.get("format") != "pdf":
            raise HTTPException(422, "Upload a PDF résumé before approving a paced outreach batch.")
        if any(item.get("outreachChannel") != "direct_email"
               or type(item.get("matchScore")) is not int
               or item["matchScore"] < floor for item in snapshots):
            raise HTTPException(422, "Paced outreach requires a verified email and published skill match at or above the campaign minimum. Remove ineligible drafts.")
    capacity = await batch_capacity(uid)
    send_now = snapshots[:capacity["remaining"]]
    # Truncate to MongoDB's datetime precision before computing a hash that must survive a roundtrip.
    now = datetime.now(timezone.utc)
    now = now.replace(microsecond=(now.microsecond // 1000) * 1000)
    expiry = now + timedelta(minutes=PREVIEW_MINUTES)
    row = {
        "_id": uuid4().hex, "userId": uid, "campaignId": campaign, "status": "previewed",
        "campaignRevision": campaign_version, "outreachMode": mode, "minMatchScore": floor,
        "senderEmail": data.senderEmail, "resumeVersion": data.resumeVersion, "resumeFileName": meta["fileName"],
        "createdAt": now, "expiresAt": expiry, "purgeAt": expiry + timedelta(hours=1),
        "items": send_now, "selectedCount": len(snapshots), "deferredCount": len(snapshots) - len(send_now),
        "capacity": capacity, "results": [],
    }
    row["previewHash"] = _hash(row)
    await db.agent_outreach_batches.insert_one(row)
    try:
        await _assert_sender_and_resume(uid, data.senderEmail, data.resumeVersion)
        await require_active_campaign(db, uid, campaign, campaign_version)
    except HTTPException:
        # Do not leave a snapshot written concurrently after résumé cleanup.
        await db.agent_outreach_batches.delete_one({"_id": row["_id"], "userId": uid, "status": "previewed"})
        raise
    return {**_present(row), **(await delivery_readiness(db))}


@router.post("/batches/{batch_id}/approve", status_code=202)
async def approve_batch(batch_id: str, data: ApproveBatch, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    key = {"_id": batch_id, "userId": uid}
    row = await db.agent_outreach_batches.find_one(key)
    if not row:
        raise HTTPException(404, "Batch not found.")
    active = await require_active_campaign(db, uid, row["campaignId"])
    if not secrets.compare_digest(row.get("previewHash", ""), data.previewHash):
        raise HTTPException(409, "This preview changed. Review the batch again.")
    if (row["status"] in ("approved", "paused", "running", "recovering", "completed", "partial", "blocked", "interrupted")
            or (row["status"] == "cancelled" and row.get("approvedAt"))):
        return _present(row)  # a retry observes the same approval, it never creates another set of deliveries
    require_campaign_delivery(active)
    delivery = await delivery_readiness(db)
    if not delivery["deliveryAvailable"]:
        raise HTTPException(503, delivery["deliveryReason"])
    now = datetime.now(timezone.utc)
    if (row["status"] != "previewed" or _aware(row["expiresAt"]) <= now
            or not secrets.compare_digest(_hash(row), data.previewHash)):
        raise HTTPException(409, "Preview expired or changed. Review the batch again.")
    if not row.get("items"):
        capacity = await batch_capacity(uid)
        raise HTTPException(429, f"No capacity was available in this preview. Remaining now: {capacity['hourlyRemaining']} this hour, {capacity['dailyRemaining']} today. Open a new preview when capacity returns. Nothing was queued.")
    capacity = await batch_capacity(uid)
    if capacity["remaining"] < len(row["items"]):
        raise HTTPException(409, f"Sending capacity changed. Remaining: {capacity['hourlyRemaining']} this hour, {capacity['dailyRemaining']} today. Review a new preview.")
    await _assert_sender_and_resume(uid, row["senderEmail"], row["resumeVersion"])
    campaign_version = int(row.get("campaignRevision") or 0)
    for item in row["items"]:
        draft = await _draft_for_batch(
            db, uid=uid, campaign=row["campaignId"], draft_id=item["draftId"],
            version=row["resumeVersion"], revision=item["revision"], campaign_version=campaign_version,
        )
        if _snapshot(draft) != item:
            raise HTTPException(409, "A draft changed. Review the batch again.")
    async with campaign_write_guard(db, uid, row["campaignId"], campaign_version) as held:
        await confirm_campaign_write_guard(db, held)
        approval_time = datetime.now(timezone.utc)
        dispatch_minutes = PACED_DISPATCH_MINUTES if row.get("outreachMode") == "auto_send" else DISPATCH_MINUTES
        updated = await db.agent_outreach_batches.find_one_and_update(
            {**key, "status": "previewed", "previewHash": data.previewHash, "expiresAt": {"$gt": approval_time}},
            {"$set": {"status": "approved", "approvedAt": approval_time,
                      "executeBefore": approval_time + timedelta(minutes=dispatch_minutes), "purgeAt": None}},
            return_document=ReturnDocument.AFTER,
        )
    if updated:
        return _present(updated)
    current = await db.agent_outreach_batches.find_one(key)
    if current and current.get("previewHash") == data.previewHash and current.get("approvedAt"):
        return _present(current)
    raise HTTPException(409, "The batch changed. Review it again.")


@router.get("/campaigns/{campaign}/batches")
async def batch_history(campaign: str, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    await require_active_campaign(db, uid, campaign)
    rows = await db.agent_outreach_batches.find(
        {"campaignId": campaign, "userId": uid, "status": {"$ne": "previewed"}}
    ).sort("createdAt", -1).to_list(20)
    return [_present(row, history=True) for row in rows]


@router.get("/batches/{batch_id}")
async def batch_status(batch_id: str, response: Response, user=Depends(agent_user)):
    response.headers["Cache-Control"] = "private, no-store"
    db = _get_db()
    row = await db.agent_outreach_batches.find_one({"_id": batch_id, "userId": user["uid"]})
    if not row:
        raise HTTPException(404, "Batch not found.")
    return {**_present(row), **(await delivery_readiness(db))}


@router.get("/batches/{batch_id}/preview-resume")
async def preview_resume(batch_id: str, user=Depends(agent_user)):
    from services.resume import get_resume_attachment

    db, uid = _get_db(), user["uid"]
    row = await db.agent_outreach_batches.find_one({"_id": batch_id, "userId": uid})
    if not row:
        raise HTTPException(404, "Batch not found.")
    if row.get("status") != "previewed" or _aware(row["expiresAt"]) <= datetime.now(timezone.utc):
        raise HTTPException(409, "Review an active batch to preview its résumé.")
    await require_active_campaign(db, uid, row["campaignId"], int(row.get("campaignRevision") or 0))
    await _assert_sender_and_resume(uid, row["senderEmail"], row["resumeVersion"])
    data, filename, mime = await get_resume_attachment(uid, row["resumeVersion"])
    disposition = "inline" if mime == "application/pdf" else "attachment"
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename, safe='')}",
    })


def _audit_update(event: str, now: datetime) -> dict:
    return {"deliveryAudit": {"$each": [{"event": event, "at": now}], "$slice": -20}}


@router.post("/batches/{batch_id}/pause")
async def pause_batch(batch_id: str, user=Depends(agent_user)):
    db = _get_db()
    key = {"_id": batch_id, "userId": user["uid"]}
    now = datetime.now(timezone.utc)
    row = await db.agent_outreach_batches.find_one_and_update(
        {**key, "status": "approved", "executeBefore": {"$gt": now}, "stopRequestedAt": None},
        {"$set": {"status": "paused", "pausedAt": now}, "$push": _audit_update("paused", now)},
        return_document=ReturnDocument.AFTER,
    )
    if row:
        return _present(row)
    current = await db.agent_outreach_batches.find_one(key)
    if not current:
        raise HTTPException(404, "Batch not found.")
    if current["status"] == "paused":
        return _present(current)
    raise HTTPException(409, "Only queued batches can be paused. Use Stop unsent emails if delivery has started.")


@router.post("/batches/{batch_id}/resume")
async def resume_batch(batch_id: str, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    key = {"_id": batch_id, "userId": uid}
    current = await db.agent_outreach_batches.find_one(key)
    if not current:
        raise HTTPException(404, "Batch not found.")
    if current["status"] != "paused":
        raise HTTPException(409, "This batch is not paused.")
    if _aware(current["executeBefore"]) <= datetime.now(timezone.utc):
        raise HTTPException(409, "The approval window expired. Review a new batch.")
    if current.get("resumeRevoked") or not secrets.compare_digest(_hash(current), current.get("previewHash", "")):
        raise HTTPException(409, "The approved résumé or batch changed. Review a new batch.")
    expected_revision = int(current.get("campaignRevision") or 0)
    await _assert_sender_and_resume(uid, current["senderEmail"], current["resumeVersion"])
    readiness = await delivery_readiness(db)
    if not readiness["deliveryAvailable"]:
        raise HTTPException(503, readiness["deliveryReason"])
    async with campaign_write_guard(db, uid, current["campaignId"], expected_revision) as held:
        await confirm_campaign_write_guard(db, held)
        now = datetime.now(timezone.utc)
        row = await db.agent_outreach_batches.find_one_and_update(
            {**key, "status": "paused", "pausedAt": current["pausedAt"],
             "executeBefore": {"$gt": now}, "stopRequestedAt": None, "resumeRevoked": {"$ne": True}},
            {"$set": {"status": "approved", "resumedAt": now}, "$push": _audit_update("resumed", now)},
            return_document=ReturnDocument.AFTER,
        )
    if not row:
        raise HTTPException(409, "The batch changed. Check its current status.")
    return _present(row)


@router.post("/batches/{batch_id}/cancel")
async def cancel_batch(batch_id: str, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    key = {"_id": batch_id, "userId": uid}
    now = datetime.now(timezone.utc)
    for _ in range(3):  # An approved batch can be claimed or parked during this request.
        current = await db.agent_outreach_batches.find_one(key)
        if not current:
            raise HTTPException(404, "Batch not found.")
        status = current["status"]
        if status == "cancelled" or current.get("stopRequestedAt"):
            return _present(current)
        if status not in ("previewed", "paused", "approved", "running", "recovering"):
            raise HTTPException(409, "This batch has already finished.")
        fields = {"stopRequestedAt": now}
        if status in ("previewed", "paused", "approved"):
            fields.update(status="cancelled", finishedAt=now, nextSendAt=None, purgeAt=None)
            results = list(current.get("results", []))
            if status == "previewed":
                fields["items"] = []
            else:
                recorded = {item["draftId"] for item in results}
                results.extend({"draftId": item["draftId"], "company": item["company"],
                                "status": "blocked", "error": "Cancelled before delivery."}
                               for item in current.get("items", []) if item["draftId"] not in recorded)
                fields["results"] = results
        row = await db.agent_outreach_batches.find_one_and_update(
            {**key, "status": status, "stopRequestedAt": None},
            {"$set": fields, "$push": _audit_update("stop_requested", now)},
            return_document=ReturnDocument.AFTER,
        )
        if row:
            if status in ("approved", "paused"):
                await db.agent_send_queue.update_many(
                    {"userId": uid, "outreachBatchId": batch_id, "status": "queued"},
                    {"$set": {"status": "failed", "lastError": "Cancelled before delivery.", "updatedAt": now}},
                )
            return _present(row)
    raise HTTPException(409, "The batch changed. Check its current status.")
