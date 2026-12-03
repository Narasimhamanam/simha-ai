"""Gmail OAuth integration with minimum required sending scope.

Handles:
  - OAuth consent URL generation (https://www.googleapis.com/auth/gmail.send only)
  - Token exchange and encrypted refresh token storage
  - Sending emails via Gmail API
  - Token disconnect

OAuth state is bound to the Firebase uid to prevent cross-account attacks.
Refresh tokens are encrypted at rest using services.encryption.
"""
import base64
import json
import os
import secrets
from datetime import datetime, timezone
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException

from database import _get_db
from services.encryption import _derive_key, decrypt_token, encrypt_token

GMAIL_SCOPES = "https://www.googleapis.com/auth/gmail.send openid email"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
USERINFO_ENDPOINT = "https://www.googleapis.com/oauth2/v2/userinfo"


class UncertainSendError(Exception):
    """Raised when provider delivery outcome cannot be confirmed (timeout/network/5xx)."""


def _ensure_encryption_key() -> None:
    try:
        _derive_key()
    except RuntimeError as exc:
        raise HTTPException(
            503,
            "Token encryption is not configured on this server (missing SECRET_KEY).",
        ) from exc


def _oauth_config() -> tuple[str, str]:
    _ensure_encryption_key()
    client_id = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
    client_secret = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        raise HTTPException(503, "Gmail OAuth is not configured on this server.")
    return client_id, client_secret


def _email_from_id_token(id_token: str) -> str:
    """Decode email claim from Google OAuth id_token payload (received over HTTPS from TOKEN_ENDPOINT)."""
    if not id_token or "." not in id_token:
        return ""
    try:
        payload_b64 = id_token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded.encode()).decode("utf-8"))
        return (claims.get("email") or "").strip().lower()
    except Exception:
        return ""


def _oauth_col():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "OAuth storage unavailable.")
    return db.gmail_oauth


async def create_auth_url(uid: str, redirect_uri: str) -> str:
    """Generate a Google OAuth consent URL with state bound to uid."""
    client_id, _ = _oauth_config()
    state = f"{uid}:{secrets.token_urlsafe(24)}"
    col = _oauth_col()
    await col.update_one(
        {"_id": f"pending:{uid}"},
        {"$set": {
            "state": state,
            "redirect_uri": redirect_uri,
            "createdAt": datetime.now(timezone.utc),
        }},
        upsert=True,
    )
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GMAIL_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return f"{AUTH_ENDPOINT}?{urlencode(params)}"


async def exchange_code(uid: str, code: str, state: str, redirect_uri: str) -> dict:
    """Exchange authorization code for tokens. Verifies state matches uid."""
    client_id, client_secret = _oauth_config()
    col = _oauth_col()
    pending = await col.find_one({"_id": f"pending:{uid}"})
    if not pending or pending.get("state") != state or not state.startswith(f"{uid}:"):
        raise HTTPException(400, "Invalid OAuth state. Try reconnecting Gmail.")
    await col.delete_one({"_id": f"pending:{uid}"})

    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(TOKEN_ENDPOINT, data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": pending.get("redirect_uri") or redirect_uri,
            "grant_type": "authorization_code",
        })
        if resp.status_code != 200:
            raise HTTPException(502, "Google token exchange failed.")
        tokens = resp.json()

        refresh = tokens.get("refresh_token")
        existing = await col.find_one({"_id": f"tokens:{uid}"})
        if not refresh and not (existing and existing.get("refreshToken")):
            raise HTTPException(400, "No refresh token received. Revoke app access in Google Account and retry.")

        connected_email = _email_from_id_token(tokens.get("id_token", ""))
        if not connected_email and tokens.get("access_token"):
            try:
                info_resp = await client.get(
                    USERINFO_ENDPOINT,
                    headers={"Authorization": f"Bearer {tokens['access_token']}"},
                )
                if info_resp.status_code == 200:
                    connected_email = (info_resp.json().get("email") or "").strip().lower()
            except httpx.HTTPError:
                connected_email = ""
        if not refresh and connected_email and connected_email != (existing or {}).get("email"):
            raise HTTPException(409, "Google did not issue a refresh token for the selected Gmail account.")
        if not connected_email and existing and not refresh:
            connected_email = existing.get("email", "")

    set_fields = {
        "scope": GMAIL_SCOPES,
        "connectedAt": datetime.now(timezone.utc),
    }
    set_fields["email"] = connected_email
    if refresh:
        set_fields["refreshToken"] = encrypt_token(refresh)

    await col.update_one(
        {"_id": f"tokens:{uid}"},
        {"$set": set_fields},
        upsert=True,
    )
    return {"connected": True, "email": connected_email}


