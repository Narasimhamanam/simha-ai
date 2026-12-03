"""Evidence-based, read-only job shortlist built from owned discovery snapshots.

No crawling, recipient enrichment, sends, or external AI calls live here.
"""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html import unescape
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

IST = timezone(timedelta(hours=5, minutes=30))
DAILY_HOURS = 24
DEADLINE_DAYS = 14
MAX_SHORTLIST = 8
MAX_DEADLINES = 8
MAX_SNAPSHOTS = 24
MAX_IN_APP_NOTICES = 6
ALERT_DEADLINE_DAYS = 7
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_URL = re.compile(r"https?://\S+", re.I)
_TAG = re.compile(r"<[^>]{1,300}>")
_HIDE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_PREFERRED = re.compile(r"\b(?:preferred|desirable|nice to have|optional|advantage|not required|not mandatory)\b", re.I)
_YEAR = r"(?:20\d{2})"
_YEAR_LIST = rf"({_YEAR}(?:\s*(?:/|,|or|and)\s*{_YEAR}){{0,5}})"
_GRAD = re.compile(
    rf"(?:\b(?:eligible (?:graduation years?|batches)|required graduation years?|graduation year required)"
    rf"\s*[:–—-]\s*{_YEAR_LIST})|(?:\b(?:only|must be (?:from )?)(?:\s+the)?\s*{_YEAR_LIST}"
    r"\s+(?:graduation\s+)?(?:batch(?:es)?|graduates?)\b)", re.I,
)
_EXPERIENCE = re.compile(
    r"\b(?:minimum(?: of)?\s+|at least\s+|(?=\d{1,2}\s*\+))"
    r"(\d{1,2})\s*(?:\+\s*|or more\s*)?years?\s+(?:of\s+)?"
    r"(?:(?:professional|relevant|prior|work|industry|full[- ]time|commercial|hands[- ]on)\s+){0,3}experience\b",
    re.I,
)
_AUTH_INDIA = re.compile(r"\b(?:must|required to)\s+(?:be\s+(?:legally\s+)?(?:authorized|authorised|eligible)\s+to work in India|have\s+(?:valid\s+)?(?:India[n]? work authori[sz]ation|authori[sz]ation to work in India))\b", re.I)
_FRESHER = re.compile(r"\b(?:freshers? (?:are )?(?:eligible|welcome|may apply)|no (?:prior |work |professional )?experience (?:is )?required|open to freshers?)\b", re.I)
_DURATION = re.compile(r"\b(?:internship\s+duration|duration of internship)\s*[:–—-]\s*(\d{1,2})\s*(weeks?|months?)\b", re.I)
_MONTHS = r"January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
_DEADLINE = re.compile(
    rf"\b(?:applications?\s+(?:close(?:s)?|deadline)|last date to apply|apply by)\s*(?:[:–—-]|on\b)?\s*"
    rf"(20\d{{2}}-\d{{2}}-\d{{2}}|\d{{1,2}}\s+(?:{_MONTHS})\s+20\d{{2}}|(?:{_MONTHS})\s+\d{{1,2}},?\s+20\d{{2}})\b",
    re.I,
)


def _public_text(value: str) -> str:
    value = _HIDE.sub(" ", unescape(value[:12000]))
    value = re.sub(r"</?(?:p|br|li|div|h[1-6])\b[^>]*>", "\n", value, flags=re.I)
    return _TAG.sub(" ", value)


def _proof(match: re.Match) -> str:
    return " ".join(match.group(0).split())[:160]


