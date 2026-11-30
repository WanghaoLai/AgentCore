"""极简 Hooks：在 Agent 生命周期事件上触发回调。

事件：agent_start / iteration_start / text_delta / llm_end /
      tool_start / tool_end / tool_error / max_iterations / agent_end。
回调接收一个 dict；用 "*" 监听所有事件。回调异常只记录日志，不影响主流程。
"""

from __future__ import annotations

import inspect
import logging
from collections import defaultdict
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


class Hooks:
    def __init__(self) -> None:
        self._handlers: dict[str, list[Callable[[dict], Any]]] = defaultdict(list)

    def on(
        self,
        event: str,
        handler: Callable[[dict], Any] | None = None,
    ) -> Any:
        """可作为装饰器使用：@hooks.on("tool_end")。"""

        def register(func: Callable[[dict], Any]) -> Callable[[dict], Any]:
            self._handlers[event].append(func)
            return func

        return register(handler) if handler else register

    async def emit(self, event: str, **data: Any) -> None:
        for handler in self._handlers.get(event, []) + self._handlers.get("*", []):
            try:
                result = handler(data)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("Hook 执行失败：%s", event)
