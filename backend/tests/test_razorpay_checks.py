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
