"""Project policy at native execution boundaries, separate from observation."""

from collections.abc import Callable

from nanobot.agent.tools.base import ToolResult
from nanobot.agent.tools.context import current_request_context
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolExecutionAborted, ToolRegistry

from app.harness.controller import (
    RunController,
    RunState,
    StopReason,
    current_run_context,
    current_run_controller,
)


class GovernanceUnavailable(ToolExecutionAborted):
    """A required admission check is unavailable; never continue ungoverned."""


class NativeCommandDenied(ToolExecutionAborted):
    """Native commands are not exposed as platform operations."""


class ToolGovernance:
    """One root run's fail-closed policy; no raw Tool proxies or second registry."""

    def __init__(self, controller: RunController):
        self.controller = controller
        self._command_name: Callable[[str], str | None] | None = None

    def bind_commands(self, command_name: Callable[[str], str | None]) -> None:
        if self._command_name is not None or not callable(command_name):
            self._unavailable()
        self._command_name = command_name

    def _unavailable(self):
        self.controller.record_stop(StopReason.EXECUTION_FAILED)
        raise GovernanceUnavailable(
            "Tool execution governance is unavailable"
        ) from None

    def _require_run(self):
        context = current_run_context()
        if (
            current_run_controller() is not self.controller
            or context is None
            or context.run_id != self.controller.context.run_id
            or self.controller.snapshot().state != RunState.RUNNING
        ):
            self._unavailable()
        return context

    def registry(self) -> ToolRegistry:
        self._require_run()
        return ToolRegistry(execution_interceptor=self.execute)

    def check_input(self, message: str) -> None:
        try:
            self._require_run()
            if self._command_name is None:
                self._unavailable()
            command = self._command_name(message)
        except ToolExecutionAborted:
            raise
        except Exception:  # noqa: BLE001 - A classifier failure cannot admit input.
            self._unavailable()
        if command is not None:
            self.controller.record_stop(StopReason.POLICY_DENIED)
            raise NativeCommandDenied("Native commands are not available")

    def before_spawn(self) -> None:
        self._require_run()
        # No child tasks until root lifetime, budgets and scope propagation are
        # integrated. This native guard runs before session/task allocation.
        self.controller.record_stop(StopReason.POLICY_DENIED)
        raise GovernanceUnavailable("Subagent creation is not available")

    def _allowed(self, tool, params) -> bool:
        context = self._require_run()
        if tool.name in context.policy.denied_tools:
            return False
        # Exact audited native type and name: a plugin with the same name or a
        # subclass is not implicitly trusted. MCP and all other tools stay closed.
        if type(tool) is not MessageTool or tool.name != "message":
            return False
        native = current_request_context()
        return not (
            native is None
            or native.session_key != f"agentcore:{context.session_id}"
            or not native.channel
            or not native.chat_id
            or (params.get("channel") or native.channel) != native.channel
            or (params.get("chat_id") or native.chat_id) != native.chat_id
            or bool(params.get("media"))
        )

    async def execute(self, tool, params, call_id):
        try:
            allowed = self._allowed(tool, params)
        except ToolExecutionAborted:
            raise
        except Exception:  # noqa: BLE001 - Policy failure cannot become permission.
            self._unavailable()
        if not allowed:
            return ToolResult.error(
                "Tool is not available for this run", error_code="policy_denied"
            )
        # Keep ordinary native tool errors recoverable. Only admission failures
        # above become control exceptions; cancellation propagates unchanged.
        return await tool.execute(**params)
