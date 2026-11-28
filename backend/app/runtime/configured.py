"""Project-owned configuration, native SDK execution and native session persistence."""

import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from pathlib import Path

import anyio

from app.harness import HarnessConfig, RunContext, RunController, StopReason
from app.runtime.adapters.nanobot import NanobotRuntimeAdapter
from app.runtime.privacy import credential_values
from app.runtime.storage import restore_visible_history, runtime_location
from app.runtime.types import RunEvent, RuntimeConfig

_HARNESS_STOP_REASONS = {
    "budget_exceeded",
    "deadline_exceeded",
    "usage_unavailable",
    "queue_timeout",
    "cleanup_timeout",
    "worker_unavailable",
    "loop_detected",
}


def resolved_key(config: RuntimeConfig) -> str:
    if config.api_key is not None:
        key = config.api_key.get_secret_value().strip()
        if key:
            return key
    if config.credential_ref:
        if not config.credential_ref.startswith("env:"):
            raise ValueError("Only environment credential references are supported")
        key = os.environ.get(config.credential_ref.removeprefix("env:"), "")
        if key:
            return key
    if config.provider != "ollama":
        raise ValueError("Model credential is not configured")
    return ""


def _sdk_config_data(config: RuntimeConfig, *, policy=None) -> dict:
    # This dictionary is private, in-memory SDK input. Never serialize or return it.
    key = resolved_key(config)
    data = {
        "agents": {
            "defaults": {
                "model": config.model,
                "provider": config.provider,
                "temperature": config.temperature,
                "max_tokens": config.max_tokens,
                "max_tool_iterations": 20,
            }
        },
        "providers": {config.provider: {"api_key": key, "api_base": config.base_url}},
        "tools": {
            "restrict_to_workspace": True,
            "exec": {"enable": False},
            "cli_apps": {"enable": False},
            "my": {"enable": False},
            "file": {"enable": False},
            "web": {"enable": False},
            "image_generation": {"enabled": False},
            "mcp_servers": {},
        },
        "channels": {"show_reasoning": False},
    }
    if policy is not None:
        from nanobot.providers.base import CONTEXT_SAFETY_BUFFER

        if config.max_tokens + CONTEXT_SAFETY_BUFFER >= policy.context_window_tokens:
            raise ValueError("Model output leaves no usable context window")
        data["agents"]["defaults"].update(
            context_window_tokens=policy.context_window_tokens,
            max_tool_result_chars=policy.max_tool_result_chars,
            disabled_skills=list(policy.disabled_skills),
        )
    return data


def sdk_config(config: RuntimeConfig, *, workspace=None, source=None, policy=None):
    from loguru import logger
    from nanobot.config.schema import Config

    logger.disable("nanobot")
    result = Config.model_validate(_sdk_config_data(config, policy=policy))
    if workspace is not None:
        result.agents.defaults.workspace = str(workspace)
    if source is not None:
        # Bind native storage paths without writing a configuration file.
        result.bind_source_path(source)
    return result


def build_bot(
    config,
    workspace,
    source,
    *,
    trace=None,
    resource_stack=None,
    governance=None,
    mcp_snapshot=None,
    pinned_catalogs=None,
):
    from nanobot import Nanobot
    from nanobot.agent.hooks import create_file_edit_activity_hook
    from nanobot.agent.loop import AgentLoop
    from nanobot.agent.tools.registry import ToolRegistry
    from nanobot.goal.assembly import install_goal
    from nanobot.providers.factory import make_provider

    settings = sdk_config(
        config,
        workspace=workspace,
        source=source,
        policy=governance.controller.context.policy if governance else None,
    )
    mcp_secrets = frozenset()
    if mcp_snapshot is not None and mcp_snapshot.servers:
        servers, mcp_secrets = (
            mcp_snapshot.native_configs()
            if pinned_catalogs is None
            else mcp_snapshot.native_configs(pinned_catalogs=pinned_catalogs)
        )
        settings.tools.mcp_servers = servers
    provider = make_provider(settings)
    owner = provider
    if resource_stack is not None:

        async def close_partial_assembly():
            await owner.aclose()

        resource_stack.push_async_callback(close_partial_assembly)
    if governance is not None:
        provider.set_llm_call_interceptor(governance.model_attempt)
    # OpenAI-compatible providers already use native Langfuse instrumentation.
    # The current Anthropic provider doesn't; use its payload-free native observer.
    if trace is not None and trace.span is not None and config.provider == "anthropic":
        provider.set_llm_call_observer(trace.generation)
    # Native assembly; file/image stay disabled, MCP only comes from the snapshot.
    loop = AgentLoop.from_config(
        settings,
        hook_factories=[create_file_edit_activity_hook],
        tool_registry=governance.registry()
        if governance is not None
        else ToolRegistry(),
        builtin_assembly=None if governance is not None else install_goal,
        **(
            {
                "subagent_registry_factory": governance.registry,
                "subagent_before_spawn": governance.before_spawn,
            }
            if governance is not None
            else {}
        ),
        provider=provider,
    )
    owner = loop
    if governance is not None:
        # Retain native classification, without Goal tools or auto-resume policy.
        from nanobot.goal.command import register_goal_command

        register_goal_command(loop.commands)
        governance.bind_commands(loop.commands.command_name)
        if governance.controller.context.policy.loop_detection:
            loop.register_runtime_context_provider(governance.loop_context)
        if trace is not None and trace.span is not None:
            try:
                from app.observability.hooks import context_recorder

                loop.bus.outbound_recorder = context_recorder(
                    trace, governance.controller
                )
            except Exception:  # noqa: BLE001 - Optional context observation fails open.
                governance.controller.record_observer_failure()
    if mcp_snapshot is not None and mcp_snapshot.servers:
        from nanobot.agent.tools.mcp import MCPProvider

        mcp_provider = MCPProvider.from_config(
            settings,
            loop.tools,
            server_loader=lambda: (settings.tools.mcp_servers, settings.network),
        )
        if resource_stack is not None:
            resource_stack.push_async_callback(mcp_provider.aclose)
        governance.bind_mcp(mcp_provider, loop.tools, mcp_secrets)
        return Nanobot(loop, config=settings, mcp_provider=mcp_provider)
    return Nanobot(loop, config=settings)


