"""User-reported website applications, separate from email delivery."""

import hashlib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from database import _get_db
from routes.agent_mode import agent_user

router = APIRouter(prefix="/api/agent", tags=["Agent Mode"])


class WebsiteApplication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=3, max_length=2048)
    listingTitle: str = Field(default="", max_length=250)


def _opening_snapshot_key(uid: str, campaign: str) -> dict:
    return {"_id": hashlib.sha256(f"{uid}:{campaign}".encode()).hexdigest(),
            "userId": uid, "campaignId": campaign}


@router.get("/campaigns/{campaign}/openings")
async def saved_openings(campaign: str, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    if not await db.agent_campaigns.find_one({"_id": campaign, "userId": uid}):
        raise HTTPException(404, "Campaign not found.")
    row = await db.agent_opening_snapshots.find_one(_opening_snapshot_key(uid, campaign))
    if not row:
        return None
    timestamp = row["observedAt"]
    return {**row["results"], "saved": True,
            "observedAt": timestamp.replace(tzinfo=timezone.utc) if timestamp.tzinfo is None else timestamp}


@router.post("/campaigns/{campaign}/discover")
async def discover_campaign_openings(campaign: str, user=Depends(agent_user)):
    from services.company_discovery import search_companies

    db, uid = _get_db(), user["uid"]
    camp = await db.agent_campaigns.find_one({"_id": campaign, "userId": uid})
    if not camp:
        raise HTTPException(404, "Campaign not found.")
    result = await search_companies(role=camp["role"], locations=camp["locations"], goal=camp["goal"],
                                    include_trackers=True)
    key = _opening_snapshot_key(uid, campaign)
    now = datetime.now(timezone.utc)
    now = now.replace(microsecond=(now.microsecond // 1000) * 1000)
    fields = {"observedAt": now, "purgeAt": now + timedelta(days=7), "results": result}
    try:
        await db.agent_opening_snapshots.update_one(key, {"$set": fields}, upsert=True)
    except DuplicateKeyError:
        await db.agent_opening_snapshots.update_one(key, {"$set": fields})
    return {**result, "observedAt": now, "saved": False}


@router.get("/campaigns/{campaign}/website-applications")
async def website_applications(campaign: str, user=Depends(agent_user)):
    return await _get_db().agent_website_applications.find(
        {"userId": user["uid"], "campaignId": campaign}, {"userId": 0}
    ).sort("appliedAt", -1).to_list(100)


@router.post("/campaigns/{campaign}/website-applications", status_code=201)
async def mark_website_application(campaign: str, data: WebsiteApplication, user=Depends(agent_user)):
    from services.company_discovery import search_companies

    db, uid = _get_db(), user["uid"]
    camp = await db.agent_campaigns.find_one({"_id": campaign, "userId": uid})
    if not camp:
        raise HTTPException(404, "Campaign not found.")
    found = await search_companies(role=camp["role"], locations=camp["locations"], goal=camp["goal"], include_trackers=True)
    candidates = [row for row in found["companies"] if row["url"] == data.url and not row.get("contacts")
                  and (not data.listingTitle or data.listingTitle == row["title"])]
    if len(candidates) != 1:
        raise HTTPException(409, "Could not identify this website listing. Refresh discovery and try again.")
    row = candidates[0]
    identifier = hashlib.sha256(f"{uid}:{campaign}:{row['url']}:{row['title']}".encode()).hexdigest()
    record = {"_id": identifier, "userId": uid, "campaignId": campaign, "status": "applied",
              **{key: row[key] for key in ("title", "url", "name", "location")}, "appliedAt": datetime.now(timezone.utc)}
    key = {"_id": identifier, "userId": uid}
    try:
        await db.agent_website_applications.update_one(key, {"$setOnInsert": record}, upsert=True)
    except DuplicateKeyError:
        if not await db.agent_website_applications.find_one(key):
            raise
    return await db.agent_website_applications.find_one(key, {"userId": 0})


@router.delete("/campaigns/{campaign}/website-applications/{application}")
async def undo_website_application(campaign: str, application: str, user=Depends(agent_user)):
    result = await _get_db().agent_website_applications.delete_one(
        {"_id": application, "userId": user["uid"], "campaignId": campaign}
    )
    if not result.deleted_count:
        raise HTTPException(404, "Website application not found.")
    return {"deleted": True}
