import test from "node:test";
import assert from "node:assert/strict";
import { chatRequestFailure, persistedChatId, readEvents } from "../src/services/chatStream.js";

test("only immutable database identifiers leave the browser as saved chats", () => {
  assert.equal(persistedChatId("507f1f77bcf86cd799439011"), "507f1f77bcf86cd799439011");
  assert.equal(persistedChatId("workspace-default"), null);
  assert.equal(persistedChatId("workspace-e472bfb4-5b97-495c-b1a3-f6869b5dd07f"), null);
  assert.equal(persistedChatId(null), null);
});

test("only the before-write CHAT_NOT_FOUND error permits workspace recovery", () => {
  assert.equal(chatRequestFailure(404, { code: "CHAT_NOT_FOUND", message: "Gone" }).staleChat, true);
  for (const [status, detail] of [
    [404, "Chat not found."],
    [404, "Document not found."],
    [404, { code: "MISSING_DOCUMENT" }],
    [503, { code: "CHAT_NOT_FOUND" }],
    [503, { code: "STREAM_INTERRUPTED" }],
  ]) assert.equal(chatRequestFailure(status, detail).staleChat, false);
});

test("stopping consumption cancels the underlying stream instead of leaking a reader", async () => {
  let cancelled = false;
  const input = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(
        'event: delta\ndata: {"text":"visible"}\n\nevent: delta\ndata: {"text":"unread"}\n\n'));
    },
    cancel() { cancelled = true; },
  });
  const entries = [];
  for await (const value of readEvents(input)) {
    entries.push(value.data.text);
    break;
  }
  assert.deepEqual(entries, ["visible"]);
  assert.equal(cancelled, true);
  assert.equal(input.locked, false);
});