def _parse_source_date(raw: str) -> date | None:
    raw = " ".join(raw.replace(",", "").split())
    raw = re.sub(r"\bSept\b", "Sep", raw, flags=re.I)
    for fmt in ("%Y-%m-%d", "%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    return None


def extract_opening_eligibility(published_details: str) -> dict:
    """Use only with role-specific, officially sourced listing content.

    Compact exact excerpts, explicit hard requirements, and calendar-date only.
    Negation, soft language, noisy or conflicting evidence stays unverified.
    """
    if not isinstance(published_details, str) or not published_details:
        return {}
    text = _public_text(published_details)
    chunks = [" ".join(v.split()) for v in re.split(r"[\n;]+|(?<=[.!?])\s", text)]
    requirements, deadlines, durations = {}, set(), set()
    conflicts = set()

    def keep(kind, value, match):
        if compare := requirements.get(kind):
            if compare["value"] != value:
                conflicts.add(kind)
        else:
            requirements[kind] = {"kind": kind, "value": value, "evidence": _proof(match)}

    deadline_proofs, duration_proofs = {}, {}
    for segment in chunks:
        # Evidence is intentionally short and cannot include emails/links.
        if not segment or len(segment) > 800:
            continue
        segment = _EMAIL.sub(" ", _URL.sub(" ", segment))
        if match := _DEADLINE.search(segment):
            if matched_date := _parse_source_date(match[1]):
                deadlines.add(matched_date)
                deadline_proofs[matched_date] = _proof(match)
        if match := _DURATION.search(segment):
            duration = (int(match[1]), match[2].casefold().rstrip("s"))
            if duration[0] > 0:
                durations.add(duration)
                duration_proofs[duration] = _proof(match)
        if _PREFERRED.search(segment):
            continue
        if match := _GRAD.search(segment):
            keep("graduation_year", sorted({int(y) for y in re.findall(_YEAR, match[1] or match[2])}), match)
        if match := _EXPERIENCE.search(segment):
            keep("minimum_years", int(match[1]), match)
        if match := _AUTH_INDIA.search(segment):
            keep("work_authorization_india", True, match)
        if match := _FRESHER.search(segment):
            keep("freshers_eligible", True, match)

    if requirements.get("minimum_years", {}).get("value", 0) > 0 and "freshers_eligible" in requirements:
        conflicts.update(("minimum_years", "freshers_eligible"))
    found = {}
    if checked := [value for key, value in requirements.items() if key not in conflicts]:
        found["eligibility_requirements"] = checked
    if len(deadlines) == 1:
        deadline, = deadlines
        found.update(application_deadline=deadline.isoformat(), application_deadline_evidence=deadline_proofs[deadline])
    if len(durations) == 1:
        value, unit = item = next(iter(durations))
        found["internship_duration"] = {"value": value, "unit": unit, "evidence": duration_proofs[item]}
    return found


def _safe_public_url(value) -> str:
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\x00-\x20\x7f\\]", value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and "." in url.hostname and not url.username and not url.password:
            return value
    except ValueError:
        pass
    return ""


def _listing_id(url, title):
    parsed = urlsplit(url)
    items = [(key, val) for key, val in parse_qsl(parsed.query, max_num_fields=100)
             if not key.casefold().startswith("utm_") and key.casefold() not in {"gh_src", "source", "ref"}]
    return urlunsplit(("", parsed.netloc.lower(), parsed.path.rstrip("/"), urlencode(sorted(items)), parsed.fragment)), _normalized(title)


def _normalized(value) -> str:
    return " ".join(re.findall(r"[^\W_]+(?:[+#]{1,2}|\.js)?", str(value or "").casefold(), re.UNICODE))


def _as_utc(value):
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    if isinstance(value, str) and len(value) <= 40:
        try:
            return _as_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except ValueError:
            pass
    return None


def _raw_requirements(row):
    items = row.get("eligibility_requirements")
    return items if isinstance(items, list) else []


def evaluate_eligibility(row: dict, profile: dict) -> dict:
    checks, explicit = [], _raw_requirements(row)
    for requirement in explicit[:8]:
        if not isinstance(requirement, dict):
            continue
        evidence, kind, value = (requirement.get(k) for k in ("evidence", "kind", "value"))
        if not isinstance(evidence, str) or not evidence:
            continue
        if kind == "graduation_year" and isinstance(value, list) and value and all(type(year) is int for year in value):
            actual = profile.get("graduationYear")
            label, matches = "Graduation year", actual in value
        elif kind == "minimum_years" and type(value) is int and value >= 0:
            actual = profile.get("experienceYears")
            label, matches = "Minimum experience", isinstance(actual, (float, int)) and actual >= value
        elif kind == "work_authorization_india" and value is True:
            actual = profile.get("authorizedInIndia")
            label, matches = "Authorization to work in India", actual is True
        elif kind == "freshers_eligible" and value is True:
            actual = True
            label, matches = "Freshers explicitly accepted", True
        else:
            continue
        checks.append({"label": label, "status": "unknown" if actual is None else "match" if matches else "possible_blocker",
                       "evidence": _EMAIL.sub("", _URL.sub("", evidence))[:160]})
    status = ("possible_blocker" if any(r["status"] == "possible_blocker" for r in checks) else
              "disclosed_checks_match" if checks and all(r["status"] == "match" for r in checks) else "unknown")
    return {"status": status, "checks": checks}


