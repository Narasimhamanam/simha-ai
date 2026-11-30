"""Razorpay primitives shared by Checkout and signed raw webhook handlers."""
import hashlib
import hmac


def valid_signature(secret: str, payload: bytes, supplied: str) -> bool:
    if not secret or not isinstance(supplied, str) or not supplied.isascii():
        return False
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, supplied)


def matches_capture(order: dict, entity: dict) -> bool:
    return (
        entity.get("status") == "captured"
        and entity.get("order_id") == order["_id"]
        and isinstance(entity.get("id"), str)
        and entity["id"].startswith("pay_")
        and entity.get("amount") == order["amount"]
        and entity.get("currency") == order["currency"]
    )
