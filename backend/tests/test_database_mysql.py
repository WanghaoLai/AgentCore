"""Real MySQL constraints in generated disposable databases; never reset agentcore."""

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from app.db.engine import create_database_engine
from app.db.migrate import (
    MIGRATIONS,
    SchemaError,
    apply_schema,
    render_schema_sql,
    verify_schema,
)
from app.db.schema import (
    Agent,
    ChatSession,
    Membership,
    Message,
    ModelConfig,
    Role,
    Tenant,
    User,
)
from app.db.settings import DatabaseSettings
from pymysql.constants import CLIENT
from sqlalchemy import create_engine, func, insert, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, StatementError

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
    reason="Set AGENTCORE_MYSQL_TEST=1 for real MySQL integration tests",
)


@pytest.fixture(scope="module")
def database_factory():
    settings = DatabaseSettings()
    admin = create_database_engine(settings)

    @contextmanager
    def create():
        name = "agentcore_test_" + uuid4().hex
        # The generated identifier is never read from configuration or a caller.
        assert (
            name.startswith("agentcore_test_")
            and len(name) == len("agentcore_test_") + 32
        )
        with admin.connect() as connection:
            connection.execute(
                text(
                    f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
            connection.commit()
        engine = create_database_engine(settings.model_copy(update={"database": name}))
        try:
            yield engine, name
        finally:
            engine.dispose()
            with admin.connect() as connection:
                connection.execute(text(f"DROP DATABASE `{name}`"))
                connection.commit()

    yield create
    admin.dispose()


@pytest.fixture(scope="module")
def mysql_schema(database_factory):
    with database_factory() as (engine, name):
        created, summary = apply_schema(engine, expected_database=name)
        assert created and summary["tables"] == 9
        yield engine, name


@pytest.fixture
def graph(mysql_schema):
    engine, _ = mysql_schema
    with engine.connect() as connection:
        transaction = connection.begin()
        ids = {
            key: str(uuid4())
            for key in (
                "tenant_a",
                "tenant_b",
                "user_a",
                "user_b",
                "config_a",
                "config_b",
                "agent_a",
                "agent_b",
                "session_a",
                "session_b",
            )
        }
        for side in ("a", "b"):
            connection.execute(
                insert(Tenant),
                {
                    "id": ids["tenant_" + side],
                    "slug": "tenant-" + side,
                    "name": "租户" + side,
                },
            )
            connection.execute(
                insert(User),
                {
                    "id": ids["user_" + side],
                    "email": side + "@example.test",
                    "display_name": side,
                },
            )
            connection.execute(
                insert(Membership),
                {
                    "tenant_id": ids["tenant_" + side],
                    "user_id": ids["user_" + side],
                    "role_code": "owner",
                },
            )
            connection.execute(
                insert(ModelConfig),
                {
                    "id": ids["config_" + side],
                    "tenant_id": ids["tenant_" + side],
                    "name": "default",
                    "provider": "openai",
                    "model": "model",
                    "credential_ref": "env:MODEL_API_KEY",
                },
            )
            connection.execute(
                insert(Agent),
                {
                    "id": ids["agent_" + side],
                    "tenant_id": ids["tenant_" + side],
                    "model_config_id": ids["config_" + side],
                    "name": "default",
                },
            )
            connection.execute(
                insert(ChatSession),
                {
                    "id": ids["session_" + side],
                    "tenant_id": ids["tenant_" + side],
                    "user_id": ids["user_" + side],
                    "agent_id": ids["agent_" + side],
                },
            )
        try:
            yield connection, ids
        finally:
            transaction.rollback()


def message_values(ids, **updates):
    return {
        "id": str(uuid4()),
        "tenant_id": ids["tenant_a"],
        "session_id": ids["session_a"],
        "run_id": str(uuid4()),
        "sequence": 1,
        "role": "assistant",
        "content": "公开回答你好🌍",
        "status": "completed",
        "finished_at": datetime.now(timezone.utc).replace(tzinfo=None),
        **updates,
    }


def test_mysql_bootstrap_is_idempotent_and_roles_seeded(mysql_schema):
    engine, name = mysql_schema
    created, summary = apply_schema(engine, expected_database=name)
    assert not created and summary["foreign_keys"] == 9
    with engine.connect() as connection:
        assert set(connection.scalars(select(Role.code))) == {
            "owner",
            "admin",
            "member",
            "viewer",
        }
        assert connection.scalar(select(func.count()).select_from(MIGRATIONS)) == 1
        assert connection.scalar(text("SELECT @@session.time_zone")) == "+00:00"
        assert summary["check_constraints"] >= 15


@pytest.mark.parametrize(
    "relation", ["agent_model", "session_agent", "session_member", "message_session"]
)
def test_mysql_rejects_cross_tenant_references(graph, relation):
    connection, ids = graph
    if relation == "agent_model":
        statement = insert(Agent).values(
            tenant_id=ids["tenant_a"], name="bad", model_config_id=ids["config_b"]
        )
    elif relation == "session_agent":
        statement = insert(ChatSession).values(
            tenant_id=ids["tenant_a"], user_id=ids["user_a"], agent_id=ids["agent_b"]
        )
    elif relation == "session_member":
        statement = insert(ChatSession).values(
            tenant_id=ids["tenant_a"], user_id=ids["user_b"], agent_id=ids["agent_a"]
        )
    else:
        statement = insert(Message).values(
            **message_values(ids, session_id=ids["session_b"])
        )
    with pytest.raises(IntegrityError) as caught:
        connection.execute(statement)
    assert caught.value.orig.args[0] == 1452


@pytest.mark.parametrize(
    "invalid",
    [
        {"role": "system"},
        {"role": "tool"},
        {"status": "unknown"},
        {"sequence": 0},
        {"status": "streaming"},
        {"status": "completed", "finished_at": None},
        {"role": "user", "status": "failed"},
        {"error_code": "private error text"},
        {"input_tokens": 10, "output_tokens": 5, "total_tokens": 2},
    ],
)
def test_mysql_rejects_invalid_or_internal_message_records(graph, invalid):
    connection, ids = graph
    with pytest.raises(DBAPIError) as caught:
        connection.execute(insert(Message), message_values(ids, **invalid))
    assert caught.value.orig.args[0] == 3819


def test_mysql_message_order_and_run_deduplication(graph):
    connection, ids = graph
    first = message_values(ids)
    connection.execute(insert(Message), first)
    with pytest.raises(IntegrityError):
        connection.execute(insert(Message), message_values(ids))
    with pytest.raises(IntegrityError):
        connection.execute(
            insert(Message), message_values(ids, sequence=2, run_id=first["run_id"])
        )
    connection.execute(
        insert(Message),
        message_values(ids, sequence=2, run_id=first["run_id"], role="user"),
    )
    assert list(
        connection.scalars(
            select(Message.sequence)
            .where(Message.session_id == ids["session_a"])
            .order_by(Message.sequence)
        )
    ) == [1, 2]


def test_mysql_streaming_message_can_finish_and_preserves_unicode(graph):
    connection, ids = graph
    values = message_values(ids, status="streaming", finished_at=None)
    connection.execute(insert(Message), values)
    connection.execute(
        Message.__table__.update()
        .where(Message.id == values["id"])
        .values(
            status="completed",
            finished_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    assert (
        connection.scalar(select(Message.content).where(Message.id == values["id"]))
        == "公开回答你好🌍"
    )


def test_mysql_unique_membership_and_case_insensitive_email(graph):
    connection, ids = graph
    with pytest.raises(IntegrityError):
        connection.execute(
            insert(Membership),
            {
                "tenant_id": ids["tenant_a"],
                "user_id": ids["user_a"],
                "role_code": "member",
            },
        )
    with pytest.raises(IntegrityError):
        connection.execute(
            insert(User), {"email": "A@EXAMPLE.TEST", "display_name": "duplicate"}
        )


def test_mysql_restricts_deletion_of_referenced_history(graph):
    connection, ids = graph
    connection.execute(insert(Message), message_values(ids))
    with pytest.raises(IntegrityError) as caught:
        connection.execute(
            ChatSession.__table__.delete().where(ChatSession.id == ids["session_a"])
        )
    assert caught.value.orig.args[0] == 1451


@pytest.mark.parametrize(
    "values",
    [
        {"credential_ref": "plaintext-secret"},
        {"temperature": 3},
        {"top_p": 2},
        {"max_tokens": 0},
        {"is_enabled": 2},
    ],
)
def test_mysql_model_config_constraints(graph, values):
    connection, ids = graph
    data = {
        "tenant_id": ids["tenant_a"],
        "name": "invalid",
        "provider": "provider",
        "model": "model",
        **values,
    }
    # Core Boolean bind processing rejects non-boolean values before MySQL.
    if values.get("is_enabled") == 2:
        with pytest.raises(StatementError) as caught:
            connection.execute(insert(ModelConfig), data)
        assert isinstance(caught.value.orig, ValueError)
        with pytest.raises(DBAPIError) as caught:
            connection.execute(
                text("UPDATE model_configs SET is_enabled = 2 WHERE id = :id"),
                {"id": ids["config_a"]},
            )
        assert caught.value.orig.args[0] == 3819
    else:
        with pytest.raises(DBAPIError) as caught:
            connection.execute(insert(ModelConfig), data)
        assert caught.value.orig.args[0] == 3819


def test_mysql_refuses_nonempty_unknown_schema_without_modifying_it(database_factory):
    with database_factory() as (engine, name):
        with engine.begin() as connection:
            connection.execute(
                text("CREATE TABLE sentinel (id INT PRIMARY KEY) ENGINE=InnoDB")
            )
            connection.execute(text("INSERT INTO sentinel VALUES (7)"))
        with pytest.raises(SchemaError):
            apply_schema(engine, expected_database=name)
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT id FROM sentinel")) == 7


def test_mysql_detects_schema_drift(database_factory):
    with database_factory() as (engine, name):
        apply_schema(engine, expected_database=name)
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE users ADD unexpected INT NULL"))
        with (
            engine.connect() as connection,
            pytest.raises(SchemaError, match="Column mismatch"),
        ):
            verify_schema(connection)


def test_mysql_detects_unenforced_checks(database_factory):
    with database_factory() as (engine, name):
        apply_schema(engine, expected_database=name)
        with engine.begin() as connection:
            connection.execute(
                text("ALTER TABLE messages ALTER CHECK ck_messages_role NOT ENFORCED")
            )
        with (
            engine.connect() as connection,
            pytest.raises(SchemaError, match="must be enforced"),
        ):
            verify_schema(connection)


def test_mysql_rejects_changed_migration_checksum(database_factory):
    with database_factory() as (engine, name):
        apply_schema(engine, expected_database=name)
        with engine.begin() as connection:
            connection.execute(MIGRATIONS.update().values(checksum="0" * 64))
        with pytest.raises(SchemaError, match="checksum mismatch"):
            apply_schema(engine, expected_database=name)


def test_exported_standalone_sql_builds_the_same_schema(database_factory):
    with database_factory() as (engine, _):
        script = "\n".join(
            line
            for line in render_schema_sql().splitlines()
            if not line.startswith("--")
        )
        # Enable multi-statements only for this trusted generated SQL script.
        # Let MySQL parse quoted semicolons in column comments itself.
        assert script.count("USE agentcore;") == 1
        script = script.replace("USE agentcore;", "", 1)
        script_engine = create_engine(
            engine.url,
            hide_parameters=True,
            connect_args={"client_flag": CLIENT.MULTI_STATEMENTS},
        )
        raw = script_engine.raw_connection()
        try:
            with raw.cursor() as cursor:
                cursor.execute(script)
                while cursor.nextset():
                    pass
            raw.commit()
        finally:
            raw.close()
            script_engine.dispose()
        with engine.connect() as connection:
            assert verify_schema(connection)["tables"] == 9