def _pay_status(row):
    published = row.get("compensation")
    if not (isinstance(published, str) and published and _safe_public_url(row.get("compensationSource") or row.get("compensation_source"))):
        return "unknown"
    if re.search(r"\b(?:unpaid|no stipend|zero stipend)\b", published, re.I):
        return "unpaid"
    if (re.search(r"\bpaid\b|\bstipend plus\b", published, re.I)
            or re.search(r"(?:₹|\$|€|£|\b(?:INR|USD|GBP|EUR|Rs\.?))\s*[1-9]\d*|\b[1-9]\d*(?:\.\d+)?\s*(?:lpa|lakhs?|crores?)\b", published, re.I)) and not re.search(
                r"\b(?:not paid|not provided|not applicable|negotiable|none\b)", published, re.I):
        return "paid"
    return "unknown"


def _freshers(row):
    return any(isinstance(x, dict) and x.get("kind") == "freshers_eligible" and x.get("value") is True
               for x in _raw_requirements(row))


def _matches_filter(row, search):
    title = row.get("title", "")
    role = _normalized(search.get("role"))
    if role and not set(role.split()).issubset(set(_normalized(title).split())):
        return False
    if search.get("goal") == "Internship" and not re.search(r"\bintern(?:ship)?s?\b", title, re.I):
        return False
    if search.get("goal") == "Job" and re.search(r"\bintern(?:ship)?s?\b", title, re.I):
        return False
    modes = search.get("workModes") or []
    if modes and row.get("work_mode") not in modes:
        return False
    if search.get("locations") and row.get("work_mode") != "remote":
        location = " " + _normalized(row.get("location")) + " "
        if not any(" " + _normalized(city) + " " in location for city in search["locations"]):
            return False
    if search.get("stipend") == "Paid only" and _pay_status(row) != "paid":
        return False
    if search.get("freshersOnly") and not _freshers(row):
        return False
    if duration := search.get("internshipDurationMonths"):
        info = row.get("internship_duration")
        if not isinstance(info, dict) or info.get("unit") != "month" or info.get("value") != duration:
            return False
    return True


