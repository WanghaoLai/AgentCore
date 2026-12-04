"""Bounded proposal and evidence contracts for enterprise research v1."""

import json
import re
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EvidenceId = Annotated[str, Field(pattern=r"^e[1-8]$")]
ClaimId = Annotated[str, Field(pattern=r"^c[1-8]$")]
ClaimKind = Literal["fact", "inference", "recommendation"]
References = Annotated[list[EvidenceId], Field(max_length=4)]


class ResearchRecord(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True
    )


class EvidenceProposal(ResearchRecord):
    id: EvidenceId
    uri: Annotated[str, Field(min_length=1, max_length=128)]
    quote: Annotated[str, Field(min_length=12, max_length=220, pattern=r"\S")]


class ClaimProposal(ResearchRecord):
    id: ClaimId
    kind: ClaimKind
    text: Annotated[str, Field(min_length=1, max_length=240, pattern=r"\S")]
    evidence_ids: References
    conflicting_evidence_ids: References


class ResearchProposal(ResearchRecord):
    unable_to_answer: bool = False
    evidence: Annotated[list[EvidenceProposal], Field(max_length=8)]
    claims: Annotated[list[ClaimProposal], Field(max_length=8)]

    @model_validator(mode="after")
    def unique_ids(self):
        if any(
            len({entry.id for entry in rows}) != len(rows)
            for rows in (self.evidence, self.claims)
        ):
            raise ValueError("Research proposal IDs must be unique")
        return self


class VerifiedEvidence(EvidenceProposal):
    source_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    document_id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
    title: Annotated[str, Field(min_length=1, max_length=160)]
    capability_revision: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    quote_start: Annotated[int, Field(ge=0, lt=4096)]
    receipt_id: Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]


class RejectedEvidence(ResearchRecord):
    id: EvidenceId
    reason: Literal["source_unavailable", "quote_mismatch", "document_read_unproven"]


class EvidenceReview(ResearchRecord):
    topic: str
    knowledge_available: bool
    verified: list[VerifiedEvidence]
    rejected: list[RejectedEvidence]


ResearchEvidenceCheck = Callable[[list[EvidenceProposal]], Awaitable[EvidenceReview]]


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate research JSON field")
    return result


def parse_proposal(content: str) -> ResearchProposal:
    content = content.strip()
    fenced = re.fullmatch(
        r"```(?:json)?\s*\n(.*?)\n```", content, flags=re.DOTALL | re.IGNORECASE
    )
    if fenced:
        content = fenced[1]
    return ResearchProposal.model_validate(
        json.loads(content, object_pairs_hook=_unique_keys)
    )
