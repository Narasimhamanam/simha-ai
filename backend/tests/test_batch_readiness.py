"""Two-opening regression for résumé replacement and delivery preflight."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

from test_agent_mode import FakeCollection
from test_agent_release_flow import api  # noqa: F401


def test_legacy_resume_replacement_unblocks_two_draft_preview_but_not_paused_delivery(api, monkeypatch):
    client, db, _ = api
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_ENABLED", "false")
    sender = AsyncMock(side_effect=AssertionError("Preview and paused approvals never send"))
    monkeypatch.setattr("services.gmail_oauth.send_email", sender)
    monkeypatch.setattr("services.draft_generator.generate_outreach_draft",
                        Mock(return_value={"subject": "Application", "body": "My résumé is attached."}))
    db.agent_campaigns.docs.append({"_id": "campaign", "userId": "qa-user", "role": "Software Developer",
                                     "locations": ["Pune"], "goal": "Job"})
    db.gmail_oauth.docs.append({"_id": "tokens:qa-user", "email": "sender@example.test"})
    db.agent_resumes.docs.append({"_id": "legacy", "userId": "qa-user", "fileName": "old.pdf"})
    rows = [
        {"name": f"Employer {i}", "title": "Software Developer", "location": "Pune",
         "url": f"https://example{i}.test/jobs/1", "outreach_channel": "direct_email",
         "contacts": [{"email": f"talent@example{i}.test", "source": f"https://example{i}.test/jobs/1"}]}
        for i in range(2)
    ]
    monkeypatch.setattr("services.company_discovery.search_companies", AsyncMock(return_value={"companies": rows}))
    base = "/api/agent/campaigns/campaign"
    for row in rows:
        blocked = client.post(base + "/discovery-drafts", json={"url": row["url"], "listingTitle": row["title"]})
        assert blocked.status_code == 422
        assert "attachment" in blocked.json()["detail"]
    uploaded = client.post("/api/agent/resume", files={
        "file": ("replacement.txt", b"Software developer with Python, React, and data engineering skills.", "text/plain")
    })
    assert uploaded.status_code == 200, uploaded.text
    version = uploaded.json()["attachmentVersion"]
    drafts = []
    for row in rows:
        fresh = client.post(base + "/discovery-drafts", json={"url": row["url"], "listingTitle": row["title"]})
        assert fresh.status_code == 201, fresh.text
        draft = fresh.json()
        drafts.append({"id": draft["_id"], "revision": draft["revision"]})
    result = client.post(base + "/batches/preview", json={
        "drafts": drafts, "resumeVersion": version, "senderEmail": "sender@example.test"})
    assert result.status_code == 201, result.text
    preview = result.json()
    assert len(preview["items"]) == 2 and preview["deferredCount"] == 0
    assert preview["deliveryAvailable"] is False
    assert "paused" in preview["deliveryReason"]
    home = client.get("/api/agent/home").json()
    assert home["capabilities"]["outreachDelivery"] is False
    assert home["batchCapacity"] == preview["capacity"]
    status = client.get(f"/api/agent/batches/{preview['id']}").json()
    assert status["deliveryAvailable"] is False
    attempted = client.post(f"/api/agent/batches/{preview['id']}/approve",
                            json={"previewHash": preview["previewHash"]})
    assert attempted.status_code == 503 and "paused" in attempted.json()["detail"]
    sender.assert_not_called()
    assert db.agent_send_queue.docs == []
    # Configuration alone does not allow approvals, including a cold start.
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_ENABLED", "true")
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_MODE", "inprocess")
    monkeypatch.setattr("routes.agent_batches.inprocess_worker_ready", lambda: False)
    worker_not_ready = client.get(f"/api/agent/batches/{preview['id']}")
    assert worker_not_ready.headers["Cache-Control"] == "private, no-store"
    assert worker_not_ready.json()["deliveryAvailable"] is False
    assert client.get("/api/agent/home").json()["capabilities"]["outreachDelivery"] is False
    attempted = client.post(f"/api/agent/batches/{preview['id']}/approve",
                            json={"previewHash": preview["previewHash"]})
    assert attempted.status_code == 503 and "recent check" in attempted.json()["detail"]
    sender.assert_not_called()
    # Simulate a successful worker check without sending.
    monkeypatch.setattr("routes.agent_batches.inprocess_worker_ready", lambda: True)
    approved = client.post(f"/api/agent/batches/{preview['id']}/approve",
                           json={"previewHash": preview["previewHash"]})
    assert approved.status_code == 202 and approved.json()["status"] == "approved"
    assert len(approved.json()["items"]) == 2
    sender.assert_not_called()
    assert db.agent_send_queue.docs == []


def test_standalone_worker_needs_recent_heartbeat(api, monkeypatch):
    client, db, _ = api
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_ENABLED", "true")
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_MODE", "standalone")
    db.agent_outreach_runtime = FakeCollection()
    assert client.get("/api/agent/home").json()["capabilities"]["outreachDelivery"] is False
    now = datetime.now(timezone.utc)
    db.agent_outreach_runtime.docs.append({"_id": "standalone", "seenAt": now - timedelta(minutes=8)})
    assert client.get("/api/agent/home").json()["capabilities"]["outreachDelivery"] is False
    db.agent_outreach_runtime.docs[0]["seenAt"] = now
    home = client.get("/api/agent/home").json()
    assert home["capabilities"]["outreachDelivery"] is True
    assert home["outreachDeliveryReason"] == ""
    assert home["batchCapacity"]["hourlyLimit"] >= home["batchCapacity"]["hourlyRemaining"]
