"""Batch controls with mocked providers; never send a real email."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from test_agent_mode import FakeCollection
from test_agent_release_flow import api  # noqa: F401
from test_outreach_worker import append_item, make_batch, world  # noqa: F401
from routes.agent_batches import cancel_batch
from services import outreach_worker


class BatchCollection(FakeCollection):
    async def find_one_and_update(self, filt, update, **kwargs):
        row = await super().find_one_and_update(filt, update, **kwargs)
        if row and "deliveryAudit" in update.get("$push", {}):
            stored = next(doc for doc in self.docs if doc["_id"] == row["_id"])
            push = update["$push"]["deliveryAudit"]
            stored["deliveryAudit"] = (stored.get("deliveryAudit", []) + push["$each"])[push["$slice"]:]
            row["deliveryAudit"] = stored["deliveryAudit"]
        return row


def preview(api, monkeypatch):
    client, db, identity = api
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_ENABLED", "true")
    monkeypatch.setenv("AGENT_OUTREACH_WORKER_MODE", "inprocess")
    db.agent_outreach_batches = BatchCollection()
    db.agent_campaigns.docs.append({"_id": "camp", "userId": "qa-user", "role": "Developer",
                                     "locations": ["Pune"], "goal": "Job"})
    db.gmail_oauth.docs.append({"_id": "tokens:qa-user", "email": "sender@example.test"})
    meta = {"attachmentVersion": "f" * 32, "fileName": "candidate résumé.pdf", "format": "pdf"}
    attachment = AsyncMock(return_value=(b"%PDF synthetic attachment bytes", meta["fileName"], "application/pdf"))
    monkeypatch.setattr("services.resume.get_resume_attachment", attachment)
    monkeypatch.setattr("services.resume.get_resume_meta", AsyncMock(return_value=meta))
    db.agent_drafts.docs.append({
        "_id": "a" * 32, "userId": "qa-user", "campaign": "camp", "company": "Sample",
        "revision": 0, "recipientVerified": True, "publishedApplication": True,
        "status": "Drafted", "resumeVersion": meta["attachmentVersion"], "subject": "Private subject",
        "body": "Private draft", "recipient": "jobs@example.test",
    })
    response = client.post("/api/agent/campaigns/camp/batches/preview", json={
        "drafts": [{"id": "a" * 32, "revision": 0}],
        "resumeVersion": meta["attachmentVersion"], "senderEmail": "sender@example.test",
    })
    assert response.status_code == 201, response.text
    batch = response.json()
    return f"/api/agent/batches/{batch['id']}", batch, attachment


def test_preview_serves_exact_attachment_only_to_owner_before_approval(api, monkeypatch):
    client, db, identity = api
    path, batch, attachment = preview(api, monkeypatch)
    identity["uid"] = "second-user"
    assert client.get(path + "/preview-resume").status_code == 404
    attachment.assert_not_awaited()
    identity["uid"] = "qa-user"
    got = client.get(path + "/preview-resume")
    assert got.status_code == 200 and got.content == b"%PDF synthetic attachment bytes"
    assert got.headers["Content-Type"] == "application/pdf"
    assert got.headers["Cache-Control"] == "private, no-store"
    attachment.assert_awaited_once_with("qa-user", "f" * 32)
    approved = client.post(path + "/approve", json={"previewHash": batch["previewHash"]})
    assert approved.status_code == 202
    assert client.get(path + "/preview-resume").status_code == 409


def test_paused_batch_requires_explicit_resume_and_uses_same_approval(api, monkeypatch):
    client, db, identity = api
    path, batch, _ = preview(api, monkeypatch)
    assert client.post(path + "/approve", json={"previewHash": batch["previewHash"]}).status_code == 202
    paused = client.post(path + "/pause").json()
    assert paused["status"] == "paused"
    assert asyncio.run(outreach_worker.process_outreach_batches()) == []
    replay = client.post(path + "/approve", json={"previewHash": batch["previewHash"]})
    assert replay.status_code == 202 and replay.json()["status"] == "paused"
    identity["uid"] = "second-user"
    assert client.post(path + "/resume").status_code == 404
    identity["uid"] = "qa-user"
    resumed = client.post(path + "/resume")
    assert resumed.status_code == 200 and resumed.json()["status"] == "approved"
    assert resumed.json()["previewHash"] == batch["previewHash"]
    assert [entry["event"] for entry in resumed.json()["audit"]] == ["previewed", "approved", "paused", "resumed"]
    assert client.post(path + "/pause").status_code == 200
    db.agent_outreach_batches.docs[0]["executeBefore"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert client.post(path + "/resume").status_code == 409


def test_stop_mid_send_preserves_accepted_outcome_and_blocks_other_emails(world, monkeypatch):
    db, _, _, gmail = world
    db.agent_outreach_batches = BatchCollection()
    monkeypatch.setattr("routes.agent_batches._get_db", lambda: db)
    batch = make_batch(db)
    append_item(db, batch, 2)

    async def accepting_one(*args, **kwargs):
        stopped = await cancel_batch(batch["_id"], {"uid": "uid"})
        assert stopped["status"] == "running" and stopped["stopRequestedAt"]
        return {"messageId": "one-fake-message"}

    gmail.side_effect = accepting_one
    [finished] = asyncio.run(outreach_worker.process_outreach_batches())
    assert gmail.await_count == 1
    assert finished["status"] == "cancelled"
    assert [item["status"] for item in finished["results"]] == ["sent", "blocked"]
    assert asyncio.run(outreach_worker.process_outreach_batches()) == []


def test_manual_approval_recovers_only_unstarted_item_after_restart(world):
    db, _, _, gmail = world
    batch = make_batch(db, status="running")
    batch["leaseUntil"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    append_item(db, batch, 2)
    db.agent_send_queue.docs.append({"_id": "first-in-flight", "userId": "uid", "draftId": "draft-one",
                                    "outreachBatchId": batch["_id"], "status": "sending"})
    [recovered] = asyncio.run(outreach_worker.process_outreach_batches())
    assert recovered["status"] == "approved"
    gmail.assert_not_awaited()
    [finished] = asyncio.run(outreach_worker.process_outreach_batches())
    assert finished["status"] == "partial"
    assert [item["status"] for item in finished["results"]] == ["review", "sent"]
    assert gmail.await_count == 1 and gmail.await_args.args[1] == "jobs-2@otherexample.com"
