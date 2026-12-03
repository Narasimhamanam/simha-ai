"""A bounded, read-only import of India internship trackers on GitHub.

Trackers provide leads, not verified live vacancies or recruiting contacts.
Only known employer career domains and employer-specific ATS routes are exposed.
We never follow an import redirect or request any URL supplied by a tracker.
"""
import asyncio
import html
import json
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import httpx

SARTHZK_RAW = "https://raw.githubusercontent.com/Sarthzk/internship-tracker/main/data/listings.json"
SARTHZK_TRACKER = "https://github.com/Sarthzk/internship-tracker#open-internships"
DREAMWORK_RAW = "https://raw.githubusercontent.com/dreamworkhq/Open-Tech-Internships-2027/main/international/india.md"
DREAMWORK_TRACKER = "https://github.com/dreamworkhq/Open-Tech-Internships-2027/blob/main/international/india.md"
_MAX_BYTES = 1024 * 1024
_MAX_INPUT_ROWS = 2400
_MAX_RESULTS = 180
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", re.ASCII)

# Exact host/path pairs, not ATS-wide suffixes or guessed brand/domain matches.
_WORKDAY = {
    "airbus": "ag.wd3", "boeing": "boeing.wd1", "deutsche bank": "db.wd3",
    "finastra": "finastra.wd3", "fox": "fox.wd1", "ge healthcare": "gehc.wd5",
    "ge vernova": "gevernova.wd5", "hewlett packard enterprise": "hpe.wd5",
    "johnson controls": "jci.wd5", "marvell": "marvell.wd1", "northern trust": "ntrs.wd1",
    "nvidia": "nvidia.wd5", "nxp": "nxp.wd3", "philips": "philips.wd3",
    "rolls-royce": "rollsroyce.wd3", "s&p global": "spgi.wd5",
    "wells fargo": "wf.wd1", "zebra technologies": "zebra.wd501",
}
_DIRECT = {
    "adobe": ("careers.adobe.com", r"^/[^/]+/[^/]+/job/[^/]+(?:/[^/]+)?/?$"),
    "american express": ("careers.americanexpress.com", r"^/(?:careers/)?job/[^/]+/?$"),
    "commerceiq": ("boards.greenhouse.io", r"^/commerceiq/jobs/[0-9]+/?$"),
    "eaton": ("eaton.eightfold.ai", r"^/careers/job/[0-9]+/?$"),
    "fampay": ("jobs.lever.co", r"^/fampay/[a-f0-9-]{36}/?$"),
    "google": ("www.google.com", r"^/about/careers/applications/jobs/results/[0-9]+(?:-[^/]+)?/?$"),
    "hevo data": ("jobs.lever.co", r"^/hevodata/[a-f0-9-]{36}/?$"),
    "interviewkickstart": ("jobs.ashbyhq.com", r"^/interview-kickstart/[a-f0-9-]{36}/?$"),
    "juspay": ("joinus.juspay.in", r"^/$"),
    "lokal app": ("apply.workable.com", r"^/lokal-app/j/[a-z0-9]+/?$"),
    "microsoft": ("apply.careers.microsoft.com", r"^/careers/job/[0-9]+/?$"),
    "paytm": ("jobs.lever.co", r"^/paytm/[a-f0-9-]{36}/?$"),
    "qualcomm": ("careers.qualcomm.com", r"^/(?:careers/)?job/[0-9]+/?$"),
    "rubrik": ("www.rubrik.com", r"^/company/careers/departments/job\.[0-9]+/?$"),
    "wayground": ("jobs.lever.co", r"^/wayground/[a-f0-9-]{36}/?$"),
}
_WORKDAY_POSTING = r"^/(?:[a-z]{2}-[a-z]{2}/)?[a-z0-9_-]+/job/(?:[^/]+/)*[^/]+/?$"


def _posting_url(company: str, raw: str) -> str | None:
    if not isinstance(raw, str) or len(raw) > 2048 or re.search(r"[\s\\<>\x00-\x1f\x7f]", raw):
        return None
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme != "https":
        return None
    company_key = company.casefold()
    direct = _DIRECT.get(company_key)
    if direct:
        host, pattern = direct
    elif company_key in _WORKDAY:
        host, pattern = _WORKDAY[company_key] + ".myworkdayjobs.com", _WORKDAY_POSTING
    else:
        return None
    # Using netloc rather than hostname also rejects baked-in credentials and ports.
    if parsed.netloc.lower() != host:
        return None
    path = parsed.path or "/"
    decoded = unquote(path)
    if (
        decoded.count("/") != path.count("/")
        or any(piece in (".", "..") for piece in decoded.split("/"))
        or re.search(r"[\\<>?#%\x00-\x1f\x7f]", decoded)
        or not re.fullmatch(pattern, decoded, re.IGNORECASE)
    ):
        return None
    query = ""
    if company_key == "juspay":
        # This job portal identifies the posting by a bounded ID instead of a path.
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        if len(pairs) != 1 or pairs[0][0] != "jobId" or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", pairs[0][1]):
            return None
        query = urlencode(pairs)
    return urlunsplit(("https", host, path, query, ""))


