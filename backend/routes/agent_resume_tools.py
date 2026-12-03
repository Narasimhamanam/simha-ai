"""Opt-in local résumé diagnostics and role preparation; nothing here sends email."""
import hashlib
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from database import _get_db
from routes.agent_mode import agent_user
from services import resume_tools as tools
from services.campaign_state import campaign_revision, require_active_campaign

router = APIRouter(prefix="/api/agent/resume-tools", tags=["Agent Mode"])
_VERSION = r"^[a-f0-9]{32}$"


def _private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


@router.get("/variants")
async def variants(response: Response, user=Depends(agent_user)):
    _private(response)
    return {"variants": await tools.list_variants(user["uid"]), "limit": tools.MAX_VARIANTS}


@router.post("/variants", status_code=201)
async def create_variant(response: Response, label: str = Form(min_length=1, max_length=80),
                         file: UploadFile = File(...), user=Depends(agent_user)):
    _private(response)
    return await tools.upload_variant(user["uid"], label, file)


@router.get("/variants/{version}/file")
async def variant_file(version: str = Path(pattern=_VERSION), user=Depends(agent_user)):
    row, raw = await tools.get_variant_file(user["uid"], version)
    return Response(raw, media_type="application/pdf", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(row['fileName'], safe='')}",
    })


class ActivateVariantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedActiveVersion: str | None = Field(pattern=_VERSION)
    confirmed: Literal[True]


@router.post("/variants/{version}/activate")
async def set_active_variant(data: ActivateVariantRequest, response: Response,
                             version: str = Path(pattern=_VERSION), user=Depends(agent_user)):
    _private(response)
    return await tools.activate_variant(user["uid"], version, expected_active_version=data.expectedActiveVersion)


@router.delete("/variants/{version}")
async def remove_variant(response: Response, version: str = Path(pattern=_VERSION), user=Depends(agent_user)):
    _private(response)
    await tools.delete_variant(user["uid"], version)
    return {"deleted": True}


@router.get("/ats")
async def check_ats(response: Response, version: str | None = Query(default=None, pattern=_VERSION),
                    user=Depends(agent_user)):
    _private(response)
    meta, text = await tools.get_tool_resume(user["uid"], version)
    return tools.ats_checks(text, meta)


class RoleGuideRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    listingUrl: str = Field(min_length=1, max_length=2048)
    listingTitle: str = Field(min_length=1, max_length=250)
    version: str | None = Field(default=None, pattern=_VERSION)


@router.post("/campaigns/{campaign}/role-guide")
async def role_guide(campaign: str, data: RoleGuideRequest, response: Response, user=Depends(agent_user)):
    _private(response)
    db, uid = _get_db(), user["uid"]
    active = await require_active_campaign(db, uid, campaign)
    snapshot = await db.agent_opening_snapshots.find_one({
        "_id": hashlib.sha256(f"{uid}:{campaign}".encode()).hexdigest(),
        "userId": uid, "campaignId": campaign, "campaignRevision": campaign_revision(active),
    })
    if not snapshot:
        raise HTTPException(409, "Discover companies again before preparing for an opening.")
    rows = [
        row for row in snapshot.get("results", {}).get("companies", [])
        if row.get("url") == data.listingUrl and row.get("title") == data.listingTitle
    ]
    if len(rows) != 1:
        raise HTTPException(409, "This opening no longer matches your saved discovery. Refresh the results.")
    meta, text = await tools.get_tool_resume(uid, data.version)
    field = tools.role_skills_key(data.listingUrl, data.listingTitle)
    published = (snapshot.get("roleSkills") or {}).get(field)
    profile = {**rows[0], "published_skills": published}
    return {**tools.build_role_guide(profile, text), "resumeFileName": meta["fileName"]}
