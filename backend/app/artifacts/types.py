"""Artifact contracts contain data and immutable references only."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ARTIFACT_VERSION = 1
MAX_ARTIFACT_BYTES = 64 * 1024
MAX_TASK_BYTES = 256 * 1024
MAX_STEP_ARTIFACTS = 4
MAX_TASK_ARTIFACTS = 12

ArtifactFormat = Literal["json", "markdown"]
ArtifactVisibility = Literal["internal", "evidence", "deliverable"]
ArtifactKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")]
_ARTIFACT_FILES = {
    "json": ("json", "application/json"),
    "markdown": ("md", "text/markdown"),
}


class ArtifactSlot(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, hide_input_in_errors=True
    )
    key: ArtifactKey
    format: ArtifactFormat
    visibility: ArtifactVisibility


class ArtifactDraft(ArtifactSlot):
    content: Annotated[
        str, Field(min_length=1, max_length=MAX_ARTIFACT_BYTES, repr=False)
    ]


class ArtifactReference(BaseModel):
    model_config = ArtifactSlot.model_config
    id: str
    version: Annotated[int, Field(ge=ARTIFACT_VERSION, le=ARTIFACT_VERSION)]
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", repr=False)]


@dataclass(frozen=True, slots=True)
class CommittedArtifact:
    reference: ArtifactReference
    slot: ArtifactSlot
    content: str = field(repr=False)


class ArtifactMetadata(BaseModel):
    id: UUID
    filename: str
    format: ArtifactFormat
    size_bytes: int
    step_id: str
    step_execution_id: UUID
    run_id: UUID
    generation: int
    created_at: datetime


def file_contract(slot: ArtifactSlot) -> tuple[str, str]:
    suffix, media_type = _ARTIFACT_FILES[slot.format]
    return f"{slot.key}.{suffix}", media_type
