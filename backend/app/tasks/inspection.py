"""Read-only operator snapshot of the durable task runtime."""

import asyncio
import json
import sys

from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import case, func, select
from sqlalchemy.exc import SQLAlchemyError

from app.db.async_engine import SCHEMA_REVISION
from app.db.lifecycle import database_resources
from app.db.task_schema import Task, TaskOutbox, TaskRun, ToolExecution
from app.settings import Settings, load_project_environment
from app.tasks.dispatch import queue_client
from app.tasks.state import RunStatus, TaskStatus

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


async def _main():
    load_project_environment()
    settings = Settings()
    async with database_resources() as (_, sessions, _):
        if sessions is None:
            raise RuntimeError("Task inspection requires MySQL")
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
