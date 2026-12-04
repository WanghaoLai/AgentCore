"""Authenticated workflow step evidence shared by commit and recovery."""

import hmac
import json

from app.tasks.state import TaskConflict
from app.workflows.catalog import canonical_json

RECOVERY_VERSION = 1
OUTPUT_BYTES = 32768


def _digest(key, purpose, step, *values):
    return hmac.digest(
        key.encode(),
        canonical_json(
            [
                purpose,
                step.tenant_id,
                step.task_id,
                step.run_id,
                step.generation,
                step.id,
                step.ordinal,
                step.step_id,
                step.executor_revision,
                *values,
            ]
        ).encode(),
        "sha256",
    ).hex()


def step_input_digest(key, meta, step, payload):
    return _digest(
        key,
        "workflow-step-input-v1",
        step,
        meta.definition_digest,
        payload.model_dump(mode="json"),
    )


def output_digest(key, task, meta, step, encoded):
    references = () if step.artifact_refs is None else (step.artifact_refs,)
    return _digest(
        key,
        "workflow-step-output-v2" if references else "workflow-step-output-v1",
        step,
        task.user_id,
        task.config_digest,
        meta.definition_digest,
        meta.input_digest,
        step.input_digest,
        step.checkpoint_event_seq,
        step.source_step_id,
        encoded,
        *references,
    )


def output_scope(task, step):
    return {
        "tenant": task.tenant_id,
        "owner": task.user_id,
        "task": task.id,
        "step": step.id,
    }


def open_output(vault, task, meta, step, key, schema):
    try:
        if not (
            step.output_ciphertext
            and step.output_digest
            and step.checkpoint_event_seq
            and step.input_digest
            and len(step.output_ciphertext) <= 44000
        ):
            raise ValueError
        encoded = vault.decrypt_workflow_output(
            step.output_ciphertext, **output_scope(task, step)
        )
        if len(encoded.encode()) > OUTPUT_BYTES or not hmac.compare_digest(
            step.output_digest, output_digest(key, task, meta, step, encoded)
        ):
            raise ValueError
        output = schema.model_validate(json.loads(encoded), strict=True)
        if canonical_json(output.model_dump(mode="json")) != encoded:
            raise ValueError
        return output
    except (ValueError, TypeError, RuntimeError, RecursionError):
        raise TaskConflict("Workflow checkpoint output is unavailable") from None
