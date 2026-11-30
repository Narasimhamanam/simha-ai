"""Company discovery backed by Google Custom Search (Programmable Search).

Returns real company results with source provenance (URL + snippet).
Never fabricates contact details — contacts list is always empty until
the user supplies and verifies a recipient from the source.
"""
import os
from typing import Optional

import httpx


async def search_companies(
    role: str,
    locations: list[str],
    goal: str = "Internship",
    limit: int = 10,
) -> dict:
    """Search for companies hiring for *role* in *locations*.

    Uses Google Programmable Search Engine (GOOGLE_SEARCH_API_KEY + GOOGLE_SEARCH_CX).
    Returns {"configured": bool, "source": str, "companies": list[dict], "message": str}.
    """
    api_key = os.getenv("GOOGLE_SEARCH_API_KEY") or os.getenv("GEMINI_API_KEY")
    cx = os.getenv("GOOGLE_SEARCH_CX", "").strip()

    if not api_key or not cx:
        return {
            "configured": False,
            "source": "unconfigured",
            "companies": [],
            "message": (
                "Company discovery search is not configured on this server "
                "(missing GOOGLE_SEARCH_API_KEY / GOOGLE_SEARCH_CX). "
                "Add companies and verified public source URLs manually below."
            ),
        }

    location_text = " OR ".join(locations) if locations else ""
    query = f"{role} {goal} {location_text} careers hiring".strip()

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://www.googleapis.com/customsearch/v1",
                params={
                    "key": api_key,
                    "cx": cx,
                    "q": query,
                    "num": min(max(limit, 1), 10),
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPError:
        return {
            "configured": True,
            "source": "google_custom_search",
            "companies": [],
            "message": "Company search provider failed temporarily. Please retry or add manually.",
        }

    companies = []
    for item in data.get("items", []):
        link = item.get("link", "")
        if not link:
            continue
        companies.append({
            "name": item.get("title", "").split(" - ")[0].split(" | ")[0].strip()[:200],
            "url": link,
            "snippet": (item.get("snippet") or "")[:500],
            "source": "google_custom_search",
            "provenanceUrl": link,
            "contacts": [],  # Never fabricated
        })
    return {
        "configured": True,
        "source": "google_custom_search",
        "companies": companies,
        "message": "" if companies else "No matching public listings found for this query.",
    }


async def lookup_company(name: str, url: Optional[str] = None) -> dict:
    """Return metadata for a named company without fabricating contacts."""
    return {
        "name": name,
        "url": url or "",
        "verified": bool(url),
        "contacts": [],
    }
