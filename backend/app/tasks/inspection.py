"""Read-only operator snapshot of the durable task runtime."""

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import timedelta

from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import case, func, select
from sqlalchemy.exc import SQLAlchemyError

from app.db.async_engine import SCHEMA_REVISION
from app.db.lifecycle import database_resources
from app.db.session_lifecycle import SessionDeletion
from app.db.task_artifact import TaskArtifact
from app.db.task_review import TaskReview
from app.db.task_schema import Task, TaskCheckpoint, TaskOutbox, TaskRun, ToolExecution
from app.db.task_workflow import TaskWorkflow, TaskWorkflowStep
from app.runtime.lifecycle_storage import StorageUnsafe, directory
from app.runtime.storage import runtime_parts
from app.settings import Settings, load_project_environment
from app.tasks.dispatch import queue_client
from app.tasks.state import TASK_TERMINAL, RunStatus, TaskStatus

ACTIVE_TASKS = (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.CANCELLING)
ACTIVE_RUNS = (RunStatus.RUNNING, RunStatus.CANCELLING)


def _count_when(condition):
    return func.count(case((condition, 1)))


def _age_seconds(at, since):
    return max(0, int((at - since).total_seconds())) if since is not None else None


async def mysql_snapshot(sessions):
    async with sessions() as db:
        at = await db.scalar(select(func.utc_timestamp(6)))
        status_rows = await db.execute(
            select(Task.status, func.count()).group_by(Task.status)
        )
        statuses = dict.fromkeys(TaskStatus, 0) | dict(status_rows.tuples().all())
        expired_leases, overdue_running = (
            await db.execute(
                select(
                    _count_when(TaskRun.lease_expires_at <= at),
                    _count_when(TaskRun.run_deadline_at <= at),
                ).where(TaskRun.status.in_(ACTIVE_RUNS))
            )
        ).one()
        oldest_queued, overdue_queued = (
            await db.execute(
                select(
                    func.min(TaskRun.created_at),
                    _count_when(TaskRun.queue_deadline_at <= at),
                ).where(TaskRun.status == RunStatus.QUEUED)
            )
        ).one()
        outbox_rows = (
            await db.execute(
                select(
                    TaskOutbox.status,
                    func.count(),
                    func.min(TaskOutbox.created_at),
                    _count_when(TaskOutbox.last_error_code == "redis_unavailable"),
                    _count_when(TaskOutbox.claim_expires_at <= at),
                )
                .where(TaskOutbox.status.in_(("pending", "claimed", "enqueued")))
                .group_by(TaskOutbox.status)
            )
        ).all()
        unknown_tools = await db.scalar(
            select(func.count())
            .select_from(ToolExecution)
            .where(ToolExecution.state == "unknown")
        )
    outbox = dict.fromkeys(("pending", "claimed", "enqueued"), 0)
    outbox.update((state, count) for state, count, *_ in outbox_rows)
    oldest_outbox = min((row[2] for row in outbox_rows), default=None)
    return {
        "observed_at_utc": at.isoformat() + "Z",
        "schema_revision": SCHEMA_REVISION,
        "tasks": statuses,
        "open_outbox": outbox,
        "oldest_queued_seconds": _age_seconds(at, oldest_queued),
        "oldest_open_outbox_seconds": _age_seconds(at, oldest_outbox),
        "outbox_with_redis_error": sum(row[3] for row in outbox_rows),
        "expired_outbox_claims": sum(row[4] for row in outbox_rows),
        "expired_run_leases": expired_leases,
        "overdue_queued_runs": overdue_queued,
        "overdue_active_runs": overdue_running,
        "unknown_tool_executions": unknown_tools,
        "drained": not any(statuses[state] for state in ACTIVE_TASKS)
        and not any(outbox.values()),
    }


async def redis_snapshot(settings):
    try:
        redis = queue_client(settings)
        try:
            async with asyncio.timeout(3):
                await redis.ping()
                depth = await redis.zcard(settings.task_queue_name)
        finally:
            await redis.aclose(close_connection_pool=True)
    except (RedisError, OSError, TimeoutError, RuntimeError):
        return {"reachable": False, "queued_addresses": None}
    return {"reachable": True, "queued_addresses": depth}


