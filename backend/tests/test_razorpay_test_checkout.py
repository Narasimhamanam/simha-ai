"""Exercise staging order creation and activation without any network or charge."""

import hashlib
import hmac
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from routes import razorpay_billing as billing


def test_test_checkout_grants_pro_only_after_capture(monkeypatch):
    user = {"uid": "staging-qa", "email": "staging-qa@example.test"}
    test_secret = "in-process-test-secret"
    monkeypatch.setenv("RAZORPAY_LIVE_MODE", "false")
    monkeypatch.setenv("RAZORPAY_TEST_CHECKOUT_ENABLED", "true")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_fixture")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", test_secret)

    order = {}
    payment = {
        "id": "pay_Fixture1", "order_id": "order_Fixture1",
        "amount": 19900, "currency": "INR", "status": "authorized",
    }

    class FakeOrders:
        async def find_one(self, query, **_):
            for field, wanted in query.items():
                value = order.get(field)
                if isinstance(wanted, dict):
                    if "$ne" in wanted and value == wanted["$ne"]:
                        return None
                    if "$gt" in wanted and (value is None or value <= wanted["$gt"]):
                        return None
                elif value != wanted:
                    return None
            return order.copy() if order else None

        async def insert_one(self, document):
            order.update(document)

        async def update_one(self, query, update):
            if await self.find_one(query):
                order.update(update["$set"])

    db = FakeOrders()
    provider = AsyncMock(side_effect=lambda method, path, **kwargs:
        {"id": payment["order_id"]} if (method, path) == ("POST", "orders") else payment.copy()
    )
    monkeypatch.setattr(billing, "orders", lambda: db)
    monkeypatch.setattr(billing, "provider", provider)
    app = FastAPI()
    app.include_router(billing.router)
    app.dependency_overrides[billing.get_current_user] = lambda: user

    @app.get("/qa/pro-gate")
    async def pro_gate(user=Depends(billing.require_paid_plan)):
        return {"active": True}

    signed = f'{payment["order_id"]}|{payment["id"]}'.encode()
    result = {
        "razorpay_order_id": payment["order_id"],
        "razorpay_payment_id": payment["id"],
        "razorpay_signature": hmac.new(test_secret.encode(), signed, hashlib.sha256).hexdigest(),
    }
    with TestClient(app) as client:
        assert client.get("/qa/pro-gate").status_code == 403
        create = client.post("/api/payments/create-order", json={"plan": "monthly"})
        assert create.status_code == 200
        assert create.json()["key_id"].startswith("rzp_test_")
        assert create.json()["amount"] == 19900
        assert order["status"] == "created" and order["mode"] == "test"
        assert client.post("/api/payments/verify", json=result).json() == {"status": "pending"}
        assert client.get("/qa/pro-gate").status_code == 403
        payment["status"] = "captured"
        assert client.post("/api/payments/verify", json=result).json() == {"status": "captured"}
        assert client.get("/qa/pro-gate").json() == {"active": True}
        expiry = order["currentPeriodEnd"]
        assert 29 <= (expiry - datetime.now(timezone.utc)).days <= 30
        assert client.post("/api/payments/verify", json=result).status_code == 200
        assert order["currentPeriodEnd"] == expiry
        monkeypatch.setenv("RAZORPAY_TEST_CHECKOUT_ENABLED", "false")
        assert client.get("/qa/pro-gate").status_code == 403
        assert client.post("/api/payments/create-order", json={"plan": "monthly"}).status_code == 503
