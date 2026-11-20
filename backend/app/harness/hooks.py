"""Native lifecycle adapters: payload-free observation and context checkpoints.

No registry, hook bus, model loop, authorization or budget policy lives here.
Critical construction happens before calling the SDK, outside its fail-open
turn-hook factories. Resource owners still determine the final run outcome.
"""

import logging
from threading import Lock

from nanobot.agent.hook import AgentHook

from app.harness.context import RunContext
from app.harness.controller import (
    LifecyclePhase,
    RunController,
    RunState,
    StopReason,
    current_run_context,
    current_run_controller,
)

logger = logging.getLogger(__name__)


class HookPreparationError(RuntimeError):
    """Required native checkpoints could not be prepared."""


class HookContextError(RuntimeError):
    """A native checkpoint lost its admitted execution context."""


class LifecycleObservationHook(AgentHook):
    """Observe only fixed stages; do not inspect messages, responses or tools."""

    def __init__(self, controller: RunController, context: RunContext):
        super().__init__()
        self.controller = controller
        self.context = context
        self._lock = Lock()
        self._finalized = False
        self._warned = False

    def _emit(self, phase, iteration=None):
        try:
            if current_run_context() is not self.context:
                raise RuntimeError("Lifecycle observation context mismatch")
            self.controller.observe(phase, iteration)
        except Exception:  # noqa: BLE001 - Observation must never control execution.
            self.controller.record_observer_failure()
            with self._lock:
                if not self._warned:
                    self._warned = True
                    logger.warning("Harness lifecycle observation is unavailable")

    async def before_run(self, context):
        self._emit(LifecyclePhase.BEFORE_RUN)

    async def before_iteration(self, context):
        self._emit(LifecyclePhase.BEFORE_ITERATION, context.iteration)

    async def before_model_request(self):
        self._emit(LifecyclePhase.MODEL_REQUEST)

    async def before_execute_tools(self, context):
        self._emit(LifecyclePhase.BEFORE_TOOLS, context.iteration)
        self._progress("requests", context.tool_calls)

    async def before_execute_tool(self, context, tool_call, tool, params):
        self._emit(LifecyclePhase.TOOL_ATTEMPT, context.iteration)
        self._progress("bind", tool_call)

    async def after_execute_tool(self, context, tool_call, tool, params, result):
        self._emit(LifecyclePhase.TOOL_SUCCESS, context.iteration)

    async def on_execute_tool_error(self, context, tool_call, tool, params, error):
        self._emit(LifecyclePhase.TOOL_ERROR, context.iteration)

    async def after_iteration(self, context):
        self._emit(LifecyclePhase.AFTER_ITERATION, context.iteration)
        self._progress("settle_requests")

    def _progress(self, method, *args):
        try:
            getattr(self.controller.progress, method)(*args)
        except Exception:  # noqa: BLE001 - Optional UI observation cannot control execution.
            self.controller.record_observer_failure()

    async def after_run(self, context):
        self._emit(LifecyclePhase.AFTER_RUN)

    async def on_error(self, context):
        self._emit(LifecyclePhase.RUN_ERROR)

    async def on_finally(self, context):
        with self._lock:
            if self._finalized:
                return
            self._finalized = True
        if context.stop_reason == "cancelled":
            self._emit(LifecyclePhase.RUN_CANCELLED)
        self._emit(LifecyclePhase.FINALLY)


class ExecutionContextHook(AgentHook):
    """Fail-closed context checks; this is not a tool admission policy."""

    def __init__(self, controller: RunController, context: RunContext):
        super().__init__(reraise=True)
        self.controller = controller
        self.context = context

    def validate(self, native_context=None):
        if (
            current_run_controller() is not self.controller
            or current_run_context() is not self.context
            or self.controller.snapshot().state != RunState.RUNNING
            or (
                native_context is not None
                and native_context.session_key != f"agentcore:{self.context.session_id}"
            )
        ):
            self.controller.record_stop(StopReason.EXECUTION_FAILED)
            raise HookContextError("Harness execution context is unavailable")

    async def before_run(self, context):
        self.validate()

    async def before_iteration(self, context):
        self.validate(context)

    async def before_model_request(self):
        self.validate()

    async def before_execute_tools(self, context):
        self.validate(context)

    async def before_execute_tool(self, context, tool_call, tool, params):
        self.validate(context)


def prepare_run_hooks(controller: RunController) -> list[AgentHook]:
    """Prepare one SDK invocation's hooks while its run binding is active."""
    context = current_run_context()
    try:
        if context is None:
            raise HookContextError("Missing execution context")
        checkpoint = ExecutionContextHook(controller, context)
        if not isinstance(checkpoint, AgentHook) or checkpoint._reraise is not True:
            raise HookPreparationError("Invalid checkpoint")
        checkpoint.validate()
    except Exception:  # noqa: BLE001 - Never pass a missing checkpoint to the SDK.
        controller.record_stop(StopReason.SETUP_FAILED)
        raise HookPreparationError(
            "Harness checkpoints could not be prepared"
        ) from None

    try:
        observer = LifecycleObservationHook(controller, context)
        if not isinstance(observer, AgentHook) or observer._reraise:
            raise TypeError("Invalid observation hook")
    except Exception:  # noqa: BLE001 - Optional observation fails open.
        controller.record_observer_failure()
        logger.warning("Harness lifecycle observation is unavailable")
        return [checkpoint]
    return [observer, checkpoint]
