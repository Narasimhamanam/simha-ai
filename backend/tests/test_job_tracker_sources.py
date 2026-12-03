"""Service tests against synthetic data at the two fixed tracker URLs."""
import asyncio

import httpx
import pytest

from services import job_tracker_sources as trackers


WAYGROUND = "https://jobs.lever.co/Wayground/bceb284f-56bd-48a1-9c46-dec05d28dc18"
ZEBRA = "https://zebra.wd501.myworkdayjobs.com/Zebra_careers/job/Bengaluru-India/Software-Engineering_JR104100"


def _sarthzk(**fields):
    return {
        "company": "Zebra Technologies", "title": "Software Engineering Intern",
        "locations": ["Bengaluru", "Pune"], "url": ZEBRA, "status": "open", **fields,
    }


def _markdown(*rows):
    return "\n".join((
        "# India", "<!-- TABLE_START -->",
        "| Company | Role | Location | Pay | Added |",
        "| --- | --- | --- | --- | --- |",
        *rows,
        "<!-- TABLE_END -->",
    ))


def _fetch(handler):
    async def run():
        # Deliberately enable client-wide redirects. The import must override this.
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            return await trackers.fetch_tracker_postings(client)
    return asyncio.run(run())


def test_imports_both_sources_and_never_exposes_a_contact():
    requested = []

    def handle(request):
        url = str(request.url)
        requested.append(url)
        if url == trackers.SARTHZK_RAW:
            return httpx.Response(200, json=[
                _sarthzk(email="hidden@example.test", title="Software Engineering Intern hidden@example.test"),
                _sarthzk(status="closed"),
                _sarthzk(closed_at="2026-12-02"),
                _sarthzk(url=ZEBRA + "?utm_source=tracker"),
            ])
        assert url == trackers.DREAMWORK_RAW
        return httpx.Response(200, text=_markdown(
            fr"| **Wayground** | [Software Engineer \| Intern]({WAYGROUND}) | Bangalore (Hybrid) | | 0d |",
            f"| **Zebra Technologies** | [Software Engineering Intern]({ZEBRA}) | Bengaluru | | 0d |",
            "| **Wayground** | [Engineer Intern](https://www.dreamworkhq.com/job/redirector) | Bangalore | | 0d |",
            "| **Wayground** | [Engineer Intern](https://linkedin.com/jobs/view/1) | Bangalore | | 0d |",
        ))

    rows, successful = _fetch(handle)
    assert set(requested) == {trackers.SARTHZK_RAW, trackers.DREAMWORK_RAW}
    assert successful == 2
    assert rows == [
        {
            "name": "Zebra Technologies", "title": "Software Engineering Intern",
            "location": "Bengaluru; Pune", "url": ZEBRA, "contact": None,
            "source": "GitHub · India Tech Internships Tracker", "trackerUrl": trackers.SARTHZK_TRACKER,
        },
        {
            "name": "Wayground", "title": "Software Engineer | Intern",
            "location": "Bangalore (Hybrid)", "url": WAYGROUND, "contact": None,
            "source": "GitHub · Open Tech Internships India", "trackerUrl": trackers.DREAMWORK_TRACKER,
        },
    ]


@pytest.mark.parametrize("bad_url", [
    WAYGROUND.replace("Wayground", "A-Different-Employer"),
    WAYGROUND.replace("https:", "http:"),
    WAYGROUND.replace("jobs.lever.co", "jobs.lever.co.example.test"),
    WAYGROUND.replace("jobs.lever.co", "user:password@jobs.lever.co"),
    WAYGROUND.replace("jobs.lever.co", "jobs.lever.co:1234"),
    WAYGROUND.replace("Wayground/", "Wayground/%2f"),
    WAYGROUND.replace("Wayground/", "Wayground/../"),
])
def test_tenant_identity_and_https_link_validation(bad_url):
    assert trackers._posting_url("Wayground", bad_url) is None


def test_preserves_job_selector_but_strips_other_urls_queries_and_fragments():
    assert trackers._posting_url("Wayground", WAYGROUND + "?utm_source=github#x") == WAYGROUND
    assert trackers._posting_url("Juspay", "https://joinus.juspay.in/?jobId=DEV-BE02") == (
        "https://joinus.juspay.in/?jobId=DEV-BE02"
    )
    assert trackers._posting_url("Juspay", "https://joinus.juspay.in/?jobId=1&other=2") is None
    assert trackers._posting_url("Fake Company", WAYGROUND) is None


def test_redirect_or_bad_payload_is_not_a_successful_source():
    requested = []

    def handle(request):
        url = str(request.url)
        requested.append(url)
        if url == trackers.SARTHZK_RAW:
            return httpx.Response(302, headers={"Location": "https://untrusted.example.test/"})
        return httpx.Response(200, text="# unexpected file format")

    assert _fetch(handle) == ([], 0)
    assert set(requested) == {trackers.SARTHZK_RAW, trackers.DREAMWORK_RAW}


def test_oversized_response_does_not_discard_working_source(monkeypatch):
    monkeypatch.setattr(trackers, "_MAX_BYTES", 512)

    def handle(request):
        if str(request.url) == trackers.SARTHZK_RAW:
            return httpx.Response(200, json=[_sarthzk()])
        return httpx.Response(200, content=b"x" * 513, headers={"Content-Length": "1"})

    rows, successful = _fetch(handle)
    assert successful == 1
    assert [row["url"] for row in rows] == [ZEBRA]
