"""Find matching public job postings from a bounded set of employer ATS feeds."""

import asyncio
import logging
import html
from html.parser import HTMLParser
import re
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from typing import NamedTuple, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from services.contact_enrichment import (
    approved_evidence_urls, domain_mx_status, employer_contact_pages, employer_domain,
    enrich_official_postings, matching_contact, provider_leads, valid_application_email,
)
from services.job_preferences import IST, extract_opening_eligibility
from services.job_research import find_skills, opening_fields, published_compensation
from services.official_career_sources import EXTRA_CAREER_PAGES, fetch_official_careers

log = logging.getLogger("uvicorn.error")


class Board(NamedTuple):
    company: str
    provider: str
    slug: str


BOARDS = (
    Board("Stripe", "Greenhouse", "stripe"),
    Board("Zscaler", "Greenhouse", "zscaler"),
    Board("Razorpay", "Greenhouse", "razorpaysoftwareprivatelimited"),
    Board("Datadog", "Greenhouse", "datadog"),
    Board("GitLab", "Greenhouse", "gitlab"),
    Board("Twilio", "Greenhouse", "twilio"),
    Board("SAFE Security", "Lever", "safe"),
    Board("Endpoint Clinical", "Lever", "endpointclinical"),
    Board("Invoay", "Official careers", "https://invoay.com/career/"),
    Board("Gagan APPS", "Official careers", "https://gaganapps.in/career"),
    Board("Breeur Solutions", "Official careers", "https://www.breeur.com/careers/"),
    Board("GIRI Tech Services", "Official careers", "https://www.giritechservices.in/hiring.html"),
    *(Board(name, "Employer careers", url) for name, url in EXTRA_CAREER_PAGES),
)
# Only employer-controlled domains. Do not use ATS privacy/support contacts or guess addresses.
_COMPANY_DOMAINS = {
    "Stripe": "stripe.com", "Zscaler": "zscaler.com", "Razorpay": "razorpay.com",
    "Datadog": "datadoghq.com", "GitLab": "gitlab.com", "Twilio": "twilio.com",
    "SAFE Security": "safe.security", "Endpoint Clinical": "endpointclinical.com",
    "Invoay": "invoay.com", "Gagan APPS": "gaganapps.in",
    "Breeur Solutions": "breeur.com", "GIRI Tech Services": "giritechservices.in",
}
_EMAIL = re.compile(r"(?<![\w.+-])[A-Z0-9][A-Z0-9._%+-]{0,63}@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_RECRUITMENT = re.compile(r"\b(?:apply by email|apply (?:via|by sending)|(?:send|email|submit|forward|share) (?:us )?(?:(?:a copy of|your|a|the) )?(?:(?:updated|current) )?(?:résumé|resume|cv|application)|to apply[,:]?)\b", re.I)
_NOT_APPLICATION = re.compile(r"accommodat|disabilit|privacy|fraud|scam|do not|please note|will not|never|security (?:issue|incident)|(?:unable|cannot) to apply", re.I)


class _JobText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip += 1
        if tag in {"p", "li", "div", "br"}:
            self.parts.append("\n")
        if tag == "a" and not self.skip:
            attrs = dict(attrs)
            protected = attrs.get("data-cfemail") or ""
            if re.fullmatch(r"[0-9a-fA-F]{6,516}", protected) and len(protected) % 2 == 0:
                encoded = bytes.fromhex(protected)
                try:
                    self.parts.append(" " + bytes(n ^ encoded[0] for n in encoded[1:]).decode("ascii") + " ")
                except UnicodeError:
                    pass
            href = attrs.get("href") or ""
            if href.lower().startswith("mailto:"):
                self.parts.append(" " + href[7:].split("?", 1)[0] + " ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1
        if tag in {"p", "li", "div"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def published_application_contact(company: str, description: str, url: str) -> dict | None:
    expected = _COMPANY_DOMAINS.get(company)
    host = urlsplit(url).hostname if url else None
    if (not expected or not description or not host or not (
        host == expected or host.endswith("." + expected)
        or host in {"boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co"}
    )):
        return None
    parser = _JobText()
    try:
        parser.feed(html.unescape(description[:60000]))
    except (ValueError, AssertionError):
        return None
    # When applying via a website is the only supported route, never use its general contact inbox.
    matches = set()
    for line in "".join(parser.parts).splitlines():
        if not _RECRUITMENT.search(line) or _NOT_APPLICATION.search(line):
            continue
        for match in _EMAIL.finditer(line):
            address = match.group().lower()
            local, domain = address.rsplit("@", 1)
            if domain == expected and not re.search(r"privacy|security|support|abuse|noreply|no-reply|legal|accessibility|accommodat|press", local):
                matches.add(address)
    if len(matches) != 1:
        return None
    return {"email": matches.pop(), "name": "", "source": url}


_CITY_ALIASES = {
    "bengaluru": ("bangalore",),
    "gurugram": ("gurgaon",),
    "mumbai": ("bombay",),
    "chennai": ("madras",),
    "kolkata": ("calcutta",),
    "kochi": ("cochin",),
    "thiruvananthapuram": ("trivandrum",),
    "visakhapatnam": ("vizag",),
    "vadodara": ("baroda",),
    "noida": ("greater noida",),
    "new delhi": ("delhi",),
    "delhi": ("new delhi",),
}
_CACHE_TTL = 480
_cache: tuple[float, list[dict], int] | None = None
_refresh_lock = asyncio.Lock()
_tracker_cache: tuple[float, list[dict], int] | None = None
_tracker_lock = asyncio.Lock()
_INTERNSHIP = re.compile(r"\b(intern|internship|co-op|apprentice|apprenticeship)s?\b", re.I)
_SOFTWARE = re.compile(r"\b(software|sde|backend|frontend|full stack|full-stack)\b", re.I)
_GENERIC = {"engineer", "engineering", "developer", "development", "intern", "internship", "job", "role", "senior", "junior"}


def _matches_city(text: str, city: str) -> bool:
    city = city.casefold()
    return any(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", text.casefold())
               for alias in (city, *_CITY_ALIASES.get(city, ())))


def _matches_role(title: str, role: str) -> bool:
    terms = re.findall(r"[a-z0-9]+", role.casefold())
    title_words = set(re.findall(r"[a-z0-9]+", title.casefold()))
    exact = " ".join(terms)
    if exact and re.search(rf"\b{re.escape(exact)}\b", " ".join(re.findall(r"[a-z0-9]+", title.casefold()))):
        return True
    if exact in {"software developer", "software engineer", "software development engineer", "swe", "sde"}:
        return bool(_SOFTWARE.search(title)) and bool(title_words & {"engineer", "developer", "sde", "engineering", "development"})
    applicable = set(terms) - _GENERIC
    return bool(applicable) and applicable <= title_words


def _safe_url(value):
    if not isinstance(value, str) or not value or len(value) > 2048:
        return ""
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    return value if url.scheme == "https" and url.hostname and url.username is None and url.password is None else ""


def _trusted_board_url(board: Board, value) -> str:
    """Display a feed's own listing URLs; a shared ATS host alone isn't employer provenance."""
    safe = _safe_url(value)
    if not safe:
        return ""
    parsed = urlsplit(safe)
    host = parsed.hostname
    expected = employer_domain(board.company) or _COMPANY_DOMAINS.get(board.company)
    if (parsed.netloc.casefold() != host or any(char.isspace() for char in safe)
            or "\\" in safe):
        return ""
    if expected and (host == expected or host.endswith("." + expected)):
        return safe
    allowed_hosts = ({"boards.greenhouse.io", "job-boards.greenhouse.io"}
                     if board.provider == "Greenhouse" else {"jobs.lever.co"})
    if host in allowed_hosts and parsed.path.split("/")[1:2] == [board.slug]:
        return safe
    return ""


_IGNORED_ATTRIBUTION = frozenset({"gh_src", "gclid", "fbclid", "lever-source", "lever-origin"})


def _canonical_listing_url(value: str) -> str:
    # Preserve requisition IDs, unknown query parameters, and anchor-based listings.
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").casefold()
        if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
            host = "job-boards.greenhouse.io"
        kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=50)
                if not (k.casefold().startswith("utm_") or k.casefold() in _IGNORED_ATTRIBUTION)]
        query = urlencode(kept)
    except ValueError:
        return value
    return urlunsplit((parts.scheme.casefold(), host, parts.path.rstrip("/") or "/", query, parts.fragment))


_FEE_REQUEST = re.compile(
    r"\b(?:applicants? must |candidates? must |please |required to )"
    r"(?:pay|submit|transfer|deposit)\b.{0,80}\b(?:application|processing|registration|recruitment|interview) fee\b"
    r"|\b(?:application|registration|recruitment|interview) fee (?:of|is required)\b", re.I)
_NEGATED_RISK = re.compile(r"\b(?:never|don.t|do not|does not|not required|no|scam|fraud)\b", re.I)
_SENSITIVE_REQUEST = re.compile(
    r"\b(?:email|send|share|submit|upload)\b.{0,70}\b(?:aadhaar|passport scan|bank account details)\b"
    r".{0,50}\b(?:to apply|with your application|before (?:the )?interview)\b", re.I)


def _listing_risk_flags(row: dict) -> list[dict]:
    excerpt = row.get("skillsText")
    if not isinstance(excerpt, str) or not excerpt.strip():
        return []
    parser = _JobText()
    try:
        parser.feed(html.unescape(excerpt[:5000]))
    except (ValueError, AssertionError):
        return []
    flags = {}
    for line in "".join(parser.parts).splitlines():
        if _NEGATED_RISK.search(line):
            continue
        if _FEE_REQUEST.search(line):
            flags["application_fee_requested"] = "The job description appears to request an application fee. Verify the requirement with the employer before paying."
        if _SENSITIVE_REQUEST.search(line):
            flags["early_sensitive_document_request"] = "The job description appears to request sensitive information early. Verify the requirement before sharing anything."
    return [{"code": code, "message": msg, "sourceUrl": row["url"]} for code, msg in flags.items()]

async def _official_html(client: httpx.AsyncClient, url: str) -> str:
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        if "html" not in response.headers.get("content-type", ""):
            raise ValueError("Unexpected official careers response")
        chunks = bytearray()
        async for chunk in response.aiter_bytes():
            chunks.extend(chunk)
            if len(chunks) > 600_000:
                raise ValueError("Official careers page exceeds size limit")
        return chunks.decode(response.encoding or "utf-8", errors="replace")


async def _official_postings(client: httpx.AsyncClient, board: Board) -> list[dict]:
    document = await _official_html(client, board.slug)
    if board.company == "Invoay":
        # Each job preview binds its title, location and URL in one bounded element.
        contact_block = re.search(r"How do I apply for a job at Invoay[?]</summary>(.*?)</details>", document, re.I | re.S)
        contact = (published_application_contact(board.company, contact_block[1], board.slug)
                   if contact_block and "any open role" in contact_block[1].lower() else None)
        matches = re.findall(
            r'class="job-preview[^"]*".*?<h5><a href="(https://invoay[.]com/job/[a-z0-9/-]+)"[^>]*>'
            r'<span>([^<]+)</span></a></h5>\s*<div[^>]+job-additional-information[^>]*>\s*<span>([^<]+)</span>',
            document, re.S,
        )
        return [dict(name=board.company, title=html.unescape(title).strip()[:240],
                     location=html.unescape(location).strip()[:240], url=url, source=board.provider,
                     contact=contact) for url, title, location in matches[:80]]

    if board.company == "Breeur Solutions":
        # Only role cards in the open-roles section; email requires a role-specific mailto.
        section = re.search(r"Roles open now[.]</h2>(.*?)</section>", document, re.S | re.I)
        if not section:
            return []
        matches = re.findall(
            r'<div class="job rv"><h3>([^<]+)</h3><div><span class="tag">([^<]+)</span></div>'
            r'(.*?)(?=<div class="job rv">|\Z)', section[1], re.S | re.I,
        )
        result = []
        for title, location, card in matches[:20]:
            addresses = re.findall(
                r'<a[^>]*href="mailto:([^"?]+)[^"]*"[^>]*>Apply for This Position', card, re.I,
            )
            contact = (published_application_contact(board.company, "Apply by email: " + addresses[0], board.slug)
                       if len(set(addresses)) == 1 else None)
            if contact:
                contact["includeRoleInSubject"] = True
            result.append(dict(name=board.company, title=html.unescape(title).strip(),
                               location=html.unescape(location).strip(), url=board.slug,
                               source=board.provider, contact=contact))
        return result

    if board.company == "GIRI Tech Services":
        markets = re.search(r">\s*Bengaluru\s*(?:&amp;|&)\s*Kolkata\s*</li>", document, re.I)
        role = re.search(
            r'id="job-3".*?<span class="gt-job-title">(Software Developer Intern)</span>'
            r'<span class="gt-job-meta"><span>Internship</span><span>[1-9][0-9]* openings?</span>'
            r'(?:(?!id="job-[0-9]+").){0,12000}?<small class="gt-job-note">(.{1,500}?)</small>',
            document, re.S | re.I,
        )
        if not markets or not role:
            return []
        url = board.slug + "#job-3"
        contact = published_application_contact(board.company, role[2], url)
        return [dict(name=board.company, title=role[1], location="Bengaluru / Kolkata (confirm location)",
                     url=url, source=board.provider, contact=contact)]

    links = set(re.findall(r'href="(/career/[a-z]{2,6}-[0-9]{4}-[0-9]{2})"', document, re.I))
    async def job(path):
        url = urljoin(board.slug, path)
        page = await _official_html(client, url)
        title = re.search(r"<h1[^>]*>([^<]+)</h1>", page, re.I)
        location = re.search(r"(?:Hybrid|On-site|Onsite)\s*(?:&middot;|·)\s*([A-Za-z /]+)<", page, re.I)
        if not title or not location:
            return None
        return dict(name=board.company, title=html.unescape(title[1]).strip()[:240],
                    location=location[1].strip()[:240], url=url, source=board.provider, contact=None)

    results = await asyncio.gather(*(job(path) for path in sorted(links)[:10]), return_exceptions=True)
    return [row for row in results if isinstance(row, dict)]


async def _board_postings(client: httpx.AsyncClient, board: Board) -> list[dict]:
    if board.provider == "Employer careers":
        return await fetch_official_careers(client, board.company, board.slug)
    if board.provider == "Official careers":
        return await _official_postings(client, board)
    if board.provider == "Greenhouse":
        response = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{board.slug}/jobs", params={"content": "true"})
    else:
        response = await client.get(f"https://api.lever.co/v0/postings/{board.slug}", params={"mode": "json"})
    response.raise_for_status()
    data = response.json()
    items = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("Unexpected job feed")
    result = []
    for row in items[:2000]:
        if not isinstance(row, dict):
            continue
        if board.provider == "Greenhouse":
            title = row.get("title")
            loc = row.get("location") or {}
            location = loc.get("name", "") if isinstance(loc, dict) else ""
            url = _trusted_board_url(board, row.get("absolute_url"))
            description = row.get("content")
        else:
            cat = row.get("categories") or {}
            if not isinstance(cat, dict):
                continue
            title = row.get("text")
            label = cat.get("location") or ""
            extra = cat.get("allLocations")
            location = " · ".join(str(x) for x in [label, *(extra if isinstance(extra, list) else [])] if x)
            url = _trusted_board_url(board, row.get("hostedUrl"))
            lists = row.get("lists")
            description = "\n".join(str(item or "") for item in (
                row.get("description"), row.get("additional"),
                *((part.get("content") for part in lists[:25] if isinstance(part, dict)) if isinstance(lists, list) else ()),
            ))
        if isinstance(title, str) and title.strip() and isinstance(location, str) and location.strip() and url:
            result.append({"name": board.company, "title": title.strip()[:240],
                           "location": location.strip()[:240], "url": url,
                           "source": board.provider,
                           "contact": published_application_contact(board.company, description, url)
                           if isinstance(description, str) else None,
                           "skillsText": description[:5000] if isinstance(description, str) else "",
                           "compensation": published_compensation(description) if isinstance(description, str) else "",
                           "compensationSource": url})
    return result


async def _fetch_boards(client: httpx.AsyncClient, boards=BOARDS, *, deadline: float = 15) -> list:
    """Limit burst traffic and retain completed results even if some sources stall."""
    gate = asyncio.Semaphore(4)
    ordered = sorted(boards, key=lambda board: board.provider != "Employer careers")

    async def get_board(board):
        async with gate:
            return await asyncio.wait_for(_board_postings(client, board), timeout=7)

    tasks = [asyncio.create_task(get_board(board)) for board in ordered]
    if not tasks:
        return []
    try:
        _, pending = await asyncio.wait(tasks, timeout=deadline)
        for task in pending:
            task.cancel()
        return await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()


async def _public_postings() -> tuple[list[dict], int]:
    global _cache
    now = time.monotonic()
    if _cache and _cache[0] > now:
        return _cache[1:]
    async with _refresh_lock:
        now = time.monotonic()
        if _cache and _cache[0] > now:
            return _cache[1:]
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), follow_redirects=False) as client:
                outcomes = await _fetch_boards(client)
        except (ImportError, OSError, ValueError) as exc:
            log.warning("Public employer board client unavailable (%s)", type(exc).__name__)
            _cache = (now + 60, [], 0)
            return [], 0
        rows = []
        checked_at = datetime.now(timezone.utc).isoformat()
        completed = 0
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                log.info("Public employer board temporarily unavailable (%s)", type(outcome).__name__)
            else:
                rows.extend({**row, "listingCheckedAt": checked_at} for row in outcome)
                completed += 1
        # Recheck partial failures sooner and never present stale ads as current.
        _cache = (now + (_CACHE_TTL if completed == len(BOARDS) else 60), rows, completed)
        return rows, completed


