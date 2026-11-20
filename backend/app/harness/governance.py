"""Project policy at native execution boundaries, separate from observation."""

from collections.abc import Callable

from nanobot.agent.execution_policy import ExecutionControlError
from nanobot.agent.tools.base import ToolResult
from nanobot.agent.tools.context import current_request_context
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolExecutionAborted, ToolRegistry

from app.harness.budget import BudgetLimitError
from app.harness.controller import (
    RunController,
    RunState,
    StopReason,
    current_run_context,
    current_run_controller,
)
from app.harness.loops import FingerprintLimitError, LoopAction


class GovernanceUnavailable(ToolExecutionAborted):
    """A required admission check is unavailable; never continue ungoverned."""


class BudgetExecutionError(ToolExecutionAborted, ExecutionControlError):
    def __init__(self, reason: str):
        super().__init__("Execution stopped by configured limits")
        self.reason = reason


class LoopExecutionError(ToolExecutionAborted, ExecutionControlError):
    reason = "loop_detected"

    def __init__(self):
        super().__init__("Execution stopped after repeated tool outcomes")


_LOOP_WARNING = "[Harness loop warning] Repeated tool outcomes show no new progress. Change parameters or approach; do not repeat this call."
_LOOP_DENIED = "Repeated tool call refused because no new progress was observed. Choose a different approach."


class NativeCommandDenied(ToolExecutionAborted):
    """Native commands are not exposed as platform operations."""

    reason = "command_not_available"


