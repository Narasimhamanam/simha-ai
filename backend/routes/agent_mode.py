"""Complete Agent Mode API — résumé, company discovery, draft generation,
Gmail/Calendar OAuth, and durable sending queue.

All routes require an active paid plan (Pro). Owner isolation is enforced
via Firebase uid from the verified JWT.
"""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo import ReturnDocument

from database import _get_db
from routes.razorpay_billing import require_paid_plan
from services.city_catalog import MAX_CITIES, normalize_locations
from services.campaign_state import (
    campaign_response, campaign_revision, get_active_campaign, require_active_campaign, require_current_draft_campaign,
)


# ── Shared Pro + rate-limit dependency ──────────────────────────────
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
MAX_OUTREACH_BATCH = 20


# ── Schemas ────────────────────────────────────────────────────────
class Campaign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: Literal["Internship", "Job"]
    role: str = Field(min_length=2, max_length=120)
    locations: list[str] = Field(min_length=1, max_length=MAX_CITIES)
    stipend: Literal["Paid only", "Unpaid OK", "Any"]
    instructions: str = Field(default="", max_length=1000)
    outreach_mode: Literal["draft_only", "auto_send"] = "draft_only"
    min_match_score: int = Field(default=50, ge=0, le=100)

    @field_validator("locations")
    @classmethod
    def validate_locations(cls, locations):
        return normalize_locations(locations)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["approve", "skip", "edit"]
    recipient: Optional[str] = Field(default=None, max_length=254, pattern=r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
    subject: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=12000)
    revision: int = Field(ge=0)


class DraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    company: str = Field(min_length=2, max_length=200)
    recipient: str = Field(max_length=254, pattern=r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
    source: str = Field(max_length=2048, pattern=r"^https?://[^\s]+$")
    subject: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=12000)


class ApprovalInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    recipient: str = Field(max_length=254, pattern=r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
    subject: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=12000)


class OAuthCallbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=1, max_length=512)


class CalendarEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    start: str = Field(min_length=10, max_length=50)
    end: str = Field(min_length=10, max_length=50)
    timezone: str = Field(default="Asia/Kolkata", max_length=50)
    guests: list[str] = Field(default_factory=list, max_length=20)
    description: str = Field(default="", max_length=2000)
    requestId: str = Field(default="", max_length=64)
    reviewed: bool = Field(default=False)


class QueueResolve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolution: Literal["sent", "failed"]


class GenerateDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company: str = Field(min_length=2, max_length=200)
    companyUrl: str = Field(default="", max_length=2048)
    recipientName: str = Field(default="", max_length=200)
    recipientEmail: str = Field(default="", max_length=254)
    listingTitle: str = Field(default="", max_length=240)


class SuppressionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    email: str = Field(max_length=254, pattern=r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
    reason: str = Field(default="manual", max_length=120)


class TemplateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=80)
    subject: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=12000)


class ScheduleSendInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scheduledFor: str = Field(min_length=10, max_length=50)


class FollowUpInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=12000)


def google_connection_capabilities():
    """Read availability from server settings without exposing secrets."""
    common = all(os.getenv(key, "").strip() for key in (
        "SECRET_KEY", "GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET",
    ))
    from services.google_oauth import redirect_uri

    unified = common and bool(redirect_uri())
    return {
        "google": unified,
        "gmail": unified or (common and bool(os.getenv("GMAIL_OAUTH_REDIRECT_URI", "").strip())),
        "calendar": unified or (common and bool(os.getenv("CALENDAR_OAUTH_REDIRECT_URI", "").strip())),
        "scheduledEmail": scheduled_email_enabled(),
    }


# ── Home / Consent ─────────────────────────────────────────────────
@router.get("/home")
async def home(response: Response, user=Depends(agent_user)):
    response.headers["Cache-Control"] = "private, no-store"
    db = _get_db()
    consent = await db.agent_consent.find_one({"_id": user["uid"]})
    from services.gmail_oauth import get_connection_status as gmail_status_fn
    from services.calendar_integration import is_connected as cal_connected
    from services.resume import get_resume_meta
    from routes.agent_batches import batch_capacity, delivery_readiness
    from services.send_queue import get_daily_cap_status
    gmail_info = await gmail_status_fn(user["uid"])
    daily_cap = await get_daily_cap_status(user["uid"])
    delivery = await delivery_readiness(db)
    return {
        "consented": bool(consent),
        "capabilities": {**google_connection_capabilities(), "outreachDelivery": delivery["deliveryAvailable"]},
        "outreachDeliveryReason": delivery["deliveryReason"],
        "batchCapacity": await batch_capacity(user["uid"], daily=daily_cap),
        "contactProviderLeadsEnabled": (
            os.getenv("AGENT_CONTACT_PROVIDER_LEADS_ENABLED", "").strip().lower() == "true"
            and any(os.getenv(key, "").strip() for key in ("HUNTER_API_KEY", "APOLLO_API_KEY"))
        ),
        "dailyLimit": daily_cap["limit"],
        "dailyUsed": daily_cap["used"],
        "dailyRemaining": daily_cap["remaining"],
        "gmailConnected": gmail_info["connected"],
        "gmailEmail": gmail_info["email"],
        "calendarConnected": await cal_connected(user["uid"]),
        "resume": await get_resume_meta(user["uid"]),
    }


