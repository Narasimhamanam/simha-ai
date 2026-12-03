"""Safe, owner-only campaign editing and logical deletion."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from pymongo import ReturnDocument

from database import _get_db
from routes.agent_mode import Campaign, agent_user
from services.campaign_state import campaign_response, campaign_revision, campaign_write_guard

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
