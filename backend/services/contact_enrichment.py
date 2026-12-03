"""Evidence-only contact enrichment; no SMTP or arbitrary-host requests."""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from urllib.parse import urlsplit

import dns.asyncresolver
import dns.exception
import dns.resolver
import httpx

from services.official_career_sources import EXTRA_CAREER_PAGES, _Document

EMPLOYER_DOMAINS = {
    "Stripe": "stripe.com", "Zscaler": "zscaler.com", "Razorpay": "razorpay.com",
    "Datadog": "datadoghq.com", "GitLab": "gitlab.com", "Twilio": "twilio.com",
    "SAFE Security": "safe.security", "Endpoint Clinical": "endpointclinical.com",
    "Invoay": "invoay.com", "Gagan APPS": "gaganapps.in",
    "Breeur Solutions": "breeur.com", "GIRI Tech Services": "giritechservices.in",
    **{name: urlsplit(url).hostname.removeprefix("www.") for name, url in EXTRA_CAREER_PAGES},
}
_ORIGINS = {name: f"https://{domain}" for name, domain in EMPLOYER_DOMAINS.items()}
_ORIGINS.update({name: "https://" + urlsplit(url).netloc for name, url in EXTRA_CAREER_PAGES})
_ORIGINS.update({"GIRI Tech Services": "https://www.giritechservices.in",
                 "Breeur Solutions": "https://www.breeur.com"})