@router.post("/consent")
async def consent(user=Depends(agent_user)):
    await _get_db().agent_consent.update_one({"_id": user["uid"]}, {"$setOnInsert": {
        "timestamp": datetime.now(timezone.utc), "version": 1}}, upsert=True)
    return {"consented": True}


# ── Résumé ─────────────────────────────────────────────────────────
@router.post("/resume")
async def upload_resume(file: UploadFile = File(...), user=Depends(agent_user)):
    from services.resume import upload_resume as do_upload
    return await do_upload(file, user["uid"])


@router.get("/resume")
async def get_resume(user=Depends(agent_user)):
    from services.resume import get_resume_meta
    meta = await get_resume_meta(user["uid"])
    if not meta:
        raise HTTPException(404, "No résumé uploaded.")
    return meta


@router.delete("/resume")
async def delete_resume(user=Depends(agent_user)):
    from services.resume import delete_resume as do_delete
    if not await do_delete(user["uid"]):
        raise HTTPException(404, "No résumé to delete.")
    return {"deleted": True}


# ── Company Discovery ──────────────────────────────────────────────
@router.get("/companies")
async def discover_companies(
    role: str = Query(min_length=2, max_length=120),
    goal: Literal["Internship", "Job"] = "Internship",
    locations: str = Query(default="Guntur", min_length=1, max_length=300),
    user=Depends(agent_user),
):
    from services.company_discovery import search_companies
    try:
        locs = normalize_locations(locations.split(","))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return await search_companies(role=role, locations=locs, goal=goal, include_trackers=True)


# ── Campaigns ──────────────────────────────────────────────────────
@router.post("/campaigns", status_code=201)
async def create_campaign(data: Campaign, user=Depends(agent_user)):
    db = _get_db()
    if not await db.agent_consent.find_one({"_id": user["uid"]}):
        raise HTTPException(409, "Review and accept outreach consent first.")
    now = datetime.now(timezone.utc)
    row = {**data.model_dump(), "_id": uuid4().hex, "userId": user["uid"], "createdAt": now, "revision": 0}
    await db.agent_campaigns.insert_one(row)
    return row


@router.get("/campaigns")
async def campaigns(user=Depends(agent_user)):
    rows = await _get_db().agent_campaigns.find({"userId": user["uid"], "archivedAt": None}).sort("createdAt", -1).to_list(100)
    return [campaign_response(row) for row in rows]


@router.get("/campaigns/{campaign}/drafts")
async def drafts(campaign: str, user=Depends(agent_user)):
    db, uid = _get_db(), user["uid"]
    row = await get_active_campaign(db, uid, campaign)
    if not row:
        return []
    revision = campaign_revision(row)
    found = await db.agent_drafts.find({"userId": uid, "campaign": campaign}).sort("createdAt", -1).to_list(200)
    return [draft for draft in found if draft.get("status") == "Sent" or int(draft.get("campaignRevision") or 0) == revision]


# ── Draft Generation ───────────────────────────────────────────────
@router.post("/campaigns/{campaign}/generate-draft")
async def generate_draft_ai(campaign: str, data: GenerateDraftInput, user=Depends(agent_user)):
    """Generate a draft using the user's résumé and campaign context."""
    return await _generate_draft_ai(campaign, data, user)


async def _generate_draft_ai(campaign: str, data: GenerateDraftInput, user: dict, *,
                             pinned_version: str | None = None, matched_skills: list[str] | None = None):
    db = _get_db()
    uid = user["uid"]
    camp = await require_active_campaign(db, uid, campaign)

    from services.resume import get_resume_text
    resume_text = (await get_resume_text(uid, expected_version=pinned_version)
                   if pinned_version else await get_resume_text(uid))
    if not resume_text:
        if pinned_version:
            raise HTTPException(409, "The résumé changed before drafting. Review the uploaded file.")
        raise HTTPException(422, "Upload your résumé before generating drafts.")

    from services.draft_generator import generate_outreach_draft
    try:
        return await asyncio.to_thread(
            generate_outreach_draft,
            resume_text=resume_text,
            company_name=data.company,
            company_url=data.companyUrl,
            role=data.listingTitle or camp["role"],
            goal=camp["goal"],
            recipient_name=data.recipientName,
            recipient_email=data.recipientEmail,
            instructions=camp.get("instructions", ""),
            **({"matched_skills": matched_skills} if matched_skills is not None else {}),
        )
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc


