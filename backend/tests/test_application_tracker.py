from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import agent_tracker
from routes.agent_mode import agent_user
from services.application_tracker import proof_csv, safe_web_url, spreadsheet_text

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, pairs):
        for key, direction in reversed(pairs):
            self.rows.sort(key=lambda row: row.get(key) or "", reverse=direction < 0)
        return self

    def limit(self, cap):
        self.rows = self.rows[:cap]
        return self

    async def to_list(self, cap):
        return deepcopy(self.rows[:cap])


class Collection:
    def __init__(self, *rows):
        self.rows = {row["_id"]: row for row in rows}
        self.predicates = []

    def match(self, row, query):
        for key, expected in query.items():
            v = row.get(key)
            if isinstance(expected, dict) and "$in" in expected:
                good = v in expected["$in"]
            elif isinstance(expected, dict) and expected.get("$type") == "string":
                good = isinstance(v, str)
            else:
                good = v == expected
            if not good:
                return False
        return True

    def find(self, query, *args):
        self.predicates.append(query)
        return Cursor([row for row in self.rows.values() if self.match(row, query)])

    async def find_one(self, query, *args):
        return next(iter(await self.find(query).to_list(1)), None)

    async def update_one(self, query, update, upsert=False):
        self.predicates.append(query)
        row = next((row for row in self.rows.values() if self.match(row, query)), None)
        if row is None and upsert:
            row = self.rows[query["_id"]] = {**query, **update.get("$setOnInsert", {})}
        if row is not None:
            row.update(update.get("$set", {}))
            for key, value in update.get("$min", {}).items():
                row[key] = min(row.get(key, value), value)
            for key in update.get("$unset", {}):
                row.pop(key, None)
            for key, value in update.get("$push", {}).items():
                values = row.get(key, [])
                row[key] = (values + value["$each"])[value["$slice"]:]
        return SimpleNamespace(matched_count=int(row is not None))


@pytest.fixture
def configured(monkeypatch):
    old = NOW - timedelta(days=8)
    recent = NOW - timedelta(days=2)
    db = SimpleNamespace(
        agent_send_queue=Collection(
            dict(_id="mine", userId="owner", status="sent", subject="SUBJECT_SECRET", recipient="SECRET_RECIPIENT",
                 channel="email", outreachBatchId="mine-batch", campaignId="camp", createdAt=old, sentAt=recent,
                 draftId="draft", resumeVersion="resume-v3"),
            dict(_id="manual-email", userId="owner", status="sent", channel="email", createdAt=recent, sentAt=recent),
            dict(_id="hidden", userId="other", status="sent", channel="email", outreachBatchId="other-batch",
                 createdAt=recent, sentAt=recent)),
        agent_drafts=Collection(
            dict(_id="draft", userId="owner", status="Sent", company="Example", listingTitle="Developer",
                 listingUrl="https://example.com/job", createdAt=old),
            dict(_id="ready", userId="owner", status="Drafted", publishedApplication=True, recipientVerified=True,
                 campaign="camp", createdAt=recent, body="BODY_SECRET"),
            dict(_id="hidden-draft", userId="other", status="Approved", publishedApplication=True, recipientVerified=True,
                 campaign="other-camp", createdAt=recent)),
        agent_website_applications=Collection(
            dict(_id="applied", userId="owner", name="Portal Co", title="Intern",
                 url="https://example.org/intern", appliedAt=old, campaignId="camp"),
            dict(_id="notmine", userId="other", name="Secret employer", title="Intern",
                 url="https://example.org/intern", appliedAt=recent, campaignId="other-camp")),
        agent_application_tracking=Collection(),
    )
    monkeypatch.setattr(agent_tracker, "_get_db", lambda: db)
    monkeypatch.setattr(agent_tracker, "now_utc", lambda: NOW)
    monkeypatch.setattr("services.application_tracker.now_utc", lambda: NOW)
    app = FastAPI()
    app.include_router(agent_tracker.router)
    app.dependency_overrides[agent_user] = lambda: {"uid": "owner"}
    with TestClient(app) as client:
        yield client, db


def test_dashboard_has_owned_safe_source_status_and_weekly_totals(configured):
    client, db = configured
    resp = client.get("/api/agent/tracker")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    report = resp.json()
    assert [row["id"] for row in report["applications"]] == ["email:mine", "portal:applied"]
    email, portal = report["applications"]
    assert email["company"] == "Example" and email["title"] == "Developer"
    assert email["resumeVersion"] == "resume-v3"
    assert email["deliveryStatus"] == "accepted_by_gmail"
    assert portal["deliveryStatus"] == "reported_applied_on_portal"
    assert portal["followUpDue"]
    assert report["summary"]["gmailAcceptedInPeriod"] == 1
    assert report["summary"]["portalReportedInPeriod"] == 0
    assert report["approvalInbox"] == [{"campaignId": "camp", "preparedDraftCount": 1}]
    assert "SECRET" not in resp.text
    for col in (db.agent_send_queue, db.agent_website_applications, db.agent_drafts, db.agent_application_tracking):
        assert all(query["userId"] == "owner" for query in col.predicates)


