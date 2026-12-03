import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from routes import agent_applications as route
from services import company_discovery as discovery, contact_enrichment

URL = "https://job-boards.greenhouse.io/stripe/jobs/123"
TITLE = "Software Engineer"
CONTACT = {"email": "jobs@stripe.com", "source": URL}


@pytest.fixture(autouse=True)
def prevent_network():
    with pytest.MonkeyPatch.context() as patch:
        original = httpx.AsyncClient
        def deny_unmocked(request):
            raise AssertionError(f"Unexpected network fetch during a fixture test: {request.url.host}")
        def local_client(*args, **kwargs):
            kwargs.setdefault("transport", httpx.MockTransport(deny_unmocked))
            return original(*args, **kwargs)
        patch.setattr(discovery.httpx, "AsyncClient", local_client)
        yield


def opening(**kwargs):
    return {**{"name": "Stripe", "title": TITLE, "location": "Bengaluru",
               "url": URL, "source": "Greenhouse", "contact": CONTACT}, **kwargs}


@pytest.mark.parametrize(("outcome", "expected"), [
    ([], "not_listed"),
    (None, "source_unavailable"),
    ([opening()], "listed"),
])
def test_fresh_check_distinguishes_closed_feed_from_outage(monkeypatch, outcome, expected):
    board = discovery.Board("Stripe", "Greenhouse", "stripe")
    monkeypatch.setattr(discovery, "BOARDS", (board,))
    async def fresh(client, seen_board):
        assert seen_board == board
        assert client.headers["cache-control"] == "no-cache"
        assert client.follow_redirects is False
        if outcome is None:
            raise httpx.ConnectError("unavailable")
        return outcome
    monkeypatch.setattr(discovery, "_board_postings", fresh)
    mx = AsyncMock(return_value="mx_present")
    monkeypatch.setattr(discovery, "domain_mx_status", mx)
    result = asyncio.run(discovery.recheck_opening(opening(contacts=[CONTACT])))
    assert result["status"] == expected
    assert result["checkedAt"].endswith("+00:00")
    assert result["contactStatus"] == ("published" if outcome else "unverified")
    if outcome:
        mx.assert_awaited_once_with("stripe.com", fresh=True)


def test_missing_html_or_unknown_tracker_is_not_declared_closed(monkeypatch):
    monkeypatch.setattr(discovery, "BOARDS", (discovery.Board("Stripe", "Official careers", URL),))
    fetch = AsyncMock(return_value=[])
    monkeypatch.setattr(discovery, "_board_postings", fetch)
    assert asyncio.run(discovery.recheck_opening(opening()))["status"] == "unverified"
    assert asyncio.run(discovery.recheck_opening(opening(name="Unknown tracker company")))["status"] == "unverified"
    assert fetch.await_count == 1


def test_recheck_does_not_disclose_changed_recipient(monkeypatch):
    changed = {**CONTACT, "email": "hiring@stripe.com"}
    monkeypatch.setattr(discovery, "_board_postings", AsyncMock(return_value=[opening(contact=changed)]))
    result = asyncio.run(discovery.recheck_opening(opening(contacts=[CONTACT])))
    assert result["status"] == "listed"
    assert result["contactStatus"] == "unverified"
    assert "hiring@" not in str(result)


def test_attribution_dedupe_prefers_official_requisition_and_keeps_other_roles(monkeypatch):
    alt = "https://boards.greenhouse.io/stripe/jobs/123?utm_source=somewhere&gh_src=123"
    direct = opening()
    dupe = opening(url=alt, contact=None, trackerUrl="https://github.com/example/board")
    distinct = opening(url=URL + "?jobId=other", contact=None, trackerUrl="https://github.com/example/board")
    anchor = opening(url=URL + "#job-4", contact=None, trackerUrl="https://github.com/example/board")
    monkeypatch.setattr(discovery, "_public_postings", AsyncMock(return_value=([direct], 1)))
    monkeypatch.setattr(discovery, "_tracker_postings", AsyncMock(return_value=([dupe, distinct, anchor], 1)))
    monkeypatch.setattr(contact_enrichment, "domain_mx_status", AsyncMock(return_value="mx_present"))
    result = asyncio.run(discovery.search_companies(TITLE, ["Bengaluru"], "Job", include_trackers=True))
    assert [row["url"] for row in result["companies"]] == [URL, URL + "?jobId=other", URL + "#job-4"]
    verified, *tracker = result["companies"]
    assert verified["contactEvidence"]["sourceUrl"] == URL
    assert verified["listingStatus"] == "listed"
    assert verified["contactStatus"] == "published"
    assert all(row["listingStatus"] == "unverified" and row["outreach_channel"] == "portal_only" for row in tracker)


def test_only_matching_employer_path_is_trusted_on_shared_ats_host():
    board = discovery.Board("Stripe", "Greenhouse", "stripe")
    assert discovery._trusted_board_url(board, URL) == URL
    assert discovery._trusted_board_url(board, "https://careers.stripe.com/job/123")
    assert not discovery._trusted_board_url(board, "https://job-boards.greenhouse.io/unrelated/jobs/123")
    assert not discovery._trusted_board_url(board, "https://stripe.com.evil.invalid/jobs/123")
    assert not discovery._trusted_board_url(board, "https://stripe.com:443/jobs/123")