# ── Draft CRUD & Review / Reapproval ──────────────────────────────
@router.post("/campaigns/{campaign}/drafts", status_code=201)
async def create_draft(campaign: str, data: DraftInput, user=Depends(agent_user)):
    db = _get_db()
    uid = user["uid"]
    camp = await require_active_campaign(db, uid, campaign)
    from services.send_queue import is_suppressed
    if await is_suppressed(uid, data.recipient):
        raise HTTPException(422, f"Recipient {data.recipient.strip().lower()} is on your suppression list.")
    meta = await db.agent_resumes.find_one(
        {"userId": uid, "deletePending": {"$ne": True}}, {"attachmentVersion": 1},
    )
    now = datetime.now(timezone.utc)
    draft = {
        **data.model_dump(),
        # Manual drafts can also be grounded in the account résumé; pin for deletion hygiene.
        "resumeVersion": (meta or {}).get("attachmentVersion"),
        "_id": uuid4().hex,
        "campaign": campaign,
        "campaignRevision": campaign_revision(camp),
        "userId": uid,
        "revision": 0,
        "status": "Drafted",
        "recipientVerified": False,
        "approvedRecipient": None,
        "approvedSubject": None,
        "approvedBody": None,
        "createdAt": now,
        "audit": [{"userId": uid, "action": "drafted", "timestamp": now}],
    }
    await db.agent_drafts.insert_one(draft)
    version = draft.get("resumeVersion")
    if version and not await db.agent_resumes.find_one(
        {"userId": uid, "attachmentVersion": version, "deletePending": {"$ne": True}}, {"_id": 1},
    ):
        await db.agent_drafts.delete_one({"_id": draft["_id"], "userId": uid, "revision": 0})
        raise HTTPException(409, "The résumé changed while saving the draft. Try again.")
    return draft


@router.post("/drafts/{identifier}/verify-recipient")
async def verify_recipient(identifier: str, user=Depends(agent_user)):
    """Explicitly mark a draft's recipient as verified by the owner."""
    db, uid = _get_db(), user["uid"]
    draft = await db.agent_drafts.find_one({"_id": identifier, "userId": uid})
    if not draft:
        raise HTTPException(404, "Draft not found.")
    await require_current_draft_campaign(db, draft)
    result = await db.agent_drafts.update_one(
        {"_id": identifier, "userId": uid, "revision": draft.get("revision"), "status": {"$in": ["Drafted", "Approved"]}},
        {"$set": {"recipientVerified": True, "recipientVerifiedAt": datetime.now(timezone.utc)}},
    )
    if not result.matched_count:
        raise HTTPException(404, "Draft not found.")
    return {"verified": True}


@router.post("/drafts/{identifier}/review")
async def review(identifier: str, data: Review, user=Depends(agent_user)):
    """Review, edit, approve, or skip a draft.

    Editing an Approved draft transitions it back to Drafted and clears prior
    approval, requiring explicit reapproval before sending.
    """
    db = _get_db()
    uid = user["uid"]
    draft = await db.agent_drafts.find_one({"_id": identifier, "userId": uid})
    if not draft:
        raise HTTPException(404, "Draft not found.")
    await require_current_draft_campaign(db, draft)
    if draft.get("publishedApplication") and data.recipient is not None and data.recipient != draft["recipient"]:
        raise HTTPException(422, "The published application recipient cannot be changed on this draft.")
    if draft.get("revision") != data.revision:
        raise HTTPException(409, "Refresh the draft before reviewing it.")
    if draft.get("status") not in ("Drafted", "Approved"):
        raise HTTPException(409, f"Draft in '{draft.get('status')}' status cannot be reviewed.")

    now = datetime.now(timezone.utc)
    new_recipient = data.recipient or draft["recipient"]
    recipient_changed = new_recipient != draft["recipient"]

    if data.action == "approve":
        if draft["status"] != "Drafted":
            raise HTTPException(409, "Draft is already approved.")
        if recipient_changed or not draft.get("recipientVerified"):
            raise HTTPException(422, "Verify the recipient before approving.")
        from services.send_queue import is_suppressed
        if await is_suppressed(uid, new_recipient):
            raise HTTPException(422, f"Recipient {new_recipient.lower()} is on your suppression list.")
        next_status = "Approved"
        set_fields = {
            "recipient": new_recipient,
            "subject": data.subject,
            "body": data.body,
            "status": next_status,
            "approvedRecipient": new_recipient,
            "approvedSubject": data.subject,
            "approvedBody": data.body,
        }
    elif data.action == "skip":
        if draft["status"] != "Drafted":
            raise HTTPException(409, "Only drafted items can be skipped.")
        next_status = "Skipped"
        set_fields = {
            "subject": data.subject,
            "body": data.body,
            "status": next_status,
        }
    else:  # edit
        next_status = "Drafted"
        set_fields = {
            "recipient": new_recipient,
            "subject": data.subject,
            "body": data.body,
            "status": next_status,
            "approvedRecipient": None,
            "approvedSubject": None,
            "approvedBody": None,
        }
        if recipient_changed:
            set_fields["recipientVerified"] = False

    event = {
        "userId": uid,
        "action": data.action,
        "timestamp": now,
        "revision": data.revision + 1,
    }
    result = await db.agent_drafts.update_one(
        {"_id": identifier, "userId": uid, "revision": data.revision},
        {"$set": set_fields, "$inc": {"revision": 1}, "$push": {"audit": event}},
    )
    if not result.modified_count:
        raise HTTPException(409, "Refresh the draft before reviewing it.")
    return {
        "status": next_status,
        "revision": data.revision + 1,
        "recipient": new_recipient,
        "recipientVerified": set_fields.get("recipientVerified", draft.get("recipientVerified", False)),
    }