_PAGE_PATHS = ("/careers", "/jobs", "/contact", "/about", "/team")
_MAX_HTML = 300_000
_MAIL = re.compile(r"(?<![\w.+-])[a-z0-9][a-z0-9_+%-]*(?:\.[a-z0-9_+%-]+)*@[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.I)
_GENERIC = re.compile(r"^(?:hr|jobs?|careers?|hiring|recruit(?:ing|ment)?|talent(?:[.-]acquisition)?)(?:[-.](?:india|in))?$", re.I)
_NOT_APPLY = re.compile(r"\b(?:privacy|support|scam|accommodat\w*|security|unsubscribe|do not|don't|cannot|not accept|unsolicited|never|future openings|open application|general enquiries|general inquiries)\b", re.I)
_APPLY = re.compile(r"\b(?:(?:send|email|submit) (?:us )?(?:your |a |the )?(?:updated )?(?:r[eé]sum[eé]|cv|application)|apply (?:via|by) email)\b", re.I)
_ALL_ROLES = re.compile(r"\b(?:any|all|each) (?:of (?:our |the )?)?(?:current |open |listed )?(?:positions?|roles?|openings?|vacancies)\b|\b(?:for|to) (?:these |our )?(?:current|listed|open) (?:positions?|roles?|openings?|vacancies)\b", re.I)
_MX_CACHE: dict[str, tuple[float, str]] = {}
_EVIDENCE_CACHE: dict[str, tuple[float, dict[str, list[tuple[str, str]]]]] = {}
_LOOKUP_DISABLED = {"LivingAI Solutions", "Clobrix", "Tekksol Global"}
_DOH = "https://dns.google/resolve"
_HUNTER = "https://api.hunter.io/v2/domain-search"
_APOLLO = "https://api.apollo.io/api/v1/contacts/search"


def employer_domain(company: str) -> str:
    return EMPLOYER_DOMAINS.get(company, "")


def valid_application_email(address: str, domain: str, *, generic=False) -> bool:
    if not isinstance(address, str) or not domain or len(address) > 254 or not _MAIL.fullmatch(address):
        return False
    local, found = address.casefold().rsplit("@", 1)
    return (len(local) <= 64 and found == domain
            and not re.search(r"support|noreply|no-reply|abuse|privac|accommodat|press|legal|security", local)
            and (not generic or bool(_GENERIC.fullmatch(local))))


async def domain_mx_status(domain: str, *, fresh=False) -> str:
    """MX is domain-level evidence only; it never proves a mailbox exists."""
    if not domain or domain not in EMPLOYER_DOMAINS.values():
        return "invalid"
    now = time.monotonic()
    cached = _MX_CACHE.get(domain)
    if not fresh and cached and cached[0] > now:
        return cached[1]
    try:
        answers = await dns.asyncresolver.resolve(domain, "MX", lifetime=1.5)
        status = "mx_present" if any(str(answer.exchange).strip(".") for answer in answers) else "no_mx"
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        status = "no_mx"
    except (dns.exception.DNSException, OSError, ValueError):
        status = await _public_dns_mx(domain)
    _MX_CACHE[domain] = (now + (600 if status != "unknown" else 35), status)
    return status


def _evidence(document: str, domain: str) -> list[tuple[str, str]]:
    parser = _Document()
    parser.feed(document)
    parser.close()
    rows = set()
    for node in parser.root.nodes():
        if node.tag not in {"p", "li", "dd"}:
            continue
        text = node.text()
        if len(text) > 700 or _NOT_APPLY.search(text) or not _APPLY.search(text):
            continue
        matches = {e.casefold() for e in _MAIL.findall(text)}
        for part in node.nodes():
            href = part.attrs.get("href") or ""
            if part.tag == "a" and href.casefold().startswith("mailto:"):
                matches.add(href[7:].partition("?")[0].strip().casefold())
        if len(matches) != 1:
            continue
        email = next(iter(matches))
        if valid_application_email(email, domain, generic=True):
            rows.add((email, text))
    return sorted(rows)


async def _bounded(client, method, url, *, content_type, limit, **kwargs) -> bytes:
    data = bytearray()
    async with client.stream(method, url, follow_redirects=False, **kwargs) as response:
        response.raise_for_status()
        if content_type not in response.headers.get("content-type", "").casefold():
            raise ValueError("Unexpected source content type")
        declared = response.headers.get("content-length")
        if declared and int(declared) > limit:
            raise ValueError("Source response too large")
        async for chunk in response.aiter_bytes(chunk_size=16000):
            if len(data) + len(chunk) > limit:
                raise ValueError("Source response too large")
            data.extend(chunk)
    return bytes(data)


async def _public_dns_mx(domain: str) -> str:
    # Only an allowlisted public domain is disclosed (never the candidate, email
    # local part, or résumé). The system resolver remains the first choice.
    try:
        async with asyncio.timeout(11):
            async with httpx.AsyncClient(timeout=httpx.Timeout(9, connect=8), follow_redirects=False) as client:
                payload = json.loads(await _bounded(
                    client, "GET", _DOH, content_type="application/json", limit=16000,
                    params={"name": domain, "type": "MX", "edns_client_subnet": "0.0.0.0/0"},
                ))
    except (TimeoutError, httpx.HTTPError, ImportError, OSError, ValueError, LookupError):
        return "unknown"
    if not isinstance(payload, dict) or payload.get("TC") or payload.get("Status") not in (0, 3):
        return "unknown"
    questions = payload.get("Question")
    if not isinstance(questions, list) or not any(
        isinstance(row, dict) and isinstance(row.get("name"), str)
        and row["name"].rstrip(".").casefold() == domain and row.get("type") == 15
        for row in questions
    ):
        return "unknown"
    if payload["Status"] == 3:
        return "no_mx"
    answers = payload.get("Answer", [])
    if not isinstance(answers, list):
        return "unknown"
    return "mx_present" if any(
        isinstance(row, dict) and row.get("type") == 15 and isinstance(row.get("data"), str)
        and re.fullmatch(r"[0-9]+\s+(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]+\.?", row["data"])
        for row in answers
    ) else "no_mx"


def eligible_lookup(company: str) -> bool:
    return bool(employer_domain(company)) and company not in _LOOKUP_DISABLED


def approved_evidence_urls(company: str) -> tuple[str, ...]:
    if not eligible_lookup(company):
        return ()
    return tuple(_ORIGINS[company] + path for path in _PAGE_PATHS)


async def employer_contact_pages(client, company: str, *, source=None) -> dict:
    urls = approved_evidence_urls(company)
    if source is not None and source not in urls:
        return {}
    now = time.monotonic()
    cache = _EVIDENCE_CACHE.get(company)
    if source is None and cache and cache[0] > now:
        return cache[1]

    async def one(url):
        try:
            async with asyncio.timeout(3.2):
                body = await _bounded(client, "GET", url, content_type="text/html", limit=_MAX_HTML,
                                      headers={"Cache-Control": "no-cache", "Pragma": "no-cache"})
            return _evidence(body.decode("utf-8", errors="replace"), employer_domain(company))
        except (TimeoutError, httpx.HTTPError, OSError, ValueError, LookupError):
            return []

    if source is not None:
        return {source: await one(source)}
    outcomes = await asyncio.gather(*(one(url) for url in urls))
    result = dict(zip(urls, outcomes))
    if urls:
        _EVIDENCE_CACHE[company] = (now + (420 if any(outcomes) else 50), result)
    return result


def matching_contact(evidence: dict, listing_title: str) -> dict | None:
    title = " ".join(listing_title.lower().split())
    if len(title) < 3:
        return None
    title_mention = re.compile(
        r'\b(?:apply for|for (?:the |our |this )?)\s*["“]?' + re.escape(title)
        + r'(?:\s+(?:position|role|opening))?(?=["”.,:;!?]|\s+(?:to|at|by|via)\b|$)', re.I,
    )
    choices = [(email, url) for url, matches in evidence.items() for email, statement in matches
               if _ALL_ROLES.search(statement) or title_mention.search(statement)]
    if len({email for email, _ in choices}) != 1:
        return None
    email, source = choices[0]
    return {"email": email, "name": "", "source": source, "includeRoleInSubject": True,
            "evidence": "official_employer_application_instructions"}


async def enrich_official_postings(rows: list[dict]) -> list[dict]:
    """Limited discovery-time lookup for current official listings only."""
    approved = {}
    needs_evidence = tuple(dict.fromkeys(job["name"] for job in rows
        if eligible_lookup(job["name"]) and not job.get("contact") and not job.get("trackerUrl")))[:6]
    if needs_evidence:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(6, connect=4), follow_redirects=False) as client:
                lookup = await asyncio.gather(*(employer_contact_pages(client, company) for company in needs_evidence))
            approved = dict(zip(needs_evidence, lookup))
        except (ImportError, OSError, ValueError):
            pass

    prepared = []
    for row in rows:
        domain = employer_domain(row["name"])
        if not domain or row.get("trackerUrl"):
            # Fixed adapters always provide a known employer. An unknown row never becomes eligible.
            prepared.append({**row, "contact": None})
            continue
        contact = row.get("contact") or matching_contact(approved.get(row["name"], {}), row["title"])
        if contact and not valid_application_email(contact.get("email"), domain):
            contact = None
        prepared.append({**row, "contact": contact})

    domains = tuple(dict.fromkeys(employer_domain(row["name"]) for row in prepared if row.get("contact")))
    states = dict(zip(domains, await asyncio.gather(*(domain_mx_status(domain) for domain in domains))))
    return [{**row, "contact": (
                {**row["contact"], "mailDomainStatus": "mx_present"}
                if row.get("contact") and states.get(employer_domain(row["name"])) == "mx_present" else None),
             "mailDomainStatus": states.get(employer_domain(row["name"])),
             "publishedContact": row.get("contact")}
            for row in prepared]


