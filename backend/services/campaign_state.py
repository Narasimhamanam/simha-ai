"""Owner-scoped campaign versions and a short, fenced cross-document write lease."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument

CAMPAIGN_WRITE_LEASE = timedelta(seconds=90)


def campaign_revision(campaign: dict) -> int:
    return int(campaign.get("revision") or 0)


async def get_active_campaign(db, uid: str, campaign_id: str):
    return await db.agent_campaigns.find_one({"_id": campaign_id, "userId": uid, "archivedAt": None})


async def require_active_campaign(db, uid: str, campaign_id: str, revision: int | None = None):
    row = await get_active_campaign(db, uid, campaign_id)
    if not row:
        raise HTTPException(404, "Campaign not found.")
    if revision is not None and campaign_revision(row) != revision:
        raise HTTPException(409, "The campaign changed. Refresh it and prepare new drafts.")
    return row


async def require_current_draft_campaign(db, draft):
    return await require_active_campaign(
        db, draft["userId"], draft["campaign"], int(draft.get("campaignRevision") or 0),
    )


def campaign_delivery_paused(campaign: dict) -> bool:
    return campaign.get("deliveryPaused") is True


def require_campaign_delivery(campaign: dict) -> None:
    if campaign_delivery_paused(campaign):
        raise HTTPException(409, "This campaign’s delivery is paused. Resume it before a fresh review.")


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


@asynccontextmanager
async def campaign_write_guard(db, uid: str, campaign_id: str, revision: int | None = None, *, purpose="approval"):
    """Serialize edits, archive, and final approval without holding a Mongo transaction.

    Also bind durable records to the revision. A paused writer cannot use the
    lease to mutate a newer or archived campaign, and a worker fails closed on
    a revision mismatch even if a stale approved record was persisted.
    """
    row = await require_active_campaign(db, uid, campaign_id, revision)
    if purpose in {"approval", "manual_send", "batch_send"}:
        require_campaign_delivery(row)
    now = datetime.now(timezone.utc)
    lease_until = _utc(row.get("writeLeaseUntil"))
    if row.get("writeLease") and lease_until and lease_until > now:
        raise HTTPException(409, "This campaign is busy. Wait briefly and try again.")
    token = uuid4().hex
    target = {"_id": campaign_id, "userId": uid, "archivedAt": None}
    locked = await db.agent_campaigns.find_one_and_update(
        {**target, "revision": row.get("revision"), "writeLease": row.get("writeLease"),
         "writeLeaseUntil": row.get("writeLeaseUntil")},
        {"$set": {"writeLease": token, "writeLeaseUntil": now + CAMPAIGN_WRITE_LEASE, "writeLeasePurpose": purpose}},
        return_document=ReturnDocument.AFTER,
    )
    if not locked:
        raise HTTPException(409, "This campaign changed or is busy. Refresh and try again.")
    try:
        yield locked
    finally:
        await db.agent_campaigns.update_one(
            {"_id": campaign_id, "userId": uid, "writeLease": token},
            {"$set": {"writeLease": None, "writeLeaseUntil": None, "writeLeasePurpose": None}},
        )


async def confirm_campaign_write_guard(db, row: dict):
    now = datetime.now(timezone.utc)
    held = await db.agent_campaigns.find_one({
        "_id": row["_id"], "userId": row["userId"], "archivedAt": None, "revision": row.get("revision"),
        "writeLease": row["writeLease"], "writeLeaseUntil": {"$gt": now},
    })
    if not held:
        raise HTTPException(409, "The campaign changed or the operation expired. Refresh and try again.")


def campaign_response(row: dict):
    audit = [{"event": d["event"], "at": _utc(d["at"])} for d in row.get("deliveryAudit", [])[-20:]
             if d.get("event") in {"paused", "resumed"} and isinstance(d.get("at"), datetime)]
    response = {**{k: v for k, v in row.items() if not k.startswith("writeLease")},
                "revision": campaign_revision(row)}
    if "deliveryPaused" in row:
        response.update(deliveryPaused=campaign_delivery_paused(row),
                        deliveryPausedAt=_utc(row.get("deliveryPausedAt")), deliveryAudit=audit)
    return response


def campaign_mutating(row: dict, now: datetime | None = None) -> bool:
    until = _utc(row.get("writeLeaseUntil"))
    return bool(row.get("writeLeasePurpose") == "mutation" and row.get("writeLease")
                and until and until > (now or datetime.now(timezone.utc)))
