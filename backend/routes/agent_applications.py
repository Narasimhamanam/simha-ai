"""User-reported website applications, separate from email delivery."""

import hashlib
import os
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from database import _get_db
from routes.agent_mode import agent_user
from security.rate_limiter import rate_limit_check
from services.campaign_state import campaign_revision, get_active_campaign

router = APIRouter(prefix="/api/agent", tags=["Agent Mode"])
_ACTIVE_OPENING_CHECKS = set()
_MAX_OPENING_CHECKS = 4


class WebsiteApplication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=3, max_length=2048)
    listingTitle: str = Field(default="", max_length=250)


class OpeningRecheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=3, max_length=2048)
    listingTitle: str = Field(min_length=1, max_length=250)


def _opening_snapshot_key(uid: str, campaign: str) -> dict:
    return {"_id": hashlib.sha256(f"{uid}:{campaign}".encode()).hexdigest(),
            "userId": uid, "campaignId": campaign}


@router.get("/campaigns/{campaign}/openings")
async def saved_openings(campaign: str, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    camp = await get_active_campaign(db, uid, campaign)
    if not camp:
        raise HTTPException(404, "Campaign not found.")
    row = await db.agent_opening_snapshots.find_one(_opening_snapshot_key(uid, campaign))
    if not row or row.get("campaignRevision", 0) != campaign_revision(camp):
        return None
    timestamp = row["observedAt"]
    results = row["results"]
    return {**results, "saved": True,
            "observedAt": timestamp.replace(tzinfo=timezone.utc) if timestamp.tzinfo is None else timestamp}


@router.post("/campaigns/{campaign}/openings/recheck")
async def recheck_saved_opening(campaign: str, data: OpeningRecheck, request: Request, user=Depends(agent_user)):
    from services.company_discovery import recheck_opening

    rate_limit_check(request, limit=10)
    db, uid = _get_db(), user["uid"]
    camp = await get_active_campaign(db, uid, campaign)
    if not camp:
        raise HTTPException(404, "Campaign not found.")
    snapshot = await db.agent_opening_snapshots.find_one(_opening_snapshot_key(uid, campaign))
    revision = campaign_revision(camp)
    if not snapshot or snapshot.get("campaignRevision", 0) != revision:
        raise HTTPException(409, "Discover openings for this campaign again before checking a listing.")
    matches = [row for row in snapshot["results"]["companies"]
               if row["url"] == data.url and row["title"] == data.listingTitle]
    if len(matches) != 1:
        raise HTTPException(404, "Opening not found in your current discovery results.")
    # Keep source refreshes bounded across signed-in users. A busy check is
    # read-only and can be retried without changing the application state.
    if uid in _ACTIVE_OPENING_CHECKS or len(_ACTIVE_OPENING_CHECKS) >= _MAX_OPENING_CHECKS:
        raise HTTPException(429, "An employer check is already in progress. Try again shortly.")
    _ACTIVE_OPENING_CHECKS.add(uid)
    try:
        checked = await recheck_opening(matches[0])
    finally:
        _ACTIVE_OPENING_CHECKS.discard(uid)
    current = await get_active_campaign(db, uid, campaign)
    if not current or campaign_revision(current) != revision:
        raise HTTPException(409, "Campaign changed while checking the opening. Discover again.")
    return checked


@router.post("/campaigns/{campaign}/discover")
async def discover_campaign_openings(
    campaign: str, include_provider_leads: bool = False, user=Depends(agent_user),
    work_mode: Literal["remote", "hybrid", "on_site"] | None = None,
    fresher_only: bool = False,
    graduation_year: Annotated[int | None, Query(ge=2000, le=2099)] = None,
    max_internship_weeks: Annotated[int | None, Query(ge=1, le=104)] = None,
    deadline_within_days: Annotated[int | None, Query(ge=1, le=90)] = None,
):
    from services.company_discovery import search_companies
    from services.job_research import enrich_matches
    from services.resume import get_resume_text
    from services.resume_tools import snapshot_role_skills

    db, uid = _get_db(), user["uid"]
    camp = await get_active_campaign(db, uid, campaign)
    if not camp:
        raise HTTPException(404, "Campaign not found.")
    filters = {key: value for key, value in {
        "work_mode": work_mode, "fresher_only": fresher_only,
        "graduation_year": graduation_year, "deadline_within_days": deadline_within_days,
        "max_internship_weeks": max_internship_weeks if camp["goal"] == "Internship" else None,
        "paid_only": camp["goal"] == "Internship" and
                     str(camp.get("stipend", "")).strip().casefold() == "paid only",
    }.items() if value is not None and value is not False}
    result = await search_companies(role=camp["role"], locations=camp["locations"], goal=camp["goal"],
                                    include_trackers=True, **filters,
                                    **({"include_provider_leads": True} if include_provider_leads and os.getenv("AGENT_CONTACT_PROVIDER_LEADS_ENABLED", "").strip().lower() == "true" else {}))
    try:
        resume_text = await get_resume_text(uid) or ""
    except HTTPException as exc:
        if exc.status_code >= 500:
            resume_text = ""  # Missing encryption configuration must not prevent public job research.
        else:
            raise
    role_skills = snapshot_role_skills(result["companies"])
    companies, skills_used = enrich_matches(result["companies"], resume_text)
    result = {**result, "companies": companies, "searchDetails": {
        "emailResults": sum(bool(row.get("contacts")) for row in companies),
        "websiteResults": sum(not row.get("contacts") for row in companies),
        "compensationResults": sum(bool(row.get("compensation")) for row in companies),
        "resumeSkillsUsed": skills_used,
    }}
    if companies and not result["searchDetails"]["emailResults"]:
        result["message"] = (result.get("message", "") +
            " None of these openings published an email for applications; use the employer links below.").strip()
    latest = await get_active_campaign(db, uid, campaign)
    revision = campaign_revision(camp)
    if not latest or campaign_revision(latest) != revision:
        raise HTTPException(409, "Campaign changed during research. Discover again for the new filters.")
    key = _opening_snapshot_key(uid, campaign)
    now = datetime.now(timezone.utc)
    now = now.replace(microsecond=(now.microsecond // 1000) * 1000)
    fields = {"observedAt": now, "purgeAt": now + timedelta(days=7), "results": result,
              "campaignRevision": revision, "roleSkills": role_skills}
    try:
        await db.agent_opening_snapshots.update_one(key, {"$set": fields}, upsert=True)
    except DuplicateKeyError:
        await db.agent_opening_snapshots.update_one(key, {"$set": fields})
    return {**result, "observedAt": now, "saved": False}


@router.get("/campaigns/{campaign}/website-applications")
async def website_applications(campaign: str, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    if not await get_active_campaign(db, uid, campaign):
        raise HTTPException(404, "Campaign not found.")
    return await db.agent_website_applications.find(
        {"userId": uid, "campaignId": campaign}, {"userId": 0}
    ).sort("appliedAt", -1).to_list(100)


@router.post("/campaigns/{campaign}/website-applications", status_code=201)
async def mark_website_application(campaign: str, data: WebsiteApplication, user=Depends(agent_user)):
    from services.company_discovery import search_companies

    db, uid = _get_db(), user["uid"]
    camp = await get_active_campaign(db, uid, campaign)
    if not camp:
        raise HTTPException(404, "Campaign not found.")
    found = await search_companies(role=camp["role"], locations=camp["locations"], goal=camp["goal"], include_trackers=True)
    candidates = [row for row in found["companies"] if row["url"] == data.url and not row.get("contacts")
                  and (not data.listingTitle or data.listingTitle == row["title"])]
    if len(candidates) != 1:
        raise HTTPException(409, "Could not identify this website listing. Refresh discovery and try again.")
    row = candidates[0]
    identifier = hashlib.sha256(f"{uid}:{campaign}:{row['url']}:{row['title']}".encode()).hexdigest()
    record = {"_id": identifier, "userId": uid, "campaignId": campaign, "status": "applied", "outreachStatus": "applied_on_portal",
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
    db, uid = _get_db(), user["uid"]
    if not await get_active_campaign(db, uid, campaign):
        raise HTTPException(404, "Campaign not found.")
    result = await db.agent_website_applications.delete_one(
        {"_id": application, "userId": uid, "campaignId": campaign}
    )
    if not result.deleted_count:
        raise HTTPException(404, "Website application not found.")
    return {"deleted": True}
