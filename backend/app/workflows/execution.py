"""In-process workflow execution under a caller-owned admission and deadline."""

import asyncio
import math
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Annotated, Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.artifacts.types import (
    MAX_STEP_ARTIFACTS,
    ArtifactDraft,
    ArtifactSlot,
    CommittedArtifact,
)
from app.runtime.base import AgentRuntime
from app.runtime.configured import ConfiguredNanobotRuntime
from app.runtime.types import RunRequest, RunResult
from app.workflows.definitions import (
    StepDefinition,
    WorkflowDefinition,
    WorkflowIdentifier,
    WorkflowRef,
)
from app.workflows.research_types import ResearchEvidenceCheck

_AGENT_EXECUTOR = "agent"
_IDENTIFIER = TypeAdapter(WorkflowIdentifier)
_ScopeId = Annotated[str, Field(max_length=128, pattern=r"\S")]


class WorkflowScope(BaseModel):
    model_config = ConfigDict(
        strict=True, frozen=True, extra="forbid", revalidate_instances="always"
    )

    tenant_id: _ScopeId
    user_id: _ScopeId
    agent_id: _ScopeId


class StepPayload(BaseModel):
    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        revalidate_instances="always",
        hide_input_in_errors=True,
    )


class AgentInput(StepPayload):
    message: Annotated[str, Field(min_length=1)]


class AgentOutput(StepPayload):
    content: Annotated[str, Field(min_length=1)]


InputT = TypeVar("InputT", bound=StepPayload)
OutputT = TypeVar("OutputT", bound=StepPayload)


@dataclass(frozen=True, slots=True)
class StepContext(Generic[InputT]):
    scope: WorkflowScope
    step_id: str
    input: InputT = field(repr=False)
    artifacts: tuple[CommittedArtifact, ...] = field(default=(), repr=False)
    research_evidence: ResearchEvidenceCheck | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class StepResult(Generic[OutputT]):
    output: OutputT = field(repr=False)
    trace_id: str | None = None
    drafts: tuple[ArtifactDraft, ...] = field(default=(), repr=False)


class StepExecutor(Protocol[InputT, OutputT]):
    @property
    def input_schema(self) -> type[InputT]: ...

    @property
    def output_schema(self) -> type[OutputT]: ...

    async def execute(self, context: StepContext[InputT]) -> StepResult[OutputT]: ...


_StepErrorCode = Literal[
    "admission_denied",
    "invalid_input",
    "invalid_output",
    "invalid_agent_binding",
    "incomplete_agent_run",
]


class WorkflowStepError(RuntimeError):
    def __init__(self, step_id: str, code: _StepErrorCode):
        super().__init__(f"{step_id}: {code}")
        self.step_id = step_id
        self.code = code


class WorkflowDeadlineExceeded(TimeoutError):
    """The caller's absolute deadline elapsed."""


@dataclass(frozen=True, slots=True)
class DeterministicStepExecutor(Generic[InputT, OutputT]):
    """An audited transformation of validated data with no resource handles."""

    input_schema: type[InputT]
    output_schema: type[OutputT]
    handler: Callable[[StepContext[InputT]], Awaitable[StepResult[OutputT]]]
    artifact_slots: tuple[ArtifactSlot, ...] = ()
    requires_research_evidence: bool = False

    def __post_init__(self):
        if not (
            issubclass(self.input_schema, StepPayload)
            and issubclass(self.output_schema, StepPayload)
            and callable(self.handler)
            and len(self.artifact_slots) <= MAX_STEP_ARTIFACTS
            and len({slot.key for slot in self.artifact_slots})
            == len(self.artifact_slots)
        ):
            raise TypeError("Invalid deterministic executor registration")

    async def execute(self, context: StepContext[InputT]) -> StepResult[OutputT]:
        return await self.handler(context)


