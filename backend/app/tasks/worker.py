"""Independent ARQ worker with a MySQL-owned execution boundary."""

import asyncio
import logging
import os
from contextlib import aclosing, suppress
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import anyio
from arq.worker import Worker, func
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.db.lifecycle import database_resources
from app.observability import Observability
from app.runtime.configured import ConfiguredNanobotRuntime, resolved_key
from app.runtime.privacy import credential_values
from app.runtime.types import RunEvent
from app.services.credentials import CredentialVault
from app.settings import Settings, load_project_environment
from app.tasks.dispatch import RUN_JOB, RunMessage, queue_client, stop_event
from app.tasks.events import TaskTextWriter, runtime_events
from app.tasks.repository import TaskRepository
from app.tasks.service import execution_request, project_action
from app.tasks.state import TaskAction, TaskConflict, TaskReason

logger = logging.getLogger(__name__)


class TaskExecutor:
    def __init__(self, sessions, runtime, settings, vault, signing_key):
        self.sessions = sessions
        self.runtime = runtime
        self.settings = settings
        self.vault = vault
        self.signing_key = signing_key
        self.worker_id = str(uuid4())
        self.run_timeout = timedelta(seconds=settings.task_run_timeout_s)
        self.lease = self.run_timeout + timedelta(
            seconds=settings.harness.cleanup_timeout_s + 15
        )

    async def execute(self, message: RunMessage):
        target = message.target
        async with self.sessions.begin() as db:
            run = await TaskRepository(db).claim(
                target,
                worker_id=self.worker_id,
                lease=self.lease,
                run_timeout=self.run_timeout,
            )
        if run is None:
            return

        trace_id = None
        try:
            async with asyncio.timeout(
                (run.run_deadline_at - run.started_at).total_seconds()
            ):
                async with self.sessions() as db:
                    request = await execution_request(
                        db,
                        run,
                        settings=self.settings,
                        vault=self.vault,
                        signing_key=self.signing_key,
                    )
                async with self.sessions.begin() as db:
                    await TaskRepository(db).mark_external_start(
                        target, worker_id=self.worker_id
                    )
                terminal, trace_id = await self._consume(target, request)
        except TimeoutError:
            await self._timeout(target)
            return
        except asyncio.CancelledError:
            with anyio.CancelScope(shield=True):
                await self._settle(
                    target,
                    TaskAction.INTERRUPT,
                    interrupt_reason=TaskReason.WORKER_SHUTDOWN,
                )
            raise
        except TaskConflict:
            # A write fence can close while a text batch is pending.
            await self._timeout(target)
            return
        except SQLAlchemyError:
            # A commit may be uncertain. MySQL can classify the lease.
            raise
        except Exception:  # noqa: BLE001 - Configuration and SDK errors may contain secrets.
            terminal = None

        if terminal is not None and terminal.data.get("code") == "cleanup_timeout":
            await self._settle(
                target,
                TaskAction.INTERRUPT,
                interrupt_reason=TaskReason.CLEANUP_TIMEOUT,
            )
            return
        action = (
            TaskAction.SUCCEED
            if terminal is not None and terminal.type == "run.completed"
            else TaskAction.FAIL
        )
        try:
            await self._settle(target, action, terminal=terminal, trace_id=trace_id)
        except TaskConflict:
            # A terminal frame can arrive after the MySQL execution deadline.
            await self._timeout(target)

    async def _consume(self, target, request):
        secrets = (
            self.runtime.secrets
            | credential_values(dict(os.environ))
            | {resolved_key(request.config)}
        )
        writer = TaskTextWriter(self.sessions, target, self.worker_id, secrets)
        terminal = trace_id = None
        async with (
            aclosing(self.runtime.stream(request)) as source,
            aclosing(runtime_events(source, writer)) as events,
        ):
            async for event in events:
                if (
                    event.run_id != request.run_id
                    or event.session_id != request.session_id
                    or terminal is not None
                ):
                    raise RuntimeError("Invalid runtime event sequence")
                if event.type == "run.started":
                    trace_id = event.data.get("trace_id")
                elif event.type == "text.delta" and isinstance(
                    event.data.get("delta"), str
                ):
                    await writer.push(event.data["delta"])
                elif event.type in {"run.completed", "run.failed"}:
                    terminal = event
        completed = terminal is not None and terminal.type == "run.completed"
        await writer.finish(completed=completed)
        if completed and isinstance(terminal.data.get("content"), str):
            terminal = replace(
                terminal,
                data={
                    **terminal.data,
                    "content": writer.redactor.redact(terminal.data["content"]),
                },
            )
        return terminal or RunEvent.failed(request), trace_id

    async def _settle(self, target, action, **kwargs):
        async with self.sessions.begin() as db:
            await project_action(db, target, action, worker_id=self.worker_id, **kwargs)

    async def _timeout(self, target):
        async with self.sessions.begin() as db:
            await project_action(db, target, TaskAction.TIMEOUT)
            await project_action(
                db, target, TaskAction.STOPPED, worker_id=self.worker_id
            )