async def _tracker_postings() -> tuple[list[dict], int]:
    """Cache public tracker leads independently; draft preparation uses official data only."""
    from services.job_tracker_sources import fetch_tracker_postings

    global _tracker_cache
    now = time.monotonic()
    if _tracker_cache and _tracker_cache[0] > now:
        return _tracker_cache[1:]
    async with _tracker_lock:
        now = time.monotonic()
        if _tracker_cache and _tracker_cache[0] > now:
            return _tracker_cache[1:]
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), follow_redirects=False) as client:
                rows, checked = await asyncio.wait_for(fetch_tracker_postings(client), timeout=9)
        except (TimeoutError, httpx.HTTPError, ImportError, OSError, ValueError) as exc:
            log.info("India tracker sources temporarily unavailable (%s)", type(exc).__name__)
            rows, checked = [], 0
        _tracker_cache = (now + (_CACHE_TTL if checked else 60), rows, checked)
        return rows, checked


def _company_key(company: str) -> str:
    return re.sub(r"[^a-z0-9]", "", company.casefold())


def _listing_key(row: dict) -> tuple[str, str, str]:
    # Some employers use a single job-board URL for several distinct roles.
    # The same opening in multiple cities is still one listing.
    return (_company_key(row["name"]), " ".join(row["title"].casefold().split()), _canonical_listing_url(row["url"]))