@dataclass(frozen=True, slots=True)
class AgentStepExecutor:
    """Use the durable Runtime path with the worker's original admission hooks."""

    runtime: AgentRuntime
    request: RunRequest = field(repr=False)

    input_schema = AgentInput
    output_schema = AgentOutput

    def matches(self, scope: WorkflowScope) -> bool:
        run = self.request
        config = run.config
        return (
            isinstance(self.runtime, ConfiguredNanobotRuntime)
            and config is not None
            and (config.tenant_id, run.user_id, config.agent_id)
            == (scope.tenant_id, scope.user_id, scope.agent_id)
            and all(
                type(value) is str and 0 < len(value) <= 128 and bool(value.strip())
                for value in (run.task_id, run.run_id, run.session_id)
            )
            and type(run.task_generation) is int
            and 1 <= run.task_generation <= 2**32 - 1
            and callable(run.model_admission)
            and callable(run.tool_execution)
            and run.chat_admission is None
            and not run.visible_history
        )

    async def execute(
        self, context: StepContext[AgentInput]
    ) -> StepResult[AgentOutput]:
        if not self.matches(context.scope):
            raise WorkflowStepError(context.step_id, "invalid_agent_binding")
        request = replace(self.request, message=context.input.message)
        result = await self.runtime.run(request)
        if (
            not isinstance(result, RunResult)
            or result.run_id != request.run_id
            or result.session_id != request.session_id
        ):
            raise WorkflowStepError(context.step_id, "invalid_output")
        if result.stop_reason not in (None, "stop", "end_turn"):
            raise WorkflowStepError(context.step_id, "incomplete_agent_run")
        return StepResult(
            _validate(
                AgentOutput,
                {"content": result.content},
                context.step_id,
                "invalid_output",
            ),
            result.trace_id,
        )


class WorkflowRegistry:
    """Create the registry from a server-owned manifest at composition time."""

    def __init__(
        self,
        definitions: Iterable[WorkflowDefinition],
        deterministic: Mapping[str, DeterministicStepExecutor],
        *,
        allow_multiple_agents: bool = False,
    ):
        self._deterministic = dict(deterministic)
        for name, executor in self._deterministic.items():
            _IDENTIFIER.validate_python(name, strict=True)
            if (
                name == _AGENT_EXECUTOR
                or type(executor) is not DeterministicStepExecutor
            ):
                raise ValueError("Invalid deterministic executor registration")

        self._definitions: dict[tuple[str, int], WorkflowDefinition] = {}
        for definition in definitions:
            definition = WorkflowDefinition.model_validate(definition)
            if (
                not allow_multiple_agents
                and sum(step.kind == "agent" for step in definition.steps) > 1
            ):
                raise ValueError("Multiple agent steps require a task-wide budget")
            key = (definition.workflow_id, definition.version)
            if key in self._definitions:
                raise ValueError("Duplicate workflow version")
            for step in definition.steps:
                registered = (
                    step.executor_id == _AGENT_EXECUTOR
                    if step.kind == "agent"
                    else step.executor_id in self._deterministic
                )
                if not registered:
                    raise ValueError(
                        f"Invalid executor for workflow step {step.step_id}"
                    )
            self._definitions[key] = definition

    def resolve(self, ref: WorkflowRef) -> WorkflowDefinition:
        ref = WorkflowRef.model_validate(ref)
        return self._definitions[ref.workflow_id, ref.version]

    def deterministic(self, executor_id: str) -> DeterministicStepExecutor:
        return self._deterministic[executor_id]


