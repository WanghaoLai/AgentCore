"""Task contract acceptance against disposable MySQL schemas."""

import asyncio
import os
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.db.async_engine import SCHEMA_REVISION, create_engine, session_factory
from app.db.schema import Agent, ChatSession, Membership, ModelConfig, Tenant, User
from app.db.session_lifecycle import SessionDeletion
from app.db.settings import DatabaseSettings
from app.db.task_review import TaskReview
from app.db.task_schema import (
    Task,
    TaskCheckpoint,
    TaskEvent,
    TaskOutbox,
    TaskRun,
    ToolExecution,
)
from app.db.task_schema_v1 import TASK_TABLE_NAMES
from app.db.task_workflow import TaskWorkflow
from app.tasks.repository import RunTarget, TaskRepository, TaskSubmission
from app.tasks.state import RunStatus, TaskAction, TaskConflict, TaskReason, TaskStatus
from sqlalchemy import func, insert, inspect, select, text, update
from sqlalchemy.exc import DBAPIError
from test_database_mysql import (
    database_factory,  # noqa: F401 - shared disposable schema fixture
)

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
    reason="Requires local disposable MySQL databases",
)
PREVIOUS = "0005_loop_stop_reason"
DURABLE_REVISION = "0006_durable_tasks"
LIFECYCLE_REVISION = "0007_session_lifecycle"


def migration_config(connection):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


def new_id():
    return str(uuid4())


def create_graph(connection, *, durable=False, existing_tenant=None):
    graph = {
        key: new_id()
        for key in ("tenant_id", "user_id", "agent_id", "model_config_id", "session_id")
    }
    if existing_tenant is not None:
        graph["tenant_id"] = existing_tenant
    else:
        connection.execute(
            insert(Tenant).values(id=graph["tenant_id"], name="Tenant", slug=new_id())
        )
    tenant, user, agent, model, session = graph.values()
    connection.execute(
        insert(User).values(id=user, email=f"{user}@test.invalid", display_name="User")
    )
    connection.execute(
        insert(Membership).values(tenant_id=tenant, user_id=user, role_code="member")
    )
    connection.execute(
        insert(ModelConfig).values(
            id=model,
            tenant_id=tenant,
            name=new_id(),
            provider="openai",
            model="fixture",
        )
    )
    connection.execute(
        insert(Agent).values(
            id=agent, tenant_id=tenant, name=new_id(), model_config_id=model
        )
    )
    connection.execute(
        text(
            "INSERT INTO sessions (id, tenant_id, user_id, agent_id) VALUES (:session, :tenant, :user, :agent)"
        ),
        {"session": session, "tenant": tenant, "user": user, "agent": agent},
    )
    if durable:
        connection.execute(
            update(ChatSession)
            .where(ChatSession.id == session)
            .values(execution_mode="durable")
        )
    return graph


@pytest.fixture(scope="module")
def migrated(database_factory):  # noqa: F811 - pytest fixture injection
    with database_factory() as (engine, name):
        with engine.begin() as connection:
            command.upgrade(migration_config(connection), "head")
        yield engine, name


def task_submission(graph, **kwargs):
    return replace(
        TaskSubmission(
            task_id=new_id(),
            **graph,
            idempotency_key=new_id(),
            request_hmac="a" * 64,
            input_ciphertext="test-ciphertext",
            input_key_version="v1",
            config_version=1,
            config_ref=graph["model_config_id"],
            config_digest="b" * 64,
            max_runs=2,
            timeout=timedelta(minutes=5),
            queue_timeout=timedelta(minutes=2),
        ),
        **kwargs,
    )


def async_for(name):
    return create_engine(DatabaseSettings().model_copy(update={"database": name}))


def target_for(submission, generation=1):
    return RunTarget(submission.tenant_id, submission.task_id, generation)


async def claim(
    factory,
    target,
    worker_id,
    *,
    lease=timedelta(seconds=30),
    run_timeout=timedelta(seconds=60),
):
    async with factory.begin() as db:
        return await TaskRepository(db).claim(
            target, worker_id=worker_id, lease=lease, run_timeout=run_timeout
        )


async def validate_fixture_input(db, run):
    task = await db.get(Task, run.task_id)
    assert task.input_ciphertext == "test-ciphertext"


