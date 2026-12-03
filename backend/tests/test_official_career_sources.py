"""Official career source adapters do not send messages or follow page links."""
import asyncio

import httpx
import pytest

from services.official_career_sources import EXTRA_CAREER_PAGES, fetch_official_careers

SEGURA, SEGURA_URL = EXTRA_CAREER_PAGES[0]
ADVAITECS, ADVAITECS_URL = EXTRA_CAREER_PAGES[1]


def _fetch(name, url, handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            return await fetch_official_careers(client, name, url)
    return asyncio.run(run())


def _html(body):
    return httpx.Response(200, text=body, headers={"Content-Type": "text/html; charset=utf-8"})


def _segura_card(title, href, pay=""):
    return f"""
    <div class="job-card">
      <h3 class="job-title">{title}</h3>
      <span class="job-meta-item"><i class="bi bi-geo-alt"></i>Vijayawada / Remote</span>
      <span class="job-meta-item"><i class="bi bi-currency-rupee"></i>{pay}</span>
      <p>Build Python applications with FastAPI.</p>
      <div class="job-tags"><span>Python</span><span>FastAPI</span></div>
      <a href="{href}">Apply Now</a>
    </div>
    """


def test_direct_email_and_pay_are_tied_to_each_role():
    current = _segura_card("Software Engineer", "mailto:hr@segurainvendors.com?subject=Application for Software Engineer", "₹8-15 LPA")
    wrong_role = _segura_card("Backend Engineer", "mailto:hr@segurainvendors.com?subject=Application for Software Engineer", "Competitive")
    third_party = _segura_card("AI Engineer", "mailto:hr@other.example?subject=Application for AI Engineer")
    outside = _segura_card("Not in opening section", "mailto:hr@segurainvendors.com?subject=Application for Not in opening section")
    hidden = _segura_card("Closed", "mailto:hr@segurainvendors.com?subject=Application for Closed")
    document = f'<section id="open-positions">{current}{wrong_role}{third_party}<div hidden>{hidden}</div></section>{outside}'

    def handler(request):
        assert str(request.url) == SEGURA_URL
        return _html(document)

    rows = _fetch(SEGURA, SEGURA_URL, handler)
    assert [row["title"] for row in rows] == ["Software Engineer", "Backend Engineer", "AI Engineer"]
    first, second, third = rows
    assert first["contact"] == {
        "email": "hr@segurainvendors.com", "name": "", "source": SEGURA_URL + "#open-positions",
        "includeRoleInSubject": True,
    }
    assert first["compensation"] == "₹8-15 LPA" and first["compensationSource"] == first["url"]
    assert first["location"] == "Vijayawada / Remote"
    assert "Python" in first["skillsText"]
    assert second["contact"] is None and "compensation" not in second
    assert third["contact"] is None


@pytest.mark.parametrize("instruction,allowed", [
    ("Send your updated resume to our HR team. Please mention the position you are applying for in the subject line.", True),
    ("Contact HR for general questions", False),
])
def test_explicit_shared_application_instructions_only(instruction, allowed):
    html = f"""
    <section class="careers_openingsSection__abcd">
      <div class="careers_openingCard__abcd">
        <h3 class="careers_openingTitle__abcd">AI Intern</h3>
        <ul class="careers_jobMetaList__abcd"><li class="careers_jobMetaItem__abcd">Vijayawada, Andhra Pradesh</li></ul>
        <ul class="careers_jobCheckList__abcd"><li>Build AI systems using Python</li></ul>
      </div>
    </section>
    <section id="apply"><p>{instruction}</p><a href="mailto:hr@advaitecs.com">HR</a></section>
    <footer><a href="mailto:info@advaitecs.com">Info</a></footer>"""
    row, = _fetch(ADVAITECS, ADVAITECS_URL, lambda _: _html(html))
    assert bool(row["contact"]) is allowed
    if allowed:
        assert row["contact"]["email"] == "hr@advaitecs.com"
    assert row["skillsText"] == "Build AI systems using Python"


def test_esotas_keeps_paid_condition_and_does_not_borrow_email_from_other_role():
    name, url = EXTRA_CAREER_PAGES[-1]
    html = """
    <div class="elementor-widget-text-editor"><h5>1. Software Engineer Research – Internship</h5>
    <h5>Paid internship (stipend) for the qualified candidates with the desired skills.</h5>
    <p>Work from office @ Bengaluru.</p>
    <h5>2. Software Engineer Trainee</h5><p>Send Your Resume: hr@esotas.com</p></div>
    """
    row, = _fetch(name, url, lambda _: _html(html))
    assert row["contact"] is None
    assert row["compensation"] == "Paid stipend for qualifying candidates; amount not published"
    assert row["compensationSource"] == url


def test_unconfigured_urls_and_redirects_do_not_make_additional_requests():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://outside.example/"})

    with pytest.raises(ValueError):
        _fetch(SEGURA, "https://outside.example/", handler)
    assert not seen
    with pytest.raises(httpx.HTTPStatusError):
        _fetch(SEGURA, SEGURA_URL, handler)
    assert seen == [SEGURA_URL]


def test_body_size_rejects_even_if_declared_content_length_is_small():
    def handler(_):
        return httpx.Response(200, content=b"a" * 600_001,
                              headers={"Content-Type": "text/html", "Content-Length": "1"})
    with pytest.raises(ValueError, match="too large"):
        _fetch(SEGURA, SEGURA_URL, handler)


def test_pune_salary_is_employer_published_but_application_remains_website_only():
    name = "Clobrix"
    url = dict(EXTRA_CAREER_PAGES)[name]
    html = """
    <section id="openPositions"><div class="border-radius-10">
      <h4>React Developer</h4><p><i class="fa-map-marker-alt"></i>Pune | 2 years</p>
      <span>₹7L – ₹14L / year</span><a href="#applyModal">Apply Now</a>
    </div></section>
    <a href="mailto:careers@clobrix.com">Send Your Resume for future openings</a>
    """
    row, = _fetch(name, url, lambda _: _html(html))
    assert row["location"] == "Pune" and row["compensation"] == "₹7L – ₹14L / year"
    assert row["contact"] is None
