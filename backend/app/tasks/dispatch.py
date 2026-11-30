"""Dispatch MySQL outbox rows. Redis only carries versioned execution addresses."""

import asyncio
import json
import logging
import signal
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from arq.connections import ArqRedis
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import ConnectionPool
from redis.exceptions import RedisError
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.db.lifecycle import database_resources
from app.db.task_schema import TaskOutbox, TaskRun
from app.services.credentials import CredentialVault
from app.settings import Settings, load_project_environment
from app.tasks.recovery import TaskRecovery
from app.tasks.repository import RunTarget
from app.tasks.service import project_action
from app.tasks.state import RunStatus, TaskAction, TaskConflict, TaskReason

logger = logging.getLogger(__name__)
RUN_JOB = "execute_task"
_BATCH_SIZE = 16


class RunMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    version: int = Field(strict=True, ge=1, le=1)
    tenant_id: UUID
    task_id: UUID
    generation: int = Field(strict=True, ge=1, le=2**32 - 1)

    @property
    def target(self):
        return RunTarget(str(self.tenant_id), str(self.task_id), self.generation)


def _serialize(value):
    # ARQ may pass its own operational exceptions to the result serializer.
    # Results are disabled, and even the transient envelope stays content-free.
    if "r" in value:
        value = {**value, "r": None}
    return json.dumps(value, allow_nan=False, separators=(",", ":")).encode()


def _deserialize(data):
    if len(data) > 2048:
        raise ValueError("Oversized queue message")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise TypeError("Invalid queue envelope")
    args = value.get("a")
    if (
        value.get("f") != RUN_JOB
        or value.get("k") != {}
        or not isinstance(args, list)
        or len(args) != 1
    ):
        raise ValueError("Invalid queue envelope")
    try:
        message = RunMessage.model_validate(args[0])
    except ValidationError:
        raise ValueError("Invalid queue address") from None
    value["a"] = [message.model_dump(mode="json")]
    return value


