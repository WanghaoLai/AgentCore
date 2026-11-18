import { streamChat } from "../chat-stream.js";
import { authorizationHeaders, apiBase } from "./http";
import { demoStream } from "./demo-stream";
import type { RunEvent, DataMode } from "@/types";
export async function runChat(options: {
  message: string;
  sessionId: string;
  signal: AbortSignal;
  onEvent: (event: RunEvent) => void;
  mode: DataMode;
}) {
  if (options.mode === "demo") return demoStream(options);
  return streamChat({
    ...options,
    headers: authorizationHeaders(),
    url: `${apiBase}/chat/stream`,
  });
}
