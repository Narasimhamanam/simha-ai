"""Unified OAuth: no request here leaves the test process."""
import asyncio
import base64
import hashlib
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import HTTPException

from services import calendar_integration, gmail_oauth, google_oauth as oauth
from services.encryption import encrypt_token


def _get(doc, key):
    for part in key.split("."):
        if not isinstance(doc, dict):
            return None
        doc = doc.get(part)
    return doc


def _accept(doc, query):
    for key, arg in query.items():
        value = _get(doc, key)
        if isinstance(arg, dict) and "$gt" in arg:
            if value is None or value <= arg["$gt"]:
                return False
        elif value != arg:
            return False
    return True


def _assign(doc, key, value):
    target = doc
    parts = key.split(".")
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = deepcopy(value)


class Store:
    def __init__(self):
        self.rows = {}

    async def find_one(self, query, projection=None):
        return next((deepcopy(row) for row in self.rows.values() if _accept(row, query)), None)

    async def update_one(self, query, update, upsert=False):
        prior = await self.find_one(query)
        if prior is None and not upsert:
            return SimpleNamespace(matched_count=0)
        doc = self.rows.setdefault(query["_id"], {"_id": query["_id"]})
        for key, value in update.get("$set", {}).items():
            _assign(doc, key, value)
        for key in update.get("$unset", {}):
            doc.pop(key, None)
        return SimpleNamespace(matched_count=1)

    async def find_one_and_update(self, query, update, return_document=None):
        result = await self.update_one(query, update)
        return deepcopy(self.rows[query["_id"]]) if result.matched_count else None

    async def find_one_and_delete(self, query):
        doc = await self.find_one(query)
        if doc:
            del self.rows[doc["_id"]]
        return doc

    async def delete_one(self, query):
        result = await self.find_one_and_delete(query)
        return SimpleNamespace(deleted_count=int(result is not None))


@pytest.fixture
def store(monkeypatch):
    data = SimpleNamespace(google_oauth=Store(), gmail_oauth=Store(), calendar_oauth=Store())
    for module in (oauth, gmail_oauth, calendar_integration):
        monkeypatch.setattr(module, "_get_db", lambda: data)
    monkeypatch.setenv("SECRET_KEY", "fixture-google-encryption")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "fixture-app")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "fixture-secret")
    monkeypatch.delenv("GOOGLE_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.setenv("GMAIL_OAUTH_REDIRECT_URI", "https://simha.example/?oauth=gmail")
    return data


def test_exact_scopes_pkce_claim_owner_and_no_replay(store, monkeypatch):
    calls = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, endpoint, *, data):
            calls.append((endpoint, data))
            return httpx.Response(200, json={"access_token": "access", "refresh_token": "refresh", "expires_in": 3600,
                "scope": " ".join((*oauth.SCOPES.values(), "openid", "email", "profile", "unneeded-scope"))})

        async def get(self, endpoint, *, headers):
            assert endpoint == oauth._USERINFO
            assert headers["Authorization"] == "Bearer access"
            return httpx.Response(200, json={"email": "Owner@example.test", "sub": "subject1", "email_verified": True})

    async def run():
        monkeypatch.setattr(oauth.httpx, "AsyncClient", Client)
        url = (await oauth.create_auth_url("owner"))["authUrl"]
        query = parse_qs(urlsplit(url).query)
        assert query["scope"] == [" ".join(("openid", "email", "profile", *oauth.SCOPES.values()))]
        assert query["access_type"] == ["offline"] and query["include_granted_scopes"] == ["true"]
        assert query["redirect_uri"] == ["https://simha.example/?oauth=gmail"]
        assert query["code_challenge_method"] == ["S256"]
        state = query["state"][0]
        assert state.startswith("google-v2.") and "owner" not in state
        with pytest.raises(HTTPException) as forbidden:
            await oauth.exchange_code("different-user", "known-code", state)
        assert forbidden.value.status_code == 400 and not calls
        result = await oauth.exchange_code("owner", "known-code", state)
        assert result == {"connected": True, "gmailConnected": True, "calendarConnected": True,
                          "email": "owner@example.test", "legacy": False}
        digest = base64.urlsafe_b64encode(hashlib.sha256(calls[0][1]["code_verifier"].encode()).digest()).decode().rstrip("=")
        assert query["code_challenge"] == [digest]
        assert calls[0][1]["redirect_uri"] == query["redirect_uri"][0]
        stored = store.google_oauth.rows["owner"]
        assert set(stored) == {"_id", "credentials"}
        assert set(oauth._open("owner", stored["credentials"])["scopes"]) == set(oauth.SCOPES.values())
        with pytest.raises(HTTPException):
            oauth._open("different-user", stored["credentials"])
        with pytest.raises(HTTPException) as replay:
            await oauth.exchange_code("owner", "known-code", state)
        assert replay.value.status_code == 400 and len(calls) == 1
        assert "authUrl" not in await oauth.create_auth_url("owner")

    asyncio.run(run())


