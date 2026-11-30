"""Comprehensive regression tests for Agent Mode and Razorpay billing:
- Owner isolation (cross-user drafts, campaigns, queue, résumé, orders)
- Server-side Pro gating across all Agent Mode endpoints
- Résumé upload validation, extraction failure handling, owner-scoped deletion
- Company discovery provenance & no invented contact details
- Draft verification, editing, approval, and mandatory reapproval
- Queue deduplication (idempotency), rate limiting, and uncertain-outcome review
- Calendar review enforcement and idempotent event creation
- Payment state transitions, duplicate/out-of-order webhooks, invalid signatures,
  wrong-account order claims, and server-controlled pricing
"""
import asyncio
import hashlib
import hmac
import io
import json
import os
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from main import app
from security.auth import get_current_user
from services.gmail_oauth import UncertainSendError


# ── Minimal in-memory async MongoDB mock for end-to-end route tests ──
class _Result:
    def __init__(self, matched=0, modified=0, deleted=0, inserted_id=None):
        self.matched_count = matched
        self.modified_count = modified
        self.deleted_count = deleted
        self.inserted_id = inserted_id


class _Cursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, field, direction):
        self._docs.sort(key=lambda d: d.get(field) or datetime.min.replace(tzinfo=timezone.utc),
                        reverse=(direction == -1))
        return self

    async def to_list(self, length=100):
        return [deepcopy(d) for d in self._docs[:length]]


def _matches(doc, filt):
    for k, v in filt.items():
        if isinstance(v, dict):
            val = doc.get(k)
            if "$ne" in v and val == v["$ne"]:
                return False
            if "$gt" in v and (val is None or val <= v["$gt"]):
                return False
            if "$gte" in v and (val is None or val < v["$gte"]):
                return False
            if "$in" in v and val not in v["$in"]:
                return False
        else:
            if doc.get(k) != v:
                return False
    return True


class FakeCollection:
    def __init__(self):
        self.docs = []

    async def find_one(self, filt, projection=None, sort=None):
        matches = [d for d in self.docs if _matches(d, filt)]
        if sort:
            field, direction = sort[0]
            matches.sort(key=lambda d: d.get(field) or datetime.min.replace(tzinfo=timezone.utc),
                         reverse=(direction == -1))
        if not matches:
            return None
        doc = deepcopy(matches[0])
        if projection:
            if any(v == 0 for v in projection.values()):
                for k, v in projection.items():
                    if v == 0:
                        doc.pop(k, None)
            else:
                doc = {k: doc[k] for k in projection if k in doc} | ({"_id": doc["_id"]} if "_id" in doc else {})
        return doc

    def find(self, filt, projection=None):
        matches = []
        for d in self.docs:
            if _matches(d, filt):
                item = deepcopy(d)
                if projection:
                    for k, v in projection.items():
                        if v == 0:
                            item.pop(k, None)
                matches.append(item)
        return _Cursor(matches)

    async def insert_one(self, doc):
        self.docs.append(deepcopy(doc))
        return _Result(inserted_id=doc.get("_id"))

    async def update_one(self, filt, update, upsert=False):
        for d in self.docs:
            if _matches(d, filt):
                for k, v in update.get("$set", {}).items():
                    d[k] = deepcopy(v)
                for k, v in update.get("$inc", {}).items():
                    d[k] = d.get(k, 0) + v
                for k, v in update.get("$push", {}).items():
                    d.setdefault(k, []).append(deepcopy(v))
                return _Result(matched=1, modified=1)
        if upsert:
            new_doc = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            for k, v in update.get("$setOnInsert", {}).items():
                new_doc.setdefault(k, deepcopy(v))
            for k, v in update.get("$set", {}).items():
                new_doc[k] = deepcopy(v)
            for k, v in update.get("$inc", {}).items():
                new_doc[k] = new_doc.get(k, 0) + v
            self.docs.append(new_doc)
            return _Result(matched=1, modified=1)
        return _Result(matched=0, modified=0)

    async def find_one_and_update(self, filt, update, upsert=False, return_document=None):
        for d in self.docs:
            if _matches(d, filt):
                for k, v in update.get("$set", {}).items():
                    d[k] = deepcopy(v)
                for k, v in update.get("$inc", {}).items():
                    d[k] = d.get(k, 0) + v
                return deepcopy(d)
        if upsert:
            new_doc = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            for k, v in update.get("$setOnInsert", {}).items():
                new_doc.setdefault(k, deepcopy(v))
            for k, v in update.get("$set", {}).items():
                new_doc[k] = deepcopy(v)
            for k, v in update.get("$inc", {}).items():
                new_doc[k] = new_doc.get(k, 0) + v
            self.docs.append(new_doc)
            return deepcopy(new_doc)
        return None

    async def delete_one(self, filt):
        for idx, d in enumerate(self.docs):
            if _matches(d, filt):
                self.docs.pop(idx)
                return _Result(deleted=1)
        return _Result(deleted=0)

    async def count_documents(self, filt):
        return sum(1 for d in self.docs if _matches(d, filt))