def test_empty_mysql_migration_roundtrip_and_metadata(database_factory):  # noqa: F811
    with database_factory() as (engine, _), engine.begin() as connection:
        config = migration_config(connection)
        command.upgrade(config, "head")
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == SCHEMA_REVISION
        )
        assert set(TASK_TABLE_NAMES) <= set(inspect(connection).get_table_names())
        assert inspect(connection).has_table("task_reviews")
        assert connection.scalar(text("SELECT @@session.time_zone")) == "+00:00"
        command.check(config)
        command.downgrade(config, PREVIOUS)
        assert set(TASK_TABLE_NAMES).isdisjoint(inspect(connection).get_table_names())
        assert not inspect(connection).has_table("task_reviews")
        assert "execution_mode" not in {
            column["name"] for column in inspect(connection).get_columns("sessions")
        }
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        assert connection.scalar(text("SELECT COUNT(*) FROM roles")) == 4


@pytest.mark.asyncio
async def test_workflow_upgrade_preserves_0008_task_and_guards_down_revision(
    database_factory,  # noqa: F811
):
    prior = "0008_task_review"
    with database_factory() as (engine, name):
        with engine.begin() as connection:
            command.upgrade(migration_config(connection), prior)
            graph = create_graph(connection, durable=True)
        async_engine = async_for(name)
        try:
            async with session_factory(async_engine).begin() as db:
                run = await TaskRepository(db).create(task_submission(graph))
            with engine.begin() as connection:
                config = migration_config(connection)
                previous_tables = set(inspect(connection).get_table_names())
                task = select(Task).where(Task.id == run.task_id)
                task_run = select(TaskRun).where(TaskRun.id == run.id)
                task_before = connection.execute(task).one()
                run_before = connection.execute(task_run).one()
                command.upgrade(config, "head")
                command.check(config)
                assert (
                    connection.scalar(text("SELECT version_num FROM alembic_version"))
                    == SCHEMA_REVISION
                )
                assert set(inspect(connection).get_table_names()) == previous_tables | {
                    "task_artifacts",
                    "task_workflow_reservations",
                    "task_workflow_steps",
                    "task_workflows",
                }
                assert connection.execute(task).one() == task_before
                assert connection.execute(task_run).one() == run_before
                assert (
                    connection.scalar(select(func.count()).select_from(TaskWorkflow))
                    == 0
                )
                command.downgrade(config, prior)
                assert not inspect(connection).has_table("task_workflows")
                command.upgrade(config, "head")
                connection.execute(
                    insert(TaskWorkflow).values(
                        tenant_id=run.tenant_id,
                        task_id=run.task_id,
                        workflow_id="fixture",
                        version=1,
                        definition_digest="a" * 64,
                        input_digest="b" * 64,
                        executor_revisions={"agent": "1"},
                        max_model_attempts=1,
                        max_tool_calls=0,
                        max_tokens=8,
                    )
                )
            with engine.begin() as connection:
                with pytest.raises(
                    RuntimeError, match="Durable workflow records require"
                ):
                    command.downgrade(migration_config(connection), prior)
                assert (
                    connection.scalar(select(func.count()).select_from(TaskWorkflow))
                    == 1
                )
        finally:
            await async_engine.dispose()


