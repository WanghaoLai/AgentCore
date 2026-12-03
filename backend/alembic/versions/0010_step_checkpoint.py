"""Add evidence and provenance to workflow steps; keep historical rows unchanged."""

from alembic import op
from sqlalchemy import inspect, text

revision = "0010_step_checkpoint"
down_revision = "0009_task_workflow"
branch_labels = depends_on = None

_STEPS = "task_workflow_steps"
_WORKFLOWS = "task_workflows"
_HASH = "VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin"
_ID = "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin"


def _has_column(bind, table, column):
    return any(item["name"] == column for item in inspect(bind).get_columns(table))


def upgrade():
    bind = op.get_bind()
    if not _has_column(bind, _WORKFLOWS, "recovery_version"):
        op.execute(
            "ALTER TABLE task_workflows ADD COLUMN recovery_version INTEGER UNSIGNED"
        )
    if not _has_column(bind, _STEPS, "input_digest"):
        op.execute(f"""
            ALTER TABLE task_workflow_steps
            ADD COLUMN input_digest {_HASH},
            ADD COLUMN output_digest {_HASH},
            ADD COLUMN checkpoint_event_seq BIGINT UNSIGNED,
            ADD COLUMN source_step_id {_ID},
            ADD CONSTRAINT uq_workflow_step_task_id UNIQUE (tenant_id, task_id, id),
            DROP CHECK ck_workflow_step_runtime,
            DROP CHECK ck_workflow_step_boundaries,
            ADD CONSTRAINT ck_workflow_step_runtime CHECK (
                (kind = 'agent' AND source_step_id IS NULL AND runtime_id IS NOT NULL) OR
                (runtime_id IS NULL AND
                    (kind = 'deterministic' OR (kind = 'agent' AND source_step_id IS NOT NULL)))
            ),
            ADD CONSTRAINT ck_workflow_step_boundaries CHECK (
                (state = 'pending' OR source_step_id IS NOT NULL) = (started_at IS NULL)
                AND (state IN ('pending', 'running')) = (finished_at IS NULL)
                AND (state = 'succeeded') = (output_ciphertext IS NOT NULL)
            ),
            ADD CONSTRAINT ck_workflow_step_checkpoint CHECK (
                (output_digest IS NULL AND checkpoint_event_seq IS NULL) OR
                (state = 'succeeded' AND input_digest IS NOT NULL AND
                    output_digest IS NOT NULL AND checkpoint_event_seq IS NOT NULL)
            ),
            ADD CONSTRAINT ck_workflow_step_source CHECK (
                source_step_id IS NULL OR
                (state = 'succeeded' AND trace_id IS NULL AND checkpoint_event_seq IS NOT NULL)
            )
        """)
    if _has_column(bind, _STEPS, "source_step_id") and not any(
        key["name"] == "fk_workflow_step_source"
        for key in inspect(bind).get_foreign_keys(_STEPS)
    ):
        op.create_foreign_key(
            "fk_workflow_step_source",
            _STEPS,
            _STEPS,
            ["tenant_id", "task_id", "source_step_id"],
            ["tenant_id", "task_id", "id"],
        )


def downgrade():
    bind = op.get_bind()
    has_protocol = _has_column(bind, _WORKFLOWS, "recovery_version")
    has_evidence = _has_column(bind, _STEPS, "input_digest")
    if (
        has_protocol
        and bind.scalar(
            text(
                "SELECT 1 FROM task_workflows WHERE recovery_version IS NOT NULL LIMIT 1"
            )
        )
        or has_evidence
        and bind.scalar(
            text(
                "SELECT 1 FROM task_workflow_steps WHERE input_digest IS NOT NULL LIMIT 1"
            )
        )
    ):
        raise RuntimeError("Workflow checkpoint evidence requires a reviewed rollback")
    if has_evidence:
        if any(
            key["name"] == "fk_workflow_step_source"
            for key in inspect(bind).get_foreign_keys(_STEPS)
        ):
            op.drop_constraint("fk_workflow_step_source", _STEPS, type_="foreignkey")
        op.execute("""
            ALTER TABLE task_workflow_steps
            DROP INDEX uq_workflow_step_task_id,
            DROP CHECK ck_workflow_step_checkpoint,
            DROP CHECK ck_workflow_step_source,
            DROP CHECK ck_workflow_step_runtime,
            DROP CHECK ck_workflow_step_boundaries,
            DROP COLUMN input_digest, DROP COLUMN output_digest,
            DROP COLUMN checkpoint_event_seq, DROP COLUMN source_step_id,
            ADD CONSTRAINT ck_workflow_step_runtime CHECK (
                (kind = 'agent' AND runtime_id IS NOT NULL) OR
                (kind = 'deterministic' AND runtime_id IS NULL)
            ),
            ADD CONSTRAINT ck_workflow_step_boundaries CHECK (
                (state = 'pending') = (started_at IS NULL)
                AND (state IN ('pending', 'running')) = (finished_at IS NULL)
                AND (state = 'succeeded') = (output_ciphertext IS NOT NULL)
            )
        """)
    if has_protocol:
        op.drop_column(_WORKFLOWS, "recovery_version")
