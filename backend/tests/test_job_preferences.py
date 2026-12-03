"""Contract tests for private profiles and evidence-only shortlist views."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from routes import agent_job_preferences as api
from services.job_preferences import extract_opening_eligibility, evaluate_eligibility, rank_snapshot_openings


def test_extract_published_evidence_without_guessing():
    info = extract_opening_eligibility("""
        <p>Only the 2027/2028 graduation batches may apply.</p>
        <p>Must be legally authorized to work in India.</p>
        <p>At least 2 years of work experience.</p>
        <p>Experience: minimum 4 years of work experience preferred.</p>
        <p>Internship duration: 6 months.</p>
        <p>Application deadline: 31 December 2026.</p>
        jobs@example.com
    """)
    assert {field["kind"]: field["value"] for field in info["eligibility_requirements"]} == {
        "graduation_year": [2027, 2028], "minimum_years": 2, "work_authorization_india": True,
    }
    assert info["application_deadline"] == "2026-12-31"
    assert info["internship_duration"]["value"] == 6
    assert "jobs@example.com" not in str(info)
    assert extract_opening_eligibility("We welcome all applications. Apply by 13/04/27.") == {}
    assert extract_opening_eligibility("Apply by 31 December 2026. Apply by 2027-01-02.") == {}
    assert not extract_opening_eligibility("No experience required. At least 3 years of work experience.")


def test_eligibility_labels_distinguish_unknown_and_mismatch():
    role = extract_opening_eligibility("Required graduation year: 2027. At least 2 years of professional experience.")
    assert evaluate_eligibility(role, {})["status"] == "unknown"
    assert evaluate_eligibility(role, {"graduationYear": 2026, "experienceYears": 1})["status"] == "possible_blocker"
    assert evaluate_eligibility(role, {"graduationYear": 2027, "experienceYears": 3})["status"] == "disclosed_checks_match"
    assert evaluate_eligibility({}, {"graduationYear": 2027, "experienceYears": 3})["status"] == "unknown"


def test_shortlist_dedupes_ignores_old_and_unverified_and_only_presents_published_dates():
    def opening(name, **kw):
        return {"name": "Company", "title": f"Software Intern {name}", "url": f"https://company.example/jobs/{name}",
                "location": "Bengaluru", "work_mode": "hybrid", "listingStatus": "listed", **kw}

    def snapshot(rows, iso):
        return {"results": {"companies": rows}, "observedAt": iso}

    newer = opening("new", match_score=90, match_evidence_count=10, matched_skills=["Python"])
    duplicate = {**newer, "url": newer["url"] + "?utm_source=feed", "match_score": 40}
    results = rank_snapshot_openings([
        snapshot([duplicate], "2026-12-03T16:00:00Z"),
        snapshot([
            newer,
            opening("external", trackerUrl="https://tracker.example/role"),
            opening("unknown"),
            opening("risk", riskFlags=["application_fee"]),
            opening("blocked", **extract_opening_eligibility("Required graduation year: 2025.")),
            opening("due", **extract_opening_eligibility("Apply by 2026-12-09.")),
            opening("past", **extract_opening_eligibility("Apply by 2026-12-02.")),
        ], "2026-12-03T18:00:00Z"),
        snapshot([opening("old")], "2026-12-02T18:00:00Z"),
    ], {"graduationYear": 2027}, {"goal": "Internship", "locations": ["Bengaluru"], "workModes": ["hybrid"]},
        datetime(2026, 12, 3, 19, tzinfo=timezone.utc))
    assert results["snapshotsUsed"] == 2
    assert results["unverifiedLeadCount"] == 1
    assert {item["title"] for item in results["shortlist"]} == {"Software Intern new", "Software Intern unknown", "Software Intern due"}
    assert results["shortlist"][0]["matchScore"] == 90
    assert {item["title"] for item in results["filteredBlockers"]} == {"Software Intern risk", "Software Intern blocked"}
    assert [item["applicationDeadline"] for item in results["deadlineNotices"]] == ["2026-12-09"]


def test_strict_filters_require_positive_pay_fresher_and_duration_evidence():
    valid = {"name": "Employer", "title": "Developer Intern", "url": "https://company.example/jobs/1", "listingStatus": "listed",
             "location": "Delhi", "work_mode": "remote", "compensation": "Stipend: ₹10,000/month",
             "compensationSource": "https://company.example/jobs/1",
             **extract_opening_eligibility("Freshers may apply. Internship duration: 4 months.")}
    unknown = {**valid, "url": "https://company.example/jobs/2", "compensation": "Stipend not published"}
    r = rank_snapshot_openings([{"results": {"companies": [valid, unknown]}, "observedAt": "2026-12-03T01:00:00Z"}],
                               {}, {"locations": ["Bengaluru"], "workModes": ["remote"], "stipend": "Paid only",
                                    "freshersOnly": True, "internshipDurationMonths": 4, "goal": "Internship"},
                               datetime(2026, 12, 3, 19, tzinfo=timezone.utc))
    assert [item["url"] for item in r["shortlist"]] == [valid["url"]]


class PreferencesCollection:
    def __init__(self):
        self.rows = {}

    def _matching(self, q):
        row = self.rows.get(q["_id"])
        return row if row and all(row.get(k) == v for k, v in q.items()) else None

    async def find_one(self, q):
        return deepcopy(self._matching(q))

    async def insert_one(self, row):
        if row["_id"] in self.rows:
            raise DuplicateKeyError("duplicate")
        self.rows[row["_id"]] = deepcopy(row)

    async def update_one(self, q, update):
        if row := self._matching(q):
            row.update(deepcopy(update["$set"]))
            row["revision"] += update["$inc"]["revision"]
            return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


def test_owner_scoped_profile_saved_search_and_stale_writes(monkeypatch):
    collection = PreferencesCollection()
    monkeypatch.setattr(api, "_get_db", lambda: SimpleNamespace(agent_job_preferences=collection))
    user, other = {"uid": "student-a"}, {"uid": "student-b"}
    search = "ab" * 16

    async def exercise():
        assert (await api.job_preferences(user=user))["revision"] == 0
        data = api.ProfileVersion(revision=0, profile=api.JobProfile(graduationYear=2027))
        original = await api.save_job_profile(data, user=user)
        assert original["profile"]["graduationYear"] == 2027
        assert "userId" not in original
        assert (await api.job_preferences(user=other))["profile"]["graduationYear"] is None
        with pytest.raises(HTTPException, match="workspace changed") as err:
            await api.save_job_profile(data, user=user)
        assert err.value.status_code == 409
        filters = api.JobFilters(goal="Internship", locations=["Bengaluru"], freshersOnly=True)
        saved = await api.save_search(api.SaveSearchVersion(revision=1, label="Freshers", filters=filters), identifier=search, user=user)
        assert saved["searches"][0]["filters"]["freshersOnly"] is True
        with pytest.raises(HTTPException) as err:
            await api.delete_search(identifier=search, revision=0, user=other)
        assert err.value.status_code == 404
        cleared = await api.clear_job_profile(revision=2, user=user)
        assert cleared["profile"]["graduationYear"] is None
        assert len(cleared["searches"]) == 1
        deleted = await api.delete_search(identifier=search, revision=3, user=user)
        assert not deleted["searches"]

    asyncio.run(exercise())


def test_shortlist_checks_owner_and_current_campaign_revision(monkeypatch):
    collection = PreferencesCollection()
    now = datetime.now(timezone.utc)
    results = {"companies": [{"name": "Company", "title": "Developer Intern", "url": "https://company.example/jobs/a",
                               "location": "Delhi", "listingStatus": "listed"}]}
    docs = [{"campaignId": key, "campaignRevision": revision, "observedAt": now, "results": results}
            for key, revision in [("active", 2), ("old", 1), ("archived", 0)]]

    class Cursor:
        def __init__(self, rows):
            self.rows = rows
        def sort(self, *args):
            return self
        async def to_list(self, count):
            return self.rows[:count]

    def snapshots(query, projection):
        assert query["userId"] == "student-a"
        assert query["observedAt"]["$gte"] < now
        return Cursor(docs)

    def campaigns(query, projection):
        assert query == {"_id": {"$in": ["active", "old", "archived"]}, "userId": "student-a", "archivedAt": None}
        return Cursor([{"_id": "active", "revision": 2}, {"_id": "old", "revision": 2}])

    monkeypatch.setattr(api, "_get_db", lambda: SimpleNamespace(agent_job_preferences=collection,
        agent_opening_snapshots=SimpleNamespace(find=snapshots), agent_campaigns=SimpleNamespace(find=campaigns)))
    result = asyncio.run(api.job_shortlist(search=None, user={"uid": "student-a"}))
    assert result["snapshotsUsed"] == 1
    assert len(result["shortlist"]) == 1


def test_http_routes_validate_and_require_authenticated_owner(monkeypatch):
    from fastapi import FastAPI, Header
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(api.router)
    monkeypatch.setattr(api, "_get_db", lambda: SimpleNamespace(agent_job_preferences=PreferencesCollection()))
    assert TestClient(app).get("/api/agent/job-preferences").status_code in (401, 403)

    collection = PreferencesCollection()
    monkeypatch.setattr(api, "_get_db", lambda: SimpleNamespace(agent_job_preferences=collection))

    async def genuine_test_owner(x_user: str = Header()):
        return {"uid": x_user}

    app.dependency_overrides[api.agent_user] = genuine_test_owner
    client = TestClient(app)
    root = "/api/agent/job-preferences"
    invalid = client.put(root + "/profile", headers={"x-user": "student-a"},
                         json={"revision": 0, "profile": {"preferences": {"locations": ["fake city"]}}})
    assert invalid.status_code == 422
    private = client.put(root + "/profile", headers={"x-user": "student-a"},
                         json={"revision": 0, "profile": {"graduationYear": 2027}})
    assert private.status_code == 200
    assert private.json()["profile"]["graduationYear"] == 2027
    other = client.get(root, headers={"x-user": "student-b"})
    assert other.status_code == 200
    assert other.json()["profile"]["graduationYear"] is None
    assert client.get(root + "/shortlist?search=/invalid", headers={"x-user": "student-a"}).status_code == 422


def test_alert_feed_is_stable_and_does_not_resurface_dismissed_deadline_as_opening():
    from services.job_preferences import build_job_alerts

    opening = {"title": "Developer Intern", "company": "Employer", "url": "https://example.test/opening?utm_source=feed",
               "observedAt": datetime(2026, 12, 3, tzinfo=timezone.utc), "applicationDeadline": "2026-12-09"}
    far = {**opening, "title": "Engineer Intern", "applicationDeadline": "2026-12-14"}
    digest = {"asOf": opening["observedAt"], "deadlineNotices": [opening, far],
              "shortlist": [opening, far]}
    alerts = build_job_alerts(digest, [])
    assert [item["kind"] for item in alerts] == ["deadline", "opening"]
    assert alerts[0]["applicationDeadline"] == "2026-12-09"
    assert alerts[1]["applicationDeadline"] is None
    seen = alerts[0]["id"]
    duplicate_url = "https://example.test/opening?utm_medium=link"
    updated = {**opening, "url": duplicate_url}
    digest["shortlist"][0] = digest["deadlineNotices"][0] = updated
    assert build_job_alerts(digest, [seen]) == [alerts[1]]
    # Only change the key if a publisher actually changes the deadline.
    updated["applicationDeadline"] = "2026-12-08"
    assert build_job_alerts(digest, [seen])[0]["id"] != seen


def test_alerts_opt_in_requires_one_keyed_read_and_dismissals_stay_scoped(monkeypatch):
    class AlertCollection(PreferencesCollection):
        async def update_one(self, q, update, *, upsert=False):
            if isinstance(update, list):
                row = self._matching(q)
                if not row:
                    return SimpleNamespace(matched_count=0)
                assert q["jobAlertsEnabled"] is True
                expression, cap = update[0]["$set"]["dismissedJobAlerts"]["$slice"]
                remaining, ids = expression["$concatArrays"]
                assert remaining["$filter"]["input"] == {"$ifNull": ["$dismissedJobAlerts", []]}
                assert remaining["$filter"]["cond"] == {"$not": [{"$in": ["$$seen", ids]}]}
                surviving = [key for key in row.get("dismissedJobAlerts", []) if key not in ids]
                row["dismissedJobAlerts"] = (surviving + ids)[cap:]
                return SimpleNamespace(matched_count=1)
            if upsert:
                row = self._matching(q)
                if not row:
                    row = {**q, **update["$setOnInsert"]}
                    await self.insert_one(row)
                    row = self.rows[q["_id"]]
                row.update(deepcopy(update["$set"]))
                return SimpleNamespace(matched_count=1)
            return await super().update_one(q, update)

    seen_work = []

    async def digest(db, uid, profile, filters):
        seen_work.append((uid, filters))
        now = datetime.now(timezone.utc)
        return {"asOf": now, "deadlineNotices": [], "shortlist": [
            {"title": "Developer Intern", "company": "Employer", "url": "https://example.test/developer",
             "observedAt": now, "applicationDeadline": None}]}

    collection = AlertCollection()
    monkeypatch.setattr(api, "_get_db", lambda: SimpleNamespace(agent_job_preferences=collection))
    monkeypatch.setattr(api, "_rank_owned_snapshots", digest)
    a, b = {"uid": "a"}, {"uid": "b"}

    async def exercise():
        assert (await api.get_job_alerts(user=a)) == {"enabled": False, "notices": []}
        assert not seen_work  # no snapshot query outside opt-in
        profile = api.ProfileVersion(revision=0, profile=api.JobProfile(
            graduationYear=2027, preferences=api.JobFilters(goal="Internship")))
        await api.save_job_profile(profile, user=a)
        assert (await api.set_job_alerts(api.AlertSetting(enabled=True), user=a)) == {"enabled": True}
        result = await api.get_job_alerts(user=a)
        assert len(result["notices"]) == 1
        assert seen_work[0][0] == "a" and seen_work[0][1]["goal"] == "Internship"
        assert (await api.job_preferences(user=a))["revision"] == 1
        assert (await api.job_preferences(user=a))["profile"]["graduationYear"] == 2027
        identifier = result["notices"][0]["id"]
        with pytest.raises(HTTPException, match="alerts are off"):
            await api.dismiss_job_alerts(api.AlertDismissal(ids=[identifier]), user=b)
        assert (await api.get_job_alerts(user=a))["notices"][0]["id"] == identifier
        result = await api.dismiss_job_alerts(api.AlertDismissal(ids=[identifier, identifier]), user=a)
        assert result == {"dismissed": [identifier]}
        assert not (await api.get_job_alerts(user=a))["notices"]
        await api.set_job_alerts(api.AlertSetting(enabled=False), user=a)
        assert (await api.get_job_alerts(user=a))["enabled"] is False
        await api.set_job_alerts(api.AlertSetting(enabled=True), user=a)
        assert not (await api.get_job_alerts(user=a))["notices"]  # survives opt-out and back in

    asyncio.run(exercise())
