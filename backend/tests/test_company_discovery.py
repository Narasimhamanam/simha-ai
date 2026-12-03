import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from routes.agent_mode import Campaign
from services import company_discovery as discovery
from services.city_catalog import CITIES, normalize_locations


def test_catalog_parity_and_campaign_roundtrip():
    frontend_catalog = Path(__file__).resolve().parents[2] / "frontend/src/data/indianCities.json"
    assert CITIES == json.loads(frontend_catalog.read_text(encoding="utf-8"))
    data = Campaign(goal="Job", role="Software Developer", stipend="Any",
                    locations=[" bengaluru ", "Hyderabad", "Guntur", "Bengaluru", "Pune"])
    assert data.model_dump()["locations"] == ["Bengaluru", "Hyderabad", "Guntur", "Pune"]
    for invalid in ([], ["Nowhere"], ["Guntur"] * 6):
        with pytest.raises((ValueError, ValidationError)):
            normalize_locations(invalid)


def test_real_posting_contract_and_multi_city_filter(monkeypatch):
    posts = [
        dict(name="One", title="Software Engineer", location="Bangalore, India",
             url="https://jobs.example.org/one", source="Greenhouse"),
        dict(name="Two", title="Software Developer", location="Hyderabad, India",
             url="https://jobs.example.org/two", source="Lever"),
        dict(name="Intern Employer", title="Software Engineer Intern", location="Bangalore, India",
             url="https://jobs.example.org/intern", source="Lever"),
        dict(name="Unrelated", title="Sales Engineer", location="Hyderabad, India",
             url="https://jobs.example.org/sales", source="Lever"),
        dict(name="Elsewhere", title="Software Engineer", location="Mumbai, India",
             url="https://jobs.example.org/elsewhere", source="Greenhouse"),
    ]
    monkeypatch.setattr(discovery, "_public_postings", AsyncMock(return_value=(posts, len(discovery.BOARDS))))
    result = asyncio.run(discovery.search_companies("Software Developer", ["Bengaluru", "Hyderabad"], "Job"))
    assert {item["name"] for item in result["companies"]} == {"One", "Two"}
    assert {item["location"] for item in result["companies"]} == {"Bengaluru", "Hyderabad"}
    assert all(item["provenanceUrl"] == item["url"] and item["contacts"] == [] for item in result["companies"])
    internships = asyncio.run(discovery.search_companies("SWE", ["Bengaluru", "Hyderabad"], "Internship"))
    assert [item["name"] for item in internships["companies"]] == ["Intern Employer"]


def test_provider_uses_public_fixed_endpoint_and_filters_unsafe_urls():
    async def run():
        def respond(request):
            assert request.url.host == "boards-api.greenhouse.io"
            assert request.url.path == "/v1/boards/stripe/jobs"
            return httpx.Response(200, json={"jobs": [
                {"title": "Software Engineer", "location": {"name": "Bengaluru"},
                 "absolute_url": "https://stripe.com/jobs/listing/example/1"},
                {"title": "Malformed", "location": {"name": "Bengaluru"}, "absolute_url": "javascript:ignored"},
            ]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await discovery._board_postings(client, discovery.Board("Stripe", "Greenhouse", "stripe"))
    result = asyncio.run(run())
    assert len(result) == 1 and result[0]["url"].startswith("https://stripe.com/")


def test_no_matches_and_outage_are_distinct(monkeypatch):
    provider = AsyncMock(return_value=([], len(discovery.BOARDS)))
    monkeypatch.setattr(discovery, "_public_postings", provider)
    no_match = asyncio.run(discovery.search_companies("Developer", ["Guntur"]))
    assert no_match["companies"] == []
    assert no_match["message"].startswith("No matching")
    provider.return_value = ([], 0)
    unavailable = asyncio.run(discovery.search_companies("Developer", ["Guntur"]))
    assert unavailable["companies"] == []
    assert "temporarily unavailable" in unavailable["message"]


@pytest.mark.parametrize("markup,expected", [
    ("<p>To apply, send your résumé to <a href='mailto:hiring@stripe.com'>Hiring team</a>.</p>", "hiring@stripe.com"),
    ("<p>Email your resume to careers@stripe.com.</p>", "careers@stripe.com"),
    ("<p>For accommodations, email your resume to accessibility@stripe.com.</p>", None),
    ("<p>For accommodations, send your resume to recruiting@stripe.com.</p>", None),
    ("<p>Apply through our portal.</p><p>Contact us: jobs@stripe.com</p>", None),
    ("<p>Apply by email: recruiting@stripe.com.evil.test</p>", None),
    ("<p>Send your resume to two options: jobs@stripe.com or hr@stripe.com.</p>", None),
    ("<p>Do not send your resume to jobs@stripe.com.</p>", None),
])
def test_never_guess_published_application_address(markup, expected):
    contact = discovery.published_application_contact("Stripe", markup, "https://stripe.com/jobs/sample")
    assert (contact["email"] if contact else None) == expected


def test_tracker_leads_are_city_filtered_and_website_only(monkeypatch):
    url = "https://careers.example.test/listing/1"
    official = dict(name="Example Tech", title="Software Engineer Intern", location="Bengaluru", url=url,
                    source="Official careers", contact={"email": "careers@example.test", "source": url})
    lead = dict(name="Another Tech", title="Software Developer Intern", location="Hyderabad", url="https://example.org/jobs/2",
                source="GitHub tracker", trackerUrl="https://github.com/example/tracker",
                contact={"email": "untrusted@example.org", "source": url})
    duplicate = {**lead, "name": "example-tech"}
    wrong_city = {**lead, "name": "Outside City", "location": "Chennai"}
    monkeypatch.setattr(discovery, "_public_postings", AsyncMock(return_value=([official], len(discovery.BOARDS))))
    source = AsyncMock(return_value=([lead, duplicate, wrong_city], 2))
    monkeypatch.setattr(discovery, "_tracker_postings", source)
    result = asyncio.run(discovery.search_companies("Software Developer", ["Bengaluru", "Hyderabad"], include_trackers=True))
    assert result["trackersChecked"] == 2
    assert [row["name"] for row in result["companies"]] == ["Example Tech", "Another Tech"]
    assert result["companies"][0]["contacts"] == [official["contact"]]
    assert result["companies"][1]["contacts"] == []
    assert result["companies"][1]["availability"] == "check_on_company_site"
    direct = asyncio.run(discovery.search_companies("Software Developer", ["Bengaluru", "Hyderabad"]))
    assert [row["name"] for row in direct["companies"]] == ["Example Tech"]
    assert source.await_count == 1
