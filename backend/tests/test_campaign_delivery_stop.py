"""Owner-controlled campaign stops and revision fencing, using no live provider."""
import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from unittest.mock import AsyncMock

from routes.agent_campaign_admin import _set_delivery_state
from services import outreach_worker, send_queue
from test_agent_release_flow import api  # noqa: F401
from test_batch_delivery_control import preview
from test_outreach_worker import append_item, make_batch, world  # noqa: F401


def test_pause_preserves_review_but_blocks_old_and_new_approvals(api, monkeypatch):
    client, db, identity = api
    path, current, _ = preview(api, monkeypatch)
    monkeypatch.setattr("routes.agent_campaign_admin._get_db", lambda: db)
    launch = AsyncMock(side_effect=AssertionError("No Gmail in this test"))
    monkeypatch.setattr("services.gmail_oauth.send_email", launch)

    def prepare(*, expected_revision):
        item = db.agent_drafts.docs[0]
        item["campaignRevision"] = expected_revision
        reply = client.post("/api/agent/campaigns/camp/batches/preview", json={
            "drafts": [{"id": item["_id"], "revision": 0}],
            "resumeVersion": item["resumeVersion"], "senderEmail": current["senderEmail"],
        })
        assert reply.status_code == 201, reply.text
        return reply.json()

    base = "/api/agent/campaigns/camp"
    identity["uid"] = "second-user"
    assert client.post(base + "/pause?revision=0").status_code == 404
    identity["uid"] = "qa-user"
    paused = client.post(base + "/pause?revision=0")
    assert paused.status_code == 200 and paused.json()["deliveryPaused"]
    assert paused.json()["revision"] == 1
    assert [item["event"] for item in paused.json()["deliveryAudit"]] == ["paused"]
    assert client.get(path).json()["status"] == "cancelled"
    assert client.post(base + "/resume?revision=0").status_code == 409
    parked_preview = prepare(expected_revision=1)
    approve_path = f"/api/agent/batches/{parked_preview['id']}/approve"
    blocked = client.post(approve_path, json={"previewHash": parked_preview["previewHash"]})
    assert blocked.status_code == 409 and "paused" in blocked.json()["detail"]
    resumed = client.post(base + "/resume?revision=1")
    assert resumed.status_code == 200 and not resumed.json()["deliveryPaused"]
    assert resumed.json()["revision"] == 2
    assert [item["event"] for item in resumed.json()["deliveryAudit"]] == ["paused", "resumed"]
    assert client.post(approve_path, json={"previewHash": parked_preview["previewHash"]}).status_code == 409
    fresh = prepare(expected_revision=2)
    assert client.post(f"/api/agent/batches/{fresh['id']}/approve",
                       json={"previewHash": fresh["previewHash"]}).status_code == 202
    launch.assert_not_awaited()


def test_pause_while_one_message_is_in_flight_stops_the_rest(world):
    db, _, _, gmail = world
    batch = make_batch(db)
    append_item(db, batch, 2)

    async def accepting_first(*args, **kwargs):
        row = await _set_delivery_state(db, "uid", "camp", 0, True)
        assert row["deliveryPaused"] and row["revision"] == 1
        return {"messageId": "synthetic-accepted"}

    gmail.side_effect = accepting_first
    [result] = asyncio.run(outreach_worker.process_outreach_batches())
    assert result["status"] == "cancelled"
    assert [item["status"] for item in result["results"]] == ["sent", "blocked"]
    assert gmail.await_count == 1
    asyncio.run(_set_delivery_state(db, "uid", "camp", 1, False))
    assert asyncio.run(outreach_worker.process_outreach_batches()) == []
    assert gmail.await_count == 1


def test_paused_scheduled_work_cannot_send_or_come_back_on_resume(world):
    db, _, _, gmail = world
    make_batch(db, status="previewed")
    draft = db.agent_drafts.docs[0]
    draft.update(status="Approved", approvedRecipient=draft["recipient"], approvedSubject=draft["subject"],
                 approvedBody=draft["body"])
    scheduled_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.agent_send_queue.docs.append({"_id": "pending-scheduled", "userId": "uid", "draftId": draft["_id"],
                                    "campaignId": "camp", "status": "scheduled", "scheduledFor": scheduled_at,
                                    "createdAt": scheduled_at})
    # This legacy queued row has no creation time or revision and cannot be
    # cleaned by the cancellation update, so dispatch must fail closed.
    db.agent_send_queue.docs.append({"_id": "legacy", "userId": "uid", "draftId": draft["_id"],
                                    "campaignId": "camp", "status": "queued", "recipient": draft["recipient"],
                                    "subject": draft["subject"], "body": draft["body"], "attempts": 0,
                                    "maxRetries": 2})
    asyncio.run(_set_delivery_state(db, "uid", "camp", 0, True))
    asyncio.run(_set_delivery_state(db, "uid", "camp", 1, False))
    assert db.agent_send_queue.docs[0]["status"] == "cancelled"
    [result] = asyncio.run(send_queue.process_due_jobs(send_fn=gmail))
    assert result["status"] == "failed"
    gmail.assert_not_awaited()


def test_new_approval_can_reuse_proven_unstarted_row_but_never_auto_replays(world):
    db, _, _, gmail = world
    first = make_batch(db)
    draft = db.agent_drafts.docs[0]
    item = first["items"][0]
    key = "outreach-opening:" + sha256(
        f'{item["company"].casefold()}:{item["listingUrl"]}:{item["listingTitle"].casefold()}'.encode()
    ).hexdigest()

    async def exercise():
        old = await send_queue.enqueue(
            "uid", draft_id=draft["_id"], campaign_id="camp", channel="email",
            recipient=draft["recipient"], subject=draft["subject"], body=draft["body"],
            idempotency_key=key, outreach_batch_id=first["_id"], metadata={"campaignRevision": 0})
        await _set_delivery_state(db, "uid", "camp", 0, True)
        await _set_delivery_state(db, "uid", "camp", 1, False)
        assert await outreach_worker.process_outreach_batches() == []
        assert db.agent_send_queue.docs[0]["status"] == "cancelled"
        draft["campaignRevision"] = 2
        fresh = make_batch(db, label="newly-approved", replace=False)
        fresh["campaignRevision"] = 2
        [result] = await outreach_worker.process_outreach_batches()
        assert result["status"] == "completed"
        assert result["results"][0]["id"] == old["id"]

    asyncio.run(exercise())
    assert gmail.await_count == 1