async def execute_task(ctx, payload):
    try:
        message = RunMessage.model_validate(payload)
    except ValidationError:
        logger.warning("Rejected invalid task queue message")
        return
    try:
        await ctx["executor"].execute(message)
    except (SQLAlchemyError, TaskConflict):
        logger.warning("Task execution ownership or persistence could not be confirmed")


def build_worker(settings, executor, *, redis, burst=False):
    return Worker(
        functions=[func(execute_task, name=RUN_JOB)],
        queue_name=settings.task_queue_name,
        redis_pool=redis,
        ctx={"executor": executor},
        handle_signals=False,
        max_jobs=1,
        max_tries=1,
        retry_jobs=False,
        keep_result=0,
        log_results=False,
        poll_delay=0.2,
        job_timeout=settings.task_run_timeout_s
        + settings.harness.cleanup_timeout_s
        + 20,
        job_serializer=redis.job_serializer,
        job_deserializer=redis.job_deserializer,
        health_check_key=f"{settings.task_queue_name}:health:{executor.worker_id}",
        burst=burst,
    )


async def serve_worker(settings, executor, stop):
    while not stop.is_set():
        redis = queue_client(settings)
        worker = build_worker(settings, executor, redis=redis)
        runner = asyncio.create_task(worker.async_run())
        stopping = asyncio.create_task(stop.wait())
        try:
            done, _ = await asyncio.wait(
                (runner, stopping), return_when=asyncio.FIRST_COMPLETED
            )
            if runner in done:
                runner.result()
        except (RedisError, OSError, TimeoutError):
            logger.warning("Task queue unavailable. Worker will reconnect.")
        finally:
            stopping.cancel()
            try:
                with suppress(
                    asyncio.CancelledError, RedisError, OSError, TimeoutError
                ):
                    await worker.close()
            finally:
                await asyncio.gather(runner, stopping, return_exceptions=True)
                await redis.aclose(close_connection_pool=True)
        if not stop.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=1)


async def _main():
    from nanobot.config.home import set_home_path

    load_project_environment()
    settings = Settings()
    if not settings.durable_tasks_enabled:
        raise RuntimeError("Durable tasks are disabled")
    stop = stop_event()
    signing_key = settings.signing_key()
    vault = CredentialVault(settings)
    set_home_path(settings.data_dir / "nanobot")
    observation = Observability(settings, key=signing_key)
    try:
        async with database_resources() as (_, sessions, secrets):
            if sessions is None:
                raise RuntimeError("Task worker requires MySQL")
            runtime = ConfiguredNanobotRuntime(
                settings.data_dir,
                secrets | {signing_key},
                observability=observation,
                harness=settings.harness,
            )
            await serve_worker(
                settings,
                TaskExecutor(sessions, runtime, settings, vault, signing_key),
                stop,
            )
    finally:
        await observation.aclose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_main())
