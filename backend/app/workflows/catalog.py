"""The server-owned workflows offered through the durable task API."""

import hashlib
import json
from typing import Annotated

from pydantic import Field

from app.workflows.definitions import StepDefinition, WorkflowDefinition, WorkflowRef
from app.workflows.execution import (
    AgentInput,
    AgentOutput,
    DeterministicStepExecutor,
    StepContext,
    StepPayload,
    StepResult,
    WorkflowRegistry,
)


class AnalysisInput(StepPayload):
    topic: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]


class AnalysisOutput(StepPayload):
    answer: Annotated[str, Field(min_length=1, pattern=r"\S")]


async def prepare(context: StepContext[AnalysisInput]) -> StepResult[AgentInput]:
    return StepResult(AgentInput(message=f"Analyze this topic:\n{context.input.topic}"))


async def validate(context: StepContext[AgentOutput]) -> StepResult[AnalysisOutput]:
    return StepResult(AnalysisOutput(answer=context.input.content))


async def prepare_review(context: StepContext[AgentOutput]) -> StepResult[AgentInput]:
    return StepResult(
        AgentInput(
            message=f"Review this analysis for clarity:\n{context.input.content}"
        )
    )


_ANALYSIS = WorkflowDefinition(
    workflow_id="prepare-analyze-validate",
    version=1,
    steps=(
        StepDefinition(step_id="prepare", kind="deterministic", executor_id="prepare"),
        StepDefinition(
            step_id="analyze",
            kind="agent",
            executor_id="agent",
            depends_on=("prepare",),
        ),
        StepDefinition(
            step_id="validate",
            kind="deterministic",
            executor_id="validate",
            depends_on=("analyze",),
        ),
    ),
)
_EXECUTORS = {
    "prepare": DeterministicStepExecutor(AnalysisInput, AgentInput, prepare),
    "validate": DeterministicStepExecutor(AgentOutput, AnalysisOutput, validate),
    "prepare-review": DeterministicStepExecutor(
        AgentOutput, AgentInput, prepare_review
    ),
}
# Bump revisions for behavior changes and publish a new workflow version.
_REVISIONS = {"prepare": "1", "agent": "1", "validate": "1", "prepare-review": "1"}
_REVIEWED_ANALYSIS = WorkflowDefinition(
    workflow_id=_ANALYSIS.workflow_id,
    version=2,
    steps=(
        *_ANALYSIS.steps[:2],
        StepDefinition(
            step_id="prepare-review",
            kind="deterministic",
            executor_id="prepare-review",
            depends_on=("analyze",),
        ),
        StepDefinition(
            step_id="review",
            kind="agent",
            executor_id="agent",
            depends_on=("prepare-review",),
        ),
        StepDefinition(
            step_id="validate",
            kind="deterministic",
            executor_id="validate",
            depends_on=("review",),
        ),
    ),
)
REGISTRY = WorkflowRegistry(
    [_ANALYSIS, _REVIEWED_ANALYSIS], _EXECUTORS, allow_multiple_agents=True
)


def available_workflows():
    return [
        {"workflow_id": definition.workflow_id, "version": definition.version}
        for definition in (_ANALYSIS, _REVIEWED_ANALYSIS)
    ]


def canonical_json(value) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def manifest(ref: WorkflowRef):
    definition = REGISTRY.resolve(ref)
    revisions = {
        step.executor_id: _REVISIONS[step.executor_id] for step in definition.steps
    }
    encoded = canonical_json([definition.model_dump(mode="json"), revisions])
    return definition, hashlib.sha256(encoded.encode()).hexdigest(), revisions


def validate_input(definition: WorkflowDefinition, data: dict):
    schema, _ = step_schemas(definition.steps[0])
    return schema.model_validate(data, strict=True).model_dump(mode="json")


def step_schemas(step: StepDefinition):
    if step.kind == "agent":
        return AgentInput, AgentOutput
    executor = REGISTRY.deterministic(step.executor_id)
    return executor.input_schema, executor.output_schema
