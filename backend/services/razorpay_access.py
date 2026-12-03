"""Shared Razorpay access rules for billing, Agent Mode, and usage quotas."""
import os
from datetime import datetime, timezone


def razorpay_is_live():
    return os.getenv("RAZORPAY_LIVE_MODE", "").lower() == "true"


def razorpay_test_enabled():
    return os.getenv("RAZORPAY_TEST_CHECKOUT_ENABLED", "").lower() == "true"


def razorpay_test_allowed(email=None):
    """Use unrestricted test checkout only where explicitly enabled without a list."""
    allowlist = os.getenv("RAZORPAY_TEST_ALLOWED_EMAILS")
    if allowlist is None:
        return razorpay_test_enabled()
    allowed = {entry.strip().lower() for entry in allowlist.split(",") if entry.strip()}
    return (email or "").strip().lower() in allowed


async def active_razorpay_order(collection, owner, *, email=None):
    if razorpay_is_live():
        mode = "live"
    elif razorpay_test_allowed(email):
        mode = "test" if os.getenv("RAZORPAY_TEST_ALLOWED_EMAILS") is not None else {"$ne": "live"}
    else:
        return None
    return await collection.find_one(
        {**owner, "mode": mode, "status": "captured",
         "currentPeriodEnd": {"$gt": datetime.now(timezone.utc)}},
        sort=[("currentPeriodEnd", -1)],
    )
