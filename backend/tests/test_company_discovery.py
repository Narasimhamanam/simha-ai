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