def test_stage_only_changes_tracker_and_stops_followup(configured):
    client, db = configured
    assert client.patch("/api/agent/tracker/email:hidden", json={"stage": "replied"}).status_code == 404
    resp = client.patch("/api/agent/tracker/portal:applied", json={"stage": "replied"})
    assert resp.status_code == 200
    assert resp.json()["manualStage"] == "replied" and resp.json()["suggestedFollowUpAt"] is None
    assert "stage" not in db.agent_website_applications.rows["applied"]
    assert all(query["_id"] == "hidden" for query in db.agent_send_queue.predicates)
    assert client.get("/api/agent/tracker/email:hidden/proof.csv").status_code == 404
    exported = client.get("/api/agent/tracker/portal:applied/proof.csv")
    assert "Portal Co" in exported.text and "Example" not in exported.text


def test_manual_add_is_idempotent_and_csv_formula_neutralized(configured):
    client, _ = configured
    payload = {"company": "=SUM(1+1)", "title": "Manual", "url": "https://example.org/job"}
    first = client.post("/api/agent/tracker", json=payload)
    second = client.post("/api/agent/tracker", json=payload)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["manualStage"] == "shortlisted"
    assert client.patch("/api/agent/tracker/" + first.json()["id"], json={"stage": "applied"}).status_code == 200
    export = client.get("/api/agent/tracker/export.csv")
    assert export.headers["cache-control"] == "no-store"
    assert "'=SUM(1+1)" in export.text
    assert "SECRET" not in export.text
    assert client.get("/api/agent/tracker").json()["summary"]["manuallyMarkedAppliedInPeriod"] == 1


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://fake@actual.example/job",
                                "https://a.example:xyz", "https://a.example:5000", "https://a.example/\njob"])
def test_unsafe_listing_urls_rejected(configured, url):
    client, _ = configured
    assert not safe_web_url(url)
    assert client.post("/api/agent/tracker", json={"company": "Co", "title": "Role", "url": url}).status_code == 422
    # Pydantic strips only edge whitespace. No explicitly unsafe input is stored.
    assert client.get("/api/agent/tracker").json()["summary"]["trackedInView"] == 2


def test_export_primitives():
    assert spreadsheet_text("  @A1") == "'  @A1"
    assert spreadsheet_text("\ttext") == "'\ttext"
    assert spreadsheet_text("Safe") == "Safe"
    assert proof_csv([]).startswith("Company,Opening,Listing URL")


def test_follow_up_scheduling_is_private_and_cleared_on_reply(configured):
    client, db = configured
    path = "/api/agent/tracker/email:mine"
    foreign = "/api/agent/tracker/email:hidden/follow-up"
    date = "2026-12-10T09:30:00+05:30"
    assert client.put(foreign, json={"dueAt": date}).status_code == 404
    assert client.put(path + "/follow-up", json={"dueAt": "2026-12-10T09:30:00"}).status_code == 422
    assert client.put(path + "/follow-up", json={"dueAt": "2026-12-01T09:30:00Z"}).status_code == 422
    result = client.put(path + "/follow-up", json={"dueAt": date})
    assert result.status_code == 200
    assert result.json()["followUpReminderAt"] == "2026-12-10T04:00:00+00:00"
    assert result.headers["cache-control"] == "no-store"
    reports = client.get("/api/agent/tracker").json()["applications"]
    row = next(row for row in reports if row["id"] == "email:mine")
    assert row["followUpReminderAt"] == "2026-12-10T04:00:00+00:00"
    saved = client.patch(path, json={"stage": "replied"})
    assert saved.status_code == 200
    assert saved.json()["followUpReminderAt"] is None
    assert saved.json()["suggestedFollowUpAt"] is None
    assert "followUpReminderAt" not in db.agent_application_tracking.rows["email:mine"]
    assert client.put(path + "/follow-up", json={"dueAt": date}).status_code == 409
    assert db.agent_send_queue.rows["mine"]["status"] == "sent"


def test_status_history_is_bounded_idempotent_and_separate_from_provenance(configured):
    client, _ = configured
    path = "/api/agent/tracker/portal:applied"
    assert client.patch(path, json={"stage": "applied"}).status_code == 200
    same = client.patch(path, json={"stage": "applied"}).json()
    assert same["stageHistory"] == [{"from": None, "to": "applied", "at": "2026-12-03T00:00:00+00:00"}]
    for _ in range(18):
        assert client.patch(path, json={"stage": "interviewed"}).status_code == 200
        assert client.patch(path, json={"stage": "offered"}).status_code == 200
    last = client.patch(path, json={"stage": "replied"}).json()
    assert len(last["stageHistory"]) == 20
    assert last["stageHistory"][-1]["from"] == "offered"
    assert last["stageHistory"][-1]["to"] == "replied"
    assert last["deliveryStatus"] == "reported_applied_on_portal"


def test_reminder_requires_application_and_can_be_cleared(configured):
    client, _ = configured
    result = client.post("/api/agent/tracker", json={"company": "Example", "title": "Developer"}).json()
    path = "/api/agent/tracker/" + result["id"]
    date = "2026-12-10T10:00:00Z"
    assert result["stageHistory"][0]["to"] == "shortlisted"
    assert client.put(path + "/follow-up", json={"dueAt": date}).status_code == 409
    assert client.patch(path, json={"stage": "applied"}).json()["canSetFollowUp"]
    assert client.put(path + "/follow-up", json={"dueAt": date}).status_code == 200
    assert client.put(path + "/follow-up", json={"dueAt": None}).json()["followUpReminderAt"] is None
    downloaded = client.get(path + "/proof.csv")
    assert downloaded.status_code == 200 and "2026-12-10" not in downloaded.text
