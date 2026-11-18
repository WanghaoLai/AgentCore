import { streamChat } from "./chat-stream.js";

const form = document.querySelector("form");
const input = document.querySelector("textarea");
const send = document.querySelector("#send");
const stop = document.querySelector("#stop");
const status = document.querySelector("#status");
const conversation = document.querySelector("#conversation");
let sessionId, controller;

function message(role, text) {
  const article = document.createElement("article");
  const label = document.createElement("strong");
  label.textContent = role;
  const body = document.createElement("div");
  body.className = "message";
  body.textContent = text;
  article.append(label, body);
  conversation.append(article);
  return { article, body };
}

stop.addEventListener("click", () => controller?.abort());
window.addEventListener("pagehide", () => controller?.abort());
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text || controller) return;
  message("你", text);
  const answer = message("Agent", "");
  const tools = document.createElement("ul");
  answer.article.append(tools);
  const calls = new Map();
  controller = new AbortController();
  send.disabled = true;
  stop.disabled = false;
  input.value = "";
  status.textContent = "正在连接…";
  try {
    await streamChat({ message: text, sessionId, signal: controller.signal, onEvent(event) {
      if (event.type === "run.started") {
        sessionId = event.session_id;
        status.textContent = "正在处理…";
      } else if (event.type === "text.delta") {
        answer.body.textContent += event.data.delta;
        status.textContent = "正在回答…";
      } else if (event.type.startsWith("tool.")) {
        const id = event.data.tool_call_id;
        if (!calls.has(id)) {
          const item = document.createElement("li");
          calls.set(id, item);
          tools.append(item);
        }
        const state = { "tool.started": "执行中", "tool.completed": "已完成", "tool.failed": "失败" }[event.type];
        calls.get(id).textContent = `${event.data.name} · ${state}`;
      } else if (event.type === "run.completed") {
        // The final answer is authoritative; do not append it a second time.
        answer.body.textContent = event.data.content;
        status.textContent = "回答完成";
      }
    } });
  } catch (error) {
    status.textContent = error.name === "AbortError" ? "已停止，回答可能不完整"
      : error.name === "ChatStreamError" ? error.message : "连接失败，请重试";
  } finally {
    controller = undefined;
    send.disabled = false;
    stop.disabled = true;
    input.focus();
  }
});
