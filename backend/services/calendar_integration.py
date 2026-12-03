"""Google Calendar integration with minimum appropriate scope.

Uses the calendar.events scope (read/write events only).
Every event requires explicit user review of title, start, end, timezone,
and guests before creation.

Event creation is idempotent via (userId, requestId) persisted in MongoDB.
"""
import os
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import urlencode
from uuid import uuid4

import httpx
from fastapi import HTTPException

from database import _get_db
from services.encryption import _derive_key, decrypt_token, encrypt_token

CALENDAR_SCOPES = "https://www.googleapis.com/auth/calendar.events"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
CALENDAR_API = "https://www.googleapis.com/calendar/v3"
EMAIL_RE = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")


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
        raise HTTPException(503, "Google Calendar OAuth is not configured on this server.")
    return client_id, client_secret


def _oauth_col():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Calendar storage unavailable.")
    return db.calendar_oauth


def _events_col():
    db = _get_db()
    if db is None:
        raise HTTPException(503, "Calendar event storage unavailable.")
    return db.calendar_events


async def create_auth_url(uid: str, redirect_uri: str) -> str:
    """Generate Google Calendar OAuth consent URL with state bound to uid."""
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
        "scope": CALENDAR_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return f"{AUTH_ENDPOINT}?{urlencode(params)}"


async def exchange_code(uid: str, code: str, state: str, redirect_uri: str) -> dict:
    """Exchange authorization code for calendar tokens."""
    client_id, client_secret = _oauth_config()
    col = _oauth_col()
    pending = await col.find_one({"_id": f"pending:{uid}"})
    if not pending or pending.get("state") != state or not state.startswith(f"{uid}:"):
        raise HTTPException(400, "Invalid OAuth state. Try reconnecting Calendar.")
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
        raise HTTPException(400, "No refresh token received. Revoke app access and retry.")

    set_fields = {
        "scope": CALENDAR_SCOPES,
        "connectedAt": datetime.now(timezone.utc),
    }
    if refresh:
        set_fields["refreshToken"] = encrypt_token(refresh)

    await col.update_one(
        {"_id": f"tokens:{uid}"},
        {"$set": set_fields},
        upsert=True,
    )
    return {"connected": True}


async def _get_access_token(uid: str) -> str:
    """Get a fresh access token using the encrypted refresh token."""
    from services.google_oauth import get_valid_google_credentials

    unified = await get_valid_google_credentials(uid, "calendar", db=_get_db())
    if unified is not None:
        return unified
    client_id, client_secret = _oauth_config()
    col = _oauth_col()
    doc = await col.find_one({"_id": f"tokens:{uid}"})
    if not doc or not doc.get("refreshToken"):
        raise HTTPException(403, "Google Calendar is not connected. Connect it in Agent Mode.")

    refresh = decrypt_token(doc["refreshToken"])
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(TOKEN_ENDPOINT, data={
            "refresh_token": refresh,
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
        })
    if resp.status_code != 200:
        from services.gmail_oauth import handle_refresh_error
        await handle_refresh_error(resp, col, uid, doc, "Google Calendar")
    return resp.json()["access_token"]


async def is_connected(uid: str) -> bool:
    from services.google_oauth import service_connection

    unified = await service_connection(uid, "calendar", db=_get_db())
    if unified is not None:
        return unified
    col = _oauth_col()
    doc = await col.find_one({"_id": f"tokens:{uid}"}, {"_id": 1})
    return doc is not None


async def disconnect(uid: str) -> bool:
    col = _oauth_col()
    result = await col.delete_one({"_id": f"tokens:{uid}"})
    await col.delete_one({"_id": f"pending:{uid}"})
    return result.deleted_count > 0


