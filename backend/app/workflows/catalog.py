"""The server-owned workflows offered through the durable task API."""

import hashlib
import json
from typing import Annotated

from pydantic import Field

from app.artifacts.types import ArtifactDraft, ArtifactSlot
from app.workflows.definitions import (
    StepDefinition,
    WorkflowDefinition,
    WorkflowRef,
    canonical_json,
)
from app.workflows.execution import (
    AgentInput,
    AgentOutput,
    DeterministicStepExecutor,
    StepContext,
    StepPayload,
    StepResult,
    WorkflowRegistry,
)
from app.workflows.research import (
    ANALYSIS_JSON,
    EVIDENCE_JSON,
    REPORT_MD,
    REPORT_RESEARCH_STEP,
    RESEARCH_ID,
    RESEARCH_STEP,
    VERIFY_RESEARCH_STEP,
    ResearchInput,
    ResearchReply,
    ResearchReportInput,
    prepare_research,
    render_research,
    verify_research,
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


class ReportInput(StepPayload):
    title: str


_ANALYSIS_JSON = ArtifactSlot(key="analysis", format="json", visibility="deliverable")
_WORKING_NOTES = ArtifactSlot(key="working-notes", format="json", visibility="internal")
_REPORT_MD = ArtifactSlot(key="report", format="markdown", visibility="deliverable")


async def structure_analysis(
    context: StepContext[AgentOutput],
) -> StepResult[ReportInput]:
    title = "Analysis report"
    return StepResult(
        ReportInput(title=title),
        drafts=(
            ArtifactDraft(
                **_ANALYSIS_JSON.model_dump(),
                content=canonical_json(
                    {"title": title, "answer": context.input.content}
                ),
            ),
            ArtifactDraft(
                **_WORKING_NOTES.model_dump(),
                content=canonical_json({"source_step": "analyze"}),
            ),
        ),
    )


async def render_report(
    context: StepContext[ReportInput],
) -> StepResult[AnalysisOutput]:
    analysis = next(
        record for record in context.artifacts if record.slot == _ANALYSIS_JSON
    )
    answer = json.loads(analysis.content)["answer"]
    indented = "\n".join(f"    {line}" for line in answer.splitlines())
    return StepResult(
        AnalysisOutput(answer=answer),
        drafts=(
            ArtifactDraft(
                **_REPORT_MD.model_dump(),
                content=f"# {context.input.title}\n\n{indented}\n",
            ),
        ),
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
    "structure-analysis": DeterministicStepExecutor(
        AgentOutput, ReportInput, structure_analysis, (_ANALYSIS_JSON, _WORKING_NOTES)
    ),
    "render-report": DeterministicStepExecutor(
        ReportInput, AnalysisOutput, render_report, (_REPORT_MD,)
    ),
    "prepare-research": DeterministicStepExecutor(
        ResearchInput, AgentInput, prepare_research
    ),
    VERIFY_RESEARCH_STEP: DeterministicStepExecutor(
        AgentOutput,
        ResearchReportInput,
        verify_research,
        (EVIDENCE_JSON, ANALYSIS_JSON),
        requires_research_evidence=True,
    ),
    REPORT_RESEARCH_STEP: DeterministicStepExecutor(
        ResearchReportInput, ResearchReply, render_research, (REPORT_MD,)
    ),
}
# Bump revisions for behavior changes and publish a new workflow version.
_REVISIONS = {name: "1" for name in (*_EXECUTORS, "agent")}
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
_DELIVERABLE_ANALYSIS = WorkflowDefinition(
    workflow_id=_ANALYSIS.workflow_id,
    version=3,
    steps=(
        *_ANALYSIS.steps[:2],
        StepDefinition(
            step_id="structured",
            kind="deterministic",
            executor_id="structure-analysis",
            depends_on=("analyze",),
        ),
        StepDefinition(
            step_id="report",
            kind="deterministic",
            executor_id="render-report",
            depends_on=("structured",),
        ),
    ),
)
_RESEARCH = WorkflowDefinition(
    workflow_id=RESEARCH_ID,
    version=1,
    steps=(
        StepDefinition(
            step_id="prepare-research",
            kind="deterministic",
            executor_id="prepare-research",
        ),
        StepDefinition(
            step_id=RESEARCH_STEP,
            kind="agent",
            executor_id="agent",
            depends_on=("prepare-research",),
        ),
        StepDefinition(
            step_id=VERIFY_RESEARCH_STEP,
            kind="deterministic",
            executor_id=VERIFY_RESEARCH_STEP,
            depends_on=(RESEARCH_STEP,),
        ),
        StepDefinition(
            step_id=REPORT_RESEARCH_STEP,
            kind="deterministic",
            executor_id=REPORT_RESEARCH_STEP,
            depends_on=(VERIFY_RESEARCH_STEP,),
        ),
    ),
)
_WORKFLOWS = (_ANALYSIS, _REVIEWED_ANALYSIS, _DELIVERABLE_ANALYSIS, _RESEARCH)
REGISTRY = WorkflowRegistry(_WORKFLOWS, _EXECUTORS, allow_multiple_agents=True)


def available_workflows():
    return [
        {"workflow_id": definition.workflow_id, "version": definition.version}
        for definition in _WORKFLOWS
    ]


def manifest(ref: WorkflowRef):
    definition = REGISTRY.resolve(ref)
    revisions = {
        step.executor_id: _REVISIONS[step.executor_id] for step in definition.steps
    }
    contracts = {
        step.step_id: [slot.model_dump(mode="json") for slot in slots]
        for step in definition.steps
        if (slots := step_artifact_slots(step.kind, step.executor_id))
    }
    evidence = [definition.model_dump(mode="json"), revisions]
    if contracts:
        evidence.append(contracts)
    encoded = canonical_json(evidence)
    return definition, hashlib.sha256(encoded.encode()).hexdigest(), revisions


def validate_input(definition: WorkflowDefinition, data: dict):
    schema, _ = step_schemas(definition.steps[0])
    return schema.model_validate(data, strict=True).model_dump(mode="json")


def step_schemas(step: StepDefinition):
    if step.kind == "agent":
        return AgentInput, AgentOutput
    executor = REGISTRY.deterministic(step.executor_id)
    return executor.input_schema, executor.output_schema


def step_artifact_slots(kind: str, executor_id: str) -> tuple[ArtifactSlot, ...]:
    return (
        REGISTRY.deterministic(executor_id).artifact_slots
        if kind == "deterministic"
        else ()
    )