def _matches_campaign(row: dict, role: str, locations: list[str], goal: str) -> bool:
    return (bool(_INTERNSHIP.search(row["title"])) == (goal == "Internship")
            and _matches_role(row["title"], role)
            and any(_matches_city(row["location"], city) for city in locations))


_PAID_STIPEND = re.compile(r"\b(?:paid (?:internship|stipend)|stipend (?:will be|is) (?:paid|provided|offered)|includes? a stipend)\b", re.I)
_UNPAID_STIPEND = re.compile(r"\b(?:unpaid (?:internship|position|role)|no (?:monthly )?stipend)\b", re.I)
_STIPEND_CONFLICT = re.compile(r"\b(?:unpaid|not paid|not provided|no stipend)\b", re.I)


def _stipend_status(job: dict) -> str | None:
    excerpt = str(job.get("skillsText") or "")[:5000]
    comp = str(job.get("compensation") or "")
    positive = _PAID_STIPEND.search(excerpt) or (
        "stipend" in comp.casefold() and re.search(r"[₹$€£]|\b(?:inr|rs\.?|paid|lpa)\b", comp, re.I)
        and not _STIPEND_CONFLICT.search(comp)
    )
    negative = _UNPAID_STIPEND.search(excerpt)
    if positive and not negative and not _STIPEND_CONFLICT.search(excerpt):
        return "paid"
    if negative and not positive:
        return "unpaid"
    return None