def test_fee_warning_requires_role_evidence_and_ignores_negated_language():
    assert not discovery._listing_risk_flags(opening(skillsText="<p>We never charge an application fee.</p>"))
    flags = discovery._listing_risk_flags(opening(skillsText=(
        "<p>Applicants must pay an application fee of ₹100.</p>"
        "<p>Submit your passport scan with your application.</p>")))
    assert {row["code"] for row in flags} == {"application_fee_requested", "early_sensitive_document_request"}


def test_opening_recheck_rejects_arbitrary_and_other_users_url(monkeypatch):
    snapshot_find = AsyncMock(return_value={"campaignRevision": 0, "results": {"companies": [opening()]}})
    recheck = AsyncMock(return_value={"status": "listed"})
    monkeypatch.setattr(route, "_get_db", lambda: SimpleNamespace(
        agent_opening_snapshots=SimpleNamespace(find_one=snapshot_find)))
    monkeypatch.setattr(route, "get_active_campaign", AsyncMock(return_value={ "revision": 0 }))
    monkeypatch.setattr(route, "rate_limit_check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(discovery, "recheck_opening", recheck)

    with pytest.raises(HTTPException) as err:
        asyncio.run(route.recheck_saved_opening("my-campaign",
            route.OpeningRecheck(url="https://untrusted.invalid/job", listingTitle=TITLE), None, {"uid": "mine"}))
    assert err.value.status_code == 404
    recheck.assert_not_awaited()
    key = snapshot_find.await_args.args[0]
    assert key["userId"] == "mine" and key["campaignId"] == "my-campaign"

    result = asyncio.run(route.recheck_saved_opening("my-campaign",
        route.OpeningRecheck(url=URL, listingTitle=TITLE), None, {"uid": "mine"}))
    assert result["status"] == "listed"
    recheck.assert_awaited_once_with(opening())


def test_strict_india_filters_use_only_published_role_evidence(monkeypatch):
    from datetime import datetime, timedelta

    monkeypatch.setattr(contact_enrichment, "employer_contact_pages", AsyncMock(return_value={}))
    title = "Software Engineer Intern"
    now = datetime.now(discovery.IST).date()
    deadline = (now + timedelta(days=4)).isoformat()
    role = opening(title=title, location="Bengaluru Hybrid", contact=None, skillsText=(
        "<p>Freshers may apply. Eligible graduation years: 2027 or 2028.</p>"
        f"<p>Internship duration: 8 weeks. Applications close on {deadline}.</p>"
        "<p>This is a paid internship.</p>"))
    unknown = {**role, "url": URL + "01", "skillsText": "<p>Python knowledge.</p>"}
    too_late = {**role, "url": URL + "02", "skillsText": role["skillsText"].replace(
        deadline, (now + timedelta(days=60)).isoformat())}
    fake_tracker = {**role, "url": URL + "03", "trackerUrl": "https://github.com/example/list"}
    monkeypatch.setattr(discovery, "_public_postings", AsyncMock(return_value=([role, unknown, too_late], 1)))
    monkeypatch.setattr(discovery, "_tracker_postings", AsyncMock(return_value=([fake_tracker], 1)))
    result = asyncio.run(discovery.search_companies("Software Engineer", ["Bengaluru"], "Internship",
        include_trackers=True, work_mode="hybrid", fresher_only=True, graduation_year=2027,
        max_internship_weeks=10, paid_only=True, deadline_within_days=7))
    [match] = result["companies"]
    assert match["url"] == URL
    assert match["application_deadline"] == deadline
    assert match["internship_duration"]["value"] == 8
    assert match["stipend_status"] == "paid"
    assert "exclude listings without" in result["message"]


def test_discovery_persists_only_private_roleskill_sidecar(monkeypatch):
    from services import resume

    stash = AsyncMock()
    async def read_campaign(*_):
        return {"goal": "Internship", "role": "Software Engineer", "locations": ["Bengaluru"],
                "stipend": "Paid only", "revision": 3}
    monkeypatch.setattr(route, "get_active_campaign", read_campaign)
    monkeypatch.setattr(route, "_get_db", lambda: SimpleNamespace(
        agent_opening_snapshots=SimpleNamespace(update_one=stash)))
    monkeypatch.setattr(resume, "get_resume_text", AsyncMock(return_value="Python"))
    fake = opening(title="Software Engineer Intern", listingSkills=["Python", "FastAPI"])
    fetch = AsyncMock(return_value={"companies": [fake]})
    monkeypatch.setattr(discovery, "search_companies", fetch)

    result = asyncio.run(route.discover_campaign_openings(
        "campaign", user={"uid": "owner"}, fresher_only=True, deadline_within_days=7))
    kwargs = fetch.await_args.kwargs
    assert kwargs["paid_only"] is True and kwargs["fresher_only"] is True and kwargs["deadline_within_days"] == 7
    fields = stash.await_args.args[1]["$set"]
    assert fields["campaignRevision"] == 3
    assert fields["roleSkills"] and "FastAPI" in str(fields["roleSkills"])
    assert "roleSkills" not in result and "FastAPI" not in str(result)
    assert result["companies"][0]["matched_skills"] == ["Python"]
