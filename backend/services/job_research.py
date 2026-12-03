"""Local résumé-to-listing skill matching and evidence-only compensation."""

import html
import re

# Fixed vocabulary: discovery never sends résumé text, contact info or application data to a search service.
_SKILL_ALIASES = {
    "Python": ("python",), "Java": ("java",), "C++": ("c++",), "C#": ("c#",),
    "JavaScript": ("javascript",), "TypeScript": ("typescript",), "React": ("react", "react.js"),
    "Node.js": ("node.js", "nodejs"), "Next.js": ("next.js", "nextjs"),
    "FastAPI": ("fastapi", "fast api"), "Django": ("django",), "Flask": ("flask",),
    "Spring Boot": ("spring boot",), ".NET": (".net", "dotnet"), "Angular": ("angular",),
    "SQL": ("sql",), "PostgreSQL": ("postgresql", "postgres"), "MongoDB": ("mongodb", "mongo db"),
    "Docker": ("docker",), "Kubernetes": ("kubernetes", "k8s"),
    "Git": ("git",), "Linux": ("linux",), "AWS": ("aws", "amazon web services"),
    "Azure": ("azure",), "GCP": ("gcp", "google cloud"),
    "Machine Learning": ("machine learning",), "Deep Learning": ("deep learning",),
    "PyTorch": ("pytorch",), "TensorFlow": ("tensorflow",),
    "Data Analysis": ("data analysis", "data analytics"), "Power BI": ("power bi",),
    "Flutter": ("flutter",), "React Native": ("react native",), "Kotlin": ("kotlin",),
    "Figma": ("figma",), "CI/CD": ("ci/cd", "continuous integration"),
    "REST APIs": ("rest api", "rest apis", "restful"), "GraphQL": ("graphql",),
    "Agentic AI": ("agentic ai", "multi-agent"), "RAG": ("rag", "retrieval augmented generation"),
    "LLMs": ("llm", "llms", "large language models"), "HTML": ("html",), "CSS": ("css",),
}
_SKILLS = {
    skill: re.compile(r"(?<![\w+#])(?:" + "|".join(re.escape(alias) for alias in aliases) + r")(?![\w+#])", re.I)
    for skill, aliases in _SKILL_ALIASES.items()
}
_TAG = re.compile(r"<[^<>]*>")
_BOUNDARY = re.compile(r"</?(?:p|div|li|br|td|th|span|section|h[1-6])\b[^>]*>", re.I)
_HIDDEN = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_PAY_LABEL = re.compile(r"\b(?:salary(?:\s+range)?|base\s+pay|compensation|monthly\s+stipend|stipend|ctc)\s*(?:range\s*)?(?:[:–—-]\s*|(?:is|of)\s+)", re.I)
_PAY_VALUE = re.compile(
    r"(?:(?:₹|\$|€|£|\b(?:INR|USD|GBP|EUR|Rs\.?)\s*)\s*\d[\d,.]*(?:\s*[kKmM])?"
    r"(?:\s*(?:to|[-–—])\s*(?:(?:₹|\$|€|£|INR|USD|Rs\.?)\s*)?\d[\d,.]*(?:\s*[kKmM])?)?(?:\s*(?:lpa|lakhs?|crores?))?"
    r"|\b\d[\d,.]*\s*(?:to|[-–—])?\s*(?:\d[\d,.]*\s*)?(?:lpa|lakhs?|crores?)\b)"
    r"\+?(?:\s*(?:/\s*(?:mo(?:nth)?|year|yr|hour|hr)|per\s+(?:month|year|annum|hour)))?",
    re.I,
)
_NOT_OFFER = re.compile(r"\b(?:expected|current|previous|negotiable|fees?|deposit|not\s+(?:provided|disclosed))\b", re.I)


def _source_text(value: str) -> str:
    decoded = html.unescape(value[:60000])
    return _TAG.sub("", _BOUNDARY.sub("\n", _HIDDEN.sub("", decoded)))


def find_skills(value: str) -> list[str]:
    text = value[:50000]
    return [skill for skill, pattern in _SKILLS.items() if pattern.search(text)]


def published_compensation(value: str) -> str:
    """Extract only an explicitly labeled, currency-bearing figure from the role description."""
    lines = [" ".join(line.split()) for line in re.split(r"[\r\n]+", _source_text(value)) if line.strip()]
    for index, line in enumerate(lines):
        label = _PAY_LABEL.search(line)
        if not label or _NOT_OFFER.search(line):
            continue
        tail = line[label.end():].strip() or (lines[index + 1] if index + 1 < len(lines) else "")
        if _NOT_OFFER.search(tail[:95]):
            continue
        amount = _PAY_VALUE.match(tail[:95])
        if amount:
            label_text = "Stipend" if "stipend" in label.group().casefold() else "Salary"
            return f"{label_text}: {amount.group().strip()}"
    return ""


def opening_fields(row: dict, *, domain=None, location_detail="") -> dict:
    contacts = row.get("contacts") or []
    contact = (contacts[0] if len(contacts) == 1 else {}) if not row.get("trackerUrl") else {}
    location = location_detail or row.get("location") or ""
    work_mode = next((mode for mode, pattern in (
        ("hybrid", r"\bhybrid\b"), ("remote", r"\b(?:remote|work from home)\b"),
        ("on_site", r"\b(?:on[- ]?site|work from office|in[- ]office)\b"),
    ) if re.search(pattern, location, re.I)), None)
    return {
        "company_name": row.get("name"), "domain": domain, "company_domain": domain,
        "role_title": row.get("title"), "location": row.get("location"),
        "work_mode": work_mode, "compensation": row.get("compensation"),
        "compensation_source": row.get("compensationSource"), "apply_url": row.get("url"),
        "matched_skills": [], "match_score": None,
        "outreach_channel": "direct_email" if contact else "portal_only",
        "outreach_status": "email_enriched" if contact else "discovered",
        "contact_email": contact.get("email"), "email_source": contact.get("source"),
    }


def enrich_matches(rows: list[dict], resume_text: str = "") -> tuple[list[dict], int]:
    """Return only the intersection with disclosed role skills; do not score from private data externally."""
    skills = set(find_skills(resume_text))
    result = []
    for row in rows:
        public_skills = row.get("listingSkills", [])
        matches = [skill for skill in public_skills if skill in skills][:8]
        # Internal role text and provider data do not go to the browser or to the model adapter.
        clean = {key: value for key, value in row.items() if key not in {"listingSkills", "skillsText"}}
        if "outreach_channel" not in clean:
            clean.update(opening_fields(row))
        clean["matched_skills"] = matches
        clean["match_evidence_count"] = len(set(public_skills))
        clean["match_score"] = round(100 * len(set(public_skills) & skills) / len(set(public_skills))) if skills and public_skills else None
        if matches:
            clean["skillsMatches"] = matches
        result.append(clean)
    return sorted(result, key=lambda row: (not row.get("contacts"), -len(row.get("skillsMatches", [])))), len(skills)
