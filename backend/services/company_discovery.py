"""Find matching public job postings from a bounded set of employer ATS feeds."""

import asyncio
import logging
import re
import time
from collections import deque
from typing import NamedTuple, Optional
from urllib.parse import urlsplit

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
)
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


async def _board_postings(client: httpx.AsyncClient, board: Board) -> list[dict]:
    if board.provider == "Greenhouse":
        response = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{board.slug}/jobs")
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
        else:
            cat = row.get("categories") or {}
            if not isinstance(cat, dict):
                continue
            title = row.get("text")
            label = cat.get("location") or ""
            extra = cat.get("allLocations")
            location = " · ".join(str(x) for x in [label, *(extra if isinstance(extra, list) else [])] if x)
            url = _safe_url(row.get("hostedUrl"))
        if isinstance(title, str) and title.strip() and isinstance(location, str) and location.strip() and url:
            result.append({"name": board.company, "title": title.strip()[:240],
                           "location": location.strip()[:240], "url": url,
                           "source": board.provider})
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
    companies, seen = [], set()
    while any(buckets.values()) and len(companies) < max(1, min(limit, 10)):
        for city, entries in buckets.items():
            while entries:
                job = entries.popleft()
                key = (job["name"], city)
                if key in seen:
                    continue
                seen.add(key)
                companies.append({
                    "name": job["name"], "title": job["title"], "location": city, "url": job["url"],
                    "snippet": f"{job['title']} · {job['location']}", "source": job["source"],
                    "provenanceUrl": job["url"], "contacts": [],
                })
                break
            if len(companies) >= max(1, min(limit, 10)):
                break
    if not boards_checked:
        message = "Employer job boards are temporarily unavailable. Try again shortly or add a public source manually."
    elif not companies:
        message = "No matching jobs on the employer boards checked. Try another city or role, or add a public listing manually."
    else:
        message = "Matches from public employer job boards. Open the listing to check details; recipient emails are not supplied."
    if 0 < boards_checked < len(BOARDS):
        message += " Some boards did not respond."
    return {"configured": True, "source": "public_employer_boards", "companies": companies,
            "message": message, "boardsChecked": boards_checked}


async def lookup_company(name: str, url: Optional[str] = None) -> dict:
    return {"name": name, "url": _safe_url(url), "verified": False, "contacts": []}
