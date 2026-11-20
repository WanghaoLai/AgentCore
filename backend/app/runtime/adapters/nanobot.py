import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import nullcontext
from typing import TYPE_CHECKING
from uuid import uuid4

import anyio

from app.harness import RunController, RunState, StopReason
from app.runtime.privacy import (
    TextRedactor,
    credential_values,
    public_stop_reason,
    public_usage,
)
from app.runtime.types import RunEvent, RunRequest, RunResult

if TYPE_CHECKING:
    from nanobot import Nanobot

logger = logging.getLogger(__name__)


class NanobotRuntimeAdapter:
    def __init__(
        self,
        bot: "Nanobot",
        *,
        secrets: set[str] | frozenset[str] = frozenset(),
        trace=None,
        controller: RunController | None = None,
        governance=None,
    ):
        self.bot = bot
        self._secrets = frozenset(secrets)
        # Streaming and non-streaming requests share the same single-run limit.
        self._lock = asyncio.Lock()
        self.trace = trace
        self.controller = controller
        self.governance = governance
        if controller:
            controller.progress.set_secrets(secrets)

    def _activation(self):
        return self.controller.activate() if self.controller else nullcontext()

    def _validate_context(self, request):
        if self.controller is None:
            return
        context = self.controller.context
        if (
            context.run_id != request.run_id
            or context.session_id != request.session_id
            or context.user_id != request.user_id
            or context.tenant_id
            != (request.config.tenant_id if request.config else None)
            or context.agent_id != (request.config.agent_id if request.config else None)
            or self.controller.snapshot().state != RunState.RUNNING
        ):
            raise RuntimeError(
                "Adapter execution context does not match the active run"
            )

    def _record_stop(self, reason):
        if self.controller:
            self.controller.record_stop(reason)

    def _hook_kwargs(self):
        hooks = []
        if (
            self.governance is None
            and self.trace is not None
            and self.trace.span is not None
        ):
            try:
                from app.observability.hooks import ToolObservationHook

                hooks.append(ToolObservationHook(self.trace))
            except Exception:  # noqa: BLE001 - Optional telemetry fails open.
                if self.controller:
                    self.controller.record_observer_failure()
                logger.warning("Tool lifecycle observation is unavailable")
        if self.controller:
            from app.harness.hooks import prepare_run_hooks

            hooks.extend(prepare_run_hooks(self.controller))
        return {"hooks": hooks} if hooks else {}

    def _check_input(self, request):
        if self.controller is not None and self.governance is None:
            from app.harness.governance import GovernanceUnavailable

            self._record_stop(StopReason.SETUP_FAILED)
            raise GovernanceUnavailable("Tool execution governance is unavailable")
        if self.governance is not None:
            self.governance.check_input(request.message)

    def _check_native_result(self, result):
        if (
            self.controller
            and result is not None
            and result.stop_reason == "max_iterations"
        ):
            from app.harness.budget import BudgetLimitError

            self.controller.record_result("max_iterations")
            self._record_stop(StopReason.BUDGET_EXCEEDED)
            raise BudgetLimitError("budget_exceeded")

    async def _execute(self, operation):
        if self.controller is None:
            return await operation()
        from app.harness.budget import BudgetLimitError

        try:
            with self._activation():
                return await self.controller.resources.execute(operation)
        except BudgetLimitError as error:
            self._record_stop(StopReason(error.reason))
            raise

    async def _close_stream(self, source, handle):
        if self.controller is None:
            try:
                await source.aclose()
            finally:
                await handle.aclose()
            return
        self.controller.begin_cleanup()
        try:
            await self.controller.resources.cleanup(source.aclose)
        finally:
            await self.controller.resources.cleanup(handle.aclose)

    async def run(self, request: RunRequest) -> RunResult:
        try:
            async with self._lock:
                self._validate_context(request)
                with (
                    self._activation(),
                    self.trace.activate() if self.trace else nullcontext(),
                ):
                    self._check_input(request)
                    result = await self._execute(
                        lambda: self.bot.run(
                            request.message,
                            session_key=f"agentcore:{request.session_id}",
                            **self._hook_kwargs(),
                        )
                    )
                self._check_native_result(result)
                if result.error:
                    raise RuntimeError("Agent execution failed")
                redactor = TextRedactor(self._secrets)
                public = RunResult(
                    content=redactor.redact(result.content),
                    session_id=request.session_id,
                    tools_used=[redactor.tool_name(name) for name in result.tools_used],
                    usage=public_usage(result.usage),
                    stop_reason=public_stop_reason(result.stop_reason),
                )
                if self.controller:
                    self.controller.record_result(public.stop_reason)
                return public
        except (asyncio.CancelledError, GeneratorExit):
            self._record_stop(StopReason.CANCELLED)
            raise
        except BaseException:
            self._record_stop(StopReason.EXECUTION_FAILED)
            raise

    async def stream(self, request: RunRequest) -> AsyncIterator[RunEvent]:
        def event(kind, data=None):
            return RunEvent(kind, request.run_id, request.session_id, data or {})

        redactor = TextRedactor(self._secrets)
        tool_ids: dict[str, str] = {}
        terminal = RunEvent.failed(request)
        failure_reason = StopReason.STREAM_INCOMPLETE
        # Assign the session immediately, including while queued.
        yield event("run.started")
        try:
            async with self._lock:
                self._validate_context(request)
                with (
                    self._activation(),
                    self.trace.activate() if self.trace else nullcontext(),
                ):
                    self._check_input(request)
                    handle = await self._execute(
                        lambda: self.bot.run_streamed(
                            request.message,
                            session_key=f"agentcore:{request.session_id}",
                            **self._hook_kwargs(),
                        )
                    )
                source = handle.stream_events()
                if self.controller:
                    self.controller.resources.retain(handle)
                    self.controller.resources.retain(source)
                try:
                    finished = False
                    while True:
                        try:
                            raw = await self._execute(lambda: anext(source))
                        except StopAsyncIteration:
                            break
                        if finished:
                            continue
                        if raw.type == "text.delta":
                            delta = redactor.feed(raw.delta)
                            if delta:
                                yield event("text.delta", {"delta": delta})
                        elif raw.type in {
                            "tool.started",
                            "tool.completed",
                            "tool.failed",
                        }:
                            redactor.secrets.update(credential_values(raw.arguments))
                            if self.governance is not None:
                                continue  # Authoritative execution facts come from governance.
                            # Never expose provider IDs, arguments, outputs, errors or metadata.
                            tool_id = tool_ids.setdefault(
                                raw.tool_call_id or "", str(uuid4())
                            )
                            data = {
                                "tool_call_id": tool_id,
                                "name": redactor.tool_name(raw.name),
                            }
                            if raw.type == "tool.failed":
                                data.update(
                                    code="tool_execution_failed",
                                    message="Tool execution failed",
                                )
                            yield event(raw.type, data)
                        elif raw.type == "run.completed":
                            result = raw.result
                            self._check_native_result(result)
                            if result is None or not result.error:
                                remaining = redactor.feed("", final=True)
                                if remaining:
                                    yield event("text.delta", {"delta": remaining})
                                terminal = event(
                                    "run.completed",
                                    {
                                        "content": redactor.redact(
                                            result.content if result else raw.content
                                        ),
                                        "usage": public_usage(
                                            result.usage if result else raw.usage
                                        ),
                                        "stop_reason": public_stop_reason(
                                            result.stop_reason if result else None
                                        ),
                                    },
                                )
                            else:
                                failure_reason = StopReason.EXECUTION_FAILED
                                self._record_stop(failure_reason)
                            finished = True
                        elif raw.type == "run.failed":
                            failure_reason = StopReason.EXECUTION_FAILED
                            self._record_stop(failure_reason)
                            finished = True
                        # Drop reasoning.*, text.completed and unknown events.
                    # Drain the SDK sentinel and let successful task cleanup finish normally.
                    with self._activation():
                        await self._execute(handle.wait)
                    if terminal.type == "run.failed":
                        self._record_stop(failure_reason)
                    if self.controller and terminal.type == "run.completed":
                        self.controller.record_result(terminal.data.get("stop_reason"))
                except (asyncio.CancelledError, GeneratorExit):
                    self._record_stop(StopReason.CANCELLED)
                    raise
                except BaseException:
                    self._record_stop(StopReason.EXECUTION_FAILED)
                    raise
                finally:
                    # Always await the handle, even if its task has already failed.
                    with self._activation():
                        with anyio.CancelScope(shield=True):
                            try:
                                await self._close_stream(source, handle)
                            except BaseException:
                                self._record_stop(StopReason.CLEANUP_FAILED)
                                raise
        except (asyncio.CancelledError, GeneratorExit):
            self._record_stop(StopReason.CANCELLED)
            raise
        except Exception as error:  # noqa: BLE001 - Only fixed public failures are safe.
            self._record_stop(StopReason.EXECUTION_FAILED)
            if self.governance is not None:
                from app.harness.governance import NativeCommandDenied

                if isinstance(error, NativeCommandDenied):
                    terminal = RunEvent.command_denied(request)
                else:
                    terminal = RunEvent.failed(request)
            else:
                terminal = RunEvent.failed(request)
        # Emit the terminal event after releasing the SDK stream and lock.
        yield terminal
