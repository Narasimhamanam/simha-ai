"""NVIDIA NIM adapter for text chat (OpenAI-compatible wire protocol)."""
import json
import logging
import os
import time

import httpx
from ai.provider_errors import GenerationError, status_kind

ENDPOINT = "https://integrate.api.nvidia.com/v1/chat/completions"
MAX_ATTEMPTS = 3
MAX_RETRY_WAIT = 5
log = logging.getLogger("uvicorn.error")


class NvidiaProvider:
    def __init__(self, api_key=None, model=None):
        self.api_key = api_key if api_key is not None else os.getenv("NVIDIA_API_KEY", "")
        self.model = model if model is not None else os.getenv("NVIDIA_MODEL", "")

    def _get_client(self):
        if not self.api_key.strip() or not self.model.strip():
            raise GenerationError("configuration")
        return httpx.Client(headers={"Authorization": f"Bearer {self.api_key.strip()}"},
                            timeout=httpx.Timeout(45, connect=10))

    def _payload(self, prompt, system_prompt, temperature, max_tokens, stream):
        messages = [{"role": "user", "content": prompt}]
        if system_prompt:
            messages.insert(0, {"role": "system", "content": system_prompt})
        return {"model": self.model.strip(), "messages": messages, "temperature": temperature,
                "max_tokens": max_tokens, "stream": stream}

    @staticmethod
    def _raise_for_status(response):
        if response.status_code != 200:
            response.raise_for_status()
            raise GenerationError("unavailable")

    def _retry(self, exc, attempt):
        # Import lazily: provider.py also selects this adapter.
        from ai.provider import retry_delay

        status = getattr(getattr(exc, "response", None), "status_code", None)
        kind = "timeout" if isinstance(exc, httpx.TimeoutException) else status_kind(status)
        log.warning("Chat provider=nvidia model=%s result=%s status=%s", self.model, kind, status)
        if attempt + 1 < MAX_ATTEMPTS and (status is None or status in (408, 429) or status >= 500):
            delay = retry_delay(exc, attempt)
            # Never retry early when the provider asks us to wait longer.
            if delay <= MAX_RETRY_WAIT:
                time.sleep(delay)
                return
        raise GenerationError(kind) from None

    def generate(self, prompt, system_prompt=None, temperature=0.3, max_tokens=2048):
        payload = self._payload(prompt, system_prompt, temperature, max_tokens, False)
        with self._get_client() as client:
            for attempt in range(MAX_ATTEMPTS):
                try:
                    response = client.post(ENDPOINT, json=payload, headers={"Accept": "application/json"})
                    self._raise_for_status(response)
                    data = response.json()
                    choices = data.get("choices") or []
                    answer = (choices[0].get("message") or {}).get("content") if choices else None
                    if not isinstance(answer, str) or not answer.strip():
                        raise GenerationError("empty")
                    log.info("Chat provider=nvidia model=%s transport=json result=completed", self.model)
                    return answer
                except (httpx.HTTPStatusError, httpx.TransportError) as exc:
                    self._retry(exc, attempt)
                except (ValueError, AttributeError, IndexError, TypeError):
                    raise GenerationError("unavailable") from None

    def stream_generate(self, prompt, system_prompt=None, temperature=0.3, max_tokens=2048):
        payload = self._payload(prompt, system_prompt, temperature, max_tokens, True)
        with self._get_client() as client:
            for attempt in range(MAX_ATTEMPTS):
                emitted = False
                finished = False
                try:
                    with client.stream("POST", ENDPOINT, json=payload,
                                       headers={"Accept": "text/event-stream"}) as response:
                        self._raise_for_status(response)
                        for line in response.iter_lines():
                            if not line.startswith("data:"):
                                continue
                            raw = line[5:].strip()
                            if not raw:
                                continue
                            if raw == "[DONE]":
                                finished = True
                                break
                            event = json.loads(raw)
                            if event.get("error"):
                                raise GenerationError("interrupted" if emitted else "unavailable")
                            choices = event.get("choices") or []
                            if not choices:
                                continue
                            choice = choices[0]
                            answer = (choice.get("delta") or {}).get("content")
                            if isinstance(answer, str) and answer:
                                emitted = True
                                yield answer
                            if choice.get("finish_reason") is not None:
                                finished = True
                                break
                    if not finished:
                        raise GenerationError("interrupted")
                    if not emitted:
                        raise GenerationError("empty")
                    log.info("Chat provider=nvidia model=%s transport=sse result=completed", self.model)
                    return
                except (httpx.HTTPStatusError, httpx.TransportError) as exc:
                    if emitted:
                        log.warning("Chat provider=nvidia model=%s transport=sse result=interrupted", self.model)
                        raise GenerationError("interrupted") from None
                    self._retry(exc, attempt)
                except (ValueError, AttributeError, IndexError, TypeError):
                    raise GenerationError("interrupted" if emitted else "unavailable") from None