@pytest.mark.asyncio
async def test_review_upgrade_from_populated_lifecycle_and_guarded_downgrade(
    database_factory,  # noqa: F811
):
    with database_factory() as (engine, name):
        with engine.begin() as connection:
            config = migration_config(connection)
            command.upgrade(config, LIFECYCLE_REVISION)
            graph = create_graph(connection, durable=True)
            connection.execute(
                insert(SessionDeletion).values(
                    session_id=new_id(),
                    tenant_id=graph["tenant_id"],
                    user_id=graph["user_id"],
                    agent_id=graph["agent_id"],
                    status="completed",
                    attempts=1,
                    completed_at=func.utc_timestamp(6),
                )
            )
            deletion_audit = connection.execute(select(SessionDeletion)).one()
            previous_tables = set(inspect(connection).get_table_names())
            assert "task_reviews" not in previous_tables
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == LIFECYCLE_REVISION
            )
        submission = task_submission(graph)
        migration_engine = async_for(name)
        try:
            async with session_factory(migration_engine).begin() as db:
                run = await TaskRepository(db).create(submission)
            with engine.begin() as connection:
                config = migration_config(connection)
                command.upgrade(config, "head")
                command.upgrade(config, "head")
                command.check(config)
                assert (
                    connection.scalar(text("SELECT version_num FROM alembic_version"))
                    == SCHEMA_REVISION
                )
                assert set(inspect(connection).get_table_names()) == previous_tables | {
                    "task_reviews",
                    "task_workflows",
                    "task_workflow_steps",
                    "task_workflow_reservations",
                    "task_artifacts",
                }
                assert (
                    connection.execute(select(SessionDeletion)).one() == deletion_audit
                )
                assert (
                    connection.scalar(select(TaskRun.id).where(TaskRun.id == run.id))
                    == run.id
                )
                assert (
                    connection.scalar(select(func.count()).select_from(TaskReview)) == 0
                )
                decision = {
                    "tenant_id": run.tenant_id,
                    "task_id": run.task_id,
                    "run_id": run.id,
                    "actor_user_id": graph["user_id"],
                    "decision": "close",
                    "result_status": "failed",
                }
                with pytest.raises(DBAPIError):
                    connection.execute(
                        insert(TaskReview).values(**decision, generation=2)
                    )
                with pytest.raises(DBAPIError):
                    connection.execute(
                        insert(TaskReview).values(
                            **(decision | {"result_status": "succeeded"}), generation=1
                        )
                    )
                connection.execute(insert(TaskReview).values(**decision, generation=1))
                with pytest.raises(DBAPIError):
                    connection.execute(
                        insert(TaskReview).values(**decision, generation=1)
                    )
            with engine.begin() as connection:
                with pytest.raises(RuntimeError, match="Task review audit requires"):
                    command.downgrade(migration_config(connection), LIFECYCLE_REVISION)
                assert (
                    connection.scalar(select(func.count()).select_from(TaskReview)) == 1
                )
        finally:
            await migration_engine.dispose()


def test_populated_0005_upgrade_preserves_history_and_credential(database_factory):  # noqa: F811
    with database_factory() as (engine, _), engine.begin() as connection:
        config = migration_config(connection)
        command.upgrade(config, PREVIOUS)
        graph = create_graph(connection)
        connection.execute(
            text(
                "INSERT INTO model_credentials (id, tenant_id, owner_user_id, ciphertext, key_hint) "
                "VALUES (:id, :tenant_id, :user_id, 'encrypted-fixture', 'last')"
            ),
            {"id": new_id(), **graph},
        )
        connection.execute(
            text(
                "INSERT INTO messages (id, tenant_id, session_id, run_id, sequence, role, content, status, error_code, finished_at) "
                "VALUES (:id, :tenant_id, :session_id, :run, 1, 'assistant', '汉字', 'failed', 'loop_detected', UTC_TIMESTAMP(6))"
            ),
            {"id": new_id(), "run": new_id(), **graph},
        )
        tables = ("roles", "model_credentials", "messages", "schema_migrations")
        before = {
            table: connection.execute(text(f"SELECT * FROM {table}")).all()
            for table in tables
        }
        command.upgrade(config, "head")
        assert connection.scalar(text("SELECT execution_mode FROM sessions")) == "chat"
        assert before == {
            table: connection.execute(text(f"SELECT * FROM {table}")).all()
            for table in tables
        }
        connection.execute(text("UPDATE sessions SET execution_mode = 'durable'"))
        with pytest.raises(RuntimeError, match="Durable task data"):
            command.downgrade(config, PREVIOUS)
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == DURABLE_REVISION
        )
        assert set(TASK_TABLE_NAMES) <= set(inspect(connection).get_table_names())