class ToolGovernance:
    """One root run's fail-closed policy; no raw Tool proxies or second registry."""

    def __init__(self, controller: RunController, *, tool_observer=None):
        self.controller = controller
        self._tool_observer = tool_observer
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

    async def loop_context(self, request):
        from nanobot.runtime_context import (
            RuntimeContextBlock,
            wrap_runtime_context_lines,
        )

        self._require_run()
        if not self.controller.context.policy.loop_detection:
            return None
        if request.session_key != f"agentcore:{self.controller.context.session_id}":
            self._unavailable()
        return RuntimeContextBlock(
            source="harness_loop_policy",
            content=wrap_runtime_context_lines(
                [
                    "Loop safeguard: respect Harness warnings and refusals. Choose a different approach after unchanged tool outcomes; keep read-only polling finite and look for state changes."
                ]
            ),
        )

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
            self._blocked("state")
            raise
        except Exception:  # noqa: BLE001 - Policy failure cannot become permission.
            self._blocked("state")
            self._unavailable()
        if not allowed:
            self._blocked("policy")
            return ToolResult.error(
                "Tool is not available for this run", error_code="policy_denied"
            )
        try:
            admission = self.controller.loops.before(
                self._require_run().scope_id,
                f"{type(tool).__module__}.{type(tool).__qualname__}:{tool.name}",
                params,
                read_only=bool(tool.read_only),
            )
        except FingerprintLimitError:
            self._blocked("input")
            return ToolResult.error(
                "Tool arguments exceed loop detection bounds",
                error_code="loop_input_rejected",
            )
        except Exception:  # noqa: BLE001 - Required detector failures must close admission.
            self._blocked("state")
            self._unavailable()
        if admission.action == LoopAction.STOP:
            self._blocked("loop")
            self.controller.record_stop(StopReason.LOOP_DETECTED)
            raise LoopExecutionError()
        if admission.action == LoopAction.DENY:
            self._blocked("loop")
            return ToolResult.error(_LOOP_DENIED, error_code="loop_call_denied")
        try:
            try:
                reservation, _ = self.controller.budget.reserve("tool")
            except BudgetLimitError as error:
                self._blocked("budget")
                self._budget_failure(error)
            except Exception:  # noqa: BLE001 - Reservation is required execution control.
                self._blocked("state")
                self._budget_failure(BudgetLimitError("execution_failed"))
            entered = False

            async def invoke_tool():
                nonlocal entered
                entered = True
                operation = lambda: tool.execute(**params)
                if self._tool_observer is not None:
                    return await self._tool_observer.execute(operation)
                return await operation()

            try:
                try:
                    result = await self.controller.resources.execute(invoke_tool)
                except (BudgetLimitError, ToolExecutionAborted, ExecutionControlError):
                    raise
                except Exception as error:
                    warning = self._loop_complete(
                        admission.ticket,
                        [
                            type(error).__module__,
                            type(error).__qualname__,
                            error.args,
                        ],
                        error=True,
                        exception=True,
                    )
                    if warning:
                        return ToolResult.error(
                            _LOOP_WARNING, error_code="loop_warning"
                        )
                    raise
                warning = self._loop_complete(
                    admission.ticket,
                    result,
                    error=isinstance(result, ToolResult) and result.is_error,
                    error_code=getattr(result, "error_code", None),
                )
                if warning and isinstance(result, str):
                    return ToolResult(
                        result + "\n\n" + _LOOP_WARNING,
                        is_error=isinstance(result, ToolResult) and result.is_error,
                        error_code=getattr(result, "error_code", None),
                    )
                return result
            except BudgetLimitError as error:
                if not entered:
                    self._blocked("budget")
                self._budget_failure(error)
            finally:
                self._settle(reservation)
        finally:
            self.controller.loops.abandon(admission.ticket)

    def _blocked(self, reason):
        if self._tool_observer is not None:
            self._tool_observer.blocked(reason)

    def _loop_complete(self, ticket, outcome, **classification):
        try:
            return self.controller.loops.complete(ticket, outcome, **classification)
        except Exception:  # noqa: BLE001 - Lost outcome tracking cannot enable new work.
            self._unavailable()

    def _budget_failure(self, error):
        try:
            reason = StopReason(error.reason)
        except ValueError:
            reason = StopReason.EXECUTION_FAILED
        self.controller.record_stop(reason)
        raise BudgetExecutionError(reason.value) from None

    def _settle(self, reservation, **usage):
        try:
            self.controller.budget.settle(reservation, **usage)
        except Exception:  # noqa: BLE001 - Settlement failure must close admission.
            self._budget_failure(BudgetLimitError("execution_failed"))

    async def model_attempt(self, provider, kwargs, invoke):
        try:
            self._require_run()
        except ToolExecutionAborted:
            reason = (
                self.controller.snapshot().stop_reason or StopReason.EXECUTION_FAILED
            )
            raise BudgetExecutionError(reason.value) from None
        try:
            input_tokens = None
            if self.controller.context.policy.max_total_tokens is not None:
                from nanobot.utils.helpers import estimate_prompt_tokens_chain

                context = kwargs.get("provider_context")
                if (
                    context is not None
                    and context.current_conversation_state is not None
                ):
                    raise BudgetLimitError("usage_unavailable")
                input_tokens, _ = estimate_prompt_tokens_chain(
                    provider,
                    kwargs.get("model"),
                    kwargs["messages"],
                    kwargs.get("tools"),
                )
            reservation, output = self.controller.budget.reserve(
                "model",
                input_tokens=input_tokens,
                max_output=kwargs.get("max_tokens", 0),
            )
        except BudgetLimitError as error:
            self._budget_failure(error)
        except Exception:  # noqa: BLE001 - Admission failure cannot permit a request.
            self._budget_failure(BudgetLimitError("execution_failed"))
        if self.controller.context.policy.max_total_tokens is not None:
            kwargs["max_tokens"] = output
        response = None
        try:
            response = await self.controller.resources.execute(invoke)
            return response
        except BudgetLimitError as error:
            self._budget_failure(error)
        finally:
            usage = response.usage if response is not None else None
            self._settle(
                reservation,
                reported=getattr(usage, "reported_tokens", None),
                estimated=getattr(usage, "estimated_tokens", None),
            )
