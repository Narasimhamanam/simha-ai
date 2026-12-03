from unittest.mock import AsyncMock

from services.company_discovery import Board, _board_postings
from services.job_research import enrich_matches, find_skills, published_compensation


def test_evidence_only_pay_with_currency_and_period():
    assert published_compensation("<p>Stipend: ₹18,000–22,000 per month</p>") == "Stipend: ₹18,000–22,000 per month"
    assert published_compensation("Base pay: INR 10–12 LPA") == "Salary: INR 10–12 LPA"
    assert published_compensation("Expected salary: ₹1,00,000") == ""
    assert published_compensation("Application fees: ₹2,000; Salary: ₹50,000") == ""
    assert published_compensation("<script>Salary: ₹50,000</script>Work with our team.") == ""
    assert published_compensation("Salary: Not disclosed") == ""


def test_resume_ranking_is_local_and_uses_public_skill_overlap_only():
    resume = "Candidate private@example.test; Python, React, FastAPI and Git."
    matches, used = enrich_matches([
        {"title": "React Intern", "contacts": [], "listingSkills": ["React", "Go"], "skillsText": "raw"},
        {"title": "Python Intern", "contacts": [{"email": "careers@example.test"}], "listingSkills": ["Python", "SQL"]},
        {"title": "General Internship", "contacts": [{"email": "jobs@company.test"}]},
    ], resume)
    assert used == 4
    assert [row["title"] for row in matches] == ["Python Intern", "General Internship", "React Intern"]
    assert matches[0]["skillsMatches"] == ["Python"]
    assert matches[2]["skillsMatches"] == ["React"]
    assert "private@example.test" not in str(matches)
    assert "raw" not in str(matches)
    assert "SQL" not in str(matches)
    assert "Java" not in find_skills("JavaScript")
    assert set(find_skills("C++ and C#")) == {"C++", "C#"}


def test_extra_employer_board_delegates_to_verified_adapter(monkeypatch):
    import asyncio

    rows = [{"name": "Example Employer", "title": "Python Engineer", "contact": {
        "email": "careers@example.test", "source": "https://example.test/jobs"}}]
    source = AsyncMock(return_value=rows)
    monkeypatch.setattr("services.company_discovery.fetch_official_careers", source)
    c = object()
    board = Board("Example Employer", "Employer careers", "https://example.test/jobs")
    assert asyncio.run(_board_postings(c, board)) == rows
    source.assert_awaited_once_with(c, board.company, board.slug)



def test_slow_employer_does_not_discard_fast_email_results(monkeypatch):
    import asyncio
    from services import company_discovery as discovery

    async def fetch(_client, board):
        if board.company == "Slow":
            await asyncio.sleep(1)
        return [{"name": board.company, "contact": {"email": "careers@example.test"}}]

    monkeypatch.setattr(discovery, "_board_postings", fetch)
    outcomes = asyncio.run(discovery._fetch_boards(object(), (
        Board("Slow", "Employer careers", "slow"),
        Board("Fast", "Employer careers", "fast"),
    ), deadline=0.05))
    assert isinstance(outcomes[0], asyncio.CancelledError)
    assert outcomes[1][0]["name"] == "Fast"
