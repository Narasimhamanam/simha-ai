import asyncio
from types import SimpleNamespace

from ai.nvidia_provider import NvidiaProvider
from rag.stored_documents import answer
import main


def test_image_question_reaches_configured_vision_model(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "nvidia")
    monkeypatch.setenv("NVIDIA_MODEL", "mock-vision")
    monkeypatch.setattr(main, "rate_limit_check", lambda _: None)
    image = "data:image/png;base64,YWJj"
    def generate(self, content, **kwargs):
        assert self.model == "mock-vision"
        assert content == [{"type": "text", "text": "Read the date"},
                           {"type": "image_url", "image_url": {"url": image}}]
        return "4 December"
    monkeypatch.setattr(NvidiaProvider, "generate", generate)
    receipt = {}
    result = asyncio.run(main.analyze_image(SimpleNamespace(image_base64=image, prompt="Read the date"),
                                            None, {"email": "demo@example.invalid"}, receipt))
    assert result["response"] == "4 December" and receipt["used"]


def test_document_overview_without_embedding_key(monkeypatch):
    monkeypatch.setattr("llm.generate_response", lambda prompt, **kwargs: "A launch plan." if "release" in prompt else "")
    doc = {"_id": "sample", "file_name": "plan.txt", "chunks": [{"page": 1, "text": "Friday release."}]}
    result = asyncio.run(answer("Summarize this document.", doc))
    assert result["response"] == "A launch plan."
    assert result["sources"][0]["page"] == 1
