import os
from datetime import datetime, timezone
from fastapi import HTTPException
from database import get_usages_collection
from services.entitlement import get_user_entitlement

FREE_DAILY_MESSAGES = int(os.getenv("FREE_DAILY_MESSAGES", "10"))
PREMIUM_DAILY_MESSAGES = int(os.getenv("PREMIUM_DAILY_MESSAGES", "100"))

FREE_DAILY_DOCS = int(os.getenv("FREE_DAILY_DOCUMENTS", "2"))
PREMIUM_DAILY_DOCS = int(os.getenv("PREMIUM_DAILY_DOCUMENTS", "20"))


async def get_or_create_daily_usage(email: str, today_str: str) -> dict:
    """Fetch or initialize the daily usage document for a user."""
    usages_col = get_usages_collection()
    if usages_col is None:
        return {"messages_count": 0, "document_requests": 0, "image_requests": 0}

    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    key = {"user_id": email, "date": today_str}
    now = datetime.now(timezone.utc)
    try:
        return await usages_col.find_one_and_update(
            key, {"$setOnInsert": {"email": email, "messages_count": 0, "document_requests": 0,
                                   "image_requests": 0, "tokens_estimated": 0,
                                   "created_at": now, "updated_at": now}},
            upsert=True, return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        return await usages_col.find_one(key)


def reserve_quota(kind):
    from fastapi import Depends
    from security.auth import get_current_user

    async def reservation(user: dict = Depends(get_current_user)):
        collection = get_usages_collection()
        if collection is None:
            raise HTTPException(503, "Usage storage unavailable.")
        email = user["email"]
        day = datetime.now(timezone.utc).date().isoformat()
        premium = (await get_user_entitlement(email, uid=user.get("uid"))).get("is_active", False)
        field = "document_requests" if kind == "document" else "messages_count"
        if kind == "document":
            limit = PREMIUM_DAILY_DOCS if premium else FREE_DAILY_DOCS
        else:
            limit = PREMIUM_DAILY_MESSAGES if premium else FREE_DAILY_MESSAGES
        await get_or_create_daily_usage(email, day)
        key = {"user_id": email, "date": day}
        increments = {field: 1}
        if kind == "image":
            increments["image_requests"] = 1
        result = await collection.update_one({**key, field: {"$lt": limit}}, {"$inc": increments})
        if not result.modified_count:
            raise HTTPException(402, detail={"error": "QUOTA_EXCEEDED", "message": "Daily limit reached."})
        receipt = {"used": False}
        try:
            yield receipt
        finally:
            if not receipt["used"]:
                import anyio
                with anyio.CancelScope(shield=True):
                    await collection.update_one(key, {"$inc": {k: -v for k, v in increments.items()}})
    return reservation


async def check_user_quota(email: str, request_type: str = "message") -> dict:
    """
    Checks if user is within their daily usage quota.
    Raises HTTPException(402) if quota exceeded.
    """
    entitlement = await get_user_entitlement(email)
    is_premium = entitlement.get("is_active", False)

    message_limit = PREMIUM_DAILY_MESSAGES if is_premium else FREE_DAILY_MESSAGES
    doc_limit = PREMIUM_DAILY_DOCS if is_premium else FREE_DAILY_DOCS

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    usage_doc = await get_or_create_daily_usage(email, today_str)

    current_messages = usage_doc.get("messages_count", 0)
    current_docs = usage_doc.get("document_requests", 0)

    if request_type in ["message", "image", "wisdom"]:
        if current_messages >= message_limit:
            plan_name = "Free tier" if not is_premium else "Simha Pass"
            raise HTTPException(
                status_code=402,
                detail={
                    "error": "QUOTA_EXCEEDED",
                    "message": f"Your daily Simha AI {request_type} limit ({message_limit} requests) has been reached.",
                    "plan": entitlement.get("plan"),
                    "can_upgrade": not is_premium,
                    "upgrade_url": "/pricing",
                },
            )
    elif request_type == "document":
        if current_docs >= doc_limit:
            raise HTTPException(
                status_code=402,
                detail={
                    "error": "DOC_QUOTA_EXCEEDED",
                    "message": f"Your daily document processing limit ({doc_limit} documents) has been reached.",
                    "plan": entitlement.get("plan"),
                    "can_upgrade": not is_premium,
                    "upgrade_url": "/pricing",
                },
            )

    return {
        "entitlement": entitlement,
        "is_premium": is_premium,
        "current_messages": current_messages,
        "message_limit": message_limit,
        "current_docs": current_docs,
        "doc_limit": doc_limit,
    }


async def record_user_usage(
    email: str,
    request_type: str = "message",
    tokens_estimated: int = 0,
):
    """
    Increments daily usage counters for the user.
    """
    if not email or email in ["guest", "guest@local"]:
        return

    usages_col = get_usages_collection()
    if usages_col is None:
        return

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    inc_fields = {"tokens_estimated": tokens_estimated}

    if request_type == "document":
        inc_fields["document_requests"] = 1
    elif request_type == "image":
        inc_fields["image_requests"] = 1
        inc_fields["messages_count"] = 1
    else:
        inc_fields["messages_count"] = 1

    await usages_col.update_one(
        {"user_id": email, "date": today_str},
        {
            "$inc": inc_fields,
            "$set": {"updated_at": datetime.now(timezone.utc)},
        },
        upsert=True,
    )


async def get_usage_summary(email: str, *, uid: str | None = None) -> dict:
    """
    Returns usage information for the frontend dashboard and status pills.
    """
    entitlement = await get_user_entitlement(email, uid=uid)
    is_premium = entitlement.get("is_active", False)

    message_limit = PREMIUM_DAILY_MESSAGES if is_premium else FREE_DAILY_MESSAGES
    doc_limit = PREMIUM_DAILY_DOCS if is_premium else FREE_DAILY_DOCS

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    usage_doc = await get_or_create_daily_usage(email, today_str)

    current_messages = usage_doc.get("messages_count", 0)
    current_docs = usage_doc.get("document_requests", 0)

    return {
        "plan": entitlement.get("plan", "FREE"),
        "subscription_status": entitlement.get("subscription_status", "INACTIVE"),
        "is_premium": is_premium,
        "days_remaining": entitlement.get("days_remaining", 0),
        "access_expires_at": entitlement.get("access_expires_at"),
        "messages_used": current_messages,
        "messages_limit": message_limit,
        "documents_used": current_docs,
        "documents_limit": doc_limit,
        "quota_reached": current_messages >= message_limit,
    }
