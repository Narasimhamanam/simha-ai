"""Representative Agent Mode HTTP journeys. Never contact a live provider."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from main import app
from security.auth import get_current_user
from test_agent_mode import FakeDB


@pytest.fixture
def api(monkeypatch):
    db = FakeDB()
    identity = {"uid": "qa-user", "email": "qa-user@example.test", "is_admin": False, "is_guest": False}
    for uid in ("qa-user", "second-user"):
        db.razorpay_orders.docs.append({
            "_id": uid, "userId": uid, "status": "captured", "amount": 19900,
            "currency": "INR", "days": 30,
            "currentPeriodEnd": datetime.now(timezone.utc) + timedelta(days=7),
        })
    monkeypatch.setenv("RAZORPAY_TEST_CHECKOUT_ENABLED", "true")
    monkeypatch.setenv("RAZORPAY_LIVE_MODE", "false")
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: identity)
    for module in (
        "routes.agent_mode", "routes.razorpay_billing", "services.resume",
        "services.gmail_oauth", "services.calendar_integration", "services.send_queue",
    ):
        monkeypatch.setattr(f"{module}._get_db", lambda: db)
    return TestClient(app), db, identity


def test_consent_resume_and_generated_draft_stay_in_review(api, monkeypatch):
    client, db, _ = api
    resume = b"Dev Example - Python, FastAPI, university search project."
    generator = Mock(return_value={"subject": "Software Developer opening", "body": "Hello, I built a FastAPI project."})
    sender = AsyncMock(side_effect=AssertionError("Unapproved email must never be sent"))
    monkeypatch.setattr("services.draft_generator.generate_outreach_draft", generator)
    monkeypatch.setattr("services.gmail_oauth.send_email", sender)

    campaign_data = {
        "goal": "Job", "role": "Software Developer", "locations": ["Guntur", "Vijayawada"],
        "stipend": "Any", "instructions": "Keep it concise.",
    }
    home = client.get("/api/agent/home").json()
    assert home["consented"] is False and home["resume"] is None
    assert client.post("/api/agent/campaigns", json=campaign_data).status_code == 409
    assert client.post("/api/agent/consent").json() == {"consented": True}
    created = client.post("/api/agent/campaigns", json=campaign_data)
    assert created.status_code == 201, created.text
    campaign = created.json()
    assert client.get("/api/agent/campaigns").json() == [campaign]
    campaign_path = f"/api/agent/campaigns/{campaign['_id']}"
    company = {
        "company": "Sample Labs", "companyUrl": "https://example.test/careers",
        "recipientName": "Hiring Team", "recipientEmail": "jobs@example.test",
    }
    assert client.post(f"{campaign_path}/generate-draft", json=company).status_code == 422
    generator.assert_not_called()

    uploaded = client.post("/api/agent/resume", files={"file": ("sample.txt", resume, "text/plain")})
    assert uploaded.status_code == 200, uploaded.text
    metadata = client.get("/api/agent/resume").json()
    assert metadata == uploaded.json()
    assert metadata["extractedLength"] == len(resume)
    assert resume.decode() not in uploaded.text and "extractedText" not in metadata
    home = client.get("/api/agent/home").json()
    assert home["consented"] is True and home["resume"] == metadata

    generated = client.post(f"{campaign_path}/generate-draft", json=company)
    assert generated.status_code == 200, generated.text
    generator.assert_called_once_with(
        resume_text=resume.decode(), company_name="Sample Labs", company_url=company["companyUrl"],
        role=campaign["role"], goal=campaign["goal"], recipient_name="Hiring Team",
        recipient_email=company["recipientEmail"], instructions=campaign["instructions"],
    )
    assert client.get(f"{campaign_path}/drafts").json() == []
    saved = client.post(f"{campaign_path}/drafts", json={
        "company": company["company"], "source": company["companyUrl"],
        "recipient": company["recipientEmail"], **generated.json(),
    })
    assert saved.status_code == 201, saved.text
    draft = saved.json()
    assert draft["status"] == "Drafted"
    assert draft["recipientVerified"] is False and draft["approvedRecipient"] is None
    assert client.get(f"{campaign_path}/drafts").json() == [draft]
    assert client.post(f"/api/agent/drafts/{draft['_id']}/send").status_code == 404
    assert db.agent_send_queue.docs == []
    sender.assert_not_awaited()
    assert client.delete("/api/agent/resume").json() == {"deleted": True}
    assert client.get("/api/agent/resume").status_code == 404
    assert client.post(f"{campaign_path}/generate-draft", json=company).status_code == 422
    generator.assert_called_once()


def test_calendar_requires_review_before_calling_provider(api, monkeypatch):
    client, _, _ = api
    create_event = AsyncMock(return_value={"eventId": "fake-event"})
    monkeypatch.setattr("services.calendar_integration.create_event", create_event)
    details = {
        "title": "Mock interview", "start": "2027-01-04T10:00:00+05:30",
        "end": "2027-01-04T10:30:00+05:30", "timezone": "Asia/Kolkata",
        "guests": ["guest@example.test"], "description": "Interview practice",
        "requestId": "qa-request-1",
    }
    assert client.post("/api/agent/calendar/events", json=details).status_code == 422
    create_event.assert_not_awaited()
    created = client.post("/api/agent/calendar/events", json={**details, "reviewed": True})
    assert created.status_code == 200 and created.json() == {"eventId": "fake-event"}
    create_event.assert_awaited_once_with(
        "qa-user", title=details["title"], start=details["start"], end=details["end"],
        timezone_name=details["timezone"], guests=details["guests"],
        description=details["description"], request_id=details["requestId"],
    )


def test_template_and_suppression_lists_and_deletion_are_owner_scoped(api):
    client, _, identity = api
    templates, suppressions = "/api/agent/templates", "/api/agent/suppressions"
    template_data = {"name": "Quick intro", "subject": "Hello {{company}}", "body": "Sample text"}
    created = client.post(templates, json=template_data)
    assert created.status_code == 201, created.text
    template = created.json()
    template_path = f"{templates}/{template['_id']}"
    assert client.post(suppressions, json={"email": "Blocked@Example.Test"}).status_code == 201
    assert client.post(suppressions, json={
        "email": "blocked@example.test", "reason": "Do not contact",
    }).status_code == 201
    suppression_path = f"{suppressions}/blocked@example.test"

    identity["uid"] = "second-user"
    assert client.get(templates).json() == []
    assert client.get(suppressions).json() == []
    assert client.delete(template_path).status_code == 404
    assert client.delete(suppression_path).status_code == 404

    identity["uid"] = "qa-user"
    assert client.get(templates).json() == [template]
    rows = client.get(suppressions).json()
    assert len(rows) == 1
    assert (rows[0]["email"], rows[0]["reason"]) == ("blocked@example.test", "Do not contact")
    assert client.delete(template_path).json() == {"deleted": True}
    assert client.delete(suppression_path).json() == {"deleted": True}
    assert client.get(templates).json() == []
    assert client.get(suppressions).json() == []


def test_reviewed_discovery_batch_binds_sender_attachment_and_revision(api, monkeypatch):
    from email import policy
    from email.parser import BytesParser
    import base64
    from services.gmail_oauth import encode_email

    client, db, identity = api
    monkeypatch.setenv("SECRET_KEY", "test-only-attachment-key")
    raw = b"Sample applicant: Python, React and a university scheduling project."
    client.post("/api/agent/consent")
    campaign = client.post("/api/agent/campaigns", json={
        "goal": "Job", "role": "Software Developer", "locations": ["Guntur", "Pune"], "stipend": "Any",
    }).json()
    base = f"/api/agent/campaigns/{campaign['_id']}"
    db.gmail_oauth.docs.append({"_id": "tokens:qa-user", "email": "sender@example.test", "refreshToken": "mock"})
    resume = client.post("/api/agent/resume", files={"file": ("resume.txt", raw, "text/plain")}).json()
    assert resume["attachmentVersion"]
    assert "encryptedAttachment" not in resume
    assert db.agent_resumes.docs[0]["encryptedAttachment"] != raw
    listings = [
        dict(name="Example Software", url="https://example.test/first", title="Software Developer", contacts=[
            {"email": "careers@example.test", "source": "https://example.test/careers"}]),
        dict(name="Other Tech", url="https://example.test/second", title="Software Engineer", contacts=[
            {"email": "hiring@example.test", "source": "https://example.test/hiring"}]),
        dict(name="Form Only", url="https://example.test/third", title="Software Engineer", contacts=[]),
    ]
    discovery = AsyncMock(return_value={"companies": listings})
    monkeypatch.setattr("services.company_discovery.search_companies", discovery)
    monkeypatch.setattr("services.draft_generator.generate_outreach_draft", Mock(return_value={
        "subject": "For the engineering team", "body": "Hello, here is my interest in your listed role.",
    }))
    sender = AsyncMock(return_value={"messageId": "QA_ONLY"})
    monkeypatch.setattr("services.gmail_oauth.send_email", sender)

    assert client.post(f"{base}/discovery-drafts", json={"url": "https://unrelated.test"}).status_code == 409
    assert client.post(f"{base}/discovery-drafts", json={"url": listings[2]["url"]}).status_code == 422
    assert client.post(f"{base}/discovery-drafts", json={"url": listings[0]["url"], "recipient": "fake@example.test"}).status_code == 422
    drafts = [client.post(f"{base}/discovery-drafts", json={"url": item["url"]}).json() for item in listings[:2]]
    sender.assert_not_called()
    body = {"drafts": [{"id": item["_id"], "revision": item["revision"]} for item in drafts],
            "resumeVersion": resume["attachmentVersion"], "senderEmail": "sender@example.test"}
    assert client.post(f"{base}/send-batch", json={**body, "senderEmail": "wrong@example.test"}).status_code == 409
    assert client.post(f"{base}/send-batch", json={**body, "resumeVersion": "a" * 32}).status_code == 409
    assert client.post(f"{base}/send-batch", json={**body, "drafts": [dict(body["drafts"][0], revision=7)]}).status_code == 409
    identity["uid"] = "second-user"
    assert client.post(f"{base}/send-batch", json=body).status_code == 404
    identity["uid"] = "qa-user"
    discovery.return_value = {"companies": []}
    blocked = client.post(f"{base}/send-batch", json=body)
    assert blocked.status_code == 200 and [item["status"] for item in blocked.json()["results"]] == ["blocked", "blocked"]
    assert not db.agent_send_queue.docs
    sender.assert_not_called()
    discovery.return_value = {"companies": listings}
    response = client.post(f"{base}/send-batch", json=body)
    assert response.status_code == 200, response.text
    assert [item["status"] for item in response.json()["results"]] == ["sent", "sent"]
    assert client.post(f"{base}/send-batch", json=body).status_code == 409
    assert sender.await_count == 2
    for call, draft in zip(sender.await_args_list, drafts):
        uid, recipient, subject, content = call.args
        assert uid == "qa-user" and recipient == draft["recipient"]
        assert call.kwargs["expected_sender"] == "sender@example.test"
        encoded = encode_email(recipient, subject, content, call.kwargs["attachment"])
        parsed = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(encoded))
        part, = parsed.iter_attachments()
        assert part.get_payload(decode=True) == raw
        assert part.get_filename() == "resume.txt"


def test_invalid_google_refresh_only_disconnects_revoked_credentials():
    import asyncio
    import httpx
    from fastapi import HTTPException
    from services.gmail_oauth import handle_refresh_error

    db = FakeDB()
    uid = "qa"
    connection = {"_id": f"tokens:{uid}", "refreshToken": "encrypted"}
    db.gmail_oauth.docs.append(connection.copy())
    for status, error, expected in [(503, "unavailable", 503), (400, "invalid_grant", 403)]:
        response = httpx.Response(status, json={"error": error})
        with pytest.raises(HTTPException) as raised:
            asyncio.run(handle_refresh_error(response, db.gmail_oauth, uid, connection, "Gmail"))
        assert raised.value.status_code == expected
        assert bool(db.gmail_oauth.docs) is (expected != 403)


def test_batch_limit_validated_by_server(api, monkeypatch):
    from routes.agent_mode import BatchSendInput
    client, _, _ = api
    sender = AsyncMock(side_effect=AssertionError("Oversized batches must not reach Gmail."))
    monkeypatch.setattr("services.gmail_oauth.send_email", sender)
    body = {"drafts": [{"id": f"{i:032x}", "revision": 0} for i in range(20)],
            "resumeVersion": "a" * 32, "senderEmail": "sender@example.test"}
    assert len(BatchSendInput.model_validate(body).drafts) == 20
    too_many = {**body, "drafts": [*body["drafts"], {"id": "b" * 32, "revision": 0}]}
    assert client.post("/api/agent/campaigns/no-campaign/send-batch", json=too_many).status_code == 422
    sender.assert_not_called()