def _passes_evidence_filters(row, *, work_mode, fresher_only, graduation_year, max_internship_weeks, paid_only, deadline_within_days, today):
    reqs = {entry["kind"]: entry["value"] for entry in row.get("eligibility_requirements", [])}
    duration = row.get("internship_duration") or {}
    # Month-denominated evidence is conservatively rounded up using 31 days/month.
    weeks = (duration.get("value", 0) * 31 + 6) // 7 if duration.get("unit") == "month" else duration.get("value")
    if deadline_within_days is not None:
        try:
            deadline = date.fromisoformat(row.get("application_deadline") or "")
        except ValueError:
            return False
        if not today <= deadline <= today + timedelta(days=deadline_within_days):
            return False
    return (
        (not work_mode or row.get("work_mode") == work_mode)
        and (not fresher_only or reqs.get("freshers_eligible") is True)
        and (graduation_year is None or graduation_year in reqs.get("graduation_year", []))
        and (max_internship_weeks is None or (weeks is not None and weeks <= max_internship_weeks))
        and (not paid_only or row.get("stipend_status") == "paid")
    )


async def search_companies(
    role: str, locations: list[str], goal: str = "Internship",
    limit: int = 60, *, include_trackers: bool = False, include_provider_leads: bool = False,
    work_mode: str | None = None, fresher_only: bool = False, graduation_year: int | None = None,
    max_internship_weeks: int | None = None, paid_only: bool = False,
    deadline_within_days: int | None = None,
) -> dict:
    if include_trackers:
        (postings, boards_checked), (tracker_leads, trackers_checked) = await asyncio.gather(
            _public_postings(), _tracker_postings(),
        )
    else:
        postings, boards_checked = await _public_postings()
        tracker_leads, trackers_checked = [], 0
    postings = await enrich_official_postings([job for job in postings if _matches_campaign(job, role, locations, goal)])
    max_results = max(1, min(limit, 60))
    companies, seen = [], set()
    today = datetime.now(IST).date()
    # Prefer a current email result for the same listing, not other roles at the employer.
    stages = ([job for job in postings if job.get("contact")],
              [job for job in postings if not job.get("contact")], tracker_leads)
    for tier, jobs in enumerate(stages):
        buckets = {city: deque() for city in locations}
        for job in jobs:
            if not _matches_campaign(job, role, locations, goal):
                continue
            for city in buckets:
                if _matches_city(job["location"], city):
                    buckets[city].append(job)
        while any(buckets.values()) and len(companies) < max_results:
            for city, entries in buckets.items():
                while entries:
                    job = entries.popleft()
                    key = _listing_key(job)
                    if key in seen:
                        continue
                    row = {
                        "name": job["name"], "title": job["title"], "location": city, "url": job["url"],
                        "snippet": f"{job['title']} · {job['location']}", "source": job["source"],
                        "provenanceUrl": job["url"], "contacts": [job["contact"]] if tier == 0 else [],
                    }
                    if tier == 2:
                        row.update(trackerUrl=job["trackerUrl"], availability="check_on_company_site",
                                   listingStatus="unverified", contactStatus="unverified")
                    else:
                        row.update(listingStatus="listed",
                                   listingCheckedAt=job.get("listingCheckedAt"),
                                   contactStatus="published" if row["contacts"] else
                                       ("unverified" if job.get("publishedContact") else "not_published"))
                        if row["contacts"]:
                            contact = row["contacts"][0]
                            row["contactEvidence"] = {"kind": "employer_published",
                                                      "sourceUrl": contact["source"],
                                                      "mailDomainStatus": contact.get("mailDomainStatus")}
                        if risks := _listing_risk_flags(job):
                            row["riskFlags"] = risks
                        row.update(extract_opening_eligibility(job.get("skillsText") or ""))
                        if goal == "Internship":
                            row["stipend_status"] = _stipend_status(job)
                        skills = find_skills(job.get("skillsText") or "")
                        if skills:
                            row["listingSkills"] = skills
                        if job.get("compensation") and _safe_url(job.get("compensationSource")):
                            row.update(compensation=job["compensation"], compensationSource=job["compensationSource"])
                    row.update(opening_fields(row, domain=employer_domain(job["name"]) or job.get("domain"),
                                              location_detail=job["location"]))
                    if job.get("mailDomainStatus"):
                        row["mail_domain_status"] = job["mailDomainStatus"]
                    # Keep publication evidence separate when mail validation could
                    # not complete. This is never a send-capable contact field.
                    if tier != 2 and job.get("publishedContact") and not row["contacts"]:
                        row["published_email_source"] = job["publishedContact"]["source"]
                    if not _passes_evidence_filters(
                        row, work_mode=work_mode, fresher_only=fresher_only,
                        graduation_year=graduation_year, max_internship_weeks=max_internship_weeks,
                        paid_only=paid_only, deadline_within_days=deadline_within_days, today=today,
                    ):
                        continue
                    seen.add(key)
                    companies.append(row)
                    break
                if len(companies) >= max_results:
                    break
    if include_provider_leads:
        candidates = tuple(dict.fromkeys(row["name"] for row in companies
                           if not row["contacts"] and not row.get("trackerUrl") and employer_domain(row["name"])))[:2]
        leads_by_company = dict(zip(candidates, await asyncio.gather(*(provider_leads(name) for name in candidates))))
        for row in companies:
            if not row["contacts"] and not row.get("trackerUrl") and leads_by_company.get(row["name"]):
                row["provider_leads"] = leads_by_company[row["name"]]
    if not boards_checked and not trackers_checked:
        message = "Employer job boards are temporarily unavailable. Try again shortly or add a public source manually."
    elif not companies:
        message = "No matching jobs on the employer boards checked. Try another city or role, or add a public listing manually."
    else:
        message = ("Results match this campaign’s role and cities. Email applications require a published employer address. "
                   "Check tracker leads on the company site before applying.")
    if any((work_mode, fresher_only, graduation_year, max_internship_weeks, paid_only, deadline_within_days)) and (
        boards_checked or trackers_checked
    ):
        message += " Optional filters exclude listings without the required published evidence."
    if 0 < boards_checked < len(BOARDS):
        message += " Some boards did not respond."
    if include_trackers and not trackers_checked:
        message += " India job trackers did not respond."
    return {"configured": True, "source": "employer_boards_and_trackers" if include_trackers else "public_employer_boards",
            "companies": companies, "message": message, "boardsChecked": boards_checked, "trackersChecked": trackers_checked}


