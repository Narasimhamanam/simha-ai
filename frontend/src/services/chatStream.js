export async function* readEvents(body) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let exhausted = false;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let boundary;
      while ((boundary = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        let event = "message";
        const data = [];
        for (const line of frame.split(/\r?\n/)) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
        }
        if (data.length) yield { event, data: JSON.parse(data.join("\n")) };
      }
      if (done) {
        exhausted = true;
        break;
      }
    }
  } finally {
    if (!exhausted) await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

/** Local placeholders are not database ObjectIds. Never submit them as saved chats. */
export function persistedChatId(id) {
  return typeof id === "string" && /^[0-9a-f]{24}$/i.test(id) ? id : null;
}

/** Only the canonical route's deterministic before-write 404 permits safe recovery. */
export function chatRequestFailure(status, detail) {
  const message = typeof detail === "string" ? detail : detail?.message;
  const failure = new Error(message || "Could not send your message.");
  failure.staleChat = status === 404 && detail?.code === "CHAT_NOT_FOUND";
  return failure;
}