async def _get_access_token(uid: str, expected_sender: str = "") -> str:
    """Get a fresh access token using the encrypted refresh token."""
    from services.google_oauth import get_valid_google_credentials

    unified = await get_valid_google_credentials(uid, "gmail", expected_sender=expected_sender, db=_get_db())
    if unified is not None:
        return unified
    client_id, client_secret = _oauth_config()
    col = _oauth_col()
    doc = await col.find_one({"_id": f"tokens:{uid}"})
    if not doc or not doc.get("refreshToken"):
        raise HTTPException(403, "Gmail is not connected. Connect Gmail in Agent Mode.")

    if expected_sender and doc.get("email") != expected_sender:
        raise HTTPException(409, "Gmail sender changed. Review the batch again.")
    refresh = decrypt_token(doc["refreshToken"])
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(TOKEN_ENDPOINT, data={
            "refresh_token": refresh,
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
        })
    if resp.status_code != 200:
        await handle_refresh_error(resp, col, uid, doc, "Gmail")
    return resp.json()["access_token"]


async def handle_refresh_error(response, col, uid: str, doc: dict, service: str):
    if response.status_code in (400, 401):
        try:
            error = response.json().get("error")
        except (ValueError, AttributeError):
            error = None
        if error == "invalid_grant":
            await col.delete_one({"_id": f"tokens:{uid}", "refreshToken": doc["refreshToken"]})
            raise HTTPException(403, f"Google revoked or expired the {service} connection. Reconnect once in Agent Mode.")
    raise HTTPException(503, f"Could not refresh {service} right now. Keep the connection and try again.")


def encode_email(to: str, subject: str, body: str, attachment: tuple[bytes, str, str] | None = None) -> str:
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if attachment:
        raw, name, mime = attachment
        main, sub = mime.split("/", 1)
        msg.add_attachment(raw, maintype=main, subtype=sub, filename=name)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


async def send_email(uid: str, to: str, subject: str, body: str, *,
                     attachment=None, expected_sender: str = "") -> dict:
    """Send using the same stored Gmail grant, never request consent for a send."""
    access_token = (await _get_access_token(uid, expected_sender)
                    if expected_sender else await _get_access_token(uid))
    raw = encode_email(to, subject, body, attachment)

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                headers={"Authorization": f"Bearer {access_token}"},
                json={"raw": raw},
            )
    except httpx.HTTPError as exc:
        raise UncertainSendError("Network or timeout error while calling Gmail.") from exc

    if resp.status_code == 200:
        data = resp.json()
        return {"messageId": data.get("id", ""), "sent": True}
    if resp.status_code == 429:
        raise HTTPException(429, "Gmail rate limit reached. Wait and retry.")
    if 400 <= resp.status_code < 500:
        raise HTTPException(resp.status_code, f"Gmail rejected message (HTTP {resp.status_code}).")
    # 5xx may have been accepted upstream — treat as uncertain
    raise UncertainSendError(f"Gmail returned HTTP {resp.status_code}; delivery uncertain.")


async def is_connected(uid: str) -> bool:
    """Check if the user has Gmail connected."""
    return (await get_connection_status(uid))["connected"]


async def get_connection_status(uid: str) -> dict:
    """Return Gmail connection flag and non-secret connected email address."""
    from services.google_oauth import gmail_sender

    unified = await gmail_sender(uid, db=_get_db())
    if unified is not None:
        return {"connected": bool(unified), "email": unified}
    col = _oauth_col()
    doc = await col.find_one({"_id": f"tokens:{uid}"}, {"refreshToken": 0})
    return {
        "connected": doc is not None,
        "email": (doc or {}).get("email", ""),
    }


async def disconnect(uid: str) -> bool:
    """Remove stored Gmail tokens."""
    col = _oauth_col()
    result = await col.delete_one({"_id": f"tokens:{uid}"})
    await col.delete_one({"_id": f"pending:{uid}"})
    return result.deleted_count > 0
