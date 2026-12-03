import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from database import _get_db
from services.razorpay_access import active_razorpay_order, razorpay_is_live, razorpay_test_allowed
from security.auth import get_current_user
from services.payment.razorpay import matches_capture, valid_signature

router = APIRouter()
logger = logging.getLogger("uvicorn.error")
plans = json.loads((Path(__file__).resolve().parents[1] / "services/payment/plans.config.json").read_text())


def orders():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Billing storage is unavailable.")
    return db.razorpay_orders


def credentials():
    """Select provider credentials using the explicit deployment mode."""
    if razorpay_is_live():
        return live_credentials()
    key = os.getenv("RAZORPAY_KEY_ID", "").strip()
    secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    if not key.startswith("rzp_test_") or not secret:
        raise HTTPException(503, "Razorpay Test Mode is not configured.")
    return key, secret


def live_credentials():
    """Require a matching live key pair and a configured webhook secret."""
    if not razorpay_is_live():
        raise HTTPException(503, "Live billing is not enabled.")
    key = os.getenv("RAZORPAY_KEY_ID", "").strip()
    secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    if not key.startswith("rzp_live_") or not secret:
        raise HTTPException(503, "Live Razorpay credentials are not configured.")
    webhook_secret = os.getenv("RAZORPAY_WEBHOOK_SECRET")
    if not webhook_secret:
        raise HTTPException(503, "Live webhook secret is not configured.")
    return key, secret


def checkout_mode(email=None):
    # Test checkout must be intentionally enabled; production is unavailable
    # until live credentials and webhook secret are configured.
    if not razorpay_is_live() and not razorpay_test_allowed(email):
        return "disabled"
    try:
        credentials()
    except HTTPException:
        return "disabled"
    return "live" if razorpay_is_live() else "test"


class OrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: str = Field(max_length=32)


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    razorpay_order_id: str = Field(pattern=r"^order_[A-Za-z0-9]+$", max_length=80)
    razorpay_payment_id: str = Field(pattern=r"^pay_[A-Za-z0-9]+$", max_length=80)
    razorpay_signature: str = Field(pattern=r"^[a-f0-9]{64}$")


def provider_failure(response):
    """Classify a rejection without returning or logging Razorpay's raw content."""
    note = ""
    try:
        error = response.json().get("error") or {}
        note = str(error.get("description", "")).casefold()
    except (ValueError, AttributeError, TypeError):
        pass
    status = response.status_code
    if status == 401 or any(phrase in note for phrase in (
        "authentication failed", "invalid api key", "invalid api credentials",
    )):
        return "credentials_rejected", "Razorpay rejected the configured checkout credentials."
    if status == 429:
        return "rate_limited", "Razorpay is busy. Try checkout again in a minute."
    if status == 403:
        return "permission_denied", "Razorpay did not allow this checkout request."
    if 400 <= status < 500:
        return "request_rejected", "Razorpay rejected this checkout request."
    return "provider_unavailable", "Razorpay is temporarily unavailable."


