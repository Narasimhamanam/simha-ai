"""Shared Razorpay access rules for billing, Agent Mode, and usage quotas."""
import os
from datetime import datetime, timezone


def razorpay_is_live():
    return os.getenv("RAZORPAY_LIVE_MODE", "").lower() == "true"


def razorpay_test_enabled():
    return os.getenv("RAZORPAY_TEST_CHECKOUT_ENABLED", "").lower() == "true"


async def active_razorpay_order(collection, owner):
    if razorpay_is_live():
        mode = "live"
    elif razorpay_test_enabled():
        mode = {"$ne": "live"}
    else:
        return None
    return await collection.find_one(
        {**owner, "mode": mode, "status": "captured",
         "currentPeriodEnd": {"$gt": datetime.now(timezone.utc)}},
        sort=[("currentPeriodEnd", -1)],
    )
