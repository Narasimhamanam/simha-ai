"""Authenticated Job Tracker endpoints. They never send email or read inboxes."""

import hashlib
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

from database import _get_db
from routes.agent_mode import agent_user
from services.application_tracker import dashboard, manual_record, now_utc, owned_source, present_record, proof_csv, safe_web_url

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
              "stage": "shortlisted", "createdAt": now, "updatedAt": now}
    try:
        await db.agent_application_tracking.update_one(key, {"$setOnInsert": fields}, upsert=True)
    except DuplicateKeyError:
        if not await db.agent_application_tracking.find_one(key):
            raise
    row = await db.agent_application_tracking.find_one(key)
    return present_record(manual_record(row), row, now)


@router.patch("/{record_id}")
async def track_application(record_id: str, data: StageUpdate, user=Depends(agent_user)):
    db, uid = _db(), user["uid"]
    base = await owned_source(db, uid, record_id)
    if base is None:
        raise HTTPException(404, "Application not found.")
    now = now_utc()
    kind = "manual" if base["channel"] == "manual" else "source"
    key = {"_id": record_id, "userId": uid, "kind": kind}
    updates = {"$set": {"stage": data.stage, "updatedAt": now}}
    if kind == "source":
        updates["$setOnInsert"] = {"createdAt": now}
    if data.stage == "applied":
        updates["$min"] = {"manualAppliedAt": now}
    try:
        await db.agent_application_tracking.update_one(key, updates, upsert=kind == "source")
    except DuplicateKeyError:
        await db.agent_application_tracking.update_one(key, updates)
    overlay = await db.agent_application_tracking.find_one(key)
    if not overlay:
        raise HTTPException(404, "Application not found.")
    return present_record(base, overlay, now)