async def recheck_opening(opening: dict) -> dict:
    """Recheck a saved opening using only its configured board, never its display URL.

    A missing row in a parsed HTML career page can mean the site's layout changed;
    only an otherwise successful structured feed can establish non-listing.
    """
    listing_url, title = opening["url"], opening["title"]
    boards = [board for board in BOARDS if _company_key(board.company) == _company_key(opening["name"])]
    status = "unverified"
    contact_status = "unverified"
    contact_source = None
    if boards:
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(8, connect=4), follow_redirects=False,
                headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
            ) as client:
                async def check_board(board):
                    async with asyncio.timeout(8):
                        return await _board_postings(client, board)

                outcomes = await asyncio.gather(*(check_board(board) for board in boards), return_exceptions=True)
                candidates = []
                for board, outcome in zip(boards, outcomes):
                    if isinstance(outcome, BaseException):
                        continue
                    for row in outcome:
                        if not row.get("trackerUrl") and _listing_key(row) == (
                            _company_key(board.company), " ".join(title.casefold().split()),
                            _canonical_listing_url(listing_url),
                        ):
                            candidates.append(row)
                if candidates:
                    status = "listed"
                    published = [row["contact"] for row in candidates if row.get("contact")]
                    matched_source = (opening.get("contactEvidence") or {}).get("sourceUrl")
                    if not matched_source and len(opening.get("contacts") or []) == 1:
                        matched_source = opening["contacts"][0].get("source")
                    if not published and matched_source in approved_evidence_urls(boards[0].company):
                        evidence = await employer_contact_pages(client, boards[0].company, source=matched_source)
                        if matched := matching_contact(evidence, title):
                            published.append(matched)
                    if not published:
                        contact_status = "unverified" if matched_source else "not_published"
                    else:
                        domain = employer_domain(boards[0].company)
                        valid = [row for row in published if valid_application_email(row.get("email"), domain)]
                        previous = {row.get("email") for row in opening.get("contacts", [])}
                        current = {row["email"] for row in valid}
                        if len(current) == 1 and (not previous or previous == current):
                            if await domain_mx_status(domain, fresh=True) == "mx_present":
                                contact_status, contact_source = "published", valid[0]["source"]
                elif any(isinstance(outcome, BaseException) for outcome in outcomes):
                    status = "source_unavailable"
                elif not opening.get("trackerUrl") and all(
                    board.provider in {"Greenhouse", "Lever"} for board in boards
                ):
                    status = "not_listed"
        except (httpx.HTTPError, TimeoutError, ImportError, OSError, LookupError, ValueError):
            status = "source_unavailable"
    return {"status": status, "checkedAt": datetime.now(timezone.utc).isoformat(),
            "sourceUrl": opening.get("provenanceUrl") or listing_url,
            "contactStatus": contact_status, "contactSourceUrl": contact_source}