def queue_client(settings):
    try:
        pool = ConnectionPool.from_url(
            settings.task_redis_url.get_secret_value(),
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    except (ValueError, TypeError):
        raise RuntimeError("Invalid task Redis URL") from None
    return ArqRedis(
        pool,
        job_serializer=_serialize,
        job_deserializer=_deserialize,
        default_queue_name=settings.task_queue_name,
    )


@dataclass(frozen=True, slots=True)
class Delivery:
    id: str
    token: str
    dispatch_seq: int
    attempts: int
    message: RunMessage


class Relay:
    def __init__(self, sessions, redis: ArqRedis, settings: Settings, *, recovery=None):
        self.sessions = sessions
        self.redis = redis
        self.redelivery_s = settings.task_redelivery_s
        self.queue_name = settings.task_queue_name
        self.recovery = recovery

    async def claim(self) -> list[Delivery]:
        async with self.sessions.begin() as db:
            rows = (
                await db.scalars(
                    select(TaskOutbox)
                    .where(
                        or_(
                            TaskOutbox.status.in_(("pending", "enqueued"))
                            & (TaskOutbox.available_at <= func.utc_timestamp(6)),
                            (TaskOutbox.status == "claimed")
                            & (TaskOutbox.claim_expires_at <= func.utc_timestamp(6)),
                        ),
                    )
                    .order_by(TaskOutbox.available_at, TaskOutbox.id)
                    .limit(_BATCH_SIZE)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            now = await db.scalar(select(func.utc_timestamp(6)))
            claimed = []
            for row in rows:
                if row.status == "enqueued":
                    row.dispatch_seq += 1
                row.status = "claimed"
                row.claim_token = str(uuid4())
                row.claim_expires_at = row.available_at = now + timedelta(seconds=15)
                row.attempt_count += 1
                claimed.append(
                    Delivery(
                        row.id,
                        row.claim_token,
                        row.dispatch_seq,
                        row.attempt_count,
                        RunMessage(
                            version=1,
                            tenant_id=row.tenant_id,
                            task_id=row.task_id,
                            generation=row.generation,
                        ),
                    )
                )
            return claimed

    async def enqueue(self, delivery: Delivery):
        await self.redis.enqueue_job(
            RUN_JOB,
            delivery.message.model_dump(mode="json"),
            _job_id=f"{self.queue_name}:{delivery.id}:{delivery.dispatch_seq}",
            _queue_name=self.queue_name,
            _expires=timedelta(seconds=self.redelivery_s + 5),
        )

    async def acknowledge(self, delivery: Delivery, *, sent: bool):
        async with self.sessions.begin() as db:
            now = await db.scalar(select(func.utc_timestamp(6)))
            backoff = 2 ** min(delivery.attempts - 1, 4)
            delay = (
                min(600, self.redelivery_s * backoff)
                if sent
                else min(self.redelivery_s, backoff)
            )
            values = {
                "status": "enqueued" if sent else "pending",
                "claim_token": None,
                "claim_expires_at": None,
                "last_error_code": None if sent else "redis_unavailable",
                "available_at": now + timedelta(seconds=delay),
            }
            if sent:
                values["enqueued_at"] = now
            await db.execute(
                update(TaskOutbox)
                .where(
                    TaskOutbox.id == delivery.id,
                    TaskOutbox.status == "claimed",
                    TaskOutbox.claim_token == delivery.token,
                )
                .values(**values)
            )

    async def _send(self, delivery):
        try:
            async with asyncio.timeout(5):
                await self.enqueue(delivery)
        except (RedisError, OSError, TimeoutError):
            await self.acknowledge(delivery, sent=False)
        else:
            await self.acknowledge(delivery, sent=True)

    async def expire(self):
        # Select candidates without a lock. The repository then rechecks each
        # generation under Task -> Run ordering and shares its transaction with the message.
        async with self.sessions() as db:
            candidates = (
                await db.execute(
                    select(
                        TaskRun.tenant_id,
                        TaskRun.task_id,
                        TaskRun.generation,
                        (TaskRun.lease_expires_at <= func.utc_timestamp(6)).label(
                            "lease_expired"
                        ),
                    )
                    .where(
                        or_(
                            (TaskRun.status == RunStatus.QUEUED)
                            & (TaskRun.queue_deadline_at <= func.utc_timestamp(6)),
                            TaskRun.status.in_(
                                (RunStatus.RUNNING, RunStatus.CANCELLING)
                            )
                            & (TaskRun.lease_expires_at <= func.utc_timestamp(6)),
                            (TaskRun.status == RunStatus.RUNNING)
                            & (TaskRun.run_deadline_at <= func.utc_timestamp(6)),
                        )
                    )
                    .order_by(TaskRun.created_at, TaskRun.id)
                    .limit(_BATCH_SIZE)
                )
            ).all()
        for tenant_id, task_id, generation, lease_expired in candidates:
            try:
                async with self.sessions.begin() as db:
                    target = RunTarget(tenant_id, task_id, generation)
                    if lease_expired and self.recovery is not None:
                        await self.recovery.expire(db, target)
                        continue
                    await project_action(
                        db,
                        target,
                        TaskAction.TIMEOUT
                        if not lease_expired
                        else TaskAction.INTERRUPT,
                        interrupt_reason=TaskReason.LEASE_EXPIRED
                        if lease_expired
                        else None,
                    )
            except TaskConflict:
                pass

    async def tick(self):
        await self.expire()
        deliveries = await self.claim()
        if deliveries:
            # Drain the whole bounded batch before another tick, even when one
            # MySQL acknowledgement fails while siblings are still in flight.
            async with asyncio.TaskGroup() as batch:
                for delivery in deliveries:
                    batch.create_task(self._send(delivery))


def stop_event():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    return stop


async def _main():
    load_project_environment()
    settings = Settings()
    if not settings.durable_tasks_enabled:
        raise RuntimeError("Durable tasks are disabled")
    stop = stop_event()
    async with database_resources() as (_, sessions, _):
        if sessions is None:
            raise RuntimeError("Task relay requires MySQL")
        redis = queue_client(settings)
        try:
            recovery = TaskRecovery(
                settings, CredentialVault(settings), settings.signing_key
            )
            relay = Relay(sessions, redis, settings, recovery=recovery)
            while not stop.is_set():
                try:
                    await relay.tick()
                except* SQLAlchemyError:
                    logger.warning("Task outbox transaction unavailable")
                try:
                    await asyncio.wait_for(stop.wait(), timeout=0.5)
                except TimeoutError:
                    pass
        finally:
            await redis.aclose(close_connection_pool=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_main())
