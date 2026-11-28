const maxEventSize = 1024 * 1024;

export class SseFormatError extends Error {}
export class SseReadError extends Error {}

/** Decode complete UTF-8 SSE frames and release the reader on every exit. */
export async function readSse(body, onFrame) {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let buffer = "";
  let type = "";
  let id = "";
  let dataLines = [];
  let eventSize = 0;
  let stopped = false;

  async function line(value) {
    if (!value) {
      const frame = { type, id, data: dataLines.join("\n") };
      type = "";
      id = "";
      dataLines = [];
      eventSize = 0;
      if (frame.data) stopped = (await onFrame(frame)) === true;
      return;
    }
    if (value.startsWith(":")) return;
    eventSize += value.length;
    if (eventSize > maxEventSize) throw new SseFormatError();
    const colon = value.indexOf(":");
    const key = colon < 0 ? value : value.slice(0, colon);
    const field = colon < 0 ? "" : value.slice(colon + 1).replace(/^ /, "");
    if (key === "event") type = field;
    if (key === "id") id = field;
    if (key === "data") dataLines.push(field);
  }

  try {
    while (!stopped) {
      let result;
      try {
        result = await reader.read();
      } catch (cause) {
        throw new SseReadError("SSE read interrupted", { cause });
      }
      try {
        buffer += result.done
          ? decoder.decode()
          : decoder.decode(result.value, { stream: true });
      } catch {
        throw new SseFormatError();
      }
      while (!stopped) {
        const match = /\r\n|\r|\n/.exec(buffer);
        if (!match) break;
        if (
          !result.done &&
          match[0] === "\r" &&
          match.index === buffer.length - 1
        )
          break;
        const value = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        await line(value);
      }
      if (!stopped && buffer.length + eventSize > maxEventSize)
        throw new SseFormatError();
      if (result.done) break;
    }
    return stopped;
  } finally {
    try {
      await reader.cancel();
    } catch {
      /* The socket may already be closed. */
    }
    reader.releaseLock();
  }
}
