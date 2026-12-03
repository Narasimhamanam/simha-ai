from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from groq import APIStatusError

from ai.provider import GroqProvider


def failure(status, delay="0"):
    response = httpx.Response(status, request=httpx.Request("POST", "https://example.invalid"),
                              headers={"retry-after": delay})
    return APIStatusError("synthetic", response=response, body=None)


def provider(monkeypatch, outcomes):
    instance = GroqProvider(api_key="mock")
    instance.models_to_try = ["default", "fallback"]
    create = Mock(side_effect=outcomes)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(instance, "_get_client", lambda: nullcontext(client))
    return instance, create


@pytest.mark.parametrize("status,delay,count", [(400, "0", 1), (429, "60", 1), (503, "0", 3)])
def test_attempt_limits(monkeypatch, status, delay, count):
    instance, create = provider(monkeypatch, [failure(status, delay) for _ in range(4)])
    with pytest.raises(APIStatusError):
        instance.generate("synthetic")
    assert create.call_count == count


def test_interrupted_visible_stream(monkeypatch):
    def interrupted():
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="first"))])
        raise failure(503)
    instance, create = provider(monkeypatch, [nullcontext(interrupted())])
    stream = instance.stream_generate("synthetic")
    assert next(stream) == "first"
    with pytest.raises(APIStatusError):
        next(stream)
    assert create.call_count == 1


def test_missing_model_advances_to_next_before_visible_output(monkeypatch):
    delta = SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="fallback reply"))])
    instance, create = provider(monkeypatch, [failure(404), nullcontext(iter([delta]))])
    assert instance.generate("synthetic") == "fallback reply"
    assert [call.kwargs["model"] for call in create.call_args_list] == ["default", "fallback"]
