import os
import json
import logging
import re
from typing import Optional
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger('uvicorn.error')


EMAIL_SYSTEM_PROMPT = """You are an expert email writing assistant integrated into Simha AI.

Your job is to generate a well-structured, compelling, and context-aware email based on the user's specifications.

RULES:
1. Use only recipient names and email addresses explicitly provided. Never invent addresses or claims.
   Write the actual email, not a repetition of the user's request.
2. Generate a concise, high-impact subject line matching the requested tone.
3. Write an email body with appropriate greeting, clear body paragraphs, and professional closing.
4. Strictly adapt to the requested tone: Professional, Casual, Urgent, Formal, Friendly, or Persuasive.
5. If additional instructions are provided (e.g. "keep it concise", "include timeline"), follow them meticulously.
6. Sign off with the user's name if provided, otherwise use "Best regards,\\n[Your Name]".

ALWAYS respond with ONLY valid JSON in this exact structure:
{
  "to": "<recipient email or empty string>",
  "cc": "<cc email or empty string>",
  "subject": "<subject line>",
  "body": "<full email body with proper formatting and line breaks>",
  "tone": "<requested or inferred tone>",
  "suggestions": "<optional short 1-sentence tip to improve delivery or response rate>"
}

Do NOT include markdown fences, comments, or any text outside the JSON object."""


def _call_groq_for_email(user_context: str) -> Optional[str]:
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        return None

    try:
        from groq import Groq
        client = Groq(api_key=api_key, timeout=6.0, max_retries=0)
        models = dict.fromkeys(filter(None, (
            os.getenv("EMAIL_GROQ_MODEL"), "openai/gpt-oss-20b",
        )))
        for model in models:
            try:
                completion = client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": EMAIL_SYSTEM_PROMPT},
                        {"role": "user", "content": user_context},
                    ],
                    temperature=0.4,
                    max_completion_tokens=1800,
                    response_format={"type": "json_object"},
                )
                return completion.choices[0].message.content.strip()
            except Exception as e:
                logger.warning("Email draft Groq request failed status=%s", getattr(e, "status_code", None))
                continue
    except Exception:
        logger.warning("Email draft Groq initialization failed.")
    return None


def _call_gemini_for_email(user_context: str) -> Optional[str]:
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not gemini_key:
        return None

    try:
        import httpx
        model = os.getenv("EMAIL_GEMINI_MODEL", "gemini-3.1-flash-lite")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": f"{EMAIL_SYSTEM_PROMPT}\n\nUser Specifications:\n{user_context}"}
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.4,
                "maxOutputTokens": 1800,
                "responseMimeType": "application/json",
            },
        }
        with httpx.Client(timeout=8.0) as client:
            resp = client.post(url, json=payload, headers={"X-Goog-Api-Key": gemini_key})
            if resp.status_code == 200:
                data = resp.json()
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                if parts:
                    return parts[0].get("text", "").strip()
            else:
                logger.warning("Email draft Gemini request failed status=%s", resp.status_code)
    except Exception as exc:
        logger.warning("Email draft Gemini request failed reason=%s", type(exc).__name__)
    return None


def _smart_fallback_email(
    prompt: str,
    sender_name: str = "",
    recipient_name: str = "",
    recipient_email: str = "",
    context: str = "",
    tone: str = "professional",
    additional_instructions: str = "",
) -> dict:
    """Generate a clean, structured draft when external AI provider is offline/unreachable."""
    greeting = f"Hi {recipient_name}," if recipient_name else "Dear Team,"
    signoff = sender_name if sender_name else "Best regards,\n[Your Name]"
    subject = "[Add a subject]"
    body = (
        f"{greeting}\n\n"
        "[Explain why you’re writing.]\n\n"
        "[Add the key details and a clear next step.]\n\n"
        f"{signoff}"
    )

    return {
        "to": recipient_email or "",
        "cc": "",
        "subject": subject,
        "body": body,
        "tone": tone.lower() if tone else "professional",
        "suggestions": "AI drafting is temporarily unavailable. This is an editable template, not a generated draft.",
    }


def generate_email_draft(
    prompt: str,
    sender_name: str = "",
    recipient_name: str = "",
    recipient_email: str = "",
    context: str = "",
    tone: str = "professional",
    additional_instructions: str = "",
) -> dict:
    """
    Generate a structured email draft from natural language prompt, recipient details, and tone.
    Returns a dict with: to, cc, subject, body, tone, suggestions.
    """
    user_context_parts = []
    if sender_name:
        user_context_parts.append(f"Sender: {sender_name}")
    if recipient_name:
        user_context_parts.append(f"Recipient Name: {recipient_name}")
    if recipient_email:
        user_context_parts.append(f"Recipient Email: {recipient_email}")
    if tone:
        user_context_parts.append(f"Desired Tone: {tone}")
    if context:
        user_context_parts.append(f"Background Context: {context}")
    if additional_instructions:
        user_context_parts.append(f"Additional Instructions: {additional_instructions}")
    user_context_parts.append(f"Core Message Request: {prompt}")

    user_context = "\n".join(user_context_parts)

    for provider in (_call_groq_for_email, _call_gemini_for_email):
        raw = provider(user_context)
        if not raw:
            continue
        try:
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
            data = json.loads(cleaned)
            if not isinstance(data, dict):
                continue
            subject, body = data.get("subject"), data.get("body")
            if not isinstance(subject, str) or not isinstance(body, str) or not subject.strip() or not body.strip():
                continue
            if prompt.casefold() in body.casefold() and len(prompt) >= 24:
                continue
            return {
                "to": recipient_email or "",
                "cc": "",
                "subject": " ".join(subject.splitlines()).strip()[:200],
                "body": body.strip(),
                "tone": tone or "professional",
                "suggestions": data["suggestions"].strip()[:300] if isinstance(data.get("suggestions"), str) else "",
                "draft_source": "ai",
            }
        except (ValueError, TypeError):
            continue

    return {
        **_smart_fallback_email(
            prompt=prompt, sender_name=sender_name, recipient_name=recipient_name,
            recipient_email=recipient_email, context=context, tone=tone,
            additional_instructions=additional_instructions,
        ),
        "draft_source": "template",
    }