@router.post("/drafts/{identifier}/reapprove")
async def reapprove(identifier: str, data: ApprovalInput, user=Depends(agent_user)):
    """Explicitly reapprove an approved draft after inspecting final recipient and body."""
    db = _get_db()
    uid = user["uid"]
    draft = await db.agent_drafts.find_one({"_id": identifier, "userId": uid, "status": {"$in": ["Approved", "Drafted"]}})
    if not draft:
        raise HTTPException(404, "Draft not found.")
    await require_current_draft_campaign(db, draft)
    if data.recipient != draft["recipient"] or not draft.get("recipientVerified"):
        raise HTTPException(422, "Verify the recipient before approving.")
    from services.send_queue import is_suppressed
    if await is_suppressed(uid, data.recipient):
        raise HTTPException(422, f"Recipient {data.recipient.lower()} is on your suppression list.")

    now = datetime.now(timezone.utc)
    await db.agent_drafts.update_one(
        {"_id": identifier, "userId": uid},
        {"$set": {
            "recipient": data.recipient,
            "subject": data.subject,
            "body": data.body,
            "approvedRecipient": data.recipient,
            "approvedSubject": data.subject,
            "approvedBody": data.body,
            "status": "Approved",
        }, "$inc": {"revision": 1},
         "$push": {"audit": {"userId": uid, "action": "reapproved", "timestamp": now}}},
    )
    return {"reapproved": True, "status": "Approved", "revision": draft["revision"] + 1}


class GoogleConnectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    services: list[Literal["gmail", "calendar"]] = Field(min_length=1, max_length=2)


@router.post("/google/connect")
async def google_connect(data: GoogleConnectInput | None = None, user=Depends(agent_user)):
    from services.google_oauth import create_auth_url

    return await create_auth_url(user["uid"], data.services if data else None)


@router.post("/google/callback")
async def google_callback(data: OAuthCallbackInput, user=Depends(agent_user)):
    from services.google_oauth import exchange_code

    return await exchange_code(user["uid"], data.code, data.state)


@router.get("/google/status")
async def google_status(user=Depends(agent_user)):
    from services.google_oauth import get_connection_status

    return await get_connection_status(user["uid"])


@router.post("/google/disconnect")
async def google_disconnect(user=Depends(agent_user)):
    from services.google_oauth import disconnect

    return await disconnect(user["uid"])


# ── Gmail OAuth ────────────────────────────────────────────────────
@router.post("/gmail/connect")
async def gmail_connect(user=Depends(agent_user)):
    from services.gmail_oauth import create_auth_url, get_connection_status
    state = await get_connection_status(user["uid"])
    if state["connected"]:
        return state
    redirect_uri = os.getenv("GMAIL_OAUTH_REDIRECT_URI", "")
    if not redirect_uri:
        raise HTTPException(503, "Gmail OAuth redirect URI not configured.")
    return {"authUrl": await create_auth_url(user["uid"], redirect_uri)}


@router.post("/gmail/callback")
async def gmail_callback(data: OAuthCallbackInput, user=Depends(agent_user)):
    # Older clients interpret a Gmail redirect URI literally. A unified
    # state is verifiable only by the unified exchange path.
    if data.state.startswith("google-v2."):
        from services.google_oauth import exchange_code as exchange_google

        return await exchange_google(user["uid"], data.code, data.state)
    from services.gmail_oauth import exchange_code
    redirect_uri = os.getenv("GMAIL_OAUTH_REDIRECT_URI", "")
    return await exchange_code(user["uid"], data.code, data.state, redirect_uri)


