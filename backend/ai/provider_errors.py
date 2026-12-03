"""Safe, stable chat errors; do not surface upstream response bodies."""
import httpx


class GenerationError(Exception):
    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


_FAILURES = {
    "configuration": ("PROVIDER_CONFIGURATION", "The chat model is not configured on the server.", 503, False),
    "credentials": ("PROVIDER_CREDENTIALS", "The chat provider rejected the server credentials or access.", 503, False),
    "model": ("MODEL_UNAVAILABLE", "The configured chat model is unavailable.", 503, False),
    "limited": ("PROVIDER_RATE_LIMIT", "The chat provider rate limit was reached. Try again later.", 429, True),
    "timeout": ("PROVIDER_TIMEOUT", "The chat provider timed out. Try again.", 504, True),
    "interrupted": ("STREAM_INTERRUPTED", "The reply was interrupted. Any partial answer is shown above.", 502, False),
    "empty": ("EMPTY_MODEL_REPLY", "The chat model returned no answer. Try again.", 502, True),
    "rejected": ("PROVIDER_REQUEST_REJECTED", "The chat provider could not accept this request.", 502, False),
    "unavailable": ("PROVIDER_UNAVAILABLE", "The chat provider is temporarily unavailable. Try again.", 503, True),
}


def status_kind(status):
    if status in (401, 403):
        return "credentials"
    if status == 404:
        return "model"
    if status == 429:
        return "limited"
    if status in (408, 504):
        return "timeout"
    if status is not None and 400 <= status < 500:
        return "rejected"
    return "unavailable"


def chat_failure(exc, partial=False):
    if partial:
        return _FAILURES["interrupted"]
    if isinstance(exc, GenerationError):
        return _FAILURES[exc.kind]
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)) or type(exc).__name__ == "APITimeoutError":
        return _FAILURES["timeout"]
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    return _FAILURES[status_kind(status)]
