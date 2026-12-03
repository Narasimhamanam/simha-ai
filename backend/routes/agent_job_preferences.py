"""Private job profiles/saved searches and on-demand evidence-based digests."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator, model_validator
from pymongo.errors import DuplicateKeyError

from database import _get_db
from routes.agent_mode import agent_user
from services.campaign_state import campaign_revision
from services.city_catalog import MAX_CITIES, normalize_locations
from services.job_preferences import DAILY_HOURS, MAX_IN_APP_NOTICES, MAX_SNAPSHOTS, build_job_alerts, rank_snapshot_openings

router = APIRouter(prefix="/api/agent/job-preferences", tags=["Agent Mode"])
MAX_SAVED_SEARCHES = 12
ID_PATTERN = r"^[a-f0-9]{32}$"
MAX_DISMISSED_ALERTS = 240
AlertID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class JobFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    goal: Literal["Any", "Internship", "Job"] = "Any"
    role: str = Field(default="", max_length=120)
    locations: list[str] = Field(default_factory=list, max_length=MAX_CITIES)
    workModes: list[Literal["remote", "hybrid", "on_site"]] = Field(default_factory=list, max_length=3)
    stipend: Literal["Paid only", "Unpaid OK", "Any"] = "Any"
    freshersOnly: bool = False
    internshipDurationMonths: int | None = Field(default=None, ge=1, le=24)

    @field_validator("locations")
    @classmethod
    def validate_cities(cls, cities):
        return normalize_locations(cities) if cities else []

    @field_validator("workModes")
    @classmethod
    def unique_modes(cls, modes):
        return list(dict.fromkeys(modes))

    @model_validator(mode="after")
    def duration_is_for_internships(self):
        if self.internshipDurationMonths and self.goal != "Internship":
            raise ValueError("Select Internship before filtering by duration.")
        return self


class JobProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    graduationYear: int | None = Field(default=None, ge=1900, le=2100)
    experienceYears: float | None = Field(default=None, ge=0, le=60, allow_inf_nan=False)
    authorizedInIndia: bool | None = None
    portfolioUrl: str = Field(default="", max_length=500)
    preferences: JobFilters = Field(default_factory=JobFilters)

    @field_validator("portfolioUrl")
    @classmethod
    def valid_portfolio_url(cls, value):
        if not value:
            return ""
        if any(ord(char) < 33 or ord(char) == 127 or char == "\\" for char in value):
            raise ValueError("Use a public HTTPS portfolio link.")
        try:
            url = urlsplit(value)
        except ValueError:
            raise ValueError("Use a public HTTPS portfolio link.") from None
        if (url.scheme != "https" or not url.hostname or "." not in url.hostname or
                url.username or url.password or url.query):
            raise ValueError("Use a public HTTPS portfolio link without account credentials or query parameters.")
        return value


class ProfileVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    profile: JobProfile


class SaveSearchVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: int = Field(ge=0)
    label: str = Field(min_length=1, max_length=60)
    filters: JobFilters


class AlertSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class AlertDismissal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[AlertID] = Field(min_length=1, max_length=MAX_IN_APP_NOTICES)


def _target(uid):
    return {"_id": sha256(f"job-preferences:{uid}".encode()).hexdigest(), "userId": uid}


def _collection():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Job preferences are temporarily unavailable.")
    return db


def _public(row):
    if not row:
        return {"revision": 0, "profile": JobProfile().model_dump(), "searches": []}
    return {"revision": row["revision"], "profile": row.get("profile") or JobProfile().model_dump(),
            "searches": sorted(row.get("searches", {}).values(), key=lambda search: search["label"].casefold())}


async def _current_for_update(db, uid, revision):
    key = _target(uid)
    row = await db.agent_job_preferences.find_one(key)
    if (row["revision"] if row else 0) != revision:
        raise HTTPException(409, "Your workspace changed. Reload job preferences and try again.")
    return key, row


async def _write(db, key, row, fields):
    stamp = datetime.now(timezone.utc)
    coll = db.agent_job_preferences
    if row:
        result = await coll.update_one({**key, "revision": row["revision"]},
                                       {"$set": {**fields, "updatedAt": stamp}, "$inc": {"revision": 1}})
        if not result.matched_count:
            raise HTTPException(409, "Your workspace changed. Reload job preferences and try again.")
    else:
        try:
            await coll.insert_one({**key, **fields, "revision": 1, "updatedAt": stamp})
        except DuplicateKeyError:
            raise HTTPException(409, "Your workspace changed. Reload job preferences and try again.") from None
    return _public(await coll.find_one(key))


@router.get("")
async def job_preferences(user=Depends(agent_user)):
    db = _collection()
    return _public(await db.agent_job_preferences.find_one(_target(user["uid"])))


@router.put("/profile")
async def save_job_profile(data: ProfileVersion, user=Depends(agent_user)):
    db = _collection()
    key, row = await _current_for_update(db, user["uid"], data.revision)
    return await _write(db, key, row, {"profile": data.profile.model_dump()})


@router.delete("/profile")
async def clear_job_profile(revision: int = Query(ge=0), user=Depends(agent_user)):
    db = _collection()
    key, row = await _current_for_update(db, user["uid"], revision)
    return await _write(db, key, row, {"profile": {}}) if row else _public(None)


@router.put("/searches/{identifier}")
async def save_search(data: SaveSearchVersion, identifier: str = Path(pattern=ID_PATTERN), user=Depends(agent_user)):
    db = _collection()
    key, row = await _current_for_update(db, user["uid"], data.revision)
    searches = dict((row or {}).get("searches", {}))
    if identifier not in searches and len(searches) >= MAX_SAVED_SEARCHES:
        raise HTTPException(422, f"Save up to {MAX_SAVED_SEARCHES} searches. Delete an older one first.")
    searches[identifier] = {"id": identifier, "label": data.label, "filters": data.filters.model_dump()}
    return await _write(db, key, row, {"searches": searches})


@router.delete("/searches/{identifier}")
async def delete_search(identifier: str = Path(pattern=ID_PATTERN), revision: int = Query(ge=0), user=Depends(agent_user)):
    db = _collection()
    key, row = await _current_for_update(db, user["uid"], revision)
    searches = dict((row or {}).get("searches", {}))
    if identifier not in searches:
        raise HTTPException(404, "Saved search not found.")
    del searches[identifier]
    return await _write(db, key, row, {"searches": searches})


@router.get("/shortlist")
async def job_shortlist(search: str | None = Query(default=None, pattern=ID_PATTERN), user=Depends(agent_user)):
    db, uid = _collection(), user["uid"]
    preferences = await db.agent_job_preferences.find_one(_target(uid)) or {}
    profile = preferences.get("profile") or {}
    chosen = (preferences.get("searches") or {}).get(search) if search else None
    if search and not chosen:
        raise HTTPException(404, "Saved search not found.")
    filters = chosen["filters"] if chosen else profile.get("preferences") or {}
    return await _rank_owned_snapshots(db, uid, profile, filters)


async def _rank_owned_snapshots(db, uid, profile, filters):
    now = datetime.now(timezone.utc)
    snapshots = await db.agent_opening_snapshots.find({
        "userId": uid, "observedAt": {"$gte": now - timedelta(hours=DAILY_HOURS), "$lte": now},
    }, {"results.companies": 1, "observedAt": 1, "campaignId": 1, "campaignRevision": 1}).sort(
        "observedAt", -1
    ).to_list(MAX_SNAPSHOTS)
    campaign_ids = [snap.get("campaignId") for snap in snapshots if isinstance(snap.get("campaignId"), str)]
    active = await db.agent_campaigns.find({"_id": {"$in": campaign_ids}, "userId": uid, "archivedAt": None},
                                          {"_id": 1, "revision": 1}).to_list(MAX_SNAPSHOTS) if campaign_ids else []
    revisions = {row["_id"]: campaign_revision(row) for row in active}
    current = [snap for snap in snapshots if snap.get("campaignId") in revisions and
               revisions[snap["campaignId"]] == snap.get("campaignRevision", 0)]
    return rank_snapshot_openings(current, profile, filters, now)


@router.get("/alerts")
async def get_job_alerts(user=Depends(agent_user)):
    db, uid = _collection(), user["uid"]
    row = await db.agent_job_preferences.find_one(_target(uid)) or {}
    if row.get("jobAlertsEnabled") is not True:
        # An unopened/opted-out workspace does exactly one keyed read.
        return {"enabled": False, "notices": []}
    profile = row.get("profile") or {}
    digest = await _rank_owned_snapshots(db, uid, profile, profile.get("preferences") or {})
    notices = build_job_alerts(digest, row.get("dismissedJobAlerts") or [])
    return {"enabled": True, "notices": notices, "asOf": digest["asOf"]}


@router.put("/alerts")
async def set_job_alerts(data: AlertSetting, user=Depends(agent_user)):
    db, uid = _collection(), user["uid"]
    collection = db.agent_job_preferences
    key, changes = _target(uid), {"$set": {"jobAlertsEnabled": data.enabled}}
    try:
        await collection.update_one(key, {**changes, "$setOnInsert": {"revision": 0}}, upsert=True)
    except DuplicateKeyError:
        # Profile creation and the alert switch can race across tabs.
        if not (await collection.update_one(key, changes)).matched_count:
            raise HTTPException(409, "Preferences changed. Reload job alerts and try again.") from None
    return {"enabled": data.enabled}


@router.post("/alerts/dismiss")
async def dismiss_job_alerts(data: AlertDismissal, user=Depends(agent_user)):
    db, uid = _collection(), user["uid"]
    ids = list(dict.fromkeys(data.ids))
    # A single, bounded update preserves other devices' dismissals without
    # changing the profile/search revision. Only the current owner is touched.
    remaining = {"$filter": {"input": {"$ifNull": ["$dismissedJobAlerts", []]},
                             "as": "seen", "cond": {"$not": [{"$in": ["$$seen", ids]}]}}}
    result = await db.agent_job_preferences.update_one(
        {**_target(uid), "jobAlertsEnabled": True},
        [{"$set": {"dismissedJobAlerts": {"$slice": [{"$concatArrays": [remaining, ids]},
                                                    -MAX_DISMISSED_ALERTS]}}}],
    )
    if not result.matched_count:
        raise HTTPException(409, "Job alerts are off. Reload the alert settings.")
    return {"dismissed": ids}
