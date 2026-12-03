import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import dns.resolver
import httpx

from services import company_discovery as discovery, contact_enrichment as contact
from services.job_research import enrich_matches, opening_fields

LISTING = "https://stripe.com/jobs/listing/321"
SOURCE = "https://stripe.com/careers"
ADDRESS = "careers@stripe.com"
ROW = {"name": "Stripe", "title": "Software Engineer", "location": "Bengaluru / Hybrid",
       "url": LISTING, "source": "Greenhouse", "skillsText": "Python and Docker"}
OFFICIAL_HTML = "<p>For all current positions, send your résumé to <a href='mailto:careers@stripe.com'>our careers team</a>.</p>"


def test_application_instructions_require_role_scope_and_not_generic_contact():
    source = "https://stripe.com/contact"
    body = """
    <p>Send your résumé to hiring@stripe.com for the Senior Software Engineer role.</p>
    <p>For support, send your résumé to recruiting@stripe.com for all open positions.</p>
    <p>Send your résumé to hr@stripe.com for potential future openings.</p>
    <p>Send your résumé to person@stripe.com for our current openings.</p>
    <p>Send your résumé to jobs@elsewhere.example for all current openings.</p>
    <p>General enquiries: jobs@stripe.com.</p>
    """
    evidence = {source: contact._evidence(body, "stripe.com")}
    assert contact.matching_contact(evidence, "Software Engineer") is None
    assert contact.matching_contact(evidence, "Senior Software Engineer")["email"] == "hiring@stripe.com"
    assert not contact.valid_application_email("hiring@stripe.com.example", "stripe.com")
    assert not contact.valid_application_email("careers..in@stripe.com", "stripe.com")


def test_mx_is_domain_level_and_unknown_is_distinct_from_absent(monkeypatch):
    monkeypatch.setattr(contact, "_MX_CACHE", {})
    monkeypatch.setattr(contact, "_public_dns_mx", AsyncMock(return_value="unknown"))
    resolver = AsyncMock(side_effect=[
        [SimpleNamespace(exchange="mail.stripe.com.")], [SimpleNamespace(exchange=".")],
        dns.resolver.LifetimeTimeout(timeout=0, errors=[]),
    ])
    monkeypatch.setattr(contact.dns.asyncresolver, "resolve", resolver)
    assert asyncio.run(contact.domain_mx_status("stripe.com")) == "mx_present"
    assert asyncio.run(contact.domain_mx_status("stripe.com")) == "mx_present"
    assert asyncio.run(contact.domain_mx_status("stripe.com", fresh=True)) == "no_mx"
    assert asyncio.run(contact.domain_mx_status("stripe.com", fresh=True)) == "unknown"
    assert asyncio.run(contact.domain_mx_status("outside.example")) == "invalid"
    assert resolver.await_count == 3


def test_enriched_employer_uses_fixed_paths_and_fresh_worker_recheck(monkeypatch):
    monkeypatch.setattr(contact, "_EVIDENCE_CACHE", {})
    seen = []
    page = OFFICIAL_HTML
    real_client = httpx.AsyncClient

    def response(request):
        url = str(request.url)
        seen.append(url)
        assert request.headers["cache-control"] == "no-cache"
        if url == SOURCE:
            return httpx.Response(200, text=page, headers={"content-type": "text/html"})
        if url == "https://stripe.com/contact":
            return httpx.Response(302, headers={"location": "https://outside.example/"})
        return httpx.Response(404)

    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(response), **kw))
    monkeypatch.setattr(contact, "domain_mx_status", AsyncMock(return_value="mx_present"))
    monkeypatch.setattr(discovery, "domain_mx_status", AsyncMock(return_value="mx_present"))
    monkeypatch.setattr(discovery, "_public_postings", AsyncMock(return_value=([ROW], 1)))
    monkeypatch.setattr(discovery, "_board_postings", AsyncMock(return_value=[ROW]))
    result = asyncio.run(discovery.search_companies("Software Developer", ["Bengaluru"], "Job"))
    row, = result["companies"]
    assert row["contact_email"] == ADDRESS
    assert row["email_source"] == SOURCE and row["apply_url"] == LISTING
    assert row["company_domain"] == "stripe.com" and row["outreach_channel"] == "direct_email"
    assert row["work_mode"] == "hybrid" and row["mail_domain_status"] == "mx_present"
    assert set(seen) == set(contact.approved_evidence_urls("Stripe"))
    draft = {"company": "Stripe", "listingTitle": "Software Engineer", "listingUrl": LISTING,
             "recipient": ADDRESS, "source": SOURCE}
    check = discovery.check_current_application_address
    assert asyncio.run(check("Software Developer", ["Bengaluru"], "Job", draft)) is True
    page = "<p>Our career help desk answers website questions.</p>"
    assert asyncio.run(check("Software Developer", ["Bengaluru"], "Job", draft)) is False
    assert seen.count(SOURCE) == 3
    assert asyncio.run(check("Software Developer", ["Bengaluru"], "Job",
                             {**draft, "source": "https://outside.example"})) is False
    assert "https://outside.example/" not in seen