@router.post("/gmail/disconnect")
async def gmail_disconnect(user=Depends(agent_user)):
    from services.gmail_oauth import disconnect
    from services.google_oauth import service_connection

    if await service_connection(user["uid"], "gmail") is not None:
        raise HTTPException(409, "Use Disconnect Google to remove the unified connection.")
    await disconnect(user["uid"])
    return {"disconnected": True}


@router.get("/gmail/status")
async def gmail_status(user=Depends(agent_user)):
    from services.gmail_oauth import get_connection_status
    return await get_connection_status(user["uid"])


# ── Calendar OAuth & Events ────────────────────────────────────────
@router.post("/calendar/connect")
async def calendar_connect(user=Depends(agent_user)):
    from services.calendar_integration import create_auth_url, is_connected
    if await is_connected(user["uid"]):
        return {"connected": True}
    redirect_uri = os.getenv("CALENDAR_OAUTH_REDIRECT_URI", "")
    if not redirect_uri:
        raise HTTPException(503, "Calendar OAuth redirect URI not configured.")
    return {"authUrl": await create_auth_url(user["uid"], redirect_uri)}


@router.post("/calendar/callback")
async def calendar_callback(data: OAuthCallbackInput, user=Depends(agent_user)):
    from services.calendar_integration import exchange_code
    redirect_uri = os.getenv("CALENDAR_OAUTH_REDIRECT_URI", "")
    return await exchange_code(user["uid"], data.code, data.state, redirect_uri)


@router.post("/calendar/disconnect")
async def calendar_disconnect(user=Depends(agent_user)):
    from services.calendar_integration import disconnect
    from services.google_oauth import service_connection

    if await service_connection(user["uid"], "calendar") is not None:
        raise HTTPException(409, "Use Disconnect Google to remove the unified connection.")
    await disconnect(user["uid"])
    return {"disconnected": True}


@router.post("/calendar/events")
async def create_calendar_event(data: CalendarEventInput, user=Depends(agent_user)):
    if not data.reviewed:
        raise HTTPException(422, "Review title, start/end time, timezone, and guests before creating.")
    from services.calendar_integration import create_event
    return await create_event(
        user["uid"],
        title=data.title,
        start=data.start,
        end=data.end,
        timezone_name=data.timezone,
        guests=data.guests,
        description=data.description,
        request_id=data.requestId or None,
    )


# ── Sending Queue ──────────────────────────────────────────────────
@router.get("/queue")
async def get_queue_items(campaign: str = "", user=Depends(agent_user)):
    from services.send_queue import get_queue
    if campaign and not await get_active_campaign(_get_db(), user["uid"], campaign):
        return []
    return await get_queue(user["uid"], campaign or None)


@router.post("/drafts/{identifier}/send")
async def send_draft(identifier: str, user=Depends(agent_user)):
    """Queue and send an approved draft via the user's connected Gmail."""
    db = _get_db()
    draft = await db.agent_drafts.find_one({"_id": identifier, "userId": user["uid"], "status": "Approved"})
    if not draft:
        raise HTTPException(404, "Approved draft not found.")
    await require_current_draft_campaign(db, draft)
    if draft.get("publishedApplication"):
        raise HTTPException(409, "Review and send this draft from the résumé outreach batch.")
    if not draft.get("recipientVerified"):
        raise HTTPException(422, "Verify the recipient before sending.")
    if (draft.get("recipient") != draft.get("approvedRecipient") or
        draft.get("subject") != draft.get("approvedSubject") or
        draft.get("body") != draft.get("approvedBody")):
        raise HTTPException(409, "Draft content changed since approval. Reapprove before sending.")

    from services.gmail_oauth import is_connected, send_email
    if not await is_connected(user["uid"]):
        raise HTTPException(422, "Connect Gmail before sending.")

    from services.send_queue import enqueue, process_item
    queued = await enqueue(
        user["uid"],
        draft_id=identifier,
        campaign_id=draft["campaign"],
        channel="email",
        recipient=draft["recipient"],
        subject=draft["subject"],
        body=draft["body"],
        idempotency_key=f"draft:{identifier}:v{draft['revision']}",
        metadata={"privacyResumeVersion": draft.get("resumeVersion"), "campaignRevision": int(draft.get("campaignRevision") or 0)},
    )
    if queued.get("duplicate"):
        return queued

    send_result = await process_item(
        queued["id"],
        user["uid"],
        lambda to, subj, body: send_email(user["uid"], to, subj, body),
    )
    if send_result["status"] == "sent":
        await db.agent_drafts.update_one({"_id": identifier}, {"$set": {"status": "Sent"}})
    return send_result