def _display(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    value = html.unescape(value).replace(r"\|", "|")
    return " ".join(_EMAIL.sub("", value).split())[:limit].strip()


def _row(company, title, location, raw_url, source, tracker):
    name = _display(company, 120)
    title = _display(title, 250)
    location = _display(location, 420)
    if not name or not title or not location:
        return None
    url = _posting_url(name, raw_url)
    if not url:
        return None
    employer_domains = {
        "adobe": "adobe.com", "american express": "americanexpress.com", "google": "google.com",
        "juspay": "juspay.in", "microsoft": "microsoft.com", "qualcomm": "qualcomm.com", "rubrik": "rubrik.com",
    }
    domain = employer_domains.get(name.casefold())
    return {
        **({"domain": domain} if domain else {}),
        "name": name, "title": title, "location": location, "url": url,
        "source": source, "contact": None, "trackerUrl": tracker,
    }


def _sarthzk_rows(content: bytes) -> list[dict]:
    data = json.loads(content)
    if not isinstance(data, list):
        raise ValueError("Unexpected internship tracker JSON")
    result = []
    for item in data[:_MAX_INPUT_ROWS]:
        if not isinstance(item, dict) or item.get("status") != "open" or item.get("closed_at"):
            continue
        locations = item.get("locations")
        if not isinstance(locations, list):
            continue
        location = "; ".join(value for item_ in locations[:12] if (value := _display(item_, 150)))
        row = _row(
            item.get("company"), item.get("title"), location, item.get("url"),
            "GitHub · India Tech Internships Tracker", SARTHZK_TRACKER,
        )
        if row:
            result.append(row)
    return result[:_MAX_RESULTS]


_MARKDOWN_LINK = re.compile(r"^\[([^\[\]\n]+)\]\((https://[^()\s]+)\)$")


def _dreamwork_rows(content: bytes) -> list[dict]:
    markdown = content.decode("utf-8")
    start = "<!-- TABLE_START"
    end = "<!-- TABLE_END"
    if start not in markdown or end not in markdown:
        raise ValueError("Unexpected internship tracker markdown")
    table = markdown.split(start, 1)[1].split(end, 1)[0]
    result = []
    for line in table.splitlines()[:_MAX_INPUT_ROWS]:
        if not line.startswith("|") or len(line) > 6000:
            continue
        cells = re.split(r"(?<!\\)\|", line.strip()[1:-1])
        if len(cells) != 5:
            continue
        name = cells[0].strip()
        link = _MARKDOWN_LINK.fullmatch(cells[1].strip())
        if not link or not (name.startswith("**") and name.endswith("**")):
            continue
        row = _row(
            name[2:-2], link[1], cells[2], link[2],
            "GitHub · Open Tech Internships India", DREAMWORK_TRACKER,
        )
        if row:
            result.append(row)
    return result[:_MAX_RESULTS]


async def _fetch(client: httpx.AsyncClient, url, parse):
    data = bytearray()
    async with client.stream("GET", url, follow_redirects=False) as response:
        response.raise_for_status()
        declared_length = response.headers.get("content-length")
        if declared_length and int(declared_length) > _MAX_BYTES:
            raise ValueError("Tracker response too large")
        async for chunk in response.aiter_bytes(chunk_size=16 * 1024):
            if len(data) + len(chunk) > _MAX_BYTES:
                raise ValueError("Tracker response too large")
            data.extend(chunk)
    return parse(bytes(data))


async def fetch_tracker_postings(client: httpx.AsyncClient) -> tuple[list[dict], int]:
    """Get lead rows and count sources successfully downloaded and parsed."""
    outcomes = await asyncio.gather(
        asyncio.wait_for(_fetch(client, SARTHZK_RAW, _sarthzk_rows), timeout=8),
        asyncio.wait_for(_fetch(client, DREAMWORK_RAW, _dreamwork_rows), timeout=8),
        return_exceptions=True,
    )
    rows, seen = [], set()
    successful = 0
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            continue
        successful += 1
        for row in outcome:
            candidate = row["url"].casefold().rstrip("/")
            if candidate not in seen:
                seen.add(candidate)
                rows.append(row)
    return rows, successful
