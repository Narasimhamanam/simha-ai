"""Regression tests for revision-bound campaign mutation, archive and delivery."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from routes import agent_batches, agent_campaign_admin
from routes.agent_mode import BatchSendInput
from services.outreach_worker import process_outreach_batches
from test_agent_release_flow import api  # noqa: F401 (shared fixture)

CAMPAIGN = {"goal": "Job", "role": "Software Developer", "locations": ["Pune"], "stipend": "Any"}
DRAFT_ID = "1" * 32
RESUME_VERSION = "a" * 32
SENDER = "sender@example.test"


def setup_campaign(api, monkeypatch):
    client, db, _ = api
    monkeypatch.setattr(agent_campaign_admin, "_get_db", lambda: db)
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_ENABLED", "true")
    client.post("/api/agent/consent")
    response = client.post("/api/agent/campaigns", json=CAMPAIGN)
    assert response.status_code == 201, response.text
    cid = response.json()["_id"]
    path = f"/api/agent/campaigns/{cid}"
    return db, cid, path


def setup_batch_data(db, cid):
    db.gmail_oauth.docs.append({"_id": "tokens:qa-user", "email": SENDER, "encryptedRefreshToken": "test"})
    now = datetime.now(timezone.utc)
    db.agent_resumes.docs.append({
        "_id": "resume", "userId": "qa-user", "attachmentVersion": RESUME_VERSION,
        "fileName": "resume.pdf", "createdAt": now,
    })
    draft = {
        "_id": DRAFT_ID, "campaign": cid, "campaignRevision": 0, "userId": "qa-user",
        "revision": 0, "publishedApplication": True, "recipientVerified": True,
        "recipient": "jobs@example.test", "company": "Example Company", "subject": "Application",
        "body": "Approved text", "status": "Drafted", "resumeVersion": RESUME_VERSION, "createdAt": now,
        "listingUrl": "https://example.test/jobs/1", "listingTitle": "Software Developer", "outreachKey": "company-one",
    }
    db.agent_drafts.docs.append(draft)
    return {"drafts": [{"id": DRAFT_ID, "revision": 0}], "resumeVersion": RESUME_VERSION, "senderEmail": SENDER}


def test_edit_is_owner_only_revision_checked_and_archive_preserves_ledger(api, monkeypatch):
    client, db, identity = api
    _, cid, path = setup_campaign(api, monkeypatch)
    db.agent_drafts.docs.append({"_id": DRAFT_ID, "userId": "qa-user", "campaign": cid, "status": "Sent",
                                 "createdAt": datetime.now(timezone.utc)})
    # Unmigrated campaigns still start at revision 0.
    db.agent_campaigns.docs[0].pop("revision")
    identity["uid"] = "second-user"
    assert client.patch(path, json=CAMPAIGN).status_code == 404
    assert client.delete(path).status_code == 404
    identity["uid"] = "qa-user"
    updated = client.patch(path, json={**CAMPAIGN, "role": "Python Developer"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 1
    assert "writeLease" not in updated.json()
    assert client.patch(path, json=CAMPAIGN).status_code == 409
    assert client.delete(path + "?revision=0").status_code == 409
    assert client.delete(path + "?revision=1").json() == {"deleted": True}
    assert client.get("/api/agent/campaigns").json() == []
    assert client.get(path + "/drafts").json() == []
    assert client.patch(path, json={**CAMPAIGN, "revision": 2}).status_code == 404
    assert db.agent_drafts.docs[0]["status"] == "Sent"
    assert db.agent_campaigns.docs[0]["archivedAt"]


def test_active_batch_blocks_edit_and_archive(api, monkeypatch):
    client, db, _ = api
    _, cid, path = setup_campaign(api, monkeypatch)
    for state in ("approved", "running", "recovering", "paused"):
        db.agent_outreach_batches.docs[:] = [
            {"_id": "batch", "userId": "qa-user", "campaignId": cid, "status": state}]
        assert client.patch(path, json=CAMPAIGN).status_code == 409
        assert client.delete(path).status_code == 409
    db.agent_outreach_batches.docs[0]["status"] = "completed"
    assert client.patch(path, json=CAMPAIGN).status_code == 200


def test_edit_invalidates_old_drafts_and_preview_without_sending(api, monkeypatch):
    client, db, _ = api
    _, cid, path = setup_campaign(api, monkeypatch)
    input_data = setup_batch_data(db, cid)
    sender = AsyncMock(side_effect=AssertionError("Stale approvals must not send"))
    monkeypatch.setattr("services.gmail_oauth.send_email", sender)
    preview = client.post(path + "/batches/preview", json=input_data)
    assert preview.status_code == 201, preview.text
    reviewed = preview.json()
    assert client.patch(path, json={**CAMPAIGN, "role": "Backend Developer"}).status_code == 200
    approve = client.post(f"/api/agent/batches/{reviewed['id']}/approve", json={"previewHash": reviewed["previewHash"]})
    assert approve.status_code == 409
    assert client.post(path + "/batches/preview", json=input_data).status_code == 409
    assert client.get(path + "/drafts").json() == []
    # Exercise worker defense independently of the route/lease.
    batch = db.agent_outreach_batches.docs[0]
    now = datetime.now(timezone.utc)
    batch.update(status="approved", approvedAt=now, executeBefore=now + timedelta(minutes=5))
    [result] = asyncio.run(process_outreach_batches())
    assert result["status"] == "blocked"
    sender.assert_not_called()


def test_approve_cannot_cross_campaign_edit_lease(api, monkeypatch):
    _, db, _ = api
    db, cid, _ = setup_campaign(api, monkeypatch)
    input_data = setup_batch_data(db, cid)
    original = db.agent_outreach_batches.find_one
    user = {"uid": "qa-user"}

    async def run():
        preview = await agent_batches.preview_batch(cid, BatchSendInput(**input_data), user=user)
        mutation_holds_lease = asyncio.Event()
        finish_mutation = asyncio.Event()

        async def query(filters, *args, **kwargs):
            if filters.get("status") == {"$in": ["approved", "running", "recovering", "paused"]}:
                mutation_holds_lease.set()
                await finish_mutation.wait()
            return await original(filters, *args, **kwargs)

        monkeypatch.setattr(db.agent_outreach_batches, "find_one", query)
        changing = asyncio.create_task(agent_campaign_admin._change(db, "qa-user", cid, 0, {"role": "New role"}))
        await asyncio.wait_for(mutation_holds_lease.wait(), timeout=2)
        try:
            with pytest.raises(HTTPException) as overlap:
                await agent_batches.approve_batch(preview["id"], agent_batches.ApproveBatch(
                    previewHash=preview["previewHash"]), user=user)
            assert overlap.value.status_code == 409
        finally:
            finish_mutation.set()
            await changing
        assert db.agent_outreach_batches.docs[0]["status"] == "previewed"

    asyncio.run(run())


def test_worker_never_claims_an_approval_during_a_campaign_mutation(api, monkeypatch):
    _, _, _ = api
    db, cid, _ = setup_campaign(api, monkeypatch)
    input_data = setup_batch_data(db, cid)
    sender = AsyncMock(side_effect=AssertionError("An approval from the old campaign must not send"))
    monkeypatch.setattr("services.gmail_oauth.send_email", sender)
    original = db.agent_outreach_batches.find_one
    user = {"uid": "qa-user"}

    async def run():
        preview = await agent_batches.preview_batch(cid, BatchSendInput(**input_data), user=user)
        mutation_holds_lease = asyncio.Event()
        finish_mutation = asyncio.Event()

        async def query(filters, *args, **kwargs):
            existing = await original(filters, *args, **kwargs)
            if filters.get("status") == {"$in": ["approved", "running", "recovering", "paused"]}:
                mutation_holds_lease.set()
                await finish_mutation.wait()
            return existing

        monkeypatch.setattr(db.agent_outreach_batches, "find_one", query)
        changing = asyncio.create_task(agent_campaign_admin._change(db, "qa-user", cid, 0, {"role": "New role"}))
        await asyncio.wait_for(mutation_holds_lease.wait(), timeout=2)
        # Simulate a stalled approval write landing after the edit's active check.
        batch = db.agent_outreach_batches.docs[0]
        assert batch["_id"] == preview["id"]
        now = datetime.now(timezone.utc)
        batch.update(status="approved", approvedAt=now, executeBefore=now + timedelta(minutes=5))
        try:
            assert await process_outreach_batches() == []
            assert batch["status"] == "approved"
        finally:
            finish_mutation.set()
            await changing
        [result] = await process_outreach_batches()
        assert result["status"] == "blocked"

    asyncio.run(run())
    sender.assert_not_called()


def test_campaign_edit_audit_contains_only_safe_categories_and_is_bounded(api, monkeypatch):
    client, db, identity = api
    _, _, path = setup_campaign(api, monkeypatch)
    row = db.agent_campaigns.docs[0]
    now = datetime.now(timezone.utc)
    row["deliveryAudit"] = [{"event": "paused", "at": now}] * 20
    private_note = "private campaign note never copied into audit"
    edited = client.patch(path, json={**CAMPAIGN, "instructions": private_note, "role": "New role"})
    assert edited.status_code == 200, edited.text
    events = edited.json()["deliveryAudit"]
    assert len(events) == 20
    assert set(events[-1]) == {"event", "at", "categories"}
    assert events[-1]["event"] == "edited"
    assert events[-1]["categories"] == ["role", "instructions"]
    assert private_note not in repr(row["deliveryAudit"])
    assert "New role" not in repr(row["deliveryAudit"])
    row["deliveryAudit"][-1]["categories"].append(private_note)
    row["deliveryAudit"][-1]["raw"] = private_note
    unchanged = client.patch(path, json={**CAMPAIGN, "revision": 1, "instructions": private_note, "role": "New role"})
    assert unchanged.json()["deliveryAudit"] == events
    identity["uid"] = "second-user"
    assert client.get("/api/agent/campaigns").json() == []
