import asyncio
import json
from dataclasses import replace

import pytest
from app.runtime.configured import ConfiguredNanobotRuntime
from app.runtime.types import RunRequest, RunResult, RuntimeConfig
from app.workflows.definitions import StepDefinition, WorkflowDefinition, WorkflowRef
from app.workflows.execution import (
    AgentInput,
    AgentOutput,
    DeterministicStepExecutor,
    StepPayload,
    StepResult,
    WorkflowDeadlineExceeded,
    WorkflowExecution,
    WorkflowRegistry,
    WorkflowRunner,
    WorkflowScope,
    WorkflowStepError,
)
from pydantic import ValidationError

SCOPE = WorkflowScope(tenant_id="tenant", user_id="owner", agent_id="agent")
REF = WorkflowRef(workflow_id="sample", version=1)


class InitialInput(StepPayload):
    topic: str


class ValidatedOutput(StepPayload):
    answer: str
    verified: bool


def sample_definition(*, agent=False):
    return WorkflowDefinition.model_validate_json(
        json.dumps(
            {
                **REF.model_dump(),
                "schema_version": 1,
                "steps": [
                    {
                        "step_id": "prepare",
                        "kind": "deterministic",
                        "executor_id": "prepare",
                    },
                    {
                        "step_id": "analyze",
                        "kind": "agent" if agent else "deterministic",
                        "executor_id": "agent" if agent else "analyze",
                        "depends_on": ["prepare"],
                    },
                    {
                        "step_id": "validate",
                        "kind": "deterministic",
                        "executor_id": "validate",
                        "depends_on": ["analyze"],
                    },
                ],
            }
        )
    )


@pytest.fixture
def sample():
    calls = []

    async def prepare(context):
        calls.append((context.step_id, context.scope))
        return StepResult(AgentInput(message=f"Analyze {context.input.topic.strip()}"))

    async def analyze(context):
        calls.append((context.step_id, context.scope))
        return StepResult(AgentOutput(content=f"Result of {context.input.message}"))

    async def validate(context):
        calls.append((context.step_id, context.scope))
        return StepResult(ValidatedOutput(answer=context.input.content, verified=True))

    return calls, {
        "prepare": DeterministicStepExecutor(InitialInput, AgentInput, prepare),
        "analyze": DeterministicStepExecutor(AgentInput, AgentOutput, analyze),
        "validate": DeterministicStepExecutor(AgentOutput, ValidatedOutput, validate),
    }


async def allow(scope, ref, step):
    return scope == SCOPE and ref.workflow_id == REF.workflow_id and ref.version == 1


def execution(*, authorize=allow, request=None, scope=SCOPE, seconds=3):
    return WorkflowExecution(
        scope, asyncio.get_running_loop().time() + seconds, authorize, request
    )


def agent_request():
    async def admit():
        pass

    async def tool_execution(*args, **kwargs):
        pytest.fail("Unexpected tool")

    return RunRequest(
        "original input",
        "session",
        run_id="run-1",
        config=RuntimeConfig("tenant", "agent", "custom", "controlled"),
        user_id="owner",
        task_id="task-1",
        task_generation=1,
        model_admission=admit,
        tool_execution=tool_execution,
    )


def runner_for(sample, *, runtime=None, agent=False):
    _, registry = sample
    return WorkflowRunner(
        WorkflowRegistry([sample_definition(agent=agent)], registry), runtime=runtime
    )


def test_versions_are_selected_exactly(sample):
    definition = sample_definition()
    version_2 = definition.model_copy(update={"version": 2})
    registry = WorkflowRegistry([definition, version_2], sample[1])
    assert registry.resolve(REF) == definition
    assert registry.resolve(WorkflowRef(workflow_id="sample", version=2)) == version_2
    with pytest.raises(KeyError):
        registry.resolve(WorkflowRef(workflow_id="sample", version=3))
    with pytest.raises(ValidationError):
        registry.resolve(REF.model_copy(update={"version": True}))
    with pytest.raises(ValueError, match="Duplicate workflow version"):
        WorkflowRegistry([definition, definition], sample[1])


@pytest.mark.parametrize(
    ("bad_definition", "match"),
    [
        ({"version": "1"}, "valid integer"),
        ({"version": True}, "valid integer"),
        ({"version": 0}, "greater than 0"),
        ({"schema_version": 2}, "less than or equal to 1"),
        ({"schema_version": True}, "valid integer"),
        ({"steps": []}, "at least 1"),
        ({"shell": "not-supported"}, "Extra inputs are not permitted"),
    ],
)
def test_definition_parsing_is_strict(bad_definition, match):
    data = sample_definition().model_dump(mode="json")
    with pytest.raises(ValidationError, match=match):
        WorkflowDefinition.model_validate_json(json.dumps(data | bad_definition))


