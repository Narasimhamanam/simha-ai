"""The stale-chat response is only safe when no turn was accepted."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

import main
from models.schemas import ChatRequest


@pytest.mark.parametrize("disappeared_after_lookup", [False, True])
def test_canonical_missing_chat_proves_no_turn_was_accepted(monkeypatch, disappeared_after_lookup):
    lookup = {"messages": []} if disappeared_after_lookup else None
    db = SimpleNamespace(find_one=AsyncMock(return_value=lookup), insert_one=AsyncMock(),
                         update_one=AsyncMock(return_value=SimpleNamespace(matched_count=0)))
    generate = Mock(side_effect=AssertionError("Stale chats must not generate"))
    monkeypatch.setattr(main, "get_chat_collection", lambda: db)
    monkeypatch.setattr(main, "rate_limit_check", lambda _: None)
    monkeypatch.setattr(main, "route_query", generate)
    user = {"email": "owner@example.invalid"}
    req = SimpleNamespace(url=SimpleNamespace(path="/v1/chat/stream"))
    receipt = {"used": False}
    payload = ChatRequest(query="Keep this draft", chat_id="507f1f77bcf86cd799439011")
    with pytest.raises(HTTPException) as caught:
        asyncio.run(main.stream_chat(payload, req, user, receipt))

    assert caught.value.status_code == 404
    assert caught.value.detail["code"] == "CHAT_NOT_FOUND"
    assert db.find_one.await_args.args[0]["user_email"] == user["email"]
    assert db.update_one.await_count == int(disappeared_after_lookup)
    db.insert_one.assert_not_awaited()
    generate.assert_not_called()
    assert receipt["used"] is False
