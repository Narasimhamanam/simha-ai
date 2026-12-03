import os
import time
import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from abc import ABC, abstractmethod
from typing import Generator, List, Optional
from dotenv import load_dotenv
from ai.nvidia_provider import NvidiaProvider

load_dotenv()


def retry_delay(exc, attempt):
    headers = getattr(getattr(exc, "response", None), "headers", {})
    hint = headers.get("retry-after")
    if hint:
        try:
            return max(0.0, float(hint))
        except ValueError:
            try:
                return max(0.0, (parsedate_to_datetime(hint) - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
    return random.uniform(0.25, 0.5) * 2 ** attempt


class BaseAIProvider(ABC):
    """Abstract interface for AI model providers."""

    @abstractmethod
    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> str:
        pass

    @abstractmethod
    def stream_generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> Generator[str, None, None]:
        pass


class GroqProvider(BaseAIProvider):
    """
    Groq AI provider implementation with automated fallback chain,
    rate-limit handling, and streaming support.
    """

    def __init__(self, api_key: Optional[str] = None, *, prefer_gemini=False):
        self.prefer_gemini = prefer_gemini
        self.api_key = api_key or os.getenv("GROQ_API_KEY")
        self.default_model = os.getenv("AI_MODEL", "llama-3.3-70b-versatile")

        raw_fallbacks = os.getenv(
            "AI_FALLBACK_MODELS",
            "llama-3.3-70b-versatile,llama-3.1-8b-instant,mixtral-8x7b-32768,gemma2-9b-it",
        )
        self.models_to_try = list(dict.fromkeys(
            [self.default_model] + [m.strip() for m in raw_fallbacks.split(",") if m.strip()]
        ))

    def _get_client(self):
        from groq import Groq
        key = self.api_key or os.getenv("GROQ_API_KEY")
        if not key:
            raise ValueError("GROQ_API_KEY is not configured in the environment.")
        return Groq(api_key=key, max_retries=0, timeout=30)

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
        max_retries: int = 2,
    ) -> str:
        return "".join(self.stream_generate(prompt, system_prompt, temperature, max_tokens, max_retries))

    def stream_generate(self, prompt, system_prompt=None, temperature=0.3, max_tokens=2048, max_retries=2):
        import logging
        from groq import APIError
        log = logging.getLogger(__name__)
        messages = [{"role": "user", "content": prompt}]
        if system_prompt:
            messages.insert(0, {"role": "system", "content": system_prompt})
        emitted = False
        if not self.prefer_gemini and (os.getenv("GROQ_API_KEY") or self.api_key):
            with self._get_client() as client:
                models = list(self.models_to_try)
                attempts = min(3, max(1, 1 + max_retries))
                for attempt in range(attempts):
                    model = models[min(attempt, len(models) - 1)]
                    try:
                        with client.chat.completions.create(model=model, messages=messages,
                                max_completion_tokens=max_tokens, temperature=temperature, stream=True) as stream:
                            for chunk in stream:
                                if chunk.choices and chunk.choices[0].delta.content:
                                    emitted = True
                                    yield chunk.choices[0].delta.content
                        if emitted:
                            return
                    except APIError as exc:
                        status = getattr(exc, "status_code", None)
                        log.warning("Groq generation model=%s status=%s", model, status)
                        if emitted:
                            raise
                        if status == 404 and attempt + 1 < min(attempts, len(models)):
                            continue
                        if status is not None and status not in (408, 429) and status < 500:
                            raise
                        if attempt + 1 >= attempts:
                            raise
                        delay = retry_delay(exc, attempt)
                        if delay > 5:
                            raise
                        time.sleep(delay)
            raise RuntimeError("Groq returned an empty reply.")
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if key:
            import httpx
            import json
            with httpx.Client(base_url="https://generativelanguage.googleapis.com/v1beta/",
                              headers={"x-goog-api-key": key}, timeout=30) as client:
                catalog = client.get("models", params={"pageSize": 1000})
                catalog.raise_for_status()
                models = [m["name"] for m in catalog.json().get("models", [])
                          if "generateContent" in m.get("supportedGenerationMethods", [])
                          and "flash" in m["name"] and not any(x in m["name"] for x in
                          ("image", "audio", "tts", "robot", "live", "computer-use"))]
                payload = {"contents": [{"parts": [{"text": prompt}]}],
                           "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
                if system_prompt:
                    payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
                for model in models:
                    with client.stream("POST", model + ":streamGenerateContent", params={"alt": "sse"}, json=payload) as res:
                        if res.status_code != 200:
                            log.warning("Gemini generation model=%s status=%s", model, res.status_code)
                            if res.status_code in (401, 403):
                                break
                            continue
                        for line in res.iter_lines():
                            if line.startswith("data:"):
                                event = json.loads(line[5:])
                                for candidate in event.get("candidates", [])[:1]:
                                    for part in candidate.get("content", {}).get("parts", []):
                                        if part.get("text") and not part.get("thought"):
                                            emitted = True
                                            yield part["text"]
                        if emitted:
                            return
        raise RuntimeError("No configured provider produced a reply.")


class ModelRouter:
    """
    Routes requests to the active AI provider based on environment configuration.
    """

    def __init__(self):
        provider_name = os.getenv("AI_PROVIDER", "groq").strip().lower()
        if provider_name == "nvidia":
            self.provider = NvidiaProvider()
        elif provider_name == "gemini":
            self.provider = GroqProvider(prefer_gemini=True)
        else:
            self.provider = GroqProvider()

    def route_generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        stream: bool = False,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ):
        temp = temperature if temperature is not None else float(os.getenv("AI_TEMPERATURE", "0.3"))
        tokens = max_tokens if max_tokens is not None else int(os.getenv("AI_MAX_TOKENS", "2048"))

        if stream:
            return self.provider.stream_generate(
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=temp,
                max_tokens=tokens,
            )
        return self.provider.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temp,
            max_tokens=tokens,
        )


# Global singleton router
global_model_router = ModelRouter()
