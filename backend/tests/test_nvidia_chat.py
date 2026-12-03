import json

import httpx
import pytest

from ai.nvidia_provider import ENDPOINT, NvidiaProvider
from ai.provider import GroqProvider, ModelRouter
from ai.provider_errors import GenerationError, chat_failure


MODEL = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"


def stub(monkeypatch, callback):
    provider = NvidiaProvider("test-only", MODEL)
    calls = []

    def transport(request):
        calls.append(request)
        assert str(request.url) == ENDPOINT
        return callback(request)

    monkeypatch.setattr(provider, "_get_client",
                        lambda: httpx.Client(transport=httpx.MockTransport(transport)))
    return provider, calls


def sse(*chunks):
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)


def chunk(**delta):
    return {"choices": [{"delta": delta, "finish_reason": None}]}


def test_routing_and_nonstream_contract(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "nvidia")
    monkeypatch.setenv("NVIDIA_API_KEY", "synthetic")
    monkeypatch.setenv("NVIDIA_MODEL", MODEL)
    router = ModelRouter()
    assert isinstance(router.provider, NvidiaProvider)
    assert router.provider.model == MODEL

    provider, calls = stub(monkeypatch, lambda request: httpx.Response(200, json={"choices": [{
        "message": {"content": "Readable answer", "reasoning_content": "invisible"}}]}))
    monkeypatch.setattr(router, "provider", provider)
    assert router.route_generate("question and history", "system rules") == "Readable answer"
    assert json.loads(calls[0].content) == {
        "model": MODEL, "messages": [{"role": "system", "content": "system rules"},
          {"role": "user", "content": "question and history"}],
        "temperature": 0.3, "max_tokens": 2048, "stream": False,
    }
    assert calls[0].headers["accept"] == "application/json"


def test_explicit_gemini_and_groq_routing(monkeypatch):
    for name in ("gemini", "groq"):
        monkeypatch.setenv("AI_PROVIDER", name)
        provider = ModelRouter().provider
        assert isinstance(provider, GroqProvider)
        assert provider.prefer_gemini is (name == "gemini")


def test_stream_hides_reasoning_and_preserves_code(monkeypatch):
    events = sse(chunk(reasoning_content="private reasoning"), chunk(content="```python\n"),
                 chunk(content="return 2\n```", reasoning="private again")) + "data: [DONE]\n\n"
    provider, calls = stub(monkeypatch, lambda _: httpx.Response(200, text=events))
    assert list(provider.stream_generate("question")) == ["```python\n", "return 2\n```"]
    assert calls[0].headers["accept"] == "text/event-stream"
    assert json.loads(calls[0].content)["stream"] is True


@pytest.mark.parametrize("status,kind,attempts,wait", [(401, "credentials", 1, "0"),
    (403, "credentials", 1, "0"), (404, "model", 1, "0"), (429, "limited", 1, "60"),
    (429, "limited", 3, "1"), (503, "unavailable", 3, "0")])
def test_http_errors_and_bounded_retry(monkeypatch, status, kind, attempts, wait):
    slept = []
    monkeypatch.setattr("ai.nvidia_provider.time.sleep", slept.append)
    provider, calls = stub(monkeypatch, lambda _: httpx.Response(status, text="upstream private",
                                                      headers={"Retry-After": wait}))
    with pytest.raises(GenerationError, match=f"^{kind}$") as err:
        provider.generate("not logged")
    assert str(err.value) == kind
    assert len(calls) == attempts
    assert slept == [float(wait)] * (attempts - 1)


def test_timeout_distinct(monkeypatch):
    def timeout(request):
        raise httpx.ReadTimeout("upstream body not returned", request=request)
    monkeypatch.setattr("ai.nvidia_provider.time.sleep", lambda _: None)
    provider, calls = stub(monkeypatch, timeout)
    with pytest.raises(GenerationError) as err:
        list(provider.stream_generate("question"))
    assert chat_failure(err.value)[0] == "PROVIDER_TIMEOUT"
    assert len(calls) == 3


