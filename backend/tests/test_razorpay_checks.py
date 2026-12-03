import unittest
from services.payment.razorpay import matches_capture, valid_signature


class RazorpayChecks(unittest.TestCase):
    def test_hmac_sha256_reference_vector(self):
        signature = "f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8"
        message = b"The quick brown fox jumps over the lazy dog"
        self.assertTrue(valid_signature("key", message, signature))
        self.assertFalse(valid_signature("key", message + b" ", signature))
        self.assertFalse(valid_signature("", message, signature))
        self.assertFalse(valid_signature("key", message, "invalid"))

    def test_capture_requires_expected_amount_currency_and_order(self):
        order = {"_id": "order_a", "amount": 19900, "currency": "INR"}
        payment = {"id": "pay_a", "order_id": "order_a", "amount": 19900,
                   "currency": "INR", "status": "captured"}
        self.assertTrue(matches_capture(order, payment))
        for key, value in (("order_id", "order_b"), ("amount", 1), ("currency", "USD"),
                           ("status", "authorized"), ("id", None)):
            with self.subTest(key=key):
                self.assertFalse(matches_capture(order, {**payment, key: value}))


class RazorpayReleaseChecks(unittest.IsolatedAsyncioTestCase):
    async def test_usage_uses_captured_uid_order_even_without_profile_projection(self):
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from services.entitlement import get_user_entitlement

        now = datetime.now(timezone.utc)
        orders = SimpleNamespace(find_one=AsyncMock(return_value={
            "plan": "monthly", "currentPeriodStart": now, "currentPeriodEnd": now + timedelta(days=30),
        }))
        users = SimpleNamespace(find_one=AsyncMock(return_value={"plan": "FREE"}))
        with patch("services.entitlement._get_db", return_value=SimpleNamespace(razorpay_orders=orders)), \
             patch("services.entitlement.get_users_collection", return_value=users), \
             patch.dict("os.environ", {"RAZORPAY_LIVE_MODE": "true"}):
            result = await get_user_entitlement("account@example.test", uid="firebase-uid")
            self.assertTrue(result["is_active"])
            query = orders.find_one.call_args.args[0]
            self.assertEqual(query["userId"], "firebase-uid")
            self.assertEqual(query["mode"], "live")
            self.assertEqual(query["status"], "captured")

    async def test_inactive_order_does_not_use_old_razorpay_profile_projection(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from services.entitlement import get_user_entitlement

        users = SimpleNamespace(find_one=AsyncMock(return_value={"plan": "monthly", "is_pro": True}))
        orders = SimpleNamespace(find_one=AsyncMock(return_value=None))
        with patch("services.entitlement._get_db", return_value=SimpleNamespace(razorpay_orders=orders)), \
             patch("services.entitlement.get_users_collection", return_value=users):
            result = await get_user_entitlement("account@example.test", uid="firebase-uid")
            self.assertFalse(result["is_active"])

    def test_checkout_is_disabled_without_explicit_test_opt_in(self):
        import os
        from unittest.mock import patch
        from routes.razorpay_billing import checkout_mode

        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": "rzp_test_local", "RAZORPAY_KEY_SECRET": "local",
                                     "RAZORPAY_LIVE_MODE": "false", "RAZORPAY_TEST_CHECKOUT_ENABLED": "false"}):
            self.assertEqual(checkout_mode(), "disabled")
        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": "rzp_test_local", "RAZORPAY_KEY_SECRET": "local",
                                     "RAZORPAY_LIVE_MODE": "false", "RAZORPAY_TEST_CHECKOUT_ENABLED": "true"}):
            self.assertEqual(checkout_mode(), "test")

    async def test_owner_only_test_checkout_does_not_enable_public_checkout(self):
        from unittest.mock import AsyncMock, patch
        from routes.razorpay_billing import checkout_mode
        from services.razorpay_access import active_razorpay_order

        orders = AsyncMock()
        owner = {"userId": "owner-uid"}
        with patch.dict("os.environ", {
            "RAZORPAY_LIVE_MODE": "false",
            "RAZORPAY_TEST_CHECKOUT_ENABLED": "false",
            "RAZORPAY_TEST_ALLOWED_EMAILS": "qa@example.test",
            "RAZORPAY_KEY_ID": "rzp_test_fixture",
            "RAZORPAY_KEY_SECRET": "local-only",
        }):
            self.assertEqual(checkout_mode(" QA@example.test "), "test")
            self.assertEqual(checkout_mode("other@example.test"), "disabled")
            self.assertEqual(checkout_mode(), "disabled")
            self.assertIsNone(await active_razorpay_order(orders, owner, email="other@example.test"))
            orders.find_one.assert_not_awaited()
            await active_razorpay_order(orders, owner, email="qa@example.test")
            self.assertEqual(orders.find_one.call_args.args[0]["mode"], "test")
            with patch.dict("os.environ", {"RAZORPAY_TEST_ALLOWED_EMAILS": ""}):
                self.assertEqual(checkout_mode("qa@example.test"), "disabled")

    def test_classifies_razorpay_failures_without_exposing_response_body(self):
        import httpx
        from routes.razorpay_billing import provider_failure

        cases = [
            (400, {"error": {"description": "Authentication failed; private fixture"}},
             "credentials_rejected"),
            (401, {}, "credentials_rejected"),
            (429, {}, "rate_limited"),
            (403, {}, "permission_denied"),
            (400, {"error": ["unknown structure"]}, "request_rejected"),
            (503, {}, "provider_unavailable"),
        ]
        for status, body, expected in cases:
            with self.subTest(status=status, expected=expected):
                code, detail = provider_failure(httpx.Response(status, json=body))
                self.assertEqual(code, expected)
                self.assertNotIn("private fixture", detail)
