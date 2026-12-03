"""Find matching public job postings from a bounded set of employer ATS feeds."""

import asyncio
import logging
import html
from html.parser import HTMLParser
import re
import time
from collections import deque
from typing import NamedTuple, Optional
from urllib.parse import urljoin, urlsplit

import httpx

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
)
# Only employer-controlled domains. Do not use ATS privacy/support contacts or guess addresses.
_COMPANY_DOMAINS = {
    "Stripe": "stripe.com", "Zscaler": "zscaler.com", "Razorpay": "razorpay.com",
    "Datadog": "datadoghq.com", "GitLab": "gitlab.com", "Twilio": "twilio.com",
    "SAFE Security": "safe.security", "Endpoint Clinical": "endpointclinical.com",
    "Invoay": "invoay.com", "Gagan APPS": "gaganapps.in",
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
            url = _safe_url(row.get("absolute_url"))
            description = row.get("content")
        else:
            cat = row.get("categories") or {}
            if not isinstance(cat, dict):
                continue
            title = row.get("text")
            label = cat.get("location") or ""
            extra = cat.get("allLocations")
            location = " · ".join(str(x) for x in [label, *(extra if isinstance(extra, list) else [])] if x)
            url = _safe_url(row.get("hostedUrl"))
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
                           if isinstance(description, str) else None})
    return result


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
                outcomes = await asyncio.gather(*(_board_postings(client, board) for board in BOARDS), return_exceptions=True)
        except (ImportError, OSError, ValueError) as exc:
            log.warning("Public employer board client unavailable (%s)", type(exc).__name__)
            _cache = (now + 60, [], 0)
            return [], 0
        rows = []
        completed = 0
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                log.info("Public employer board temporarily unavailable (%s)", type(outcome).__name__)
            else:
                rows.extend(outcome)
                completed += 1
        # Recheck partial failures sooner and never present stale ads as current.
        _cache = (now + (_CACHE_TTL if completed == len(BOARDS) else 60), rows, completed)
        return rows, completed


async def search_companies(role: str, locations: list[str], goal: str = "Internship", limit: int = 10) -> dict:
    postings, boards_checked = await _public_postings()
    buckets = {city: deque() for city in locations}
    for post in postings:
        if bool(_INTERNSHIP.search(post["title"])) != (goal == "Internship") or not _matches_role(post["title"], role):
            continue
        for city in buckets:
            if _matches_city(post["location"], city):
                buckets[city].append(post)
    for city, entries in buckets.items():
        buckets[city] = deque(sorted(entries, key=lambda job: not job.get("contact")))
    companies, seen = [], set()
    while any(buckets.values()) and len(companies) < max(1, min(limit, 10)):
        for city, entries in buckets.items():
            while entries:
                job = entries.popleft()
                key = job["name"]
                if key in seen:
                    continue
                seen.add(key)
                companies.append({
                    "name": job["name"], "title": job["title"], "location": city, "url": job["url"],
                    "snippet": f"{job['title']} · {job['location']}", "source": job["source"],
                    "provenanceUrl": job["url"], "contacts": [job["contact"]] if job.get("contact") else [],
                })
                break
            if len(companies) >= max(1, min(limit, 10)):
                break
    if not boards_checked:
        message = "Employer job boards are temporarily unavailable. Try again shortly or add a public source manually."
    elif not companies:
        message = "No matching jobs on the employer boards checked. Try another city or role, or add a public listing manually."
    else:
        message = "Matches from employer job boards. We show an email only when the listing explicitly publishes it for applications."
    if 0 < boards_checked < len(BOARDS):
        message += " Some boards did not respond."
    return {"configured": True, "source": "public_employer_boards", "companies": companies,
            "message": message, "boardsChecked": boards_checked}


async def lookup_company(name: str, url: Optional[str] = None) -> dict:
    return {"name": name, "url": _safe_url(url), "verified": False, "contacts": []}