def test_provider_denial_and_candidates_do_not_authorize_automatic_application(monkeypatch):
    monkeypatch.setenv("HUNTER_API_KEY", "mock-key")
    monkeypatch.setenv("APOLLO_API_KEY", "mock-key")
    observed = []
    real_client = httpx.AsyncClient

    def response(request):
        assert request.headers["x-api-key"] == "mock-key"
        observed.append(request.url.host)
        if request.url.host == "api.apollo.io":
            return httpx.Response(403)
        assert request.url.params["domain"] == "stripe.com"
        return httpx.Response(200, json={"data": {"domain": "stripe.com", "emails": [
            {"value": ADDRESS}, {"value": "private.person@stripe.com"}, {"value": "hiring@outside.example"},
        ]}})

    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(response), **kw))
    monkeypatch.setattr(discovery, "_public_postings", AsyncMock(return_value=([ROW], 1)))
    monkeypatch.setattr(contact, "employer_contact_pages", AsyncMock(return_value={}))
    result = asyncio.run(discovery.search_companies("Software Developer", ["Bengaluru"], "Job", include_provider_leads=True))
    row, = result["companies"]
    assert row["outreach_channel"] == "portal_only"
    assert row["contact_email"] is None and row["contacts"] == []
    lead, = row["provider_leads"]
    assert lead["email"] == ADDRESS and lead["source"] == "Hunter" and lead["permission"] == "not_authorized"
    assert set(observed) == {"api.apollo.io", "api.hunter.io"}


def test_resume_match_distinguishes_no_evidence_from_no_matching_skills():
    baseline = {"name": "Stripe", "url": LISTING, "title": "Engineer", "location": "Pune"}
    rows, _ = enrich_matches([
        {**baseline, "listingSkills": ["Docker", "Python"]},
        {**baseline, "listingSkills": ["Java"]},
        {**baseline, **opening_fields(baseline)},
    ], "Experience deploying Python projects")
    assert [(row["match_score"], row["matched_skills"]) for row in rows] == [(50, ["Python"]), (0, []), (None, [])]



def test_dns_fallback_uses_only_public_domain_and_checks_an_mx_answer(monkeypatch):
    monkeypatch.setattr(contact, "_MX_CACHE", {})
    monkeypatch.setattr(contact.dns.asyncresolver, "resolve",
                        AsyncMock(side_effect=dns.resolver.LifetimeTimeout(timeout=0, errors=[])))
    real_client = httpx.AsyncClient
    data = {"Status": 0, "Question": [{"name": "stripe.com.", "type": 15}],
            "Answer": [{"name": "stripe.com.", "type": 15, "data": "10 mail.stripe.com."}]}

    def response(request):
        assert request.url.host == "dns.google"
        assert dict(request.url.params) == {"name": "stripe.com", "type": "MX", "edns_client_subnet": "0.0.0.0/0"}
        return httpx.Response(200, json=data)

    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(response), **kw))
    assert asyncio.run(contact.domain_mx_status("stripe.com", fresh=True)) == "mx_present"
    data["Answer"][0]["data"] = "0 ."
    assert asyncio.run(contact.domain_mx_status("stripe.com", fresh=True)) == "no_mx"
    data["Status"] = 2
    assert asyncio.run(contact.domain_mx_status("stripe.com", fresh=True)) == "unknown"
