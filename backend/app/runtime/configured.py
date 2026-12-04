"""Project-owned configuration, native SDK execution and native session persistence."""

import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import anyio

from app.harness import HarnessConfig, RunContext, RunController, StopReason
from app.harness.governance import (
    GovernanceUnavailable,
    NativeCommandDenied,
    ToolGovernance,
)
from app.runtime.adapters.nanobot import NanobotRuntimeAdapter
from app.runtime.privacy import environment_credential_values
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
    if config.stateless_model_requests:
        from nanobot.providers.registry import find_by_name

        spec = find_by_name(config.provider)
        if spec and "chat_completions" in spec.request_apis:
            # Send the complete visible request on each turn so budget admission
            # can estimate it without relying on remote conversation state.
            data["agents"]["defaults"]["api"] = {"supported_apis": ["chat_completions"]}
    if policy is not None:
        data["agents"]["defaults"]["disabled_skills"] = list(policy.disabled_skills)
    if policy is not None and policy.enabled:
        from nanobot.providers.base import CONTEXT_SAFETY_BUFFER

        if config.max_tokens + CONTEXT_SAFETY_BUFFER >= policy.context_window_tokens:
            raise ValueError("Model output leaves no usable context window")
        data["agents"]["defaults"].update(
            context_window_tokens=policy.context_window_tokens,
            max_tool_result_chars=policy.max_tool_result_chars,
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
    governance,
    trace=None,
    resource_stack=None,
    mcp_snapshot=None,
    pinned_catalogs=None,
):
    from nanobot import Nanobot
    from nanobot.agent.hooks import create_file_edit_activity_hook
    from nanobot.agent.loop import AgentLoop
    from nanobot.goal.command import register_goal_command
    from nanobot.providers.factory import make_provider

    if governance is None:
        raise GovernanceUnavailable("Tool execution governance is unavailable")
    registry = governance.registry()
    settings = sdk_config(
        config,
        workspace=workspace,
        source=source,
        policy=governance.controller.context.policy,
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
    provider.set_llm_call_interceptor(governance.model_attempt)
    # OpenAI-compatible providers already use native Langfuse instrumentation.
    # The current Anthropic provider doesn't; use its payload-free native observer.
    if trace is not None and trace.span is not None and config.provider == "anthropic":
        provider.set_llm_call_observer(trace.generation)
    # Native assembly; file/image stay disabled, MCP only comes from the snapshot.
    loop = AgentLoop.from_config(
        settings,
        hook_factories=[create_file_edit_activity_hook],
        tool_registry=registry,
        subagent_registry_factory=governance.registry,
        subagent_before_spawn=governance.before_spawn,
        provider=provider,
    )
    owner = loop
    # Retain native classification, without Goal tools or auto-resume policy.
    register_goal_command(loop.commands)
    governance.bind_commands(loop.commands.command_name)
    if governance.controller.context.policy.loop_detection:
        loop.register_runtime_context_provider(governance.loop_context)
    if trace is not None and trace.span is not None:
        try:
            from app.observability.hooks import context_recorder

            loop.bus.outbound_recorder = context_recorder(trace, governance.controller)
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
        if not policy.enabled and policy.loop_detection:
            policy = policy.model_copy(update={"loop_detection": False})
        return RunController(RunContext.from_request(request, policy))

    @staticmethod
    def _validate_request(run, context):
        from app.tasks.knowledge import TaskKnowledge

        def valid_id(value):
            return type(value) is str and 0 < len(value) <= 128 and bool(value.strip())

        allowed = (
            context.parent_scope_id is None
            and context.matches(run)
            and all(
                valid_id(value)
                for value in (
                    context.tenant_id,
                    context.user_id,
                    context.agent_id,
                    context.session_id,
                    context.run_id,
                )
            )
        )
        knowledge = run.task_knowledge
        if context.task_id is None:
            allowed = (
                allowed
                and (run.chat_admission is None or callable(run.chat_admission))
                and all(
                    value is None
                    for value in (
                        run.task_generation,
                        run.model_admission,
                        run.tool_execution,
                        run.native_turn_persisted,
                        knowledge,
                        run.task_run_id,
                        run.step_execution_id,
                        run.model_execution,
                    )
                )
            )
        else:
            allowed = (
                allowed
                and valid_id(context.task_id)
                and type(run.task_generation) is int
                and 1 <= run.task_generation <= 2**32 - 1
                and callable(run.model_admission)
                and callable(run.tool_execution)
                and run.chat_admission is None
                and (
                    run.task_run_id is None
                    and run.step_execution_id is None
                    and run.model_execution is None
                    or valid_id(run.task_run_id)
                    and valid_id(run.step_execution_id)
                    and run.task_run_id != run.run_id
                    and callable(run.model_execution)
                )
                and (
                    run.native_turn_persisted is None
                    or callable(run.native_turn_persisted)
                )
                and (
                    knowledge is None  # Legacy v1 tasks have a model-only policy.
                    or (
                        type(knowledge) is TaskKnowledge
                        and knowledge.snapshot.tenant_id == context.tenant_id
                        and knowledge.agent_id == context.agent_id
                        and knowledge.snapshot.grants == knowledge.capabilities.keys()
                    )
                )
            )
        if not allowed:
            raise GovernanceUnavailable("Tool execution governance is unavailable")

    @asynccontextmanager
    async def _admission(self, controller):
        from app.harness.budget import BudgetLimitError
        from app.harness.resources import WorkerUnavailable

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
        try:
            self._validate_request(run, controller.context)
            controller.queue()
            config = run.config
            async with self._admission(controller):
                controller.start()
                # A binding encloses only construction, never the yield below.
                with controller.activate():
                    mcp_snapshot = skill_snapshot = None
                    if run.task_id is None:
                        from app.harness.skills import SkillManager

                        document = self.mcp_manager.read(config.tenant_id)
                        mcp_snapshot = self.mcp_manager.snapshot(
                            config.tenant_id, config.agent_id, document=document
                        )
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
                        mcp_grants=mcp_snapshot.grants if mcp_snapshot else frozenset(),
                        model_admission=run.model_admission,
                        model_execution=run.model_execution,
                        durable_capabilities=run.task_knowledge.capabilities
                        if run.task_knowledge is not None
                        else None,
                        tool_execution=run.tool_execution,
                        chat_admission=run.chat_admission,
                    )
                    if run.chat_admission is not None:
                        await controller.resources.execute(governance.admit_chat)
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
                    try:
                        bot = build_bot(
                            config,
                            workspace,
                            path,
                            resource_stack=assembly,
                            trace=trace,
                            governance=governance,
                            mcp_snapshot=mcp_snapshot,
                            pinned_catalogs=pinned_catalogs,
                        )
                    except BaseException as error:
                        controller.record_stop(
                            StopReason.CANCELLED
                            if isinstance(
                                error, (asyncio.CancelledError, GeneratorExit)
                            )
                            else StopReason.SETUP_FAILED
                        )
                        with anyio.CancelScope(shield=True):
                            await self._close(controller, assembly, assembly.aclose)
                        raise
                    # Nanobot now owns the complete loop/provider assembly.
                    assembly.pop_all()
                    controller.resources.retain(bot)
                unsubscribe = None
                try:
                    key = resolved_key(config)
                    adapter = NanobotRuntimeAdapter(
                        bot,
                        secrets=self.secrets
                        | environment_credential_values()
                        | governance.mcp_secrets
                        | ({key} if key else set()),
                        trace=trace,
                        controller=controller,
                        governance=governance,
                    )
                    with controller.activate():
                        # Reject before opening MCP or restoring native history.
                        governance.check_input(run.message)
                        if mcp_snapshot is not None and mcp_snapshot.servers:
                            try:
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
                                    except Exception:  # noqa: BLE001 - Optional telemetry.
                                        controller.record_observer_failure()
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
                            await controller.resources.execute(
                                lambda: restore_visible_history(bot, run)
                            )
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
                    controller.record_stop(StopReason.CANCELLED)
                    raise
                except BaseException:
                    controller.record_stop(
                        StopReason.EXECUTION_FAILED
                        if ready
                        else StopReason.SETUP_FAILED
                    )
                    raise
                finally:
                    controller.begin_cleanup()
                    # Cleanup rebinds in its own Task and releases before return.
                    with controller.activate(), anyio.CancelScope(shield=True):
                        try:
                            try:
                                if unsubscribe is not None:
                                    unsubscribe()
                            finally:
                                await self._close(controller, bot, bot.aclose)
                            if controller.snapshot().cleanup_failed:
                                self._quarantine = controller.resources
                            else:
                                controller.resources.release()
                        except BaseException:
                            self._quarantine = controller.resources
                            controller.record_stop(StopReason.CLEANUP_FAILED)
                            raise
        except (asyncio.CancelledError, GeneratorExit):
            controller.record_stop(StopReason.CANCELLED)
            raise
        except BaseException:
            controller.record_stop(
                StopReason.EXECUTION_FAILED if ready else StopReason.SETUP_FAILED
            )
            raise
        finally:
            controller.finish()

    async def run(self, request):
        controller = self._new_controller(request)
        trace = self.observability.start(request) if self.observability else None
        usage = None
        try:
            async with self.adapter(request, trace, controller=controller) as adapter:
                result = await adapter.run(request)
            usage = result.usage
            result.run_id = request.run_id
            result.trace_id = trace.trace_id if trace else None
            return result
        except Exception as error:
            reason = controller.finish().reason.value
            error_reason = getattr(error, "reason", None)
            if not isinstance(error_reason, str):
                error_reason = None
            if reason != error_reason and (
                reason in _HARNESS_STOP_REASONS or error_reason in _HARNESS_STOP_REASONS
            ):
                from app.harness.budget import BudgetLimitError

                raise BudgetLimitError(reason) from None
            raise
        finally:
            if trace:
                _harness_summary(trace, controller)
                trace.finish(controller.finish().state.value, usage)

    async def stream(self, request):
        from app.harness.progress import merge_progress

        controller = self._new_controller(request)
        trace = self.observability.start(request) if self.observability else None
        source = merge_progress(
            self._stream(request, controller, trace), controller.progress, request
        )
        try:
            async for event in source:
                yield event
        finally:
            await source.aclose()

    async def _stream(self, request, controller, trace):
        usage = None
        interrupted = False
        terminal = RunEvent.failed(request)
        try:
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
                            usage = event.data.get("usage")
                        elif event.type != "run.started":
                            yield event
                except (asyncio.CancelledError, GeneratorExit):
                    interrupted = True
                    controller.record_stop(StopReason.CANCELLED)
                    raise
                finally:
                    with anyio.CancelScope(shield=True):
                        await source.aclose()
        except Exception as error:
            # A cleanup error must not make a closing async generator yield.
            if interrupted:
                raise
            terminal = (
                RunEvent.command_denied(request)
                if isinstance(error, NativeCommandDenied)
                else RunEvent.failed(request)
            )
        finally:
            # Closing at the first public yield never enters adapter().
            outcome = controller.finish()
            if outcome.reason.value in _HARNESS_STOP_REASONS:
                terminal = RunEvent.stopped(request, outcome.reason.value)
            if trace:
                _harness_summary(trace, controller)
                trace.finish(outcome.state.value, usage)
        yield terminal
