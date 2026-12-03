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
from app.db.task_workflow import TaskWorkflow
from app.observability import Observability
from app.runtime.configured import ConfiguredNanobotRuntime, resolved_key
from app.runtime.privacy import credential_values
from app.runtime.types import RunEvent
from app.services.credentials import CredentialVault
from app.settings import Settings, load_project_environment
from app.tasks.dispatch import RUN_JOB, RunMessage, queue_client, stop_event
from app.tasks.events import TaskTextWriter, runtime_events
from app.tasks.repository import TaskRepository
from app.tasks.service import TaskInputUnavailable, execution_request, project_action
from app.tasks.state import RunStatus, TaskAction, TaskConflict, TaskReason
from app.tasks.supervision import RunSupervisor
from app.tasks.tool_executions import ToolLedger
from app.workflows.durable import execute_workflow, load_workflow

logger = logging.getLogger(__name__)


class TaskExecutor:
    def __init__(self, sessions, runtime, settings, vault, signing_key):
        self.sessions = sessions
        self.runtime = runtime
        self.settings = settings
        self.vault = vault
        self.signing_key = signing_key
        self.worker_id = str(uuid4())
        self.run_timeout = timedelta(
            seconds=min(
                settings.task_run_timeout_s, settings.harness.execution_timeout_s
            )
        )
        self.lease = timedelta(seconds=settings.task_lease_s)
        self.quarantined = False

    async def execute(self, message: RunMessage):
        if self.quarantined or getattr(self.runtime, "quarantined", False):
            return
        target = message.target
        lease_started = asyncio.get_running_loop().time()
        async with self.sessions.begin() as db:
            run = await TaskRepository(db).claim(
                target,
                worker_id=self.worker_id,
                lease=self.lease,
                run_timeout=self.run_timeout,
            )
        if run is None:
            return

        control = RunSupervisor(
            self.sessions,
            target,
            self.worker_id,
            lease=self.lease,
            heartbeat=self.settings.task_heartbeat_s,
            cleanup_timeout=self.settings.harness.cleanup_timeout_s,
            lease_started=lease_started,
            run_timeout=(run.run_deadline_at - run.started_at).total_seconds(),
        )
        try:
            result = await control.execute(self._execute_owned(run, control))
        except asyncio.CancelledError:
            with anyio.CancelScope(shield=True):
                await self._finish_stop(
                    control, interrupt_reason=TaskReason.WORKER_SHUTDOWN
                )
            raise
        except TaskInputUnavailable:
            if run.generation > 1:
                await self._finish_stop(
                    control, interrupt_reason=TaskReason.CHECKPOINT_UNAVAILABLE
                )
                return
            result = (None, None)
        except TaskConflict:
            await self._finish_stop(control)
            return
        except SQLAlchemyError:
            # A commit may be uncertain. The reaper can classify the lease.
            raise
        except Exception:  # noqa: BLE001 - Configuration and SDK errors may contain secrets.
            result = (None, None)

        if result is None:
            await self._finish_stop(control)
            return
        terminal, trace_id = result
        if terminal is not None and terminal.data.get("code") == "cleanup_timeout":
            control.cleanup_failed = True
        if control.cleanup_failed or getattr(self.runtime, "quarantined", False):
            await self._finish_stop(control)
            return
        action = (
            TaskAction.SUCCEED
            if terminal is not None and terminal.type == "run.completed"
            else TaskAction.FAIL
        )
        try:
            async with self.sessions.begin() as db:
                await project_action(
                    db,
                    target,
                    action,
                    worker_id=self.worker_id,
                    terminal=terminal,
                    trace_id=trace_id,
                )
        except TaskConflict:
            # Cancellation or a deadline can win while the SDK is finishing.
            await self._finish_stop(control)

    async def _execute_owned(self, run, control):
        control.ensure_active()
        async with self.sessions() as db:
            request = await execution_request(
                db,
                run,
                settings=self.settings,
                vault=self.vault,
                signing_key=self.signing_key,
            )
        control.ensure_active()
        async with self.sessions.begin() as db:
            repo = TaskRepository(db)
            await repo.mark_external_start(control.target, worker_id=self.worker_id)
            metadata = await db.get(TaskWorkflow, (run.tenant_id, run.task_id))
            workflow = None
            if metadata is not None:
                task, owned, _ = await repo.check_external_admission(
                    control.target, worker_id=self.worker_id, for_new_work=True
                )
                workflow = await load_workflow(
                    db, task, owned, request, metadata, self.signing_key, self.vault
                )
        control.ensure_active()
        if workflow is not None:
            return await execute_workflow(self, control, request, workflow)

        async def native_turn_persisted():
            try:
                async with (
                    asyncio.timeout(self.settings.task_heartbeat_s),
                    self.sessions.begin() as db,
                ):
                    await TaskRepository(db).record_native_turn(
                        control.target, worker_id=self.worker_id
                    )
            except (TaskConflict, SQLAlchemyError, TimeoutError):
                logger.warning("Native turn evidence could not be recorded")

        return await self._consume(
            control,
            replace(
                request,
                model_admission=control.admit,
                native_turn_persisted=native_turn_persisted,
                tool_execution=ToolLedger(
                    self.sessions,
                    control.target,
                    self.worker_id,
                    self.signing_key,
                    control.ensure_active,
                ).execute,
            ),
        )

    async def _finish_stop(self, control, *, interrupt_reason=None):
        if control.cleanup_failed or getattr(self.runtime, "quarantined", False):
            self.quarantined = True
            logger.warning("Task worker quarantined after unconfirmed cleanup")
        try:
            async with asyncio.timeout(max(1, self.settings.task_heartbeat_s)):
                async with self.sessions.begin() as db:
                    repo = TaskRepository(db)
                    view = await repo.inspect_owned_run(
                        control.target, worker_id=self.worker_id
                    )
                    stopping = view.status == RunStatus.CANCELLING
                    if not stopping and view.deadline_elapsed:
                        await repo.transition(control.target, TaskAction.TIMEOUT)
                        stopping = True
                    if self.quarantined:
                        await project_action(
                            db,
                            control.target,
                            TaskAction.INTERRUPT,
                            worker_id=self.worker_id,
                            interrupt_reason=TaskReason.CLEANUP_TIMEOUT,
                        )
                    elif stopping:
                        await project_action(
                            db,
                            control.target,
                            TaskAction.STOPPED,
                            worker_id=self.worker_id,
                        )
                    elif interrupt_reason is not None:
                        await project_action(
                            db,
                            control.target,
                            TaskAction.INTERRUPT,
                            worker_id=self.worker_id,
                            interrupt_reason=interrupt_reason,
                        )
        except TaskConflict:
            # Expired or settled ownership is classified by the winning writer.
            pass
        except (SQLAlchemyError, TimeoutError):
            logger.warning("Task stop could not be committed. Lease scan will recheck.")

    async def _consume(self, control, request):
        secrets = (
            self.runtime.secrets
            | credential_values(dict(os.environ))
            | {resolved_key(request.config)}
        )
        writer = TaskTextWriter(
            self.sessions,
            control.target,
            self.worker_id,
            secrets,
            ensure_active=control.ensure_active,
        )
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
                    if trace_id is not None:
                        try:
                            async with (
                                asyncio.timeout(self.settings.task_heartbeat_s),
                                self.sessions.begin() as db,
                            ):
                                await TaskRepository(db).record_trace(
                                    control.target,
                                    worker_id=self.worker_id,
                                    trace_id=trace_id,
                                )
                        except (TaskConflict, SQLAlchemyError, TimeoutError):
                            logger.warning(
                                "Run trace association could not be recorded"
                            )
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
