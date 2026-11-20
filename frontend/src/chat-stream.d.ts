import type { RunEvent } from "./types";
export class ChatStreamError extends Error {
  code: string;
}
export function failureMessage(code: unknown): string;
export function streamChat(options: {
  message: string;
  sessionId?: string;
  signal?: AbortSignal;
  onEvent?: (event: RunEvent) => void | Promise<void>;
  url?: string;
  headers?: Record<string, string>;
  fetchImpl?: typeof fetch;
}): Promise<{ runId?: string; sessionId?: string }>;