@router.post("/queue/{item_id}/retry")
async def retry_queue_item(item_id: str, user=Depends(agent_user)):
    from services.gmail_oauth import is_connected, send_email
    from services.send_queue import retry_item
    if not await is_connected(user["uid"]):
        raise HTTPException(422, "Connect Gmail before sending.")
    return await retry_item(
        item_id,
        user["uid"],
        lambda to, subj, body: send_email(user["uid"], to, subj, body),
    )


@router.post("/queue/{item_id}/resolve")
async def resolve_queue_item(item_id: str, data: QueueResolve, user=Depends(agent_user)):
    from services.send_queue import resolve_review
    return await resolve_review(item_id, user["uid"], data.resolution)


# ── Suppression List, Templates, Follow-ups, & Scheduled Sends ─────
@router.get("/suppressions")
async def list_suppressions(user=Depends(agent_user)):
    rows = await _get_db().agent_suppressions.find({"userId": user["uid"]}).sort("createdAt", -1).to_list(200)
    return [{"email": r["email"], "reason": r.get("reason", "manual"), "createdAt": r.get("createdAt")} for r in rows]


@router.post("/suppressions", status_code=201)
async def add_suppression(data: SuppressionInput, user=Depends(agent_user)):
    email = data.email.strip().lower()
    now = datetime.now(timezone.utc)
    await _get_db().agent_suppressions.update_one(
        {"userId": user["uid"], "email": email},
        {"$set": {"reason": data.reason, "updatedAt": now}, "$setOnInsert": {"_id": uuid4().hex, "createdAt": now}},
        upsert=True,
    )
    return {"email": email, "reason": data.reason}


@router.delete("/suppressions/{email}")
async def remove_suppression(email: str, user=Depends(agent_user)):
    res = await _get_db().agent_suppressions.delete_one({"userId": user["uid"], "email": email.strip().lower()})
    if not res.deleted_count:
        raise HTTPException(404, "Suppressed recipient not found.")
    return {"deleted": True}


@router.get("/templates")
async def list_templates(user=Depends(agent_user)):
    return await _get_db().agent_templates.find({"userId": user["uid"]}).sort("createdAt", -1).to_list(100)


@router.post("/templates", status_code=201)
async def create_template(data: TemplateInput, user=Depends(agent_user)):
    now = datetime.now(timezone.utc)
    row = {**data.model_dump(), "_id": uuid4().hex, "userId": user["uid"], "createdAt": now}
    await _get_db().agent_templates.insert_one(row)
    return row


@router.delete("/templates/{template_id}")
async def delete_template(template_id: str, user=Depends(agent_user)):
    res = await _get_db().agent_templates.delete_one({"_id": template_id, "userId": user["uid"]})
    if not res.deleted_count:
        raise HTTPException(404, "Template not found.")
    return {"deleted": True}


@router.post("/drafts/{identifier}/follow-up", status_code=201)
async def create_follow_up_draft(identifier: str, data: FollowUpInput, user=Depends(agent_user)):
    db = _get_db()
    uid = user["uid"]
    parent = await db.agent_drafts.find_one({"_id": identifier, "userId": uid})
    if not parent:
        raise HTTPException(404, "Source draft not found.")
    camp = await require_current_draft_campaign(db, parent)
    version = parent.get("resumeVersion")
    if parent.get("resumeRedactedAt") or (version and not await db.agent_resumes.find_one(
        {"userId": uid, "attachmentVersion": version, "deletePending": {"$ne": True}}, {"_id": 1},
    )):
        raise HTTPException(409, "The source résumé was removed. Create a fresh draft.")
    from services.send_queue import is_suppressed
    if await is_suppressed(uid, parent["recipient"]):
        raise HTTPException(422, f"Recipient {parent['recipient'].lower()} is on your suppression list.")

    now = datetime.now(timezone.utc)
    subject = data.subject or f"Re: {parent['subject']}"
    body = data.body or (
        f"Hello,\n\nI wanted to follow up briefly on my earlier note regarding {parent['company']}. "
        "Please let me know if there is a convenient time to connect.\n\nBest regards,"
    )
    follow_up = {
        "_id": uuid4().hex,
        "campaign": parent["campaign"],
        "campaignRevision": campaign_revision(camp),
        "userId": uid,
        "parentDraftId": identifier,
        "resumeVersion": parent.get("resumeVersion"),
        "sequence": int(parent.get("sequence", 1)) + 1,
        "company": parent["company"],
        "recipient": parent["recipient"],
        "source": parent["source"],
        "subject": subject[:200],
        "body": body[:12000],
        "revision": 0,
        "status": "Drafted",
        "recipientVerified": False,
        "approvedRecipient": None,
        "approvedSubject": None,
        "approvedBody": None,
        "createdAt": now,
        "audit": [{"userId": uid, "action": "follow_up_drafted", "timestamp": now}],
    }
    await db.agent_drafts.insert_one(follow_up)
    if version and not await db.agent_resumes.find_one(
        {"userId": uid, "attachmentVersion": version, "deletePending": {"$ne": True}}, {"_id": 1},
    ):
        await db.agent_drafts.delete_one({"_id": follow_up["_id"], "userId": uid, "revision": 0})
        raise HTTPException(409, "The résumé changed while saving the draft. Try again.")
    return follow_up


