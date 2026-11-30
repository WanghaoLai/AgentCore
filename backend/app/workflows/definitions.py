"""Versioned metadata for workflows registered by the application."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

WorkflowIdentifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
StepKind = Literal["agent", "deterministic"]


class WorkflowRef(BaseModel):
    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        revalidate_instances="always",
    )

    workflow_id: WorkflowIdentifier
    version: Annotated[int, Field(gt=0)]


class StepDefinition(BaseModel):
    model_config = WorkflowRef.model_config

    step_id: WorkflowIdentifier
    kind: StepKind
    executor_id: WorkflowIdentifier
    depends_on: Annotated[tuple[WorkflowIdentifier, ...], Field(max_length=1)] = ()


class WorkflowDefinition(WorkflowRef):
    schema_version: Annotated[int, Field(ge=1, le=1)] = 1
    steps: Annotated[tuple[StepDefinition, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def validate_sequence(self):
        seen: set[str] = set()
        previous: tuple[str, ...] = ()
        agent_steps = 0
        for step in self.steps:
            if step.step_id in seen:
                raise ValueError("Duplicate workflow step identifier")
            if step.depends_on != previous:
                raise ValueError("A step must depend on its immediate predecessor")
            seen.add(step.step_id)
            previous = (step.step_id,)
            agent_steps += step.kind == "agent"
        if agent_steps > 1:
            raise ValueError("Multiple agent steps require a task-wide budget")
        return self
