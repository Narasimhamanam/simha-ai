"""Authenticated campaign draft review and shared per-owner agent request limits."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ReturnDocument

from database import _get_db
from routes.razorpay_billing import require_paid_plan


async def agent_user(user=Depends(require_paid_plan)):
    now = datetime.now(timezone.utc)
    bucket = f"{user['uid']}:{int(now.timestamp()) // 60}"
    record = await _get_db().agent_limits.find_one_and_update(
        {"_id": bucket}, {"$inc": {"count": 1}, "$setOnInsert": {"expires": now + timedelta(minutes=2)}},
        upsert=True, return_document=ReturnDocument.AFTER,
    )
    if record["count"] > 30:
        raise HTTPException(429, "Agent request limit reached. Try again in a minute.")
    return user


router = APIRouter(prefix="/api/agent", tags=["Agent Mode"])


class Campaign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: Literal["Internship", "Job"]
    role: str = Field(min_length=2, max_length=120)
    locations: list[Literal["Guntur", "Vijayawada", "Amaravati"]] = Field(min_length=1, max_length=3)
    stipend: Literal["Paid only", "Unpaid OK", "Any"]
    instructions: str = Field(default="", max_length=1000)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "skip", "edit"]
    subject: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=12000)
    revision: int = Field(ge=0)


@router.get("/home")
async def home(user=Depends(agent_user)):
    db = _get_db()
    consent = await db.agent_consent.find_one({"_id": user["uid"]})
    return {"consented": bool(consent), "dailyLimit": 25}


@router.post("/consent")
async def consent(user=Depends(agent_user)):
    await _get_db().agent_consent.update_one({"_id": user["uid"]}, {"$setOnInsert": {
        "timestamp": datetime.now(timezone.utc), "version": 1}}, upsert=True)
    return {"consented": True}


@router.post("/campaigns", status_code=201)
async def create_campaign(data: Campaign, user=Depends(agent_user)):
    db = _get_db()
    if not await db.agent_consent.find_one({"_id": user["uid"]}):
        raise HTTPException(409, "Review and accept outreach consent first.")
    now = datetime.now(timezone.utc)
    row = {**data.model_dump(), "_id": uuid4().hex, "userId": user["uid"], "createdAt": now}
    await db.agent_campaigns.insert_one(row)
    return row


@router.get("/campaigns")
async def campaigns(user=Depends(agent_user)):
    return await _get_db().agent_campaigns.find({"userId": user["uid"]}).sort("createdAt", -1).to_list(100)


@router.get("/campaigns/{campaign}/drafts")
async def drafts(campaign: str, user=Depends(agent_user)):
    return await _get_db().agent_drafts.find({"userId": user["uid"], "campaign": campaign}).to_list(200)


@router.post("/drafts/{identifier}/review")
async def review(identifier: str, data: Review, user=Depends(agent_user)):
    status = {"approve": "Approved", "edit": "Drafted", "skip": "Skipped"}[data.action]
    now = datetime.now(timezone.utc)
    event = {"userId": user["uid"], "action": data.action, "timestamp": now, "revision": data.revision + 1}
    result = await _get_db().agent_drafts.update_one(
        {"_id": identifier, "userId": user["uid"], "status": "Drafted", "revision": data.revision},
        {"$set": {"subject": data.subject, "body": data.body, "status": status},
         "$inc": {"revision": 1}, "$push": {"audit": event}},
    )
    if not result.modified_count:
        raise HTTPException(409, "Refresh the draft before reviewing it.")
    return {"status": status, "revision": data.revision + 1}


class DraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    company: str = Field(min_length=2, max_length=200)
    recipient: str = Field(max_length=254, pattern=r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
    source: str = Field(max_length=2048, pattern=r"^https?://[^\s]+$")
    subject: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=12000)


@router.post("/campaigns/{campaign}/drafts", status_code=201)
async def create_draft(campaign: str, data: DraftInput, user=Depends(agent_user)):
    db = _get_db()
    uid = user["uid"]
    if not await db.agent_campaigns.find_one({"_id": campaign, "userId": uid}):
        raise HTTPException(404, "Campaign not found.")
    now = datetime.now(timezone.utc)
    draft = {
        **data.model_dump(), "_id": uuid4().hex, "campaign": campaign,
        "userId": uid, "revision": 0, "status": "Drafted", "createdAt": now,
        "audit": [{"userId": uid, "action": "drafted", "timestamp": now}],
    }
    await db.agent_drafts.insert_one(draft)
    return draft