def scheduled_email_enabled():
    return os.getenv("AGENT_SCHEDULED_EMAIL_ENABLED", "").lower() == "true"


@router.post("/drafts/{identifier}/schedule")
async def schedule_draft_send(identifier: str, data: ScheduleSendInput, user=Depends(agent_user)):
    if not scheduled_email_enabled():
        raise HTTPException(503, "Scheduled email is not enabled on this deployment.")
    db = _get_db()
    uid = user["uid"]
    draft = await db.agent_drafts.find_one({"_id": identifier, "userId": uid, "status": "Approved"})
    if not draft:
        raise HTTPException(404, "Approved draft not found.")
    await require_current_draft_campaign(db, draft)
    if draft.get("publishedApplication"):
        raise HTTPException(409, "Send this draft from the résumé outreach batch.")
    if not draft.get("recipientVerified"):
        raise HTTPException(422, "Verify the recipient before scheduling.")
    if (draft.get("recipient") != draft.get("approvedRecipient") or
        draft.get("subject") != draft.get("approvedSubject") or
        draft.get("body") != draft.get("approvedBody")):
        raise HTTPException(409, "Draft content changed since approval. Reapprove before scheduling.")

    try:
        scheduled_dt = datetime.fromisoformat(data.scheduledFor.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(422, "Provide a valid ISO 8601 date/time for scheduled send.") from exc
    if scheduled_dt.tzinfo is None:
        scheduled_dt = scheduled_dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
    scheduled_utc = scheduled_dt.astimezone(timezone.utc)

    from services.gmail_oauth import is_connected
    if not await is_connected(uid):
        raise HTTPException(422, "Connect Gmail before scheduling sends.")

    from services.send_queue import enqueue
    return await enqueue(
        uid,
        draft_id=identifier,
        campaign_id=draft["campaign"],
        channel="email",
        recipient=draft["recipient"],
        subject=draft["subject"],
        body=draft["body"],
        idempotency_key=f"sched:{identifier}:v{draft['revision']}",
        metadata={"privacyResumeVersion": draft.get("resumeVersion"), "campaignRevision": int(draft.get("campaignRevision") or 0)},
        scheduled_for=scheduled_utc,
    )


@router.post("/queue/process-due")
async def process_user_due_jobs(user=Depends(agent_user)):
    if not scheduled_email_enabled():
        raise HTTPException(503, "Scheduled email is not enabled on this deployment.")
    from services.send_queue import process_due_jobs
    results = await process_due_jobs(uid=user["uid"])
    return {"processed": len(results), "results": results}


class DiscoveryDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)
    listingTitle: str = Field(default="", max_length=250)


class BatchDraftSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-f0-9]{32,64}$")
    revision: int = Field(ge=0)


class BatchSendInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    drafts: list[BatchDraftSelection] = Field(min_length=1, max_length=MAX_OUTREACH_BATCH)
    resumeVersion: str = Field(pattern=r"^[a-f0-9]{32}$")
    senderEmail: str = Field(min_length=3, max_length=254)


