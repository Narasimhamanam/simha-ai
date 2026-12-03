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
                 "outreachKey": f"legacy-{i}", "listingUrl": f"https://example.com/jobs/{i + 1}", "listingTitle": f"Developer {i}"}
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


def append_item(db, batch, index, *, campaign=None, mailbox=None, domain=None, role=None):
    prototype = db.agent_drafts.docs[0]
    draft = {
        **prototype, "_id": f"generated-{index}", "campaign": campaign or batch["campaignId"],
        "company": f"Company {index}", "source": f"https://example.com/new/{index}",
        "recipient": mailbox or f"jobs-{index}@otherexample.com", "status": "Drafted",
        "outreachKey": f"key-{index}", "listingUrl": f"https://example.com/new/{index}",
        "listingTitle": role or f"Engineer {index}", "companyDomain": domain or f"example-{index}.com",
    }
    db.agent_drafts.docs.append(draft)
    batch["items"].append({**draft, "draftId": draft["_id"]})
    return draft


def test_auto_batches_share_persisted_pacing_and_resume_only_when_due(world, monkeypatch):
    db, _, _, gmail = world
    first = make_batch(db)
    first["outreachMode"] = "auto_send"
    append_item(db, first, 2)
    next_batch = make_batch(db, label="second", replace=False)
    next_batch["campaignId"] = "camp2"
    next_batch["items"] = []
    next_batch["outreachMode"] = "auto_send"
    db.agent_campaigns.docs.append({**db.agent_campaigns.docs[0], "_id": "camp2"})
    append_item(db, next_batch, 3)
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(outreach_worker, "_now", lambda: clock[0])
    monkeypatch.setattr(outreach_worker.secrets, "randbelow", lambda n: 60)

    async def run():
        await outreach_worker.process_outreach_batches()
        assert gmail.await_count == 1
        assert first["status"] == next_batch["status"] == "approved"
        assert first["nextSendAt"] == next_batch["nextSendAt"] == clock[0] + timedelta(minutes=3)
        assert len(first["results"]) == 1 and len(next_batch["results"]) == 0
        clock[0] += timedelta(minutes=2)
        await outreach_worker.process_outreach_batches()
        assert gmail.await_count == 1
        clock[0] += timedelta(minutes=1)
        await outreach_worker.process_outreach_batches()
        assert gmail.await_count == 2
        assert first["status"] == "completed" and len(first["results"]) == 2
        assert next_batch["nextSendAt"] == clock[0] + timedelta(minutes=3)
        clock[0] += timedelta(minutes=3)
        await outreach_worker.process_outreach_batches()
        assert gmail.await_count == 3
        assert next_batch["status"] == "completed"

    asyncio.run(run())


@pytest.mark.parametrize(("mailbox", "domain", "role"), [
    ("jobs@example.com", "other.test", "Other job"),
    ("different@example.com", "EXAMPLE.COM", " DEVELOPER "),
])
def test_duplicate_mailbox_or_domain_role_blocks_across_campaigns(world, mailbox, domain, role):
    db, _, _, gmail = world
    first = make_batch(db)
    second = make_batch(db, label="second", replace=False)
    second["campaignId"] = "camp2"
    second["items"] = []
    db.agent_campaigns.docs.append({**db.agent_campaigns.docs[0], "_id": "camp2"})
    append_item(db, second, 2, mailbox=mailbox, domain=domain, role=role)

    asyncio.run(outreach_worker.process_outreach_batches())
    assert gmail.await_count == 1
    assert first["status"] == "completed"
    assert second["status"] == "blocked"
    assert "address or company role" in second["results"][0]["error"]


def test_auto_recovery_keeps_uncertain_result_and_resumes_untouched_items(world, monkeypatch):
    db, _, _, gmail = world
    batch = make_batch(db, status="running")
    batch["outreachMode"] = "auto_send"
    append_item(db, batch, 2)
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(outreach_worker, "_now", lambda: clock[0])
    batch["leaseUntil"] = clock[0] - timedelta(seconds=1)
    db.agent_send_queue.docs.append({"_id": "dead", "userId": "uid", "draftId": "draft-one",
                                    "outreachBatchId": "first", "status": "sending"})
    db.agent_outreach_locks.docs.append(
        {"_id": "uid", "leaseUntil": clock[0] - timedelta(seconds=1), "nextSendAt": clock[0] + timedelta(minutes=2)})

    async def run():
        [recovered] = await outreach_worker.process_outreach_batches()
        assert recovered["status"] == "approved"
        assert [r["status"] for r in recovered["results"]] == ["review"]
        await outreach_worker.process_outreach_batches()
        gmail.assert_not_called()
        clock[0] += timedelta(minutes=2)
        [done] = await outreach_worker.process_outreach_batches()
        assert done["status"] == "partial"
        assert [r["status"] for r in done["results"]] == ["review", "sent"]
        assert await outreach_worker.process_outreach_batches() == []

    asyncio.run(run())
    assert gmail.await_count == 1
    assert db.agent_send_queue.docs[0]["status"] == "review"