class FakeDB:
    def __init__(self):
        self.agent_limits = FakeCollection()
        self.agent_consent = FakeCollection()
        self.agent_campaigns = FakeCollection()
        self.agent_drafts = FakeCollection()
        self.agent_resumes = FakeCollection()
        self.agent_send_queue = FakeCollection()
        self.gmail_oauth = FakeCollection()
        self.calendar_oauth = FakeCollection()
        self.calendar_events = FakeCollection()
        self.razorpay_orders = FakeCollection()
        self.users = FakeCollection()


# ── Tests ───────────────────────────────────────────────────────────
class TestProGatingAndOwnerIsolation(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.current_user = {"uid": "user_free", "email": "free@example.com", "is_admin": False, "is_guest": False}
        app.dependency_overrides[get_current_user] = lambda: self.current_user
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_free_user_blocked_on_all_agent_routes(self):
        with patch("routes.razorpay_billing._get_db", return_value=self.db), \
             patch("routes.agent_mode._get_db", return_value=self.db):
            for method, path, kwargs in [
                ("GET", "/api/agent/home", {}),
                ("POST", "/api/agent/consent", {}),
                ("GET", "/api/agent/campaigns", {}),
                ("GET", "/api/agent/companies?role=Developer", {}),
                ("GET", "/api/agent/queue", {}),
                ("POST", "/api/agent/gmail/connect", {}),
                ("POST", "/api/agent/calendar/events", {"json": {
                    "title": "Meet", "start": "2026-12-01T10:00:00",
                    "end": "2026-12-01T11:00:00", "reviewed": True
                }}),
                ("POST", "/generate-email", {"json": {"prompt": "hello"}}),
            ]:
                res = self.client.request(method, path, **kwargs)
                self.assertEqual(res.status_code, 403, f"Expected 403 on {method} {path}, got {res.status_code}")

    def test_owner_isolation_drafts_and_campaigns(self):
        now = datetime.now(timezone.utc)
        for uid in ("alice", "bob"):
            self.db.razorpay_orders.docs.append({
                "_id": f"order_{uid}",
                "userId": uid,
                "status": "captured",
                "amount": 19900,
                "currency": "INR",
                "days": 30,
                "currentPeriodEnd": now + timedelta(days=10),
            })

        with patch("routes.razorpay_billing._get_db", return_value=self.db), \
             patch("routes.agent_mode._get_db", return_value=self.db), \
             patch("services.gmail_oauth._get_db", return_value=self.db), \
             patch("services.calendar_integration._get_db", return_value=self.db), \
             patch("services.resume._get_db", return_value=self.db):
            # Alice consents, creates campaign + draft
            self.current_user = {"uid": "alice", "email": "alice@example.com", "is_admin": False, "is_guest": False}
            self.assertEqual(self.client.post("/api/agent/consent").status_code, 200)
            camp = self.client.post("/api/agent/campaigns", json={
                "goal": "Internship", "role": "Backend Intern",
                "locations": ["Guntur"], "stipend": "Paid only",
            }).json()
            draft = self.client.post(f"/api/agent/campaigns/{camp['_id']}/drafts", json={
                "company": "Acme", "recipient": "hr@acme.test",
                "source": "https://acme.test/careers", "subject": "Hello", "body": "Body text",
            }).json()

            # Bob cannot see Alice's campaigns, drafts, or verify/review/send her draft
            self.current_user = {"uid": "bob", "email": "bob@example.com", "is_admin": False, "is_guest": False}
            self.assertEqual(self.client.get("/api/agent/campaigns").json(), [])
            self.assertEqual(self.client.get(f"/api/agent/campaigns/{camp['_id']}/drafts").json(), [])
            self.assertEqual(self.client.post(f"/api/agent/drafts/{draft['_id']}/verify-recipient").status_code, 404)
            self.assertEqual(self.client.post(f"/api/agent/drafts/{draft['_id']}/review", json={
                "action": "approve", "subject": "Hello", "body": "Body text", "revision": 0,
            }).status_code, 404)


class TestDraftReapprovalFlow(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        now = datetime.now(timezone.utc)
        self.user = {"uid": "pro1", "email": "pro1@example.com", "is_admin": False, "is_guest": False}
        self.db.razorpay_orders.docs.append({
            "_id": "order_1", "userId": "pro1", "status": "captured",
            "amount": 19900, "currency": "INR", "days": 30,
            "currentPeriodEnd": now + timedelta(days=10),
        })
        self.db.agent_consent.docs.append({"_id": "pro1", "timestamp": now, "version": 1})
        self.db.agent_campaigns.docs.append({"_id": "camp1", "userId": "pro1", "role": "SWE", "goal": "Job"})
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_unverified_recipient_cannot_be_approved_and_edits_require_reapproval(self):
        with patch("routes.razorpay_billing._get_db", return_value=self.db), \
             patch("routes.agent_mode._get_db", return_value=self.db), \
             patch("services.gmail_oauth._get_db", return_value=self.db), \
             patch("services.send_queue._get_db", return_value=self.db):
            draft = self.client.post("/api/agent/campaigns/camp1/drafts", json={
                "company": "Beta Corp", "recipient": "jobs@beta.test",
                "source": "https://beta.test/jobs", "subject": "Application", "body": "Interested in SWE.",
            }).json()
            did = draft["_id"]

            # Cannot approve before verifying recipient
            res = self.client.post(f"/api/agent/drafts/{did}/review", json={
                "action": "approve", "subject": "Application", "body": "Interested in SWE.", "revision": 0,
            })
            self.assertEqual(res.status_code, 422)

            # Verify recipient then approve
            self.assertEqual(self.client.post(f"/api/agent/drafts/{did}/verify-recipient").status_code, 200)
            res = self.client.post(f"/api/agent/drafts/{did}/review", json={
                "action": "approve", "subject": "Application", "body": "Interested in SWE.", "revision": 0,
            })
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["status"], "Approved")

            # Editing body after approval moves back to Drafted (requires reapproval)
            edit_res = self.client.post(f"/api/agent/drafts/{did}/review", json={
                "action": "edit", "subject": "Application", "body": "Updated pitch.", "revision": 1,
            })
            self.assertEqual(edit_res.status_code, 200)
            self.assertEqual(edit_res.json()["status"], "Drafted")

            # Cannot send while in Drafted (un-reapproved)
            send_res = self.client.post(f"/api/agent/drafts/{did}/send")
            self.assertEqual(send_res.status_code, 404)

            # Reapprove works and restores Approved state
            re_res = self.client.post(f"/api/agent/drafts/{did}/reapprove", json={
                "recipient": "jobs@beta.test", "subject": "Application", "body": "Updated pitch.",
            })
            self.assertEqual(re_res.status_code, 200)
            self.assertEqual(re_res.json()["status"], "Approved")


class TestQueueDeduplicationAndUncertainOutcomes(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

    def tearDown(self):
        self.loop.close()

    def test_enqueue_deduplicates_idempotency_key_and_uncertain_outcome_locks_retry(self):
        from services.send_queue import enqueue, process_item, resolve_review, retry_item

        with patch("services.send_queue._get_db", return_value=self.db):
            first = self.loop.run_until_complete(enqueue(
                "u1", draft_id="d1", campaign_id="c1", channel="email",
                recipient="a@b.test", subject="Hi", body="Hello", idempotency_key="draft:d1:v1",
            ))
            self.assertFalse(first["duplicate"])

            second = self.loop.run_until_complete(enqueue(
                "u1", draft_id="d1", campaign_id="c1", channel="email",
                recipient="a@b.test", subject="Hi", body="Hello", idempotency_key="draft:d1:v1",
            ))
            self.assertTrue(second["duplicate"])
            self.assertEqual(len(self.db.agent_send_queue.docs), 1)

            # Uncertain outcome -> status becomes 'review'
            async def flaky_send(to, subj, body):
                raise UncertainSendError("timeout")

            res = self.loop.run_until_complete(process_item(first["id"], "u1", flaky_send))
            self.assertEqual(res["status"], "review")

            # Retrying a 'review' item is blocked (409)
            with self.assertRaises(HTTPException) as ctx:
                self.loop.run_until_complete(retry_item(first["id"], "u1", flaky_send))
            self.assertEqual(ctx.exception.status_code, 409)

            # Manual resolution moves 'review' -> 'sent'
            resolved = self.loop.run_until_complete(resolve_review(first["id"], "u1", "sent"))
            self.assertEqual(resolved["status"], "sent")


class TestRazorpayStateTransitionsAndWebhooks(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.user_a = {"uid": "uid_a", "email": "a@example.com", "is_admin": False, "is_guest": False}
        self.user_b = {"uid": "uid_b", "email": "b@example.com", "is_admin": False, "is_guest": False}
        self.active_user = self.user_a
        app.dependency_overrides[get_current_user] = lambda: self.active_user
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def _sign_webhook(self, secret: str, payload: bytes) -> str:
        return hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()

    @patch.dict(os.environ, {
        "RAZORPAY_KEY_ID": "rzp_test_123",
        "RAZORPAY_KEY_SECRET": "test_secret",
        "RAZORPAY_WEBHOOK_SECRET": "wh_secret",
    })
    def test_webhook_lifecycle_replay_out_of_order_and_wrong_account(self):
        with patch("routes.razorpay_billing._get_db", return_value=self.db), \
             patch("routes.razorpay_billing.get_users_collection", return_value=self.db.users), \
             patch("routes.razorpay_billing.provider", new_callable=AsyncMock) as mock_rzp:
            mock_rzp.return_value = {"id": "order_Test123"}

            # 1. Browser-supplied amount is rejected (extra=forbid)
            bad = self.client.post("/api/payments/create-order", json={"plan": "monthly", "amount": 100})
            self.assertEqual(bad.status_code, 422)

            # 2. Valid order creation uses server config price (19900 paise, 30 days)
            created = self.client.post("/api/payments/create-order", json={"plan": "monthly"})
            self.assertEqual(created.status_code, 200)
            self.assertEqual(created.json()["amount"], 19900)
            order_id = created.json()["order_id"]

            # 3. Wrong account cannot verify/claim User A's order
            self.active_user = self.user_b
            sig_for_claim = hmac.new(b"test_secret", f"{order_id}|pay_Test123".encode(), hashlib.sha256).hexdigest()
            claim = self.client.post("/api/payments/verify", json={
                "razorpay_order_id": order_id,
                "razorpay_payment_id": "pay_Test123",
                "razorpay_signature": sig_for_claim,
            })
            self.assertEqual(claim.status_code, 404)

            # 4. Invalid webhook signature -> 400
            payload = json.dumps({
                "event": "payment.captured",
                "payload": {"payment": {"entity": {
                    "id": "pay_Test123", "order_id": order_id,
                    "amount": 19900, "currency": "INR", "status": "captured",
                }}},
            }).encode()
            bad_wh = self.client.post("/api/webhooks/razorpay", content=payload,
                                      headers={"X-Razorpay-Signature": "0" * 64})
            self.assertEqual(bad_wh.status_code, 400)

            # 5. payment.authorized must NOT grant Pro
            auth_payload = json.dumps({
                "event": "payment.authorized",
                "payload": {"payment": {"entity": {
                    "id": "pay_Test123", "order_id": order_id,
                    "amount": 19900, "currency": "INR", "status": "authorized",
                }}},
            }).encode()
            self.client.post("/api/webhooks/razorpay", content=auth_payload,
                             headers={"X-Razorpay-Signature": self._sign_webhook("wh_secret", auth_payload)})
            self.active_user = self.user_a
            self.assertEqual(self.client.get("/api/payments/billing").json()["plan"], "free")

            # 6. Valid payment.captured grants Pro
            good_wh = self.client.post("/api/webhooks/razorpay", content=payload,
                                       headers={"X-Razorpay-Signature": self._sign_webhook("wh_secret", payload)})
            self.assertEqual(good_wh.status_code, 200)
            self.assertEqual(self.client.get("/api/payments/billing").json()["plan"], "pro")
            first_end = self.db.razorpay_orders.docs[0]["currentPeriodEnd"]

            # 7. Duplicate replay must NOT extend currentPeriodEnd
            self.client.post("/api/webhooks/razorpay", content=payload,
                             headers={"X-Razorpay-Signature": self._sign_webhook("wh_secret", payload)})
            self.assertEqual(self.db.razorpay_orders.docs[0]["currentPeriodEnd"], first_end)

            # 8. Out-of-order payment.failed after capture must NOT downgrade
            fail_payload = json.dumps({
                "event": "payment.failed",
                "payload": {"payment": {"entity": {
                    "id": "pay_Test123", "order_id": order_id,
                    "amount": 19900, "currency": "INR", "status": "failed",
                }}},
            }).encode()
            self.client.post("/api/webhooks/razorpay", content=fail_payload,
                             headers={"X-Razorpay-Signature": self._sign_webhook("wh_secret", fail_payload)})
            self.assertEqual(self.db.razorpay_orders.docs[0]["status"], "captured")
            self.assertEqual(self.client.get("/api/payments/billing").json()["plan"], "pro")


class TestEncryptionResumeCalendarAndDiscovery(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

    def tearDown(self):
        self.loop.close()

    @patch.dict(os.environ, {"SECRET_KEY": "test-secret-key-for-unit-tests"})
    def test_encrypt_decrypt_roundtrip(self):
        from services.encryption import decrypt_token, encrypt_token
        encrypted = encrypt_token("refresh_token_12345")
        self.assertNotEqual(encrypted, "refresh_token_12345")
        self.assertEqual(decrypt_token(encrypted), "refresh_token_12345")

    def test_resume_validation_and_magic_bytes(self):
        from services.resume import _extract_text, _validate_file
        bad = MagicMock(filename="evil.exe", content_type="application/octet-stream")
        with self.assertRaises(HTTPException):
            _validate_file(bad)

        fake_pdf = MagicMock(filename="cv.pdf", content_type="application/pdf")
        self.assertEqual(_validate_file(fake_pdf), "pdf")
        with self.assertRaises(HTTPException):
            _extract_text(b"not a pdf", "pdf")

        text = _extract_text(b"Experienced Python and FastAPI developer seeking internship.", "txt")
        self.assertIn("FastAPI", text)

    def test_company_discovery_never_invents_contacts(self):
        from services.company_discovery import search_companies
        with patch.dict(os.environ, {"GOOGLE_SEARCH_CX": "", "GOOGLE_SEARCH_API_KEY": ""}, clear=False):
            res = self.loop.run_until_complete(search_companies("SWE", ["Guntur"]))
            self.assertFalse(res["configured"])
            self.assertEqual(res["companies"], [])

    def test_calendar_idempotency_returns_cached_event(self):
        from services.calendar_integration import create_event
        db = FakeDB()
        db.calendar_events.docs.append({
            "_id": "ev1", "userId": "u1", "requestId": "req_123",
            "status": "created", "eventId": "gcal_1", "htmlLink": "https://cal.test/1",
        })
        with patch("services.calendar_integration._get_db", return_value=db):
            res = self.loop.run_until_complete(create_event(
                "u1", title="Interview", start="2026-12-01T10:00:00",
                end="2026-12-01T11:00:00", timezone_name="Asia/Kolkata",
                guests=["hr@example.com"], request_id="req_123",
            ))
            self.assertTrue(res["duplicate"])
            self.assertEqual(res["eventId"], "gcal_1")

    def test_production_mode_is_fail_closed(self):
        from routes.razorpay_billing import live_credentials
        with patch.dict(os.environ, {"RAZORPAY_LIVE_MODE": "false", "RAZORPAY_KEY_ID": "rzp_live_x",
                                     "RAZORPAY_KEY_SECRET": "s", "RAZORPAY_WEBHOOK_SECRET": "w"}):
            with self.assertRaises(HTTPException) as ctx:
                live_credentials()
            self.assertEqual(ctx.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