@router.post("/campaigns/{campaign}/discovery-drafts", status_code=201)
async def prepare_discovery_draft(campaign: str, data: DiscoveryDraftInput, user=Depends(agent_user)):
    """Resolve recipient from a server-owned posting, never from model output or client input."""
    from hashlib import sha256
    from pymongo.errors import DuplicateKeyError
    from services.company_discovery import search_companies
    from services.resume_tools import build_role_guide
    from services.job_research import enrich_matches
    from services.resume import get_resume_meta, get_resume_text
    from services.send_queue import is_suppressed

    db, uid = _get_db(), user["uid"]
    camp = await require_active_campaign(db, uid, campaign)
    meta = await get_resume_meta(uid)
    if not meta:
        raise HTTPException(422, "Upload your résumé to make it available as an attachment.")
    if not meta.get("attachmentVersion"):
        raise HTTPException(422, "This résumé was saved without an email attachment. Replace it by uploading the original file in Agent Mode, then prepare the drafts again.")
    found = await search_companies(role=camp["role"], locations=camp["locations"], goal=camp["goal"])
    candidates = [row for row in found["companies"] if row["url"] == data.url and not row.get("trackerUrl")
                  and (not data.listingTitle or row["title"] == data.listingTitle)]
    listing = candidates[0] if len(candidates) == 1 else None
    if not listing:
        raise HTTPException(409, "This employer email listing changed. Run discovery again.")
    contacts = listing.get("contacts", [])
    if len(contacts) != 1:
        raise HTTPException(422, "No published application email. Apply on the employer’s listing.")
    contact = contacts[0]
    if listing.get("outreach_channel") not in (None, "direct_email"):
        raise HTTPException(422, "The employer has not confirmed direct email applications for this listing.")
    if await is_suppressed(uid, contact["email"]):
        raise HTTPException(422, "The published application email is suppressed.")
    outreach_key = sha256(f"{campaign}:{listing['name']}".encode()).hexdigest()
    stem = f"{uid}:{outreach_key}:{meta['attachmentVersion']}"
    if campaign_revision(camp):
        stem += f":campaign-v{campaign_revision(camp)}"
    identifier = sha256(f"{stem}:{data.url}:{listing['title']}:{contact['email']}".encode()).hexdigest()
    key = {"_id": identifier, "userId": uid}
    prior = await db.agent_drafts.find_one(key)
    if prior:
        return prior
    legacy_ids = ([sha256(stem.encode()).hexdigest(), sha256(f"{stem}:{data.url}:{contact['email']}".encode()).hexdigest()]
                  if campaign_revision(camp) == 0 else [])
    prior_versions = await db.agent_drafts.find({
        "_id": {"$in": legacy_ids}, "userId": uid, "recipient": contact["email"], "listingTitle": listing["title"],
    }).to_list(2)
    if prior_versions:
        return prior_versions[0]
    profile = await get_resume_text(uid, expected_version=meta["attachmentVersion"])
    if profile is None:
        raise HTTPException(409, "The résumé changed before drafting. Review the uploaded file.")
    ranked, _ = enrich_matches([listing], profile)
    evidence = ranked[0]
    matched_skills = evidence.get("matched_skills", evidence.get("skillsMatches", []))
    # User-supplied notes and employer text never become generation instructions.
    # The fixed wording cites only supported skill labels, never résumé lines,
    # prior job titles, dates, metrics, or invented qualifications.
    guide = build_role_guide(evidence, profile)
    generated = guide["draft"]
    grounded_skills = [item["skill"] for item in guide["evidence"] if item["lines"]][:3]
    current = await get_resume_meta(uid)
    if not current or current.get("attachmentVersion") != meta["attachmentVersion"]:
        raise HTTPException(409, "The résumé changed during drafting. Try again.")
    await require_active_campaign(db, uid, campaign, campaign_revision(camp))
    subject = " ".join(str(generated.get("subject") or "").split())[:200]
    official_title = " ".join(listing["title"].split())
    if contact.get("includeRoleInSubject") and official_title.casefold() not in subject.casefold():
        subject = f"Application: {official_title}"[:200]
    body = str(generated.get("body") or "").strip()
    if not subject or not body or len(body) > 11800:
        raise HTTPException(502, "The draft couldn’t be prepared. Try again.")
    if "attach" not in body.casefold():
        body += "\n\nMy résumé is attached for your review."
    now = datetime.now(timezone.utc)
    row = {
        **key, "campaign": campaign, "campaignRevision": campaign_revision(camp),
        "company": listing["name"], "listingTitle": listing["title"],
        "companyDomain": listing.get("company_domain") or contact["email"].rsplit("@", 1)[-1].casefold(),
        "matchScore": evidence.get("match_score"), "matchedSkills": matched_skills,
        "draftSource": "verified_listing_template", "draftEvidenceSkills": grounded_skills,
        "outreachChannel": "direct_email",
        "recipient": contact["email"], "source": contact["source"], "listingUrl": listing["url"],
        "subject": subject, "body": body,
        "revision": 0, "status": "Drafted", "recipientVerified": True, "publishedApplication": True,
        "outreachKey": outreach_key, "resumeVersion": meta["attachmentVersion"], "resumeFileName": meta["fileName"],
        "createdAt": now, "audit": [{"userId": uid, "action": "draftedFromPublicListing", "timestamp": now}],
    }
    try:
        await db.agent_drafts.insert_one(row)
    except DuplicateKeyError:
        return await db.agent_drafts.find_one(key)
    current = await get_resume_meta(uid)
    if not current or current.get("attachmentVersion") != meta["attachmentVersion"]:
        await db.agent_drafts.delete_one({**key, "revision": 0})
        raise HTTPException(409, "The résumé changed while saving the draft. Try again.")
    return row


@router.post("/campaigns/{campaign}/send-batch")
async def send_discovery_batch(campaign: str, data: BatchSendInput, user=Depends(agent_user)):
    """Retired direct-send path; fail closed for cached frontend clients."""
    raise HTTPException(410, "Refresh Simha to review and approve a durable batch. No email was sent.")