def _validate_event_fields(start: str, end: str, timezone_name: str, guests: list[str]) -> None:
    try:
        start_dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(422, "Start and end must be valid ISO 8601 datetimes.") from exc
    if end_dt <= start_dt:
        raise HTTPException(422, "Event end time must be after start time.")
    if not timezone_name or "/" not in timezone_name and timezone_name != "UTC":
        raise HTTPException(422, "Provide a valid IANA timezone (e.g. Asia/Kolkata).")
    for guest in guests:
        if not EMAIL_RE.match(guest):
            raise HTTPException(422, f"Invalid guest email address: {guest}")


async def create_event(
    uid: str,
    *,
    title: str,
    start: str,
    end: str,
    timezone_name: str = "Asia/Kolkata",
    guests: list[str] | None = None,
    description: str = "",
    request_id: str | None = None,
) -> dict:
    """Create a Google Calendar event safely and idempotently."""
    clean_guests = [g.strip() for g in (guests or []) if g.strip()]
    _validate_event_fields(start, end, timezone_name, clean_guests)

    rid = (request_id or "").strip() or uuid4().hex
    events = _events_col()

    # Idempotency check in MongoDB
    existing = await events.find_one({"userId": uid, "requestId": rid})
    if existing:
        status = existing.get("status")
        if status == "created":
            return {
                "eventId": existing.get("eventId", ""),
                "htmlLink": existing.get("htmlLink", ""),
                "created": True,
                "duplicate": True,
                "requestId": rid,
            }
        if status in ("pending", "review"):
            return {
                "created": False,
                "status": "review",
                "requestId": rid,
                "message": "Previous attempt has an uncertain outcome. Check your calendar before retrying with a new request.",
            }

    access_token = await _get_access_token(uid)
    now = datetime.now(timezone.utc)
    await events.update_one(
        {"userId": uid, "requestId": rid},
        {"$set": {
            "title": title, "start": start, "end": end,
            "timezone": timezone_name, "guests": clean_guests,
            "status": "pending", "updatedAt": now,
        }, "$setOnInsert": {"_id": uuid4().hex, "createdAt": now}},
        upsert=True,
    )

    event_body = {
        "summary": title,
        "description": description,
        "start": {"dateTime": start, "timeZone": timezone_name},
        "end": {"dateTime": end, "timeZone": timezone_name},
    }
    if clean_guests:
        event_body["attendees"] = [{"email": g} for g in clean_guests]

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{CALENDAR_API}/calendars/primary/events",
                headers={"Authorization": f"Bearer {access_token}"},
                params={"sendUpdates": "all"} if clean_guests else {},
                json=event_body,
            )
    except httpx.HTTPError as exc:
        await events.update_one(
            {"userId": uid, "requestId": rid},
            {"$set": {"status": "review", "updatedAt": datetime.now(timezone.utc)}},
        )
        raise HTTPException(502, "Calendar network error; check your calendar before retrying.") from exc

    if resp.status_code in (200, 201):
        data = resp.json()
        event_id = data.get("id", "")
        html_link = data.get("htmlLink", "")
        await events.update_one(
            {"userId": uid, "requestId": rid},
            {"$set": {
                "status": "created", "eventId": event_id, "htmlLink": html_link,
                "updatedAt": datetime.now(timezone.utc),
            }},
        )
        return {
            "eventId": event_id,
            "htmlLink": html_link,
            "created": True,
            "duplicate": False,
            "requestId": rid,
        }
    if resp.status_code == 429:
        await events.delete_one({"userId": uid, "requestId": rid, "status": "pending"})
        raise HTTPException(429, "Calendar rate limit. Wait and retry.")
    if 400 <= resp.status_code < 500:
        await events.delete_one({"userId": uid, "requestId": rid, "status": "pending"})
        raise HTTPException(resp.status_code, f"Calendar rejected request (HTTP {resp.status_code}).")

    await events.update_one(
        {"userId": uid, "requestId": rid},
        {"$set": {"status": "review", "updatedAt": datetime.now(timezone.utc)}},
    )
    raise HTTPException(502, f"Calendar event outcome uncertain (HTTP {resp.status_code}).")