async def provider(method, path, **kwargs):
    operation = "create_order" if method == "POST" else "verify_payment"
    mode = "live" if razorpay_is_live() else "test"
    async with httpx.AsyncClient(auth=credentials(), timeout=10) as client:
        try:
            response = await client.request(method, "https://api.razorpay.com/v1/" + path, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            reason, detail = provider_failure(exc.response)
            logger.warning("Razorpay checkout failed operation=%s mode=%s status=%s reason=%s",
                           operation, mode, exc.response.status_code, reason)
            raise HTTPException(502, detail) from None
        except httpx.RequestError as exc:
            logger.warning("Razorpay checkout transport failed operation=%s mode=%s reason=%s",
                           operation, mode, type(exc).__name__)
            raise HTTPException(502, "Simha could not reach Razorpay. Try again shortly.") from None
        except ValueError:
            logger.warning("Razorpay checkout response invalid operation=%s mode=%s", operation, mode)
            raise HTTPException(502, "Razorpay returned an unreadable response.") from None


@router.get("/api/payments/plans")
async def list_plans():
    """Public single source of truth for subscription plan prices and durations."""
    return {"plans": plans}


@router.post("/api/payments/create-order")
async def create_order(data: OrderInput, user=Depends(get_current_user)):
    plan = plans.get(data.plan)
    if not plan:
        raise HTTPException(422, "Choose an available plan.")
    mode = checkout_mode(user["email"])
    if mode == "disabled":
        raise HTTPException(503, "Checkout is not available yet.")
    collection = orders()
    receipt = uuid4().hex
    payload = {"amount": plan["amount"], "currency": "INR", "receipt": receipt}
    order = await provider("POST", "orders", json=payload)
    await collection.insert_one({**payload, "_id": order["id"], "userId": user["uid"],
                                 "userEmail": user["email"], "mode": mode,
                                 "plan": data.plan, "days": plan["days"], "status": "created",
                                 "createdAt": datetime.now(timezone.utc)})
    return {"order_id": order["id"], "key_id": credentials()[0], **payload}


async def capture(order, entity, signature=None):
    if not matches_capture(order, entity):
        raise HTTPException(409, "The payment does not match this order.")
    now = datetime.now(timezone.utc)
    period_end = now + timedelta(days=order["days"])
    fields = {"status": "captured", "razorpayPaymentId": entity["id"],
              "currentPeriodStart": now, "currentPeriodEnd": period_end}
    if signature:
        fields["razorpaySignature"] = signature
    # The captured order is the entitlement source of truth. No second
    # write can leave billing and usage with different access states.
    await orders().update_one({"_id": order["_id"], "status": {"$ne": "captured"}}, {"$set": fields})


@router.post("/api/payments/verify")
async def verify(data: Verification, user=Depends(get_current_user)):
    mode = checkout_mode(user["email"])
    if mode == "disabled":
        raise HTTPException(503, "Checkout is not available yet.")
    order = await orders().find_one(
        {"_id": data.razorpay_order_id, "userId": user["uid"], "mode": mode}
    )
    if not order:
        raise HTTPException(404, "Order unavailable.")
    signed = (order["_id"] + "|" + data.razorpay_payment_id).encode()
    if not valid_signature(credentials()[1], signed, data.razorpay_signature):
        raise HTTPException(400, "Invalid checkout signature.")
    payment = await provider("GET", "payments/" + data.razorpay_payment_id)
    if payment.get("status") == "authorized":
        return {"status": "pending"}
    await capture(order, payment, data.razorpay_signature)
    return {"status": "captured"}


@router.post("/api/webhooks/razorpay")
async def webhook(request: Request):
    raw = await request.body()
    if not valid_signature(os.getenv("RAZORPAY_WEBHOOK_SECRET", ""), raw,
                           request.headers.get("X-Razorpay-Signature", "")):
        raise HTTPException(400, "Invalid webhook signature.")
    event = json.loads(raw)
    kind = event.get("event")
    if kind in ("payment.captured", "payment.failed", "order.paid"):
        entity = (event.get("payload") or {}).get("payment", {}).get("entity") or {}
        order_id = entity.get("order_id")
        order = await orders().find_one({"_id": order_id}) if order_id else None
        if order and order.get("mode") == checkout_mode(order.get("userEmail")):
            if kind == "payment.failed":
                await orders().update_one({"_id": order["_id"], "status": "created"}, {"$set": {"status": "failed"}})
            else:
                await capture(order, entity)
    return {"received": True}


async def active_subscription(uid, email):
    return await active_razorpay_order(orders(), {"userId": uid}, email=email)


async def require_paid_plan(user=Depends(get_current_user)):
    if not await active_subscription(user["uid"], user["email"]):
        raise HTTPException(403, {"code": "PLAN_REQUIRED"})
    return user


@router.get("/api/payments/billing")
async def billing(user=Depends(get_current_user)):
    active = await active_subscription(user["uid"], user["email"])
    history = await orders().find({"userId": user["uid"]}, {"razorpaySignature": 0, "userId": 0}).sort("createdAt", -1).to_list(100)
    return {"plan": "pro" if active else "free", "expires": active["currentPeriodEnd"] if active else None,
            "plans": plans, "payments": history, "checkout_mode": checkout_mode(user["email"])}
