import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from database import _get_db, get_users_collection
from security.auth import get_current_user
from services.payment.razorpay import matches_capture, valid_signature

router = APIRouter()
plans = json.loads((Path(__file__).resolve().parents[1] / "services/payment/plans.config.json").read_text())


def orders():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Billing storage is unavailable.")
    return db.razorpay_orders


def credentials():
    """Select provider credentials using the explicit deployment mode."""
    if os.getenv("RAZORPAY_LIVE_MODE", "").lower() == "true":
        return live_credentials()
    key = os.getenv("RAZORPAY_KEY_ID", "")
    secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key.startswith("rzp_test_") or not secret:
        raise HTTPException(503, "Razorpay Test Mode is not configured.")
    return key, secret


def live_credentials():
    """Require a matching live key pair and a configured webhook secret."""
    if os.getenv("RAZORPAY_LIVE_MODE", "").lower() != "true":
        raise HTTPException(503, "Live billing is not enabled.")
    key = os.getenv("RAZORPAY_KEY_ID", "")
    secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key.startswith("rzp_live_") or not secret:
        raise HTTPException(503, "Live Razorpay credentials are not configured.")
    webhook_secret = os.getenv("RAZORPAY_WEBHOOK_SECRET")
    if not webhook_secret:
        raise HTTPException(503, "Live webhook secret is not configured.")
    return key, secret


class OrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: str = Field(max_length=32)


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    razorpay_order_id: str = Field(pattern=r"^order_[A-Za-z0-9]+$", max_length=80)
    razorpay_payment_id: str = Field(pattern=r"^pay_[A-Za-z0-9]+$", max_length=80)
    razorpay_signature: str = Field(pattern=r"^[a-f0-9]{64}$")


async def provider(method, path, **kwargs):
    async with httpx.AsyncClient(auth=credentials(), timeout=10) as client:
        try:
            response = await client.request(method, "https://api.razorpay.com/v1/" + path, **kwargs)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "Razorpay could not confirm this request.")


@router.get("/api/payments/plans")
async def list_plans():
    """Public single source of truth for subscription plan prices and durations."""
    return {"plans": plans}


@router.post("/api/payments/create-order")
async def create_order(data: OrderInput, user=Depends(get_current_user)):
    plan = plans.get(data.plan)
    if not plan:
        raise HTTPException(422, "Choose an available plan.")
    collection = orders()
    receipt = uuid4().hex
    mode = "live" if os.getenv("RAZORPAY_LIVE_MODE", "").lower() == "true" else "test"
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
    result = await orders().update_one({"_id": order["_id"], "status": {"$ne": "captured"}}, {"$set": fields})
    if result.modified_count == 1:
        users_col = get_users_collection()
        if users_col is not None:
            selector = {"email": order["userEmail"]} if order.get("userEmail") else {"uid": order["userId"]}
            await users_col.update_one(
                selector,
                {"$set": {
                    "uid": order["userId"],
                    "plan": order.get("plan", "pro"),
                    "subscription_status": "ACTIVE",
                    "access_started_at": now,
                    "access_expires_at": period_end,
                    "is_pro": True,
                    "updated_at": now,
                }},
                upsert=bool(order.get("userEmail")),
            )


@router.post("/api/payments/verify")
async def verify(data: Verification, user=Depends(get_current_user)):
    order = await orders().find_one({"_id": data.razorpay_order_id, "userId": user["uid"]})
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
        if order:
            if kind == "payment.failed":
                await orders().update_one({"_id": order["_id"], "status": "created"}, {"$set": {"status": "failed"}})
            else:
                await capture(order, entity)
    return {"received": True}


async def active_subscription(uid):
    live = os.getenv("RAZORPAY_LIVE_MODE", "").lower() == "true"
    mode_filter = {"mode": "live"} if live else {"mode": {"$ne": "live"}}
    return await orders().find_one({"userId": uid, "status": "captured",
                                    **mode_filter,
                                    "currentPeriodEnd": {"$gt": datetime.now(timezone.utc)}},
                                   sort=[("currentPeriodEnd", -1)])


async def require_paid_plan(user=Depends(get_current_user)):
    if not await active_subscription(user["uid"]):
        raise HTTPException(403, {"code": "PLAN_REQUIRED"})
    return user


@router.get("/api/payments/billing")
async def billing(user=Depends(get_current_user)):
    active = await active_subscription(user["uid"])
    history = await orders().find({"userId": user["uid"]}, {"razorpaySignature": 0, "userId": 0}).sort("createdAt", -1).to_list(100)
    return {"plan": "pro" if active else "free", "expires": active["currentPeriodEnd"] if active else None,
            "plans": plans, "payments": history}