def test_upgrade_recovers_after_indexes_are_partially_created(
    database_factory,  # noqa: F811
    monkeypatch,
):
    with database_factory() as (engine, _), engine.begin() as connection:
        config = migration_config(connection)
        command.upgrade(config, PREVIOUS)
        # MySQL commits the session ALTER and CREATE TABLE independently.
        revision = ScriptDirectory.from_config(config).get_revision(DURABLE_REVISION)
        ensure_table = revision.module._ensure_table

        def interrupted_table(bind, table):
            if table.name == "tasks":
                from sqlalchemy.schema import CreateTable

                bind.execute(CreateTable(table))
                raise RuntimeError("simulated DDL interruption")
            ensure_table(bind, table)

        with monkeypatch.context() as patch:
            patch.setattr(revision.module, "_ensure_table", interrupted_table)
            from alembic.migration import MigrationContext
            from alembic.operations import Operations

            with (
                Operations.context(MigrationContext.configure(connection)),
                pytest.raises(RuntimeError, match="simulated"),
            ):
                revision.module.upgrade()
        assert inspect(connection).has_table("tasks")
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == PREVIOUS
        )
        command.upgrade(config, "head")
        command.check(config)


@pytest.mark.asyncio
async def test_submission_and_state_transition_are_atomic(migrated):
    sync_engine, name = migrated
    with sync_engine.begin() as connection:
        submission = task_submission(create_graph(connection, durable=True))
    engine = async_for(name)
    factory = session_factory(engine)
    target = target_for(submission)
    try:
        with pytest.raises(RuntimeError, match="roll back"):
            async with factory.begin() as db:
                await TaskRepository(db).create(submission)
                raise RuntimeError("roll back")
        async with factory.begin() as db:
            assert await db.get(Task, submission.task_id) is None
            for model in (TaskRun, TaskEvent, TaskOutbox):
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(model)
                        .where(model.task_id == submission.task_id)
                    )
                    == 0
                )
            await TaskRepository(db).create(submission)

        first, second = await asyncio.gather(
            claim(factory, target, new_id()), claim(factory, target, new_id())
        )
        winners = [result for result in (first, second) if result is not None]
        assert len(winners) == 1
        worker_id = winners[0].worker_id
        with pytest.raises(RuntimeError, match="roll back"):
            async with factory.begin() as db:
                await TaskRepository(db).transition(
                    target, TaskAction.SUCCEED, worker_id=worker_id
                )
                raise RuntimeError("roll back")
        async with factory.begin() as db:
            repo = TaskRepository(db)
            task = await db.get(Task, submission.task_id)
            assert (task.status, task.next_event_seq) == ("running", 3)
            outbox = await db.scalar(
                select(TaskOutbox).where(TaskOutbox.task_id == task.id)
            )
            assert (outbox.status, outbox.claim_token) == ("closed", None)
            with pytest.raises(TaskConflict, match="lease"):
                await repo.transition(target, TaskAction.SUCCEED, worker_id=new_id())
            await repo.transition(target, TaskAction.SUCCEED, worker_id=worker_id)
        async with factory.begin() as db:
            task = await db.get(Task, submission.task_id)
            events = (
                await db.scalars(
                    select(TaskEvent)
                    .where(TaskEvent.task_id == task.id)
                    .order_by(TaskEvent.seq)
                )
            ).all()
            assert [(e.seq, e.event_type) for e in events] == [
                (1, "task.submitted"),
                (2, "task.claimed"),
                (3, "task.succeeded"),
            ]
            assert all(e.payload["reason"] is None for e in events)
            assert task.status == TaskStatus.SUCCEEDED and task.next_event_seq == 4
            assert task.finished_at == events[-1].created_at
            with pytest.raises(TaskConflict):
                await TaskRepository(db).transition(target, TaskAction.CANCEL)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cancel_and_complete_commit_only_one_decision(migrated):
    sync_engine, name = migrated
    with sync_engine.begin() as connection:
        submission = task_submission(create_graph(connection, durable=True))
    engine = async_for(name)
    factory = session_factory(engine)
    target = target_for(submission)
    worker_id = new_id()

    async def apply(action):
        try:
            async with factory.begin() as db:
                return (
                    await TaskRepository(db).transition(
                        target, action, worker_id=worker_id
                    )
                ).status
        except TaskConflict:
            return None

    try:
        async with factory.begin() as db:
            await TaskRepository(db).create(submission)
        await claim(factory, target, worker_id)
        cancelled, completed = await asyncio.gather(
            apply(TaskAction.CANCEL), apply(TaskAction.SUCCEED)
        )
        assert (cancelled, completed) in {
            (RunStatus.CANCELLING, None),
            (None, RunStatus.SUCCEEDED),
        }
        async with factory.begin() as db:
            task = await db.get(Task, submission.task_id)
            assert task.status == (cancelled or completed) and task.next_event_seq == 4
            last = await db.get(TaskEvent, (task.tenant_id, task.id, 3))
            assert last.payload["task_status"] == task.status
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_retry_fences_old_generation_and_blocks_external_work(migrated):
    sync_engine, name = migrated
    with sync_engine.begin() as connection:
        submission = task_submission(create_graph(connection, durable=True), max_runs=3)
    engine = async_for(name)
    factory = session_factory(engine)
    worker_id = new_id()
    target = target_for(submission)
    try:
        async with factory.begin() as db:
            await TaskRepository(db).create(submission)
        await claim(factory, target, worker_id)
        async with factory.begin() as db:
            repo = TaskRepository(db)
            with pytest.raises(TaskConflict, match="still active"):
                await repo.transition(
                    target,
                    TaskAction.INTERRUPT,
                    interrupt_reason=TaskReason.LEASE_EXPIRED,
                )
            await repo.transition(
                target,
                TaskAction.INTERRUPT,
                worker_id=worker_id,
                interrupt_reason=TaskReason.WORKER_SHUTDOWN,
            )

        async def retry():
            async with factory.begin() as db:
                return await TaskRepository(db).retry(
                    target,
                    queue_timeout=timedelta(seconds=30),
                    validate_input=validate_fixture_input,
                )

        first, second = await asyncio.gather(retry(), retry())
        assert first.id == second.id and first.generation == 2
        assert await claim(factory, target, worker_id) is None
        next_target = target_for(submission, 2)
        await claim(factory, next_target, worker_id)
        async with factory.begin() as db:
            repo = TaskRepository(db)
            with pytest.raises(TaskConflict, match="generation"):
                await repo.mark_external_start(target, worker_id=worker_id)
            await repo.mark_external_start(next_target, worker_id=worker_id)
            await repo.transition(
                next_target,
                TaskAction.INTERRUPT,
                worker_id=worker_id,
                interrupt_reason=TaskReason.WORKER_SHUTDOWN,
            )
            with pytest.raises(TaskConflict, match="Safe retry"):
                await repo.retry(
                    next_target,
                    queue_timeout=timedelta(seconds=30),
                    validate_input=validate_fixture_input,
                )
            runs = (
                await db.scalars(
                    select(TaskRun)
                    .where(TaskRun.task_id == submission.task_id)
                    .order_by(TaskRun.generation)
                )
            ).all()
            assert [run.status for run in runs] == [
                RunStatus.INTERRUPTED,
                RunStatus.INTERRUPTED,
            ]
            assert [run.external_start_possible for run in runs] == [0, 1]
            assert runs[1].retry_of_run_id == runs[0].id
            events = (
                await db.scalars(
                    select(TaskEvent)
                    .where(TaskEvent.task_id == submission.task_id)
                    .order_by(TaskEvent.seq)
                )
            ).all()
            assert [e.seq for e in events] == list(range(1, 7))
            assert [e.generation for e in events] == [1, 1, 1, 2, 2, 2]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_deadline_and_first_stop_intent(migrated):
    sync_engine, name = migrated
    with sync_engine.begin() as connection:
        cancelled, expired, lease_lost = [
            task_submission(create_graph(connection, durable=True)) for _ in range(3)
        ]
    expired = replace(expired, queue_timeout=timedelta(microseconds=1))
    engine = async_for(name)
    factory = session_factory(engine)
    worker_id = new_id()
    try:
        async with factory.begin() as db:
            for submission in (cancelled, expired, lease_lost):
                await TaskRepository(db).create(submission)
        assert await claim(factory, target_for(expired), worker_id) is None
        await claim(factory, target_for(cancelled), worker_id)
        await claim(
            factory, target_for(lease_lost), worker_id, lease=timedelta(microseconds=1)
        )
        async with factory.begin() as db:
            repo = TaskRepository(db)
            queued = await repo.transition(target_for(expired), TaskAction.TIMEOUT)
            assert (queued.status, queued.reason) == ("timed_out", "queue_timeout")
            with pytest.raises(TaskConflict, match="lease"):
                await repo.transition(
                    target_for(lease_lost), TaskAction.SUCCEED, worker_id=worker_id
                )
            stale = await repo.transition(
                target_for(lease_lost),
                TaskAction.INTERRUPT,
                interrupt_reason=TaskReason.LEASE_EXPIRED,
            )
            assert (stale.status, stale.reason) == ("interrupted", "lease_expired")
            target = target_for(cancelled)
            await repo.transition(target, TaskAction.CANCEL)
            with pytest.raises(TaskConflict):
                await repo.transition(target, TaskAction.TIMEOUT)
            with pytest.raises(TaskConflict):
                await repo.transition(target, TaskAction.SUCCEED, worker_id=worker_id)
            stopped = await repo.transition(
                target, TaskAction.STOPPED, worker_id=worker_id
            )
            assert (stopped.status, stopped.reason) == ("cancelled", "user_cancelled")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_database_rejects_invalid_scopes_keys_and_checks(migrated):
    sync_engine, name = migrated
    with sync_engine.begin() as connection:
        graph = create_graph(connection, durable=True)
        same_tenant = create_graph(
            connection, durable=True, existing_tenant=graph["tenant_id"]
        )
        other = create_graph(connection, durable=True)
        chat = create_graph(connection)
        alternate_session = new_id()
        connection.execute(
            insert(ChatSession).values(
                id=alternate_session,
                tenant_id=graph["tenant_id"],
                user_id=graph["user_id"],
                agent_id=graph["agent_id"],
                execution_mode="durable",
            )
        )
    submission = task_submission(graph)
    engine = async_for(name)
    factory = session_factory(engine)
    try:
        async with factory.begin() as db:
            run = await TaskRepository(db).create(submission)
            scope = {
                "tenant_id": run.tenant_id,
                "task_id": run.task_id,
                "run_id": run.id,
                "generation": run.generation,
            }
        worker_id = new_id()
        await claim(factory, target_for(submission), worker_id)
        async with factory.begin() as db:
            repo = TaskRepository(db)
            for invalid_submission in (
                replace(submission, task_id=new_id(), session_id=alternate_session),
                replace(submission, task_id=new_id(), idempotency_key=new_id()),
                task_submission(graph, model_config_id=other["model_config_id"]),
                task_submission(same_tenant, user_id=graph["user_id"]),
                task_submission(chat),
            ):
                with pytest.raises(DBAPIError):
                    async with db.begin_nested():
                        await repo.create(invalid_submission)
            checkpoint = dict(
                id=new_id(),
                **scope,
                ordinal=2,
                kind="tool_boundary",
                schema_version=1,
                event_seq=1,
                config_digest=submission.config_digest,
            )
            await db.execute(insert(TaskCheckpoint).values(**checkpoint))
            for changes in (
                {"id": new_id(), "ordinal": 3, "generation": 2},
                {"id": new_id(), "ordinal": 3, "event_seq": 100},
                {"id": new_id(), "ordinal": 3, "artifact_ref": "orphan-ref"},
            ):
                with pytest.raises(DBAPIError):
                    async with db.begin_nested():
                        await db.execute(
                            insert(TaskCheckpoint).values(**(checkpoint | changes))
                        )
            with pytest.raises(DBAPIError):
                async with db.begin_nested():
                    await db.execute(
                        update(Task)
                        .where(Task.id == scope["task_id"])
                        .values(status="succeeded")
                    )
            receipt = dict(
                id=new_id(),
                **scope,
                invocation_id=new_id(),
                capability_id="fixture",
                capability_revision="v1",
                operation_key="business-key",
                operation_claim_key="business-key",
                arguments_hmac="d" * 64,
                state="started",
                started_at=func.utc_timestamp(6),
            )
            await db.execute(insert(ToolExecution).values(**receipt))
            with pytest.raises(DBAPIError):
                async with db.begin_nested():
                    await db.execute(
                        insert(ToolExecution).values(
                            **(receipt | {"id": new_id(), "invocation_id": new_id()})
                        )
                    )
            later = receipt | {
                "id": new_id(),
                "invocation_id": new_id(),
                "operation_claim_key": None,
                "operation_owner_id": receipt["id"],
            }
            with pytest.raises(DBAPIError):
                async with db.begin_nested():
                    await db.execute(
                        insert(ToolExecution).values(
                            **(later | {"operation_key": "mismatch"})
                        )
                    )
            await db.execute(insert(ToolExecution).values(**later))
            with pytest.raises(TaskConflict, match="Tool outcome"):
                await repo.transition(
                    target_for(submission), TaskAction.SUCCEED, worker_id=worker_id
                )
            await repo.transition(
                target_for(submission),
                TaskAction.INTERRUPT,
                worker_id=worker_id,
                interrupt_reason=TaskReason.TOOL_EFFECT_UNKNOWN,
            )
            with pytest.raises(TaskConflict, match="Safe retry"):
                await repo.retry(
                    target_for(submission),
                    queue_timeout=timedelta(seconds=30),
                    validate_input=validate_fixture_input,
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_step_checkpoint_upgrade_keeps_0009_workflow_without_backfill(
    database_factory,  # noqa: F811
):
    from app.db.task_workflow import TaskWorkflowStep

    prior = "0009_task_workflow"
    with database_factory() as (engine, name):
        with engine.begin() as connection:
            command.upgrade(migration_config(connection), prior)
            graph = create_graph(connection, durable=True)
        async_engine = async_for(name)
        try:
            async with session_factory(async_engine).begin() as db:
                run = await TaskRepository(db).create(
                    task_submission(graph, max_runs=1)
                )
            with engine.begin() as connection:
                connection.execute(
                    text("""
                    INSERT INTO task_workflows
                      (tenant_id, task_id, workflow_id, version, definition_digest, executor_revisions,
                       input_digest, max_model_attempts, max_tool_calls, max_tokens)
                    VALUES (:tenant, :task, 'fixture', 1, :digest, '{}', :digest, 2, 0, 40)
                """),
                    {"tenant": run.tenant_id, "task": run.task_id, "digest": "a" * 64},
                )
                connection.execute(
                    text("""
                    INSERT INTO task_workflow_steps
                      (id, tenant_id, task_id, run_id, generation, ordinal, step_id, kind,
                       executor_id, executor_revision, state, started_at, finished_at, output_ciphertext)
                    VALUES (:id, :tenant, :task, :run, 1, 0, 'prepare', 'deterministic',
                            'prepare', '1', 'succeeded', UTC_TIMESTAMP(6), UTC_TIMESTAMP(6), 'legacy')
                """),
                    {
                        "id": new_id(),
                        "tenant": run.tenant_id,
                        "task": run.task_id,
                        "run": run.id,
                    },
                )
                config = migration_config(connection)
                command.upgrade(config, "head")
                row = connection.execute(
                    select(
                        TaskWorkflowStep.output_ciphertext,
                        TaskWorkflowStep.input_digest,
                        TaskWorkflowStep.checkpoint_event_seq,
                        TaskWorkflowStep.source_step_id,
                        TaskWorkflowStep.artifact_refs,
                    )
                ).one()
                assert row == ("legacy", None, None, None, None)
                assert connection.scalar(select(TaskWorkflow.recovery_version)) is None
                assert (
                    connection.scalar(
                        select(Task.max_runs).where(Task.id == run.task_id)
                    )
                    == 1
                )
                command.downgrade(config, prior)
                command.upgrade(config, "head")
                connection.execute(update(TaskWorkflowStep).values(artifact_refs=[]))
            with (
                engine.begin() as connection,
                pytest.raises(
                    RuntimeError, match="Workflow artifact evidence requires"
                ),
            ):
                command.downgrade(migration_config(connection), "0010_step_checkpoint")
            with engine.begin() as connection:
                connection.execute(update(TaskWorkflowStep).values(artifact_refs=None))
                connection.execute(update(TaskWorkflow).values(recovery_version=1))
            with (
                engine.begin() as connection,
                pytest.raises(
                    RuntimeError, match="Workflow checkpoint evidence requires"
                ),
            ):
                command.downgrade(migration_config(connection), prior)
        finally:
            await async_engine.dispose()
