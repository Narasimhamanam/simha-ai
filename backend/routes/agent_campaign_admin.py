"""Safe, owner-only campaign editing and logical deletion."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from pymongo import ReturnDocument

from database import _get_db
from routes.agent_mode import Campaign, agent_user
from services.campaign_state import (
    append_campaign_audit, campaign_delivery_paused, campaign_edit_categories, campaign_response,
    campaign_revision, campaign_write_guard, require_active_campaign,
)

router = APIRouter(prefix="/api/agent", tags=["Agent Mode"])


class EditCampaign(Campaign):
    revision: int = Field(default=0, ge=0)


async def _change(db, uid: str, campaign_id: str, revision: int | None, changes: dict, *, archive=False):
    async with campaign_write_guard(db, uid, campaign_id, revision, purpose="mutation") as row:
        # Approval takes this same lease before changing the batch to approved.
        active = await db.agent_outreach_batches.find_one({
            "userId": uid, "campaignId": campaign_id,
            "status": {"$in": ["approved", "running", "recovering", "paused"]},
        }, {"_id": 1})
        if active:
            raise HTTPException(409, "Wait for the active batch to finish or cancel it before changing the campaign.")
        now = datetime.now(timezone.utc)
        fields = {**changes, "revision": campaign_revision(row) + 1, "updatedAt": now}
        if archive:
            fields["archivedAt"] = now
        elif categories := campaign_edit_categories(row, changes):
            fields["deliveryAudit"] = append_campaign_audit(
                row, {"event": "edited", "at": now, "categories": categories},
            )
        updated = await db.agent_campaigns.find_one_and_update(
            {"_id": campaign_id, "userId": uid, "archivedAt": None, "revision": row.get("revision"),
             "writeLease": row["writeLease"], "writeLeaseUntil": {"$gt": now}},
            {"$set": fields},
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            raise HTTPException(409, "The campaign changed or the operation expired. Refresh and try again.")
        # Existing drafts and previews are version-bound. Leave history intact;
        # stale drafts cannot be approved/sent and stale previews can't be accepted.
        return campaign_response(updated)


@router.patch("/campaigns/{campaign}")
async def edit_campaign(campaign: str, data: EditCampaign, user=Depends(agent_user)):
    return await _change(_get_db(), user["uid"], campaign, data.revision, data.model_dump(exclude={"revision"}))


@router.delete("/campaigns/{campaign}")
async def delete_campaign(campaign: str, revision: int | None = Query(default=None, ge=0), user=Depends(agent_user)):
    await _change(_get_db(), user["uid"], campaign, revision, {}, archive=True)
    return {"deleted": True}


async def _stop_unstarted(db, uid: str, campaign_id: str, prior: int, now: datetime):
    # Work already in Gmail keeps its outcome. A campaign revision fence and
    # delivery bit are authoritative even if a cleanup write is interrupted.
    scoped = {"userId": uid, "campaignId": campaign_id}
    old = {**scoped, "campaignRevision": {"$in": [prior, None] if prior == 0 else [prior]}}
    await db.agent_outreach_batches.update_many(
        {**old, "status": {"$in": ["previewed", "approved", "paused"]}},
        {"$set": {"status": "cancelled", "finishedAt": now, "stopRequestedAt": now,
                  "nextSendAt": None, "purgeAt": None}},
    )
    await db.agent_outreach_batches.update_many(
        {**old, "status": {"$in": ["running", "recovering"]}, "stopRequestedAt": None},
        {"$set": {"stopRequestedAt": now}},
    )
    await db.agent_send_queue.update_many(
        {**scoped, "status": {"$in": ["queued", "scheduled"]}, "createdAt": {"$lte": now}},
        {"$set": {"status": "cancelled", "updatedAt": now, "lastError": "Campaign paused before delivery.",
                  "cancelledBeforeProvider": True}},
    )


async def _set_delivery_state(db, uid: str, campaign_id: str, revision: int, paused: bool):
    current = await require_active_campaign(db, uid, campaign_id)
    prior = campaign_revision(current)
    if prior != revision:
        raise HTTPException(409, "The campaign changed. Refresh it before changing delivery.")
    if campaign_delivery_paused(current) == paused:
        if paused and isinstance(current.get("deliveryPausedAt"), datetime):
            paused_at = current["deliveryPausedAt"]
            await _stop_unstarted(db, uid, campaign_id, prior - 1,
                                  paused_at.replace(tzinfo=timezone.utc) if paused_at.tzinfo is None else paused_at)
        return campaign_response(current)

    async def change(held: dict):
        now = datetime.now(timezone.utc)
        entry = {"event": "paused" if paused else "resumed", "at": now}
        fields = {
            "deliveryPaused": paused, "deliveryPausedAt": now if paused else None,
            "deliveryAudit": append_campaign_audit(held, entry),
            "revision": prior + 1, "updatedAt": now,
        }
        updated = await db.agent_campaigns.find_one_and_update(
            {"_id": campaign_id, "userId": uid, "archivedAt": None, "revision": held.get("revision"),
             "writeLease": held["writeLease"], "writeLeaseUntil": {"$gt": now}},
            {"$set": fields}, return_document=ReturnDocument.AFTER,
        )
        if not updated:
            raise HTTPException(409, "The campaign changed. Refresh it before changing delivery.")
        if paused:
            await _stop_unstarted(db, uid, campaign_id, prior, now)
        return campaign_response(updated)

    # A provider claim might be in flight. A safety stop can fence it (and
    # prevent later sends) without waiting for Gmail or clearing its lease.
    # Resume always takes the normal mutation lease and never promotes old rows.
    if paused and current.get("writeLeasePurpose") in {"manual_send", "batch_send"} and current.get("writeLease"):
        try:
            return await change(current)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            # Gmail may have finished and released its lease during that CAS;
            # use the ordinary mutation lease, still requiring the old revision.
    async with campaign_write_guard(db, uid, campaign_id, revision, purpose="mutation") as held:
        return await change(held)


@router.post("/campaigns/{campaign}/pause")
async def pause_campaign(campaign: str, revision: int = Query(ge=0), user=Depends(agent_user)):
    return await _set_delivery_state(_get_db(), user["uid"], campaign, revision, True)


@router.post("/campaigns/{campaign}/resume")
async def resume_campaign(campaign: str, revision: int = Query(ge=0), user=Depends(agent_user)):
    return await _set_delivery_state(_get_db(), user["uid"], campaign, revision, False)