AuthorizeStep = Callable[[WorkflowScope, WorkflowRef, StepDefinition], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class WorkflowExecution:
    scope: WorkflowScope
    deadline: float  # Absolute time on the executing event loop's clock.
    authorize: AuthorizeStep = field(repr=False)
    agent_request: RunRequest | None = field(default=None, repr=False)
    start_step: Callable[[StepDefinition, StepPayload], Awaitable[None]] | None = None
    commit_step: (
        Callable[
            [StepDefinition, StepResult],
            Awaitable[tuple[CommittedArtifact, ...] | None],
        ]
        | None
    ) = None
    bind_agent: Callable[[StepDefinition], RunRequest] | None = field(
        default=None, repr=False
    )
    verified_prefix: tuple[StepResult, ...] = field(default=(), repr=False)
    restored_artifacts: tuple[CommittedArtifact, ...] = field(default=(), repr=False)
    research_evidence: ResearchEvidenceCheck | None = field(default=None, repr=False)


def _validate(
    schema: type[OutputT],
    value: object,
    step_id: str,
    code: Literal["invalid_input", "invalid_output"],
) -> OutputT:
    try:
        return schema.model_validate(value, strict=True)
    except ValidationError:
        raise WorkflowStepError(step_id, code) from None


def _check_active(deadline: float):
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError
    if asyncio.get_running_loop().time() >= deadline:
        raise WorkflowDeadlineExceeded("Workflow deadline exceeded")


class WorkflowRunner:
    def __init__(
        self, registry: WorkflowRegistry, *, runtime: AgentRuntime | None = None
    ):
        self._registry = registry
        self._runtime = runtime

    async def run(
        self,
        ref: WorkflowRef,
        data: dict[str, object],
        execution: WorkflowExecution,
    ) -> dict[str, StepResult]:
        definition = self._registry.resolve(ref)
        reference = WorkflowRef(
            workflow_id=definition.workflow_id, version=definition.version
        )
        if (
            type(execution.deadline) not in (int, float)
            or not math.isfinite(execution.deadline)
            or not callable(execution.authorize)
        ):
            raise ValueError("Workflow execution requires a deadline and authorizer")
        scope = WorkflowScope.model_validate(execution.scope)
        _check_active(execution.deadline)
        prefix = execution.verified_prefix
        if (
            (execution.restored_artifacts and not prefix)
            or len(prefix) > len(definition.steps)
            or (
                prefix
                and not all(
                    (execution.bind_agent, execution.start_step, execution.commit_step)
                )
            )
        ):
            raise ValueError("Workflow recovery requires durable provenance")
        agent_executors = {}
        for agent in (
            step for step in definition.steps[len(prefix) :] if step.kind == "agent"
        ):
            binding = (
                execution.bind_agent(agent)
                if execution.bind_agent
                else execution.agent_request
            )
            if self._runtime is None or binding is None:
                raise WorkflowStepError(agent.step_id, "invalid_agent_binding")
            agent_executor = AgentStepExecutor(self._runtime, binding)
            if not agent_executor.matches(scope):
                raise WorkflowStepError(agent.step_id, "invalid_agent_binding")
            agent_executors[agent.step_id] = agent_executor
        if (
            agent_executors
            and sum(step.kind == "agent" for step in definition.steps) > 1
        ):
            bindings = [executor.request for executor in agent_executors.values()]
            if (
                not all(
                    (execution.bind_agent, execution.start_step, execution.commit_step)
                )
                or any(
                    not request.task_run_id
                    or not request.step_execution_id
                    or not callable(request.model_execution)
                    for request in bindings
                )
                or len(
                    {
                        (request.task_id, request.task_generation, request.task_run_id)
                        for request in bindings
                    }
                )
                != 1
                or any(
                    len({getattr(request, field) for request in bindings})
                    != len(bindings)
                    for field in ("run_id", "session_id", "step_execution_id")
                )
            ):
                raise WorkflowStepError(
                    next(iter(agent_executors)), "invalid_agent_binding"
                )

        results = {}
        predecessor_artifacts = execution.restored_artifacts
        limit = asyncio.timeout_at(execution.deadline)
        try:
            async with limit:
                for ordinal, step in enumerate(definition.steps):
                    _check_active(execution.deadline)
                    if await execution.authorize(scope, reference, step) is not True:
                        raise WorkflowStepError(step.step_id, "admission_denied")
                    _check_active(execution.deadline)
                    if ordinal < len(prefix):
                        reused = prefix[ordinal]
                        results[step.step_id] = reused
                        data = reused.output.model_dump(mode="python")
                        continue
                    executor: StepExecutor
                    if step.kind == "agent":
                        executor = agent_executors[step.step_id]
                    else:
                        executor = self._registry.deterministic(step.executor_id)
                    payload = _validate(
                        executor.input_schema, data, step.step_id, "invalid_input"
                    )
                    if execution.start_step:
                        await execution.start_step(step, payload)
                    evidence = None
                    if (
                        isinstance(executor, DeterministicStepExecutor)
                        and executor.requires_research_evidence
                    ):
                        evidence = execution.research_evidence
                        if evidence is None:
                            raise WorkflowStepError(step.step_id, "admission_denied")
                    _check_active(execution.deadline)
                    result = await executor.execute(
                        StepContext(
                            scope,
                            step.step_id,
                            payload,
                            predecessor_artifacts,
                            evidence,
                        )
                    )
                    _check_active(execution.deadline)
                    if (
                        type(result) is not StepResult
                        or type(result.output) is not executor.output_schema
                        or (result.drafts and execution.commit_step is None)
                    ):
                        raise WorkflowStepError(step.step_id, "invalid_output")
                    output = _validate(
                        executor.output_schema,
                        result.output,
                        step.step_id,
                        "invalid_output",
                    )
                    _check_active(execution.deadline)
                    if await execution.authorize(scope, reference, step) is not True:
                        raise WorkflowStepError(step.step_id, "admission_denied")
                    _check_active(execution.deadline)
                    data = output.model_dump(mode="python")
                    if execution.commit_step:
                        committed = await execution.commit_step(
                            step, StepResult(output, result.trace_id, result.drafts)
                        )
                        _check_active(execution.deadline)
                        predecessor_artifacts = committed or ()
                    results[step.step_id] = StepResult(output, result.trace_id)
                _check_active(execution.deadline)
        except TimeoutError:
            if limit.expired():
                raise WorkflowDeadlineExceeded("Workflow deadline exceeded") from None
            raise
        return results