@pytest.mark.parametrize(
    ("index", "update", "match"),
    [
        (1, {"step_id": "prepare"}, "Duplicate workflow step"),
        (0, {"depends_on": ["analyze"]}, "immediate predecessor"),
        (1, {"depends_on": []}, "immediate predecessor"),
        (1, {"depends_on": ["validate"]}, "immediate predecessor"),
        (2, {"depends_on": ["prepare"]}, "immediate predecessor"),
        (2, {"depends_on": ["prepare", "analyze"]}, "at most 1"),
        (1, {"kind": "python"}, "Input should be"),
        (1, {"executor_id": "os.system"}, "String should match pattern"),
        (1, {"command": "script"}, "Extra inputs are not permitted"),
    ],
)
def test_rejects_invalid_steps(index, update, match):
    data = sample_definition().model_dump(mode="json")
    data["steps"][index].update(update)
    with pytest.raises(ValidationError, match=match):
        WorkflowDefinition.model_validate_json(json.dumps(data))


def test_registry_rejects_unknown_executors_and_kind_mismatch(sample):
    definition = sample_definition()
    for kind, name in [
        ("deterministic", "unregistered"),
        ("deterministic", "agent"),
        ("agent", "analyze"),
    ]:
        middle = definition.steps[1].model_copy(
            update={"kind": kind, "executor_id": name}
        )
        changed = definition.model_copy(
            update={"steps": (definition.steps[0], middle, definition.steps[2])}
        )
        with pytest.raises(ValueError, match="Invalid executor"):
            WorkflowRegistry([changed], sample[1])
    with pytest.raises(ValueError, match="Invalid deterministic executor"):
        WorkflowRegistry([], {"agent": sample[1]["analyze"]})
    with pytest.raises(ValueError, match="Invalid deterministic executor"):
        WorkflowRegistry([], {"script": "os.system"})


def test_multiple_agent_steps_rejected_even_if_definition_was_copied(sample):
    definition = sample_definition(agent=True)
    extra = StepDefinition(
        step_id="extra", kind="agent", executor_id="agent", depends_on=("validate",)
    )
    changed = definition.model_copy(update={"steps": (*definition.steps, extra)})
    with pytest.raises(ValidationError, match="task-wide budget"):
        WorkflowRegistry([changed], sample[1])


@pytest.mark.asyncio
async def test_prepare_analyze_validate_with_typed_handoffs(sample):
    admissions = []

    async def authorize(scope, ref, step):
        assert scope == SCOPE
        assert (ref.workflow_id, ref.version) == ("sample", 1)
        admissions.append(step.step_id)
        return True

    results = await runner_for(sample).run(
        REF, {"topic": "  evidence "}, execution(authorize=authorize)
    )
    assert list(results) == ["prepare", "analyze", "validate"]
    assert [step for step, _ in sample[0]] == list(results)
    assert all(scope is sample[0][0][1] for _, scope in sample[0])
    assert admissions == [
        "prepare",
        "prepare",
        "analyze",
        "analyze",
        "validate",
        "validate",
    ]
    assert results["prepare"].output == AgentInput(message="Analyze evidence")
    assert results["validate"].output == ValidatedOutput(
        answer="Result of Analyze evidence", verified=True
    )


@pytest.mark.parametrize(
    "data", [{"topic": 14}, {"topic": "x", "user_id": "other"}, {}]
)
@pytest.mark.asyncio
async def test_invalid_input_never_enters_executor(sample, data):
    with pytest.raises(WorkflowStepError, match="prepare: invalid_input"):
        await runner_for(sample).run(REF, data, execution())
    assert sample[0] == []


@pytest.mark.parametrize("failure", ["input", "output", "exception"])
@pytest.mark.asyncio
async def test_step_failure_prevents_descendants(sample, failure):
    error = RuntimeError("business failed")

    async def analyze(context):
        sample[0].append((context.step_id, context.scope))
        if failure == "exception":
            raise error
        return StepResult(AgentOutput.model_construct(content=42))

    input_schema = InitialInput if failure == "input" else AgentInput
    sample[1]["analyze"] = DeterministicStepExecutor(input_schema, AgentOutput, analyze)
    runner = runner_for(sample)
    if failure == "exception":
        with pytest.raises(RuntimeError) as caught:
            await runner.run(REF, {"topic": "x"}, execution())
        assert caught.value is error
    else:
        with pytest.raises(WorkflowStepError, match=f"analyze: invalid_{failure}"):
            await runner.run(REF, {"topic": "x"}, execution())
    assert [step for step, _ in sample[0]] == (
        ["prepare"] if failure == "input" else ["prepare", "analyze"]
    )


