"""Stage and verify artifacts inside the existing Task/Run fence."""

import hmac
import json
import re
from uuid import UUID, uuid5

from sqlalchemy import func, select

from app.artifacts.types import (
    ARTIFACT_VERSION,
    MAX_ARTIFACT_BYTES,
    MAX_STEP_ARTIFACTS,
    MAX_TASK_ARTIFACTS,
    MAX_TASK_BYTES,
    ArtifactDraft,
    ArtifactMetadata,
    ArtifactReference,
    ArtifactSlot,
    CommittedArtifact,
    file_contract,
)
from app.db.task_artifact import TaskArtifact
from app.runtime.privacy import TextRedactor
from app.tasks.state import TaskConflict
from app.workflows.catalog import canonical_json

_CIPHERTEXT_CHARS = 4 * ((MAX_ARTIFACT_BYTES + 28 + 2) // 3)


class ArtifactUnavailable(TaskConflict):
    """Missing, invalid or conflicting artifact evidence."""


def _artifact_id(step_id, key):
    return str(uuid5(UUID(step_id), f"artifact:{key}"))


def _scope(task, row):
    return (
        task.tenant_id,
        task.user_id,
        task.id,
        row.run_id,
        str(row.generation),
        row.step_execution_id,
        row.id,
    )


def _slot(row):
    return ArtifactSlot(
        key=row.artifact_key, format=row.format, visibility=row.visibility
    )


def _content(slot, value, secrets=frozenset()):
    if (
        not value
        or len(value.encode()) > MAX_ARTIFACT_BYTES
        or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", value)
    ):
        raise ValueError("Invalid artifact content")
    values = [value]
    if slot.format == "json":
        parsed = json.loads(value)
        if not isinstance(parsed, (dict, list)) or canonical_json(parsed) != value:
            raise ValueError("Invalid canonical JSON artifact")
        # Inspect decoded strings as well as the encoded document.
        values.append(parsed)
    if secrets:
        redactor = TextRedactor(secrets)
        while values:
            item = values.pop()
            if isinstance(item, str) and redactor.redact(item) != item:
                raise ValueError("Artifact contains a credential")
            if isinstance(item, dict):
                values.extend(item)
                values.extend(item.values())
            elif isinstance(item, list):
                values.extend(item)
    return value


class ArtifactService:
    def __init__(self, vault, key: str):
        self.vault = vault
        self.key = key.encode()

    def _digest(self, task, row, content):
        return hmac.digest(
            self.key,
            canonical_json(
                [
                    "workflow-artifact-v1",
                    *_scope(task, row),
                    row.schema_version,
                    row.event_seq,
                    row.artifact_key,
                    row.format,
                    row.visibility,
                    row.size_bytes,
                    row.created_at.isoformat(),
                    content,
                ]
            ).encode(),
            "sha256",
        ).hex()

    async def _rows(self, db, task, step):
        return (
            await db.scalars(
                select(TaskArtifact)
                .where(
                    TaskArtifact.tenant_id == task.tenant_id,
                    TaskArtifact.task_id == task.id,
                    TaskArtifact.step_execution_id == step.id,
                )
                .order_by(TaskArtifact.artifact_key)
                .limit(MAX_STEP_ARTIFACTS + 1)
                .with_for_update()
            )
        ).all()

    async def register(
        self, db, task, run, step, now, drafts, slots, *, secrets=frozenset()
    ):
        """Called under the current Task/Run lock. The caller commits the step and event."""
        try:
            if (
                (step.tenant_id, step.task_id, step.run_id, step.generation)
                != (task.tenant_id, task.id, run.id, run.generation)
                or (run.tenant_id, run.task_id, run.generation)
                != (task.tenant_id, task.id, task.current_generation)
                or run.status != "running"
                or task.status != "running"
                or task.stop_intent is not None
                or run.lease_expires_at is None
                or run.lease_expires_at <= now
                or min(task.deadline_at, run.run_deadline_at) <= now
                or step.source_step_id is not None
                or type(drafts) is not tuple
                or not 0 < len(drafts) <= MAX_STEP_ARTIFACTS
            ):
                raise ValueError
            validated = {}
            for item in drafts:
                draft = ArtifactDraft.model_validate(
                    item.model_dump() if isinstance(item, ArtifactDraft) else item
                )
                slot = ArtifactSlot(
                    key=draft.key, format=draft.format, visibility=draft.visibility
                )
                if slot.key in validated:
                    raise ValueError
                validated[slot.key] = (slot, _content(slot, draft.content, secrets))
            if {slot.key: slot for slot in slots} != {
                key: value[0] for key, value in validated.items()
            }:
                raise ValueError
        except (ValueError, TypeError, RecursionError):
            raise ArtifactUnavailable("Artifact candidates are unavailable") from None

        existing = await self._rows(db, task, step)
        existing += [
            row
            for row in db.new
            if isinstance(row, TaskArtifact) and row.step_execution_id == step.id
        ]
        if existing:
            if {row.artifact_key for row in existing} != validated.keys():
                raise ArtifactUnavailable("Artifact registration conflicts")
            records = tuple(
                self._open(
                    task, step, row, step.checkpoint_event_seq or task.next_event_seq
                )
                for row in sorted(existing, key=lambda row: row.artifact_key)
            )
            if any(
                (entry.slot, entry.content) != validated[entry.slot.key]
                for entry in records
            ):
                raise ArtifactUnavailable("Artifact registration conflicts")
            return records

        if step.state != "running" or step.checkpoint_event_seq is not None:
            raise ArtifactUnavailable("Artifact producer is unavailable")
        size = sum(len(content.encode()) for _, content in validated.values())
        count, stored = (
            await db.execute(
                select(
                    func.count(TaskArtifact.id),
                    func.coalesce(func.sum(TaskArtifact.size_bytes), 0),
                )
                .where(
                    TaskArtifact.tenant_id == task.tenant_id,
                    TaskArtifact.task_id == task.id,
                )
                .with_for_update()
            )
        ).one()
        if count + len(drafts) > MAX_TASK_ARTIFACTS or stored + size > MAX_TASK_BYTES:
            raise ArtifactUnavailable("Task artifact limit reached")
        records = []
        for key, (slot, content) in sorted(validated.items()):
            row = TaskArtifact(
                id=_artifact_id(step.id, key),
                tenant_id=task.tenant_id,
                task_id=task.id,
                run_id=run.id,
                generation=run.generation,
                step_execution_id=step.id,
                event_seq=task.next_event_seq,
                artifact_key=key,
                format=slot.format,
                visibility=slot.visibility,
                schema_version=ARTIFACT_VERSION,
                size_bytes=len(content.encode()),
                created_at=now,
            )
            row.digest = self._digest(task, row, content)
            row.content_ciphertext = self.vault.encrypt_artifact(
                content, scope=_scope(task, row)
            )
            db.add(row)
            records.append(CommittedArtifact(self._reference(row), slot, content))
        return tuple(records)

    @staticmethod
    def _reference(row):
        return ArtifactReference(
            id=row.id, version=row.schema_version, digest=row.digest
        )

    def _open(self, task, step, row, event_seq):
        try:
            if (
                (
                    row.tenant_id,
                    row.task_id,
                    row.run_id,
                    row.generation,
                    row.step_execution_id,
                    row.event_seq,
                )
                != (
                    task.tenant_id,
                    task.id,
                    step.run_id,
                    step.generation,
                    step.id,
                    event_seq,
                )
                or row.id != _artifact_id(step.id, row.artifact_key)
                or len(row.content_ciphertext) > _CIPHERTEXT_CHARS
            ):
                raise ValueError
            ref = self._reference(row)
            slot = _slot(row)
            content = _content(
                slot,
                self.vault.decrypt_artifact(
                    row.content_ciphertext, scope=_scope(task, row)
                ),
            )
            if len(content.encode()) != row.size_bytes or not hmac.compare_digest(
                row.digest, self._digest(task, row, content)
            ):
                raise ValueError
            return CommittedArtifact(ref, slot, content)
        except (ValueError, TypeError, RuntimeError, RecursionError):
            raise ArtifactUnavailable("Artifact evidence is unavailable") from None

    async def verify(self, db, task, producer, slots):
        if not slots and producer.artifact_refs is None:
            return ()
        try:
            if (
                producer.state != "succeeded"
                or producer.source_step_id
                or not producer.checkpoint_event_seq
                or not isinstance(producer.artifact_refs, list)
                or not 0 < len(producer.artifact_refs) <= MAX_STEP_ARTIFACTS
            ):
                raise ValueError
            refs = tuple(
                ArtifactReference.model_validate(ref) for ref in producer.artifact_refs
            )
        except (ValueError, TypeError):
            raise ArtifactUnavailable("Artifact references are unavailable") from None
        rows = await self._rows(db, task, producer)
        records = tuple(
            self._open(task, producer, row, producer.checkpoint_event_seq)
            for row in rows
        )
        if (
            not records
            or refs != tuple(record.reference for record in records)
            or {record.slot.key: record.slot for record in records}
            != {slot.key: slot for slot in slots}
        ):
            raise ArtifactUnavailable("Artifact references are unavailable")
        return records

    @staticmethod
    def metadata(record, producer):
        filename, _ = file_contract(record.slot)
        return ArtifactMetadata(
            id=UUID(record.reference.id),
            filename=filename,
            format=record.slot.format,
            size_bytes=len(record.content.encode()),
            step_id=producer.step_id,
            step_execution_id=UUID(producer.id),
            run_id=UUID(producer.run_id),
            generation=producer.generation,
            created_at=producer.finished_at,
        )