async def provider_leads(company: str) -> list[dict]:
    """Opt-in provider suggestions are not employer application permission."""
    domain = employer_domain(company)
    hunter = os.getenv("HUNTER_API_KEY", "").strip()
    apollo = os.getenv("APOLLO_API_KEY", "").strip()
    if not domain or not (hunter or apollo):
        return []

    async def candidates(client, label, endpoint, method, **kwargs):
        try:
            async with asyncio.timeout(3):
                data = json.loads(await _bounded(client, method, endpoint, content_type="application/json",
                                                 limit=60_000, **kwargs))
        except (TimeoutError, httpx.HTTPError, OSError, ValueError, LookupError):
            return []
        if not isinstance(data, dict):
            return []
        if label == "Hunter":
            block = data.get("data")
            items = block.get("emails") if isinstance(block, dict) and block.get("domain") == domain else None
        else:
            items = data.get("contacts")
        if not isinstance(items, list):
            return []
        result = []
        for item in items[:8]:
            if not isinstance(item, dict):
                continue
            value = item.get("value") if label == "Hunter" else item.get("email")
            if not valid_application_email(value, domain, generic=True):
                continue
            result.append({"email": value.casefold(), "source": label, "permission": "not_authorized",
                           "mailboxStatus": "not_verified", "source_url": (
                               "https://hunter.io/api-documentation#domain-search" if label == "Hunter"
                               else "https://docs.apollo.io/reference/search-for-contacts")})
        return result[:2]

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(6, connect=4), follow_redirects=False) as client:
            calls = []
            if hunter:
                calls.append(candidates(client, "Hunter", _HUNTER, "GET", params={"domain": domain, "limit": 5,
                             "type": "generic"}, headers={"X-API-KEY": hunter}))
            if apollo:
                calls.append(candidates(client, "Apollo", _APOLLO, "POST",
                             json={"q_keywords": domain, "per_page": 5}, headers={"X-API-KEY": apollo}))
            return [lead for leads in await asyncio.gather(*calls) for lead in leads]
    except (ImportError, OSError, ValueError):
        return []