@pytest.mark.parametrize("denial", [False, None, 1, "revoked"])
@pytest.mark.asyncio
async def test_admission_has_to_explicitly_allow_each_boundary(sample, denial):
    async def authorize(scope, ref, step):
        if step.step_id != "analyze":
            return True
        if denial == "revoked":
            return all(executed != "analyze" for executed, _ in sample[0])
        return denial

    with pytest.raises(WorkflowStepError, match="analyze: admission_denied"):
        await runner_for(sample).run(
            REF, {"topic": "x"}, execution(authorize=authorize)
        )
    assert [step for step, _ in sample[0]] == (
        ["prepare", "analyze"] if denial == "revoked" else ["prepare"]
    )


@pytest.mark.parametrize(
    "change",
    [
        {"user_id": "other"},
        {"task_id": None},
        {"model_admission": None},
        {"tool_execution": None},
        {"task_generation": True},
        {"config": RuntimeConfig("tenant", "other", "custom", "controlled")},
        {"config": RuntimeConfig("other", "agent", "custom", "controlled")},
        {"chat_admission": allow},
    ],
)
@pytest.mark.asyncio
async def test_agent_binding_rejected_before_prepare(
    sample, change, tmp_path, monkeypatch
):
    async def never_run(request):
        pytest.fail("Untrusted binding entered the runtime")

    runtime = ConfiguredNanobotRuntime(tmp_path)
    monkeypatch.setattr(runtime, "run", never_run)
    runner = runner_for(sample, runtime=runtime, agent=True)
    binding = replace(agent_request(), **change)
    with pytest.raises(WorkflowStepError, match="analyze: invalid_agent_binding"):
        await runner.run(REF, {"topic": "x"}, execution(request=binding))
    assert sample[0] == []


@pytest.mark.asyncio
async def test_nongoverned_runtime_is_rejected_before_prepare(sample):
    class BareRuntime:
        async def run(self, request):
            pytest.fail("Non-governed runtime ran")

    runner = runner_for(sample, runtime=BareRuntime(), agent=True)
    with pytest.raises(WorkflowStepError, match="analyze: invalid_agent_binding"):
        await runner.run(REF, {"topic": "x"}, execution(request=agent_request()))
    assert sample[0] == []


@pytest.mark.parametrize(
    "bad_result", [None, "length", "wrong_session", "wrong_run", "wrong_type"]
)
@pytest.mark.asyncio
async def test_agent_adapter_uses_run_and_preserves_durable_binding(
    sample, bad_result, tmp_path, monkeypatch
):
    binding = agent_request()

    async def run(request):
        assert request == replace(binding, message="Analyze sample")
        assert request.model_admission is binding.model_admission
        assert request.tool_execution is binding.tool_execution
        return RunResult(
            42 if bad_result == "wrong_type" else "controlled reply",
            "other" if bad_result == "wrong_session" else request.session_id,
            run_id="other" if bad_result == "wrong_run" else request.run_id,
            stop_reason="length" if bad_result == "length" else "stop",
        )

    runtime = ConfiguredNanobotRuntime(tmp_path)
    monkeypatch.setattr(runtime, "run", run)
    runner = runner_for(sample, runtime=runtime, agent=True)
    if bad_result:
        code = "incomplete_agent_run" if bad_result == "length" else "invalid_output"
        with pytest.raises(WorkflowStepError, match=f"analyze: {code}"):
            await runner.run(REF, {"topic": "sample"}, execution(request=binding))
        assert [step for step, _ in sample[0]] == ["prepare"]
    else:
        result = await runner.run(REF, {"topic": "sample"}, execution(request=binding))
        assert result["validate"].output.answer == "controlled reply"
        assert [step for step, _ in sample[0]] == ["prepare", "validate"]


@pytest.mark.parametrize("interruption", ["cancel", "suppressed_cancel", "deadline"])
@pytest.mark.asyncio
async def test_cancellation_and_deadline_stop_the_chain(sample, interruption):
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def analyze(context):
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            if interruption != "suppressed_cancel":
                raise
            return StepResult(AgentOutput(content="late output"))
        finally:
            cleaned.set()

    sample[1]["analyze"] = DeterministicStepExecutor(AgentInput, AgentOutput, analyze)
    runner = runner_for(sample)
    budget = execution(seconds=0.1 if interruption == "deadline" else 3)
    task = asyncio.create_task(runner.run(REF, {"topic": "x"}, budget))
    await asyncio.wait_for(entered.wait(), 1)
    if interruption != "deadline":
        task.cancel()
    error_type = (
        WorkflowDeadlineExceeded
        if interruption == "deadline"
        else asyncio.CancelledError
    )
    with pytest.raises(error_type):
        await task
    assert cleaned.is_set() and [step for step, _ in sample[0]] == ["prepare"]


@pytest.mark.asyncio
async def test_expired_or_unbounded_deadline_starts_no_work(sample):
    runner = runner_for(sample)
    with pytest.raises(WorkflowDeadlineExceeded):
        await runner.run(REF, {"topic": "x"}, execution(seconds=-1))
    with pytest.raises(ValueError, match="deadline"):
        await runner.run(REF, {"topic": "x"}, execution(seconds=float("inf")))
    assert sample[0] == []
