"""Symmetric encryption for sensitive tokens (e.g. OAuth refresh tokens).

Uses Fernet (AES-128-CBC with HMAC-SHA256) from the cryptography package.
The key is derived from the SECRET_KEY env var using HKDF so a single
application secret can be reused without being directly used as key material.

NEVER log, return in API responses, or commit the plaintext of encrypted values.
"""
import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes


def _derive_key() -> bytes:
    secret = os.getenv("SECRET_KEY", "")
    if not secret:
        raise RuntimeError("SECRET_KEY must be set for token encryption.")
    kdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"simha-ai-oauth-tokens",
        info=b"fernet-key",
    )
    raw = kdf.derive(secret.encode())
    return base64.urlsafe_b64encode(raw)


def encrypt_token(plaintext: str) -> str:
    """Encrypt a plaintext string and return a URL-safe base64 ciphertext."""
    f = Fernet(_derive_key())
    return f.encrypt(plaintext.encode()).decode()


def decrypt_token(ciphertext: str) -> str:
    """Decrypt a ciphertext string back to plaintext."""
    f = Fernet(_derive_key())
    try:
        return f.decrypt(ciphertext.encode()).decode()
    except InvalidToken:
        raise ValueError("Cannot decrypt token — key may have changed.")