def rank_snapshot_openings(snapshots, profile, search, now=None):
    """Return shortlist from data already observed in this account in the past 24 hours."""
    now = _as_utc(now or datetime.now(timezone.utc))
    today = now.astimezone(IST).date()
    freshness_floor = now - timedelta(hours=DAILY_HOURS)
    found, lead_keys, snapshots_used = {}, set(), 0
    for snap in list(snapshots)[:MAX_SNAPSHOTS]:
        observed = _as_utc(snap.get("observedAt"))
        if not observed or not freshness_floor <= observed <= now:
            continue
        snapshots_used += 1
        results = (snap.get("results") or {}).get("companies") or []
        for row in results[:60]:
            if not isinstance(row, dict):
                continue
            title, company = row.get("title"), row.get("name")
            url = _safe_public_url(row.get("url"))
            source = _safe_public_url(row.get("provenanceUrl")) or url
            if not url or not isinstance(title, str) or not title.strip() or not isinstance(company, str) or not company.strip():
                continue
            try:
                key = _listing_id(url, title)
            except ValueError:
                continue
            if row.get("trackerUrl") or row.get("listingStatus") != "listed":
                lead_keys.add(key)
                continue
            if not _matches_filter(row, search):
                continue
            eligibility = evaluate_eligibility(row, profile)
            deadline = _parse_source_date(row.get("application_deadline", "")) if isinstance(row.get("application_deadline"), str) else None
            if deadline and deadline < today:
                continue
            skills = [x[:80] for x in (row.get("matched_skills") or [])[:8] if isinstance(x, str)]
            evidence_count = row.get("match_evidence_count")
            if type(evidence_count) is not int or evidence_count < 1:
                evidence_count = 0
            match_score = row.get("match_score")
            if not evidence_count or type(match_score) is not int or not 0 <= match_score <= 100:
                match_score = None
            risk = bool(row.get("riskFlags"))
            quality = (eligibility["status"] == "disclosed_checks_match", not risk, match_score or 0,
                       observed, _normalized(company), _normalized(title))
            item = {
                "title": title[:240], "company": company[:120], "url": url, "sourceUrl": source,
                "location": str(row.get("location") or "")[:120], "observedAt": observed,
                "workMode": row.get("work_mode") if row.get("work_mode") in {"remote", "hybrid", "on_site"} else None,
                "payStatus": _pay_status(row), "matchScore": match_score, "matchEvidenceCount": evidence_count,
                "matchedSkills": skills, "eligibility": eligibility, "riskFlagged": risk,
                "applicationDeadline": deadline.isoformat() if deadline else None,
                "applicationDeadlineEvidence": str(row.get("application_deadline_evidence") or "")[:160] if deadline else "",
            }
            current = found.get(key)
            if not current or observed > current[1]["observedAt"]:
                found[key] = (quality, item)

    ordered = sorted(found.values(), key=lambda pair: pair[0], reverse=True)
    top = [item for _, item in ordered if item["eligibility"]["status"] != "possible_blocker" and not item["riskFlagged"]]
    blockers = [item for _, item in ordered if item["eligibility"]["status"] == "possible_blocker" or item["riskFlagged"]]
    dead = [item for item in top if item["applicationDeadline"] and
            item["applicationDeadline"] <= (today + timedelta(days=DEADLINE_DAYS)).isoformat()]
    return {"asOf": now, "windowHours": DAILY_HOURS, "snapshotsUsed": snapshots_used,
            "shortlist": top[:MAX_SHORTLIST], "deadlineNotices": sorted(dead, key=lambda x: x["applicationDeadline"])[:MAX_DEADLINES],
            "filteredBlockers": blockers[:MAX_SHORTLIST], "unverifiedLeadCount": len(lead_keys - set(found))}


def build_job_alerts(digest: dict, dismissed: list[str]) -> list[dict]:
    """Get a small, current alert feed. Dismissal is stable across repeated discovery.

    Only digest-derived verified results enter the feed. A changed published date
    warrants a distinct deadline notice, but dismissing one must not turn it into
    a generic opening notice on the next page load.
    """
    today = _as_utc(digest["asOf"]).astimezone(IST).date()
    through = (today + timedelta(days=ALERT_DEADLINE_DAYS)).isoformat()
    eligible_deadlines = [item for item in digest["deadlineNotices"]
                          if item.get("applicationDeadline") and item["applicationDeadline"] <= through]
    pending = set(dismissed)
    due_keys = {_listing_id(item["url"], item["title"]) for item in eligible_deadlines}
    sources = [("deadline", item) for item in eligible_deadlines]
    sources.extend(("opening", item) for item in digest["shortlist"]
                   if _listing_id(item["url"], item["title"]) not in due_keys)
    alerts = []
    for kind, item in sources:
        identifier = sha256(json.dumps([kind, _listing_id(item["url"], item["title"]),
                                       item["applicationDeadline"] if kind == "deadline" else None],
                                       separators=(",", ":")).encode()).hexdigest()
        if identifier in pending:
            continue
        pending.add(identifier)
        alerts.append({
            "id": identifier, "kind": kind, "title": item["title"], "company": item["company"],
            "url": item["url"], "observedAt": item["observedAt"],
            "applicationDeadline": item["applicationDeadline"] if kind == "deadline" else None,
        })
        if len(alerts) >= MAX_IN_APP_NOTICES:
            break
    return alerts
