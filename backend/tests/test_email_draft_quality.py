from unittest.mock import patch

from agents.email_agent import generate_email_draft


def test_template_never_echoes_prompt_or_invents_recipient():
    prompt = "Write a short fake thank-you for reviewing a document."
    with patch("agents.email_agent._call_groq_for_email", return_value=None), \
         patch("agents.email_agent._call_gemini_for_email", return_value=None):
        result = generate_email_draft(prompt)
    assert result["draft_source"] == "template"
    assert prompt not in result["body"]
    assert not result["to"]
    assert "template" in result["suggestions"]


def test_malformed_first_provider_falls_back_to_valid_draft():
    draft = '{"to":"invented@example.test","subject":"Thanks","body":"Thanks for your comments."}'
    with patch("agents.email_agent._call_groq_for_email", return_value='{"body": []}'), \
         patch("agents.email_agent._call_gemini_for_email", return_value=draft) as gemini:
        result = generate_email_draft("Write a short thank-you to a reviewer.")
    gemini.assert_called_once()
    assert result["draft_source"] == "ai"
    assert result["subject"] == "Thanks"
    assert not result["to"]