def test_terminal_uncertainty_cannot_be_reapproved_from_new_campaign(world):
    db, _, _, gmail = world
    first = make_batch(db)
    gmail.side_effect = [TimeoutError("Provider outcome uncertain"), {"messageId": "unexpected"}]
    another = make_batch(db, label="two", replace=False)
    another["campaignId"] = "camp2"
    another["items"] = []
    db.agent_campaigns.docs.append({**db.agent_campaigns.docs[0], "_id": "camp2"})
    append_item(db, another, 2, mailbox="jobs@example.com")

    asyncio.run(outreach_worker.process_outreach_batches())
    assert [r["status"] for batch in (first, another) for r in batch["results"]] == ["review", "blocked"]
    assert gmail.await_count == 1


def test_manual_composer_history_does_not_trigger_discovered_dedup(world):
    db, _, _, gmail = world
    batch = make_batch(db)
    db.agent_send_queue.docs.append({
        "_id": "manual", "userId": "uid", "recipient": "jobs@example.com",
        "status": "sent", "idempotencyKey": "draft:manual:v0", "createdAt": datetime.now(timezone.utc),
    })
    asyncio.run(outreach_worker.process_outreach_batches())
    assert batch["status"] == "completed"
    gmail.assert_awaited_once()


def test_manually_resolved_uncertainty_still_deduplicates_across_campaigns(world):
    db, _, _, gmail = world
    first = make_batch(db)
    gmail.side_effect = TimeoutError("Possibly accepted")
    asyncio.run(outreach_worker.process_outreach_batches())
    uncertain_id = first["results"][0]["id"]
    asyncio.run(send_queue.resolve_review(uncertain_id, "uid", "failed"))
    another = make_batch(db, label="two", replace=False)
    another["campaignId"] = "camp2"
    another["items"] = []
    db.agent_campaigns.docs.append({**db.agent_campaigns.docs[0], "_id": "camp2"})
    append_item(db, another, 2, mailbox="jobs@example.com")
    asyncio.run(outreach_worker.process_outreach_batches())
    assert another["results"][0]["status"] == "blocked"
    assert gmail.await_count == 1


def test_legacy_opening_dedup_uses_verified_posting_draft(world):
    db, _, _, gmail = world
    old = make_batch(db, status="completed")
    db.agent_send_queue.docs.append({
        "_id": "old", "draftId": old["items"][0]["draftId"], "userId": "uid",
        "status": "sent", "idempotencyKey": "discovery:old", "recipient": "jobs@example.com",
        "createdAt": datetime.now(timezone.utc),
    })
    batch = make_batch(db, label="newer", replace=False)
    batch["campaignId"] = "camp2"
    batch["items"] = []
    db.agent_campaigns.docs.append({**db.agent_campaigns.docs[0], "_id": "camp2"})
    append_item(db, batch, 2, mailbox="hiring@example.com", domain="example.com", role="Developer")
    asyncio.run(outreach_worker.process_outreach_batches())
    assert batch["results"][0]["status"] == "blocked"
    gmail.assert_not_called()


def test_auto_resumes_only_a_known_queued_row_after_crash(world):
    from hashlib import sha256

    db, _, _, gmail = world
    batch = make_batch(db, status="running")
    batch["outreachMode"] = "auto_send"
    batch["leaseUntil"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    item = batch["items"][0]
    key = "outreach-opening:" + sha256(
        f'{item["company"].casefold()}:{item["listingUrl"]}:{item["listingTitle"].casefold()}'.encode()
    ).hexdigest()

    async def run():
        queued = await send_queue.enqueue(
            "uid", draft_id=item["draftId"], campaign_id=batch["campaignId"], channel="email",
            recipient=item["recipient"], subject=item["subject"], body=item["body"], idempotency_key=key,
            outreach_batch_id=batch["_id"], discovered_role_key=send_queue.discovered_role_key(item),
            metadata={"revision": item["revision"], "resumeVersion": batch["resumeVersion"],
                      "senderEmail": batch["senderEmail"]})
        [recovered] = await outreach_worker.process_outreach_batches()
        assert recovered["status"] == "approved" and recovered["results"] == []
        gmail.assert_not_called()
        [done] = await outreach_worker.process_outreach_batches()
        assert done["status"] == "completed" and done["results"][0]["id"] == queued["id"]

    asyncio.run(run())
    gmail.assert_awaited_once()