def _tool_observer(trace, controller):
    if trace is None or trace.span is None:
        return None
    try:
        from app.observability.hooks import ToolExecutionObserver

        return ToolExecutionObserver(
            trace, on_failure=controller.record_observer_failure
        )
    except Exception:  # noqa: BLE001 - Optional observation must fail open.
        controller.record_observer_failure()
        return None


def _harness_summary(trace, controller):
    if trace is not None and controller is not None:
        try:
            trace.harness_summary(
                controller.snapshot(), progress_dropped=controller.progress.dropped
            )
        except Exception:  # noqa: BLE001 - Export/summary never changes the outcome.
            controller.record_observer_failure()


class ConfiguredNanobotRuntime:
    """One worker, one admitted native run. No unbounded bot cache or global config inheritance."""

    def __init__(
        self, data_dir: Path, secrets=frozenset(), *, observability=None, harness=None
    ):
        from loguru import logger

        # Upstream logs full prompts/replies. Keep those out of platform console logs.
        logger.disable("nanobot")
        self.data_dir = data_dir
        self.secrets = frozenset(secrets)
        self._lock = asyncio.Lock()
        self.observability = observability
        self.harness = HarnessConfig.model_validate({} if harness is None else harness)
        self._quarantine = None
        from app.harness.managers import MCPManager

        self.mcp_manager = MCPManager(data_dir)

    @property
    def quarantined(self) -> bool:
        return self._quarantine is not None

    def _new_controller(self, request):
        policy = self.harness
        if request.task_id is not None:
            policy = policy.model_copy(update={"enabled": True})
        if not policy.enabled:
            return None
        return RunController(RunContext.from_request(request, policy))

    @asynccontextmanager
    async def _admission(self, controller):
        from app.harness.budget import BudgetLimitError
        from app.harness.resources import WorkerUnavailable

        if controller is None:
            async with self._lock:
                if self._quarantine is not None:
                    raise WorkerUnavailable()
                yield
            return
        try:
            remaining = controller.budget.queue_remaining()
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                await self._lock.acquire()
        except TimeoutError:
            controller.record_stop(StopReason.QUEUE_TIMEOUT)
            raise BudgetLimitError("queue_timeout") from None
        try:
            if self._quarantine is not None:
                controller.record_stop(StopReason.WORKER_UNAVAILABLE)
                raise WorkerUnavailable()
            yield
        finally:
            self._lock.release()

    async def _close(self, controller, resource, close):
        if controller is None:
            await close()
            return
        controller.resources.retain(resource)
        try:
            await controller.resources.cleanup(close)
        except BaseException:
            controller.record_stop(StopReason.CLEANUP_FAILED)
            self._quarantine = controller.resources
            raise

    @asynccontextmanager
    async def adapter(self, run, trace=None, *, controller=None):
        controller = controller or self._new_controller(run)
        ready = False
        governance = mcp_snapshot = skill_snapshot = None
        try:
            if controller:
                controller.queue()
            if run.config is None:
                raise ValueError("Agent configuration is required")
            config = run.config
            async with self._admission(controller):
                if controller:
                    controller.start()
                # A binding encloses only construction, never the yield below.
                with controller.activate() if controller else nullcontext():
                    if controller:
                        from app.harness.governance import ToolGovernance

                        if run.task_id is None:
                            document = self.mcp_manager.read(config.tenant_id)
                            mcp_snapshot = self.mcp_manager.snapshot(
                                config.tenant_id, config.agent_id, document=document
                            )
                            from app.harness.skills import SkillManager

                            skill_snapshot = SkillManager(self.data_dir).snapshot(
                                config.tenant_id,
                                config.agent_id,
                                document,
                                controller.context.policy.disabled_skills,
                            )
                        elif run.task_knowledge is not None:
                            mcp_snapshot = run.task_knowledge.snapshot
                        governance = ToolGovernance(
                            controller,
                            tool_observer=_tool_observer(trace, controller),
                            mcp_grants=mcp_snapshot.grants
                            if mcp_snapshot
                            else frozenset(),
                            durable=run.task_id is not None,
                            model_admission=run.model_admission,
                            durable_capabilities=run.task_knowledge.capabilities
                            if run.task_knowledge is not None
                            else None,
                            tool_execution=run.tool_execution,
                        )
                    location = runtime_location(self.data_dir, run)
                    workspace, path = location.workspace, location.source
                    pinned_catalogs = (
                        run.task_knowledge.materialize(path.parent)
                        if run.task_knowledge is not None
                        else None
                    )
                    (workspace / "SOUL.md").write_text(
                        config.system_prompt, encoding="utf-8"
                    )
                    assembly = AsyncExitStack()
                    built = False
                    try:
                        bot = build_bot(
                            config,
                            workspace,
                            path,
                            resource_stack=assembly,
                            **({"trace": trace} if trace else {}),
                            **({"governance": governance} if governance else {}),
                            **(
                                {"mcp_snapshot": mcp_snapshot}
                                if mcp_snapshot and mcp_snapshot.servers
                                else {}
                            ),
                            **(
                                {"pinned_catalogs": pinned_catalogs}
                                if pinned_catalogs
                                else {}
                            ),
                        )
                        # Nanobot now owns the complete loop/provider assembly.
                        assembly.pop_all()
                        built = True
                        if controller:
                            controller.resources.retain(bot)
                    except (asyncio.CancelledError, GeneratorExit):
                        if controller:
                            controller.record_stop(StopReason.CANCELLED)
                        raise
                    except BaseException:
                        if controller:
                            controller.record_stop(StopReason.SETUP_FAILED)
                        raise
                    finally:
                        with anyio.CancelScope(shield=True):
                            try:
                                if built:
                                    await assembly.aclose()
                                else:
                                    await self._close(
                                        controller, assembly, assembly.aclose
                                    )
                            except BaseException:
                                if controller:
                                    controller.record_stop(StopReason.CLEANUP_FAILED)
                                raise
                unsubscribe = None
                try:
                    key = resolved_key(config)
                    adapter = NanobotRuntimeAdapter(
                        bot,
                        secrets=self.secrets
                        | credential_values(dict(os.environ))
                        | (governance.mcp_secrets if governance else frozenset())
                        | ({key} if key else set()),
                        trace=trace,
                        controller=controller,
                        governance=governance,
                    )
                    if mcp_snapshot is not None and mcp_snapshot.servers:
                        with controller.activate():
                            # Reject before starting any MCP transport. The SDK
                            # repeats admission at its input boundary.
                            governance.check_input(run.message)
                        try:
                            with controller.activate():
                                await controller.resources.execute(
                                    governance.prepare_mcp
                                )
                        finally:
                            if trace is not None:
                                try:
                                    status = controller.snapshot().mcp
                                    trace.mcp_status(
                                        status.configured,
                                        status.connected,
                                        status.failed,
                                    )
                                except Exception:  # noqa: BLE001 - Optional telemetry fails open.
                                    controller.record_observer_failure()
                    if controller:
                        if skill_snapshot is not None and skill_snapshot.entries:
                            bot.runtime.add_context_provider(
                                skill_snapshot.provider(workspace, run.session_id)
                            )
                        if run.task_id is None:
                            from app.harness.knowledge import (
                                read_shared_knowledge,
                                shared_knowledge_provider,
                            )

                            knowledge = read_shared_knowledge(self.data_dir, config)
                            if knowledge is not None:
                                bot.runtime.add_context_provider(
                                    shared_knowledge_provider(knowledge, run.session_id)
                                )
                    if run.visible_history:
                        with controller.activate() if controller else nullcontext():
                            if controller:
                                await controller.resources.execute(
                                    lambda: restore_visible_history(bot, run)
                                )
                            else:
                                await restore_visible_history(bot, run)
                    if run.native_turn_persisted is not None:

                        async def observe_persisted_turn(event):
                            if (
                                event.context.session_key
                                == f"agentcore:{run.session_id}"
                            ):
                                await run.native_turn_persisted()

                        unsubscribe = bot.runtime.on_session_turn_persisted(
                            observe_persisted_turn
                        )
                    ready = True
                    yield adapter
                except (asyncio.CancelledError, GeneratorExit):
                    if controller:
                        controller.record_stop(StopReason.CANCELLED)
                    raise
                except BaseException:
                    if controller:
                        controller.record_stop(
                            StopReason.EXECUTION_FAILED
                            if ready
                            else StopReason.SETUP_FAILED
                        )
                    raise
                finally:
                    if unsubscribe is not None:
                        unsubscribe()
                    if controller:
                        controller.begin_cleanup()
                    # Cleanup rebinds in its own Task and releases before return.
                    with controller.activate() if controller else nullcontext():
                        with anyio.CancelScope(shield=True):
                            try:
                                await self._close(controller, bot, bot.aclose)
                                if controller:
                                    if controller.snapshot().cleanup_failed:
                                        self._quarantine = controller.resources
                                    else:
                                        controller.resources.release()
                            except BaseException:
                                if controller:
                                    self._quarantine = controller.resources
                                    controller.record_stop(StopReason.CLEANUP_FAILED)
                                raise
        except (asyncio.CancelledError, GeneratorExit):
            if controller:
                controller.record_stop(StopReason.CANCELLED)
            raise
        except BaseException:
            if controller:
                controller.record_stop(
                    StopReason.EXECUTION_FAILED if ready else StopReason.SETUP_FAILED
                )
            raise
        finally:
            if controller:
                controller.finish()

    async def run(self, request):
        controller = self._new_controller(request)
        trace = self.observability.start(request) if self.observability else None
        status, usage = "cancelled", None
        try:
            async with self.adapter(request, trace, controller=controller) as adapter:
                result = await adapter.run(request)
            status, usage = "completed", result.usage
            result.run_id = request.run_id
            result.trace_id = trace.trace_id if trace else None
            return result
        except Exception as error:
            status = "failed"
            if controller:
                reason = controller.finish().reason.value
                error_reason = getattr(error, "reason", None)
                if not isinstance(error_reason, str):
                    error_reason = None
                if reason != error_reason and (
                    reason in _HARNESS_STOP_REASONS
                    or error_reason in _HARNESS_STOP_REASONS
                ):
                    from app.harness.budget import BudgetLimitError

                    raise BudgetLimitError(reason) from None
            raise
        finally:
            if trace:
                _harness_summary(trace, controller)
                trace.finish(
                    controller.finish().state.value if controller else status, usage
                )

    async def stream(self, request):
        controller = self._new_controller(request)
        trace = self.observability.start(request) if self.observability else None
        source = self._stream(request, controller, trace)
        if controller:
            from app.harness.progress import merge_progress

            source = merge_progress(source, controller.progress, request)
        try:
            async for event in source:
                yield event
        finally:
            await source.aclose()

    async def _stream(self, request, controller, trace):
        status, usage = "cancelled", None
        interrupted = False
        terminal = RunEvent.failed(request)
        try:
            if controller:
                controller.queue()
            yield RunEvent(
                "run.started",
                request.run_id,
                request.session_id,
                {"trace_id": trace.trace_id} if trace and trace.trace_id else {},
            )
            async with self.adapter(request, trace, controller=controller) as adapter:
                source = adapter.stream(request)
                try:
                    async for event in source:
                        if event.type in {"run.completed", "run.failed"}:
                            terminal = event
                            status = (
                                "completed"
                                if event.type == "run.completed"
                                else "failed"
                            )
                            usage = event.data.get("usage")
                        elif event.type != "run.started":
                            yield event
                except (asyncio.CancelledError, GeneratorExit):
                    interrupted = True
                    if controller:
                        controller.record_stop(StopReason.CANCELLED)
                    raise
                finally:
                    with anyio.CancelScope(shield=True):
                        await source.aclose()
        except Exception as error:
            # Setup failures use the fixed public error contract.
            if interrupted:
                # A cleanup error must not make a closing async generator yield.
                raise
            status = "failed"
            terminal = RunEvent.failed(request)
            if controller:
                from app.harness.governance import NativeCommandDenied

                if isinstance(error, NativeCommandDenied):
                    terminal = RunEvent.command_denied(request)
        finally:
            # Closing at the first public yield never enters adapter().
            if controller:
                outcome = controller.finish()
                status = outcome.state.value
                if outcome.reason.value in _HARNESS_STOP_REASONS:
                    terminal = RunEvent.stopped(request, outcome.reason.value)
            if trace:
                _harness_summary(trace, controller)
                trace.finish(status, usage)
        yield terminal
