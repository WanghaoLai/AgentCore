"""Lease supervision, independent of the SDK event stream."""

import asyncio
from contextlib import suppress
from datetime import timedelta

from sqlalchemy.exc import SQLAlchemyError

from app.tasks.repository import RunTarget, TaskRepository
from app.tasks.state import RunStatus, TaskConflict


class RunSupervisor:
    def __init__(
        self,
        sessions,
        target: RunTarget,
        worker_id: str,
        *,
        lease: timedelta,
        heartbeat: float,
        cleanup_timeout: float,
        lease_started: float,
        run_timeout: float,
    ):
        self.sessions = sessions
        self.target = target
        self.worker_id = worker_id
        self.lease = lease
        self.heartbeat = heartbeat
        self.cleanup_timeout = cleanup_timeout
        self.clock = asyncio.get_running_loop().time
        self.lease_until = lease_started + lease.total_seconds()
        self.deadline = self.clock() + run_timeout
        self.stopping = asyncio.Event()
        self.cleanup_failed = False
        self.pending_cleanup = None

    def _remaining(self):
        return min(self.lease_until, self.deadline) - self.clock()

    def ensure_active(self):
        if self.stopping.is_set() or self._remaining() <= 0:
            self.stopping.set()
            raise TaskConflict("Execution admission is closed")

    async def admit(self):
        # Check persisted state for every native provider attempt, including
        # fallback. A successful check cannot recall a request already sent.
        self.ensure_active()
        try:
            async with asyncio.timeout(min(self.heartbeat, self._remaining())):
                async with self.sessions() as db:
                    await TaskRepository(db).check_external_admission(
                        self.target, worker_id=self.worker_id, for_new_work=True
                    )
        except (SQLAlchemyError, TimeoutError, TaskConflict):
            self.stopping.set()
            raise TaskConflict("Execution admission could not be confirmed") from None
        self.ensure_active()

    async def _watch(self):
        while not self.stopping.is_set():
            delay = min(self.heartbeat, self._remaining())
            if delay <= 0:
                return
            try:
                await asyncio.wait_for(self.stopping.wait(), timeout=delay)
                return
            except TimeoutError:
                pass
            started = self.clock()
            remaining = self._remaining()
            if remaining <= 0:
                return
            try:
                async with asyncio.timeout(min(self.heartbeat, remaining)):
                    async with self.sessions.begin() as db:
                        view = await TaskRepository(db).renew_lease(
                            self.target, worker_id=self.worker_id, lease=self.lease
                        )
            except (SQLAlchemyError, TimeoutError, TaskConflict):
                return
            if view.status != RunStatus.RUNNING or view.deadline_elapsed:
                return
            if self._remaining() <= 0:
                return
            # Anchor the local limit before the SQL call. Network and commit
            # latency can consume this window but cannot lengthen it.
            self.lease_until = started + self.lease.total_seconds()

    async def execute(self, operation):
        execution = asyncio.create_task(operation)
        watch = asyncio.create_task(self._watch())
        try:
            done, _ = await asyncio.wait(
                {execution, watch}, return_when=asyncio.FIRST_COMPLETED
            )
            if watch in done or self.stopping.is_set():
                await self._stop_execution(execution)
                if watch.done():
                    watch.result()
                return None
            return execution.result()
        except asyncio.CancelledError:
            await self._stop_execution(execution)
            raise
        finally:
            watch.cancel()
            with suppress(asyncio.CancelledError):
                await watch

    async def _stop_execution(self, execution):
        self.stopping.set()
        if not execution.done() and not execution.cancelling():
            execution.cancel()
        done, _ = await asyncio.wait({execution}, timeout=self.cleanup_timeout)
        if not done:
            self.cleanup_failed = True
            self.pending_cleanup = execution
            execution.add_done_callback(self._observe_late_cleanup)
        elif not execution.cancelled():
            error = execution.exception()
            if error is not None and not isinstance(
                error, (TaskConflict, SQLAlchemyError)
            ):
                self.cleanup_failed = True

    def _observe_late_cleanup(self, execution):
        self.pending_cleanup = None
        if not execution.cancelled():
            execution.exception()