async def storage_dry_run(sessions, data_dir, retention_days, *, limit=500):
    """Classify known durable run directories and count protected artifact evidence."""
    async with sessions() as db:
        at = await db.scalar(select(func.utc_timestamp(6)))
        cutoff = at - timedelta(days=retention_days)
        rows = (
            await db.execute(
                select(
                    Task.tenant_id,
                    Task.agent_id,
                    Task.user_id,
                    Task.id,
                    Task.status,
                    Task.finished_at,
                    TaskRun.id,
                    TaskRun.status,
                    select(TaskOutbox.id)
                    .where(TaskOutbox.task_id == Task.id, TaskOutbox.status != "closed")
                    .exists(),
                    select(ToolExecution.id)
                    .where(
                        ToolExecution.task_id == Task.id,
                        ToolExecution.state.in_(("started", "unknown")),
                    )
                    .exists(),
                    select(TaskCheckpoint.id)
                    .where(
                        TaskCheckpoint.task_id == Task.id,
                        TaskCheckpoint.artifact_ref.is_not(None),
                    )
                    .exists(),
                    select(TaskReview.run_id)
                    .where(
                        TaskReview.tenant_id == Task.tenant_id,
                        TaskReview.task_id == Task.id,
                        TaskReview.decision == "close",
                    )
                    .exists(),
                    select(TaskWorkflow.task_id)
                    .where(
                        TaskWorkflow.tenant_id == Task.tenant_id,
                        TaskWorkflow.task_id == Task.id,
                    )
                    .exists(),
                )
                .join(TaskRun, TaskRun.task_id == Task.id)
                .order_by(TaskRun.created_at, TaskRun.id)
                .limit(limit + 1)
            )
        ).all()
        step_runtimes = defaultdict(list)
        sampled_runs = [row[6] for row in rows[:limit]]
        if rows:
            for run_id, runtime_id in await db.execute(
                select(TaskWorkflowStep.run_id, TaskWorkflowStep.runtime_id).where(
                    TaskWorkflowStep.run_id.in_(sampled_runs),
                    TaskWorkflowStep.runtime_id.is_not(None),
                    TaskWorkflowStep.started_at.is_not(None),
                )
            ):
                step_runtimes[run_id].append(runtime_id)
        artifact_count, artifact_bytes = (
            await db.execute(
                select(
                    func.count(TaskArtifact.id),
                    func.coalesce(func.sum(TaskArtifact.size_bytes), 0),
                ).where(TaskArtifact.run_id.in_(sampled_runs))
            )
        ).one()
        deletions = dict(
            (
                await db.execute(
                    select(SessionDeletion.status, func.count()).group_by(
                        SessionDeletion.status
                    )
                )
            )
            .tuples()
            .all()
        )
    counts, step_counts = Counter(), Counter()
    for (
        tenant,
        agent,
        user,
        task,
        status,
        finished,
        run,
        run_status,
        outbox,
        unresolved,
        reference,
        review_closed,
        workflow,
    ) in rows[:limit]:
        protected = (
            status not in TASK_TERMINAL
            or run_status not in TASK_TERMINAL
            or outbox
            or unresolved
            or reference
            or review_closed
        )
        runtimes = step_runtimes[run] if workflow else [run]
        target = step_counts if workflow else counts
        for runtime_id in runtimes:
            if protected:
                target["protected"] += 1
            elif finished is None or finished > cutoff:
                target["retained_by_age"] += 1
            else:
                try:
                    parts = runtime_parts(
                        tenant, agent, user, task_id=task, run_id=runtime_id
                    )
                    with directory(data_dir, *parts):
                        target["expired_present"] += 1
                except FileNotFoundError:
                    target["expired_missing"] += 1
                except (OSError, StorageUnsafe, ValueError):
                    target["unsafe_path"] += 1
    categories = dict.fromkeys(
        (
            "protected",
            "retained_by_age",
            "expired_present",
            "expired_missing",
            "unsafe_path",
        ),
        0,
    )
    return {
        "dry_run": True,
        "retention_days": retention_days,
        "observed_at_utc": at.isoformat() + "Z",
        "runs_scanned": min(len(rows), limit),
        "truncated": len(rows) > limit,
        "run_storage": categories | dict(counts),
        "workflow_runtime_storage": categories | dict(step_counts),
        "artifact_storage": {
            "protected": artifact_count,
            "protected_bytes": int(artifact_bytes),
        },
        "session_deletions": dict.fromkeys(("pending", "failed", "completed"), 0)
        | deletions,
    }


async def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--storage-dry-run", action="store_true")
    options = parser.parse_args()
    load_project_environment()
    settings = Settings()
    async with database_resources() as (_, sessions, _):
        if sessions is None:
            raise RuntimeError("Task inspection requires MySQL")
        if options.storage_dry_run:
            report = await storage_dry_run(
                sessions, settings.data_dir, settings.task_storage_retention_days
            )
            print(json.dumps(report, indent=2, sort_keys=True))
            return
        report = await mysql_snapshot(sessions)
    report["local_settings"] = {
        "durable_tasks_enabled": settings.durable_tasks_enabled,
        "task_submissions_paused": settings.task_submissions_paused,
    }
    report["redis"] = await redis_snapshot(settings)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except (OSError, RuntimeError, SQLAlchemyError, ValidationError):
        sys.exit("Task inspection unavailable. Check MySQL connectivity and migration.")
