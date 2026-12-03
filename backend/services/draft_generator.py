"""Generate editable outreach email drafts using the résumé and company data.

The generator calls the configured AI provider (Groq/Gemini) to produce a
personalised draft.  The résumé text is sent to the LLM but NEVER logged.
"""
import os
from typing import Optional

from llm import generate_response


def generate_outreach_draft(
    *,
    resume_text: str,
    company_name: str,
    company_url: str,
    role: str,
    goal: str,
    recipient_name: str = "",
    recipient_email: str = "",
    instructions: str = "",
) -> dict:
    """Return {"subject": ..., "body": ...} for a personalised outreach email."""

    prompt = f"""You are a professional career advisor helping a student write a concise,
personalised outreach email for a {goal.lower()} opportunity.

COMPANY: {company_name}
COMPANY PAGE: {company_url}
TARGET ROLE: {role}
RECIPIENT: {recipient_name or '(hiring manager)'}
GOAL: {goal}

RÉSUMÉ (provided by the student — do NOT repeat it verbatim):
---
{resume_text[:6000]}
---

{f'ADDITIONAL INSTRUCTIONS: {instructions}' if instructions else ''}

Write:
1. A concise email subject line (one line, no prefix label).
2. A professional email body (3-5 short paragraphs, under 300 words).
   - Open with a clear purpose statement
   - Highlight 2-3 relevant skills/experiences from the résumé
   - Mention the company and role using the supplied details
   - Do not invent facts about the company, applicant, prior contact or referrals
   - If a person's name is not provided, address the hiring team
   - End with a clear call to action
   - Use a professional but warm tone

Format your response EXACTLY as:
SUBJECT: <subject line>
BODY:
<email body>"""

    try:
        response = generate_response(
            prompt=prompt,
            stream=False,
            temperature=0.4,
            max_tokens=1024,
        )
    except Exception:
        raise RuntimeError("Draft generation failed — AI provider unavailable.")

    # Parse subject and body from the response
    subject = ""
    body = response
    if "SUBJECT:" in response and "BODY:" in response:
        parts = response.split("BODY:", 1)
        subject_part = parts[0]
        body = parts[1].strip() if len(parts) > 1 else response
        for line in subject_part.splitlines():
            if line.strip().startswith("SUBJECT:"):
                subject = line.strip().removeprefix("SUBJECT:").strip()
                break

    if not subject:
        subject = f"Interest in {role} {goal} at {company_name}"

    return {"subject": subject, "body": body}
