import type { RunEvent } from "@/types";
const pause = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    if (signal?.aborted)
      return reject(new DOMException("Aborted", "AbortError"));
    const abort = () => {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", abort, { once: true });
  });
export async function demoStream({
  message,
  sessionId,
  signal,
  onEvent,
}: {
  message: string;
  sessionId: string;
  signal: AbortSignal;
  onEvent: (event: RunEvent) => void;
}) {
  const runId = crypto.randomUUID();
  const emit = (type: RunEvent["type"], data: RunEvent["data"] = {}) =>
    onEvent({ type, data, session_id: sessionId, run_id: runId });
  emit("run.started");
  await pause(300, signal);
  const tool = crypto.randomUUID();
  emit("tool.started", { name: "workspace_search", tool_call_id: tool });
  await pause(650, signal);
  emit("tool.completed", { name: "workspace_search", tool_call_id: tool });
  const subject = message.split("\n")[0]!.slice(0, 90).replace(/[<>]/g, "");
  const content = `好的，我们一起把这件事梳理清楚。\n\n### 关于「${subject}」\n\n建议按照 **明确目标 → 拆解任务 → 验证结果** 的顺序推进：\n\n1. **明确边界**：列出输入、预期输出和需要遵守的约束。\n2. **先完成核心流程**：把最重要的一条路径跑通，再逐步补齐细节。\n3. **保持可验证**：为关键行为补充测试，记录结果与下一步行动。\n\n> 这是一条前端演示回复，用于体验流式输出与工具状态展示。连接真实服务后，将由 Agent 根据实际任务生成回答。\n\n你希望先细化哪一个步骤？`;
  for (let i = 0; i < content.length; i += 8) {
    await pause(22, signal);
    emit("text.delta", { delta: content.slice(i, i + 8) });
  }
  emit("run.completed", { content, usage: null, stop_reason: "stop" });
}
