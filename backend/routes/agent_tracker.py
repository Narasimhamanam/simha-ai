"""Authenticated Job Tracker endpoints. They never send email or read inboxes."""

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

from database import _get_db
from routes.agent_mode import agent_user
from services.application_tracker import (
    FOLLOW_UP_ALLOWED_STAGES, STAGE_HISTORY_LIMIT, dashboard, manual_record, now_utc,
    owned_source, present_record, proof_csv, safe_web_url,
)

router = APIRouter(prefix="/api/agent/tracker", tags=["Application Tracker"])
Stage = Literal["shortlisted", "applied", "replied", "interviewed", "rejected", "offered"]
PRIVATE_HEADERS = {"Cache-Control": "no-store"}


class ManualApplication(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    company: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=250)
    url: str = Field(default="", max_length=2048)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        if value and not safe_web_url(value):
            raise ValueError("Use a valid HTTP or HTTPS listing URL.")
        return value


class StageUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: Stage


class FollowUpUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dueAt: datetime | None

    @field_validator("dueAt")
    @classmethod
    def require_timezone(cls, value):
        if value is not None and value.utcoffset() is None:
            raise ValueError("Choose a reminder date with an explicit time zone.")
        return value


def _db():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Application tracking is temporarily unavailable.")
    return db


@router.get("")
async def application_dashboard(response: Response, user=Depends(agent_user)):
    response.headers.update(PRIVATE_HEADERS)
    return await dashboard(_db(), user["uid"])


@router.get("/export.csv")
async def export_applications(user=Depends(agent_user)):
    report = await dashboard(_db(), user["uid"])
    return Response(content=proof_csv(report["applications"]), media_type="text/csv",
                    headers={**PRIVATE_HEADERS, "Content-Disposition": 'attachment; filename="simha-applications.csv"',
                             "X-Simha-Export-Truncated": str(report["applicationsTruncated"]).lower()})


@router.get("/{record_id}/proof.csv")
async def export_proof(record_id: str, user=Depends(agent_user)):
    db, uid = _db(), user["uid"]
    base = await owned_source(db, uid, record_id)
    if base is None:
        raise HTTPException(404, "Application not found.")
    overlay = await db.agent_application_tracking.find_one({"_id": record_id, "userId": uid})
    row = present_record(base, overlay or {}, now_utc())
    return Response(content=proof_csv([row]), media_type="text/csv",
                    headers={**PRIVATE_HEADERS, "Content-Disposition": 'attachment; filename="simha-application-proof.csv"'})


@router.post("", status_code=201)
async def add_application(data: ManualApplication, user=Depends(agent_user)):
    db, uid = _db(), user["uid"]
    now = now_utc()
    identity = "\0".join((uid, data.company.casefold(), data.title.casefold(), data.url))
    identifier = "manual:" + hashlib.sha256(identity.encode()).hexdigest()
    key = {"_id": identifier, "userId": uid, "kind": "manual"}
    fields = {**key, "company": data.company, "title": data.title, "url": data.url,
              "stage": "shortlisted", "createdAt": now, "updatedAt": now, "stageUpdatedAt": now,
              "stageHistory": [{"from": None, "to": "shortlisted", "at": now}]}
    try:
        await db.agent_application_tracking.update_one(key, {"$setOnInsert": fields}, upsert=True)
    except DuplicateKeyError:
        if not await db.agent_application_tracking.find_one(key):
            raise
    row = await db.agent_application_tracking.find_one(key)
    return present_record(manual_record(row), row, now)



async def _lookup(db, uid, record_id):
    base = await owned_source(db, uid, record_id)
    if base is None:
        raise HTTPException(404, "Application not found.")
    kind = "manual" if base["channel"] == "manual" else "source"
    return base, {"_id": record_id, "userId": uid, "kind": kind}


async def _ensure_overlay(db, key, now):
    if key["kind"] == "source":
        try:
            await db.agent_application_tracking.update_one(
                key, {"$setOnInsert": {"createdAt": now, "updatedAt": now}}, upsert=True
            )
        except DuplicateKeyError:
            # An owner-scoped update below will use the existing document.
            pass


@router.patch("/{record_id}")
async def track_application(record_id: str, data: StageUpdate, response: Response, user=Depends(agent_user)):
    response.headers.update(PRIVATE_HEADERS)
    db, uid = _db(), user["uid"]
    base, key = await _lookup(db, uid, record_id)
    now = now_utc()
    await _ensure_overlay(db, key, now)
    col = db.agent_application_tracking
    for _ in range(4):
        overlay = await col.find_one(key)
        if not overlay:
            raise HTTPException(404, "Application not found.")
        previous = overlay.get("stage")
        if previous == data.stage:
            return present_record(base, overlay, now)
        updates = {
            "$set": {"stage": data.stage, "updatedAt": now, "stageUpdatedAt": now},
            "$push": {"stageHistory": {
                "$each": [{"from": previous, "to": data.stage, "at": now}],
                "$slice": -STAGE_HISTORY_LIMIT,
            }},
        }
        if data.stage == "applied":
            updates["$min"] = {"manualAppliedAt": now}
        if data.stage not in FOLLOW_UP_ALLOWED_STAGES:
            updates["$unset"] = {"followUpReminderAt": ""}
        # Concurrent stage changes cannot write an audit transition from stale state.
        result = await col.update_one({**key, "stage": previous}, updates)
        if result.matched_count:
            return present_record(base, await col.find_one(key) or {}, now)
    raise HTTPException(409, "Tracking stage changed in another session. Refresh and try again.")


@router.put("/{record_id}/follow-up")
async def set_follow_up(record_id: str, data: FollowUpUpdate, response: Response, user=Depends(agent_user)):
    response.headers.update(PRIVATE_HEADERS)
    db, uid = _db(), user["uid"]
    base, key = await _lookup(db, uid, record_id)
    now = now_utc()
    col = db.agent_application_tracking
    if data.dueAt is None:
        await col.update_one(key, {"$unset": {"followUpReminderAt": ""}})
        return present_record(base, await col.find_one(key) or {}, now)
    due = data.dueAt.astimezone(timezone.utc)
    if not (now < due <= now + timedelta(days=365)):
        raise HTTPException(422, "Choose a future reminder within the next 365 days.")
    await _ensure_overlay(db, key, now)
    override = await col.find_one(key) or {}
    if not present_record(base, override, now)["canSetFollowUp"]:
        raise HTTPException(409, "Reminders are available for applications that have not reached a later stage.")
    result = await col.update_one(
        {**key, "stage": {"$in": list(FOLLOW_UP_ALLOWED_STAGES)}},
        {"$set": {"followUpReminderAt": due}},
    )
    if not result.matched_count:
        raise HTTPException(409, "Tracking stage changed. Refresh before setting a reminder.")
    return present_record(base, await col.find_one(key) or {}, now)
