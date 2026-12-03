"""Unified, owner-scoped Google OAuth. Legacy grants remain usable until migrated."""

import asyncio
import base64
import hashlib
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException
from pymongo import ReturnDocument

from database import _get_db
from services.encryption import _derive_key, decrypt_token, encrypt_token

_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN = "https://oauth2.googleapis.com/token"
_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
_REVOKE = "https://oauth2.googleapis.com/revoke"
SCOPES = {
    "gmail": "https://www.googleapis.com/auth/gmail.send",
    "calendar": "https://www.googleapis.com/auth/calendar.events",
}
_IDENTITY = ("openid", "email", "profile")
_STATE_PREFIX = "google-v2."
_PENDING_TTL = timedelta(minutes=10)
_TOKEN_SKEW = 60


def redirect_uri() -> str:
    return (os.getenv("GOOGLE_OAUTH_REDIRECT_URI", "").strip()
            or os.getenv("GMAIL_OAUTH_REDIRECT_URI", "").strip())


def _client_config() -> tuple[str, str]:
    try:
        _derive_key()
    except RuntimeError as exc:
        raise HTTPException(503, "Google credential encryption is unavailable.") from exc
    cid = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    secret = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    if not cid or not secret:
        raise HTTPException(503, "Google OAuth is not configured.")
    return cid, secret


def _database(db=None):
    db = _get_db() if db is None else db
    if db is None:
        raise HTTPException(503, "Google credential storage is unavailable.")
    return db


def _seal(uid, payload):
    return encrypt_token(json.dumps({"uid": uid, "payload": payload}, separators=(",", ":")))


def _open(uid, ciphertext):
    try:
        decoded = json.loads(decrypt_token(ciphertext))
        if decoded.get("uid") != uid or not isinstance(decoded.get("payload"), dict):
            raise ValueError("Invalid owner")
        return decoded["payload"]
    except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
        raise HTTPException(503, "Cannot open the saved Google connection.") from exc


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def _grant(uid, db):
    col = getattr(db, "google_oauth", None)
    doc = await col.find_one({"_id": uid}, {"credentials": 1}) if col is not None else None
    ciphertext = (doc or {}).get("credentials")
    return (ciphertext, _open(uid, ciphertext)) if ciphertext else (None, {})


def _connected_for(grant: dict, service: str) -> bool | None:
    scope = SCOPES[service]
    if scope not in grant.get("managedScopes", grant.get("scopes", ())):
        return None
    return bool(not grant.get("needsReauth") and scope in grant.get("scopes", ()))


async def service_connection(uid: str, service: str, *, db=None) -> bool | None:
    db = _get_db() if db is None else db
    if db is None:
        return None
    _, grant = await _grant(uid, db)
    return _connected_for(grant, service)


async def get_connection_status(uid: str, *, db=None) -> dict:
    db = _database(db)
    _, grant = await _grant(uid, db)
    gmail = _connected_for(grant, "gmail")
    calendar = _connected_for(grant, "calendar")
    # Prefer a migrated grant per scope; legacy users need not reconnect.
    legacy_gmail = None if gmail is not None else await db.gmail_oauth.find_one({"_id": f"tokens:{uid}"})
    legacy_calendar = None if calendar is not None else await db.calendar_oauth.find_one({"_id": f"tokens:{uid}"})
    email = grant.get("email", "") if gmail else (legacy_gmail or {}).get("email", "")
    if not email and calendar:
        email = grant.get("email", "")
    return {"connected": bool(gmail or calendar or legacy_gmail or legacy_calendar),
            "gmailConnected": bool(gmail or legacy_gmail),
            "calendarConnected": bool(calendar or legacy_calendar), "email": email,
            "legacy": bool(legacy_gmail or legacy_calendar)}


async def gmail_sender(uid: str, *, db=None) -> str | None:
    """None means use the legacy Gmail path, not a different Google mailbox."""
    if db is None:
        db = _get_db()
    if db is None:
        return None
    _, grant = await _grant(uid, db)
    connected = _connected_for(grant, "gmail")
    return grant.get("email", "") if connected else "" if connected is False else None