async def lookup_company(name: str, url: Optional[str] = None) -> dict:
    return {"name": name, "url": _safe_url(url), "verified": False, "contacts": []}


def has_current_application_address(companies: list[dict], draft: dict) -> bool:
    """Match only the employer, listing, title and exact published address in the draft.

    A legacy draft without a title must not match an ambiguous portal URL.
    """
    company = draft.get("company")
    listing_url = draft.get("listingUrl") or draft.get("source")
    listing_title = draft.get("listingTitle")
    recipient = draft.get("recipient")
    if not company or not listing_url or not recipient:
        return False
    candidates = [
        row for row in companies
        if row["name"] == company and not row.get("trackerUrl") and row["url"] == listing_url
        and (not listing_title or row["title"] == listing_title)
    ]
    if not candidates or len({_listing_key(row) for row in candidates}) != 1:
        return False
    return all(
        {contact.get("email") for contact in row.get("contacts", [])} == {recipient}
        for row in candidates
    )


async def check_current_application_address(role: str, locations: list[str], goal: str, draft: dict) -> bool:
    """Re-fetch only the employer's configured public source(s) at send time.

    Never use search caches, tracker data, or URLs supplied by drafts for requests.
    The exact listing URL is compared against the fresh rows after retrieval.
    """
    if goal not in ("Job", "Internship") or not role or not locations:
        return False
    company = draft.get("company")
    boards = [board for board in BOARDS if board.company == company]
    if not boards or not draft.get("recipient") or not (draft.get("listingUrl") or draft.get("source")):
        return False
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(8, connect=4), follow_redirects=False,
            headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        ) as client:
            outcomes = await asyncio.wait_for(
                asyncio.gather(*(_board_postings(client, board) for board in boards)), timeout=9,
            )
            # The stored evidence URL is matched against a fixed allowlist before use.
            # These pages can complement, never replace, the fresh official listing.
            draft_source = draft.get("source")
            evidence = (await employer_contact_pages(client, company, source=draft_source)
                        if draft_source in approved_evidence_urls(company) else {})
    except (TimeoutError, httpx.HTTPError, ImportError, OSError, ValueError, LookupError) as exc:
        log.info("Employer application address could not be refreshed (%s)", type(exc).__name__)
        return False

    matches = []
    listing_url = draft.get("listingUrl") or draft.get("source")
    for rows in outcomes:
        for row in rows:
            if row["url"] != listing_url or row.get("trackerUrl"):
                continue
            # Keep non-matching rows in the ambiguity check for legacy draft URLs,
            # but never let them provide the address that authorizes delivery.
            contact = None
            if _matches_campaign(row, role, locations, goal):
                contact = row.get("contact") or matching_contact(evidence, row["title"])
                if contact and draft.get("source") and contact.get("source") != draft["source"]:
                    contact = None
            matches.append({**row, "contacts": [contact] if contact else []})
    domain = employer_domain(company)
    return (has_current_application_address(matches, draft)
            and valid_application_email(draft["recipient"], domain)
            and await domain_mx_status(domain, fresh=True) == "mx_present")
