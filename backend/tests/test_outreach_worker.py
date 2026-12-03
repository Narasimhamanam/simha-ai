"""Approved queue lifecycle, without real providers."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from services import company_discovery, gmail_oauth, outreach_worker, resume, send_queue
from test_agent_mode import FakeCollection, FakeDB


@pytest.fixture
def world(monkeypatch):
    db = FakeDB()
    db.agent_outreach_batches = FakeCollection()
    db.agent_outreach_locks = FakeCollection()
    db.agent_hourly_caps = FakeCollection()
    for module in (outreach_worker, send_queue):
        monkeypatch.setattr(module, "_get_db", lambda: db)
    fresh = AsyncMock(return_value=True)
    attachment = AsyncMock(return_value=(b"synthetic resume", "resume.pdf", "application/pdf"))
    gmail = AsyncMock(return_value={"messageId": "fake-message"})
    monkeypatch.setattr(company_discovery, "check_current_application_address", fresh, raising=False)
    monkeypatch.setattr(resume, "get_resume_attachment", attachment)
    monkeypatch.setattr(gmail_oauth, "send_email", gmail)
    return db, fresh, attachment, gmail


def make_batch(db, *, label="first", status="approved", replace=True):
    timestamp = datetime.now(timezone.utc)
    draft = {
        "_id": "draft-one", "userId": "uid", "campaign": "camp", "revision": 1,
        "company": "Example employer", "recipient": "jobs@example.com",
        "source": "https://example.com/jobs/1", "subject": "Application", "body": "Approved text",
        "status": "Drafted", "recipientVerified": True, "publishedApplication": True,
        "resumeVersion": "rv1", "listingUrl": "https://example.com/jobs/1", "listingTitle": "Developer",
        "outreachKey": "legacy-example",
    }
    batch = {
        "_id": label, "userId": "uid", "campaignId": "camp", "status": status,
        "approvedAt": timestamp, "executeBefore": timestamp + timedelta(minutes=10),
        "resumeVersion": "rv1", "senderEmail": "sender@example.com", "resumeFileName": "resume.pdf",
        "items": [{**draft, "draftId": draft["_id"]}],
    }
    if replace:
        db.agent_campaigns.docs[:] = [
            {"_id": "camp", "userId": "uid", "role": "Developer", "locations": ["Pune"], "goal": "Job"}]
        db.agent_drafts.docs[:] = [draft]
    db.agent_outreach_batches.docs.append(batch)
    return batch


def test_no_claim_before_approval_and_only_one_provider_call(world):
    db, fresh, attachment, gmail = world
    batch = make_batch(db, status="previewed")

    async def run():
        assert await outreach_worker.process_outreach_batches() == []
        gmail.assert_not_called()
        batch["status"] = "approved"
        tasks = await asyncio.gather(outreach_worker.process_outreach_batches(),
                                     outreach_worker.process_outreach_batches())
        assert sum(len(outcome) for outcome in tasks) == 1
        assert await outreach_worker.process_outreach_batches() == []

    asyncio.run(run())
    gmail.assert_awaited_once_with("uid", "jobs@example.com", "Application", "Approved text",
                                 attachment=attachment.return_value, expected_sender="sender@example.com")
    fresh.assert_awaited_once()
    assert db.agent_drafts.docs[0]["status"] == "Sent"
    assert batch["status"] == "completed"


@pytest.mark.parametrize("changed", ["removed listing", "changed draft", "changed address evidence", "removed resume", "expired approval"])
def test_worker_blocks_changed_review_data(world, changed):
    db, fresh, attachment, gmail = world
    batch = make_batch(db)
    if changed == "removed listing":
        fresh.return_value = False
    elif changed == "changed draft":
        db.agent_drafts.docs[0]["body"] = "Not the reviewed draft"
    elif changed == "changed address evidence":
        db.agent_drafts.docs[0]["source"] = "https://example.com/jobs/replaced"
    elif changed == "removed resume":
        attachment.side_effect = HTTPException(409, "Review the uploaded résumé again.")
    else:
        batch["executeBefore"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    asyncio.run(outreach_worker.process_outreach_batches())
    gmail.assert_not_called()
    assert batch["status"] == ("interrupted" if changed == "expired approval" else "blocked")


def test_abandoned_provider_attempt_is_uncertain_and_not_replayed(world):
    db, _, _, gmail = world
    batch = make_batch(db, status="running")
    batch["leaseUntil"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.agent_send_queue.docs.append({"_id": "dead", "userId": "uid", "draftId": "draft-one",
                                    "outreachBatchId": "first", "status": "sending"})

    async def run():
        [broken] = await outreach_worker.process_outreach_batches()
        assert broken["results"][0]["status"] == "review"
        assert await outreach_worker.process_outreach_batches() == []
        with pytest.raises(HTTPException, match="cannot be retried"):
            await send_queue.retry_item("dead", "uid", AsyncMock())

    asyncio.run(run())
    gmail.assert_not_called()
    assert db.agent_send_queue.docs[0]["status"] == "review"
    assert batch["status"] == "interrupted"


def test_definite_rejection_reopens_only_after_new_approval(world):
    db, _, _, gmail = world
    make_batch(db)
    gmail.side_effect = [HTTPException(429, "Provider rate limit."), {"messageId": "retry-id"}]

    async def run():
        [outcome] = await outreach_worker.process_outreach_batches()
        assert outcome["results"][0]["status"] == "failed"
        assert await outreach_worker.process_outreach_batches() == []
        make_batch(db, label="replacement", status="previewed", replace=False)
        assert await outreach_worker.process_outreach_batches() == []
        assert gmail.await_count == 1
        db.agent_outreach_batches.docs[-1]["status"] = "approved"
        [next_outcome] = await outreach_worker.process_outreach_batches()
        assert next_outcome["results"][0]["status"] == "sent"

    asyncio.run(run())
    assert gmail.await_count == 2


def test_twenty_items_mixed_outcomes_and_no_repeat(world, monkeypatch):
    db, fresh, _, gmail = world
    batch = make_batch(db)
    monkeypatch.setattr(send_queue, "MAX_SENDS_PER_HOUR", 20)
    for i in range(1, 20):
        draft = {**db.agent_drafts.docs[0], "_id": f"draft-{i}", "recipient": f"jobs-{i}@example.com",
                 "outreachKey": f"legacy-{i}", "listingUrl": f"https://example.com/jobs/{i + 1}"}
        db.agent_drafts.docs.append(draft)
        batch["items"].append({**draft, "draftId": draft["_id"]})
    gmail.side_effect = (
        [HTTPException(400, "Not accepted")] * 3 + [TimeoutError("ambiguous")] * 2
        + [{"messageId": "mock"}] * 15
    )

    async def run():
        [result] = await outreach_worker.process_outreach_batches()
        assert result["status"] == "partial"
        assert await outreach_worker.process_outreach_batches() == []
        assert await send_queue.process_due_jobs() == []

    asyncio.run(run())
    assert gmail.await_count == fresh.await_count == 20
    assert [r["status"] for r in batch["results"]] == ["failed"] * 3 + ["review"] * 2 + ["sent"] * 15
    assert all(not r["body"] and not r["subject"] for r in db.agent_send_queue.docs)


def test_atomic_rolling_hour_counts_all_provider_attempts(world, monkeypatch):
    monkeypatch.setattr(send_queue, "MAX_SENDS_PER_HOUR", 2)

    async def run():
        attempts = await asyncio.gather(*(send_queue.reserve_hourly_attempt("uid") for _ in range(3)),
                                         return_exceptions=True)
        assert attempts[:2] == [None, None]
        assert isinstance(attempts[-1], HTTPException)
        assert attempts[-1].status_code == 429
        assert await send_queue.get_hourly_remaining("uid") == 0

    asyncio.run(run())