async def create_auth_url(uid: str, services: list[str] | None = None) -> dict:
    cid, _ = _client_config()
    uri = redirect_uri()
    if not uri:
        raise HTTPException(503, "Google OAuth redirect URI is not configured.")
    requested = set(SCOPES if services is None else services)
    if not requested or not requested <= SCOPES.keys():
        raise HTTPException(422, "Choose Gmail, Calendar, or both.")
    db = _database()
    _, existing = await _grant(uid, db)
    granted = set(existing.get("scopes", ()))
    if not existing.get("needsReauth") and all(SCOPES[service] in granted for service in requested):
        return await get_connection_status(uid, db=db)
    # Asking only for selected scopes plus identity keeps the consent minimal.
    state = _STATE_PREFIX + secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    await db.google_oauth.update_one(
        {"_id": uid}, {"$set": {"pending": {
            "stateHash": _digest(state), "claimed": False,
            "expiresAt": datetime.now(timezone.utc) + _PENDING_TTL,
            "details": _seal(uid, {"verifier": verifier, "redirect": uri}),
        }}}, upsert=True,
    )
    params = {
        "client_id": cid, "redirect_uri": uri, "response_type": "code",
        "scope": " ".join((*_IDENTITY, *(scope for name, scope in SCOPES.items() if name in requested))),
        "access_type": "offline", "include_granted_scopes": "true",
        # A first unified connection needs a refresh token even if legacy
        # consent already exists for this Google OAuth client.
        "prompt": "consent", "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if existing.get("email"):
        params["login_hint"] = existing["email"]
    return {"authUrl": f"{_AUTH}?{urlencode(params)}"}


def _json(response) -> dict:
    try:
        result = response.json()
        return result if isinstance(result, dict) else {}
    except ValueError:
        return {}


def _action_scopes(response: dict) -> set[str]:
    raw = response.get("scope", "")
    return set(raw.split()) & set(SCOPES.values()) if isinstance(raw, str) else set()


def _expires(response: dict) -> float:
    try:
        return time.time() + max(0, min(int(response.get("expires_in", 0)), 86_400))
    except (TypeError, ValueError):
        return time.time()


async def exchange_code(uid: str, code: str, state: str) -> dict:
    cid, secret = _client_config()
    db = _database()
    state_hash = _digest(state)
    pending_filter = {"_id": uid, "pending.stateHash": state_hash}
    if not state.startswith(_STATE_PREFIX):
        raise HTTPException(400, "Google authorization expired or is invalid. Start again in Agent Mode.")
    doc = await db.google_oauth.find_one_and_update(
        {**pending_filter, "pending.claimed": False, "pending.expiresAt": {"$gt": datetime.now(timezone.utc)}},
        {"$set": {"pending.claimed": True}}, return_document=ReturnDocument.AFTER,
    )
    if not doc:
        raise HTTPException(400, "Google authorization expired or is invalid. Start again in Agent Mode.")
    pending = _open(uid, doc["pending"]["details"])
    previous = _open(uid, doc["credentials"]) if doc.get("credentials") else {}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(_TOKEN, data={
                "code": code, "client_id": cid, "client_secret": secret,
                "redirect_uri": pending["redirect"], "code_verifier": pending["verifier"],
                "grant_type": "authorization_code",
            })
            tokens = _json(response)
            access = tokens.get("access_token")
            if response.status_code != 200 or not isinstance(access, str) or not access:
                raise HTTPException(400 if _json(response).get("error") == "invalid_grant" else 503,
                                    "Could not confirm Google authorization. Start again in Agent Mode.")
            profile = await client.get(_USERINFO, headers={"Authorization": f"Bearer {access}"})
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Google authorization is temporarily unavailable.") from exc
    identity = _json(profile)
    email = identity.get("email")
    sub = identity.get("sub")
    if (profile.status_code != 200 or identity.get("email_verified") is not True
            or not isinstance(email, str) or not email or not isinstance(sub, str) or not sub):
        raise HTTPException(409, "Google did not provide a verified connected account.")
    if previous.get("sub") and previous["sub"] != sub:
        raise HTTPException(409, "Use the original Google account or disconnect before switching.")
    granted = _action_scopes(tokens)
    if not granted:
        raise HTTPException(409, "No Gmail or Calendar permission was granted.")
    refresh = tokens.get("refresh_token")
    if not refresh and granted <= set(previous.get("scopes", ())):
        refresh = previous.get("refreshToken")
    if not isinstance(refresh, str) or not refresh:
        raise HTTPException(409, "Google did not provide offline access. Reconnect and grant the requested permissions.")
    saved = {"scopes": sorted(granted), "sub": sub, "email": email.strip().lower(),
             "refreshToken": refresh, "accessToken": access, "expiresAt": _expires(tokens),
             "managedScopes": sorted(granted | set(previous.get("managedScopes", previous.get("scopes", ()))))}
    write = await db.google_oauth.update_one(
        {**pending_filter, "pending.claimed": True},
        {"$set": {"credentials": _seal(uid, saved)}, "$unset": {"pending": ""}},
    )
    if not write.matched_count:
        raise HTTPException(409, "This Google connection changed before authorization finished.")
    return await get_connection_status(uid, db=db)


async def get_valid_google_credentials(
    user_id: str, service: str, *, expected_sender: str = "", db=None,
) -> str | None:
    """Return the unified token if that action is granted; legacy callers may fall back on None."""
    uid = user_id
    if db is None:
        db = _get_db()
    if db is None:
        return None
    scope = SCOPES[service]
    for _ in range(2):  # another worker may replace the encrypted token atomically
        ciphertext, grant = await _grant(uid, db)
        connected = _connected_for(grant, service)
        if connected is None:
            return None
        if not connected:
            raise HTTPException(403, "Google revoked or expired this connection. Reconnect once in Agent Mode.")
        if expected_sender and expected_sender != grant.get("email"):
            raise HTTPException(409, "Gmail sender changed. Review the batch again.")
        if grant.get("accessToken") and grant.get("expiresAt", 0) > time.time() + _TOKEN_SKEW:
            return grant["accessToken"]
        cid, secret = _client_config()
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(_TOKEN, data={
                    "refresh_token": grant["refreshToken"], "client_id": cid,
                    "client_secret": secret, "grant_type": "refresh_token",
                })
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Could not refresh Google right now. Try again.") from exc
        refreshed = _json(response)
        condition = {"_id": uid, "credentials": ciphertext}
        if response.status_code in (400, 401) and refreshed.get("error") == "invalid_grant":
            expired = {key: value for key, value in grant.items() if key not in {"accessToken", "refreshToken"}}
            expired["needsReauth"] = True
            cleared = await db.google_oauth.update_one(
                condition, {"$set": {"credentials": _seal(uid, expired)}},
            )
            if not cleared.matched_count:
                continue
            raise HTTPException(403, "Google revoked or expired this connection. Reconnect once in Agent Mode.")
        if response.status_code != 200 or not isinstance(refreshed.get("access_token"), str) or not refreshed["access_token"]:
            raise HTTPException(503, "Could not refresh Google right now. Keep the connection and try again.")
        scopes = _action_scopes(refreshed) if "scope" in refreshed else set(grant["scopes"])
        candidate = {**grant, "scopes": sorted(scopes), "accessToken": refreshed["access_token"],
                     "refreshToken": refreshed.get("refresh_token") or grant["refreshToken"],
                     "expiresAt": _expires(refreshed)}
        saved = await db.google_oauth.update_one(condition, {"$set": {"credentials": _seal(uid, candidate)}})
        if saved.matched_count:
            if scope not in scopes:
                raise HTTPException(403, "Google did not grant this permission. Reconnect once in Agent Mode.")
            return candidate["accessToken"]
    raise HTTPException(503, "Google connection changed while refreshing. Try again.")


# Compatibility for callers using the original service helper name.
access_token = get_valid_google_credentials


async def disconnect(uid: str) -> dict:
    """Remove local access now and attempt upstream revocation for each grant."""
    db = _database()
    unified = await db.google_oauth.find_one_and_delete({"_id": uid})
    grants = []
    all_readable = True
    if (unified or {}).get("credentials"):
        try:
            token = _open(uid, unified["credentials"]).get("refreshToken")
            if token:
                grants.append(token)
        except HTTPException:
            all_readable = False
    for col in (db.gmail_oauth, db.calendar_oauth):
        doc = await col.find_one_and_delete({"_id": f"tokens:{uid}"})
        await col.delete_one({"_id": f"pending:{uid}"})
        if (doc or {}).get("refreshToken"):
            try:
                grants.append(decrypt_token(doc["refreshToken"]))
            except (TypeError, ValueError, RuntimeError):
                all_readable = False

    async def revoke(token: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(_REVOKE, data={"token": token})
            return response.status_code == 200 or (
                response.status_code == 400 and _json(response).get("error") in {"invalid_token", "invalid_grant"}
            )
        except httpx.HTTPError:
            return False

    outcomes = await asyncio.gather(*(revoke(token) for token in set(grants) if token))
    return {**await get_connection_status(uid, db=db), "revoked": all_readable and all(outcomes)}