def test_expiry_and_incremental_scope_selection(store):
    async def run():
        one = parse_qs(urlsplit((await oauth.create_auth_url("owner", ["calendar"]))["authUrl"]).query)
        assert one["scope"] == [" ".join(("openid", "email", "profile", oauth.SCOPES["calendar"]))]
        store.google_oauth.rows["owner"]["pending"]["expiresAt"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        with pytest.raises(HTTPException) as expired:
            await oauth.exchange_code("owner", "known-code", one["state"][0])
        assert expired.value.status_code == 400

    asyncio.run(run())


def _fixture_grant(expires_at):
    return {"sub": "subject1", "email": "owner@example.test", "refreshToken": "original-refresh",
            "accessToken": "cached", "expiresAt": expires_at, "scopes": sorted(oauth.SCOPES.values())}


def test_refresh_cache_error_handling_and_legacy_sender_fence(store, monkeypatch):
    responses = iter([
        httpx.Response(503, json={"error": "temporarily_unavailable"}),
        httpx.Response(200, json={"access_token": "new-access", "expires_in": 3600}),
        httpx.Response(400, json={"error": "invalid_grant"}),
    ])
    calls = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, endpoint, *, data):
            calls.append((endpoint, data))
            return next(responses)

    async def run():
        monkeypatch.setattr(oauth.httpx, "AsyncClient", Client)
        grant = _fixture_grant(time.time() + 600)
        row = store.google_oauth.rows["owner"] = {"_id": "owner", "credentials": oauth._seal("owner", grant)}
        store.gmail_oauth.rows["tokens:owner"] = {"_id": "tokens:owner", "email": "other@example.test",
                                                   "refreshToken": encrypt_token("legacy-refresh")}
        assert await oauth.access_token("owner", "gmail", expected_sender="owner@example.test") == "cached"
        assert await calendar_integration._get_access_token("owner") == "cached"
        with pytest.raises(HTTPException) as wrong:
            await oauth.access_token("owner", "gmail", expected_sender="other@example.test")
        assert wrong.value.status_code == 409 and not calls
        row["credentials"] = oauth._seal("owner", {**grant, "expiresAt": 0})
        before = row["credentials"]
        with pytest.raises(HTTPException) as temporary:
            await oauth.access_token("owner", "calendar")
        assert temporary.value.status_code == 503 and row["credentials"] == before
        assert await oauth.access_token("owner", "calendar") == "new-access"
        assert await gmail_oauth._get_access_token("owner") == "new-access"
        row["credentials"] = oauth._seal("owner", {**grant, "expiresAt": 0})
        with pytest.raises(HTTPException) as revoked:
            await oauth.access_token("owner", "calendar")
        assert revoked.value.status_code == 403
        assert await gmail_oauth.get_connection_status("owner") == {"connected": False, "email": ""}
        assert not (await oauth.get_connection_status("owner"))["connected"]
        with pytest.raises(HTTPException):
            await gmail_oauth._get_access_token("owner")
        assert len(calls) == 3
        assert "refreshToken" not in oauth._open("owner", row["credentials"])

    asyncio.run(run())


def test_legacy_connection_migration_and_disconnect_are_owner_scoped(store, monkeypatch):
    revoked = set()

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, endpoint, *, data):
            assert endpoint == oauth._REVOKE
            revoked.add(data["token"])
            return httpx.Response(200)

    async def run():
        monkeypatch.setattr(oauth.httpx, "AsyncClient", Client)
        for uid in ("owner", "other"):
            store.gmail_oauth.rows[f"tokens:{uid}"] = {"_id": f"tokens:{uid}", "email": f"{uid}@example.test",
                                                         "refreshToken": encrypt_token(f"gmail-{uid}")}
        store.calendar_oauth.rows["tokens:owner"] = {"_id": "tokens:owner", "refreshToken": encrypt_token("cal-owner")}
        assert await oauth.get_connection_status("owner") == {
            "connected": True, "gmailConnected": True, "calendarConnected": True, "email": "owner@example.test", "legacy": True,
        }
        store.google_oauth.rows["owner"] = {
            "_id": "owner", "credentials": oauth._seal("owner", _fixture_grant(time.time() + 600)),
        }
        result = await oauth.disconnect("owner")
        assert result["revoked"] and not result["connected"]
        assert revoked == {"original-refresh", "gmail-owner", "cal-owner"}
        assert (await oauth.get_connection_status("other"))["gmailConnected"]

    asyncio.run(run())