def test_partial_stream_never_restarts_on_transport_error(monkeypatch):
    class Broken(httpx.SyncByteStream):
        def __iter__(self):
            yield sse(chunk(content="partial")).encode()
            raise httpx.ReadTimeout("synthetic interrupted transport")

    provider, calls = stub(monkeypatch, lambda _: httpx.Response(200, stream=Broken()))
    iterator = provider.stream_generate("question")
    assert next(iterator) == "partial"
    with pytest.raises(GenerationError) as err:
        next(iterator)
    assert chat_failure(err.value, partial=True)[0::3] == ("STREAM_INTERRUPTED", False)
    assert len(calls) == 1


def test_stream_truncated_before_finish_is_not_success(monkeypatch):
    provider, calls = stub(monkeypatch, lambda _: httpx.Response(200, text=sse(chunk(content="partial"))))
    iterator = provider.stream_generate("question")
    assert next(iterator) == "partial"
    with pytest.raises(GenerationError, match="interrupted"):
        next(iterator)
    assert len(calls) == 1


def test_stream_cleanup_closes_provider_response_on_cancellation(monkeypatch):
    class OpenStream(httpx.SyncByteStream):
        closed = False
        def __iter__(self):
            yield sse(chunk(content="first")).encode()
            yield sse(chunk(content="unread")).encode()
        def close(self):
            self.closed = True

    upstream = OpenStream()
    provider, calls = stub(monkeypatch, lambda _: httpx.Response(200, stream=upstream))
    iterator = provider.stream_generate("question")
    assert next(iterator) == "first"
    iterator.close()
    assert upstream.closed
    assert len(calls) == 1


def test_missing_setting_fails_closed(monkeypatch):
    monkeypatch.delenv("NVIDIA_MODEL", raising=False)
    with pytest.raises(GenerationError, match="configuration"):
        NvidiaProvider(api_key="synthetic").generate("question")


@pytest.mark.parametrize("interrupted", [False, True])
def test_existing_routes_render_answer_and_store_only_visible_text(monkeypatch, interrupted):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import main
    from models.schemas import ChatRequest

    active = "0123456789abcdef01234567"
    store = SimpleNamespace(find_one=AsyncMock(return_value={"messages": [
        {"role": "user", "content": "earlier"}, {"role": "assistant", "content": "earlier answer"}]}),
        update_one=AsyncMock())
    monkeypatch.setattr(main, "get_chat_collection", lambda: store)
    monkeypatch.setattr(main, "get_usage_summary", AsyncMock(return_value={"messages_used": 1, "messages_limit": 20}))
    monkeypatch.setattr(main, "rate_limit_check", lambda _: None)
    monkeypatch.setattr(main, "conversation_memory", {})

    def route(query, history, stream=False):
        if not stream:
            return "JSON answer"
        assert query == "chat: question"
        assert history == [{"user": "earlier", "assistant": "earlier answer"}]
        def answer():
            yield "visible text"
            if interrupted:
                raise GenerationError("interrupted")
        return answer()

    monkeypatch.setattr(main, "route_query", route)

    async def exercise():
        receipt = {"used": False}
        req = SimpleNamespace(url=SimpleNamespace(path="/v1/chat/stream"))
        user = {"email": "synthetic@example.invalid"}
        response = await main.stream_chat(ChatRequest(query="question", chat_id=active), req, user, receipt)
        body = "".join([part async for part in response.body_iterator])
        assert "visible text" in body
        assert ("event: done" in body) is not interrupted
        assert ("STREAM_INTERRUPTED" in body) is interrupted
        if interrupted:
            assert '"retryable": false' in body
        assert receipt["used"]
        assert (await main.chat_endpoint(ChatRequest(query="question"), req, user, receipt))["response"] == "JSON answer"

    asyncio.run(exercise())
    written = store.update_one.await_args_list[-1].args[1]["$push"]["messages"]
    assert written["content"] == "visible text" and written["partial"] is interrupted
