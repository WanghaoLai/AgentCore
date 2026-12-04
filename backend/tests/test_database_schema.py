import hashlib
import os
import subprocess
import sys

import pytest
from app.db.initial_schema import Base as InitialBase
from app.db.migrate import (
    ALL_TABLES,
    SQL_PATH,
    VERSION,
    render_schema_sql,
    schema_checksum,
)
from app.db.schema import Agent, Base, ChatSession, Message, ModelConfig
from app.db.session_lifecycle import SessionDeletion
from app.db.settings import DatabaseSettings
from app.db.task_artifact import TaskArtifact
from app.db.task_review import TaskReview
from app.db.task_schema import metadata as current_metadata
from app.db.task_workflow import TaskWorkflowReservation
from pydantic import ValidationError
from sqlalchemy import CheckConstraint
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable


def test_business_schema_has_exactly_the_requested_tables():
    assert set(Base.metadata.tables) == {
        "users",
        "roles",
        "tenants",
        "memberships",
        "agents",
        "sessions",
        "messages",
        "model_configs",
        "model_credentials",
        "tasks",
        "task_runs",
        "task_events",
        "task_checkpoints",
        "task_outbox",
        "tool_executions",
        "session_deletions",
        "task_reviews",
        "task_workflows",
        "task_workflow_steps",
        "task_workflow_reservations",
        "task_artifacts",
    }
    assert current_metadata is Base.metadata
    assert "execution_mode" not in InitialBase.metadata.tables["sessions"].c
    assert set(InitialBase.metadata.tables) < set(current_metadata.tables)
    assert len(ALL_TABLES) == 9
    assert VERSION == "0001_initial"
    assert len(schema_checksum()) == hashlib.sha256().digest_size * 2


def test_workflow_reservation_preserves_tenant_task_run_and_step_scope():
    [reference] = TaskWorkflowReservation.__table__.foreign_key_constraints
    assert tuple(reference.columns.keys()) == (
        "tenant_id",
        "task_id",
        "run_id",
        "generation",
        "step_execution_id",
    )
    assert [element.target_fullname for element in reference.elements] == [
        f"task_workflow_steps.{name}"
        for name in ("tenant_id", "task_id", "run_id", "generation", "id")
    ]


def test_artifact_requires_both_scoped_producer_and_commit_event():
    references = {
        reference.referred_table.name: tuple(reference.columns.keys())
        for reference in TaskArtifact.__table__.foreign_key_constraints
    }
    scope = ("tenant_id", "task_id", "run_id", "generation")
    assert references == {
        "task_workflow_steps": (*scope, "step_execution_id"),
        "task_events": (*scope, "event_seq"),
    }


def test_deletion_audit_survives_session_removal():
    audit = SessionDeletion.__table__
    assert list(audit.primary_key.columns.keys()) == ["session_id"]
    assert not audit.foreign_keys
    assert {"tenant_id", "user_id", "agent_id", "requested_at", "completed_at"} <= set(
        audit.c.keys()
    )
    assert audit.name not in InitialBase.metadata.tables


def test_review_is_keyed_by_the_scoped_source_run():
    table = TaskReview.__table__
    columns = ("tenant_id", "task_id", "run_id", "generation")
    assert tuple(table.primary_key.columns.keys()) == columns
    [reference] = table.foreign_key_constraints
    assert tuple(reference.columns.keys()) == columns
    assert [element.target_fullname for element in reference.elements] == [
        f"task_runs.{name}" for name in ("tenant_id", "task_id", "id", "generation")
    ]
    assert set(table.c.keys()) == {
        *columns,
        "actor_user_id",
        "decision",
        "result_status",
        "created_at",
    }


def test_tenant_scoped_references_are_composite():
    expected = {
        Agent: {("tenant_id", "model_config_id")},
        ChatSession: {("tenant_id", "user_id"), ("tenant_id", "agent_id")},
        Message: {("tenant_id", "session_id")},
    }
    for model, columns in expected.items():
        actual = {
            tuple(key.columns.keys()) for key in model.__table__.foreign_key_constraints
        }
        assert columns.issubset(actual)
    for table in Base.metadata.tables.values():
        assert table.dialect_options["mysql"]["engine"] == "InnoDB"
        assert table.dialect_options["mysql"]["charset"] == "utf8mb4"
        assert all(
            key.ondelete in {None, "RESTRICT"} for key in table.foreign_key_constraints
        )


def test_durable_database_status_values_match_the_state_machine():
    from app.tasks.state import RunStatus, TaskStatus

    for table_name, constraint_name, statuses in (
        ("tasks", "ck_tasks_status", TaskStatus),
        ("task_runs", "ck_task_runs_status", RunStatus),
    ):
        check = next(
            constraint
            for constraint in current_metadata.tables[table_name].constraints
            if isinstance(constraint, CheckConstraint)
            and constraint.name == constraint_name
        )
        assert set(str(check.sqltext).split("'")[1::2]) == set(statuses)


def test_no_internal_messages_or_plain_model_credentials_in_schema():
    assert "credential_ref" in ModelConfig.__table__.columns
    assert not {
        "api_key",
        "password",
        "access_token",
        "credentials",
        "parameters",
    }.intersection(ModelConfig.__table__.columns.keys())
    assert not {
        "reasoning",
        "metadata",
        "tool_arguments",
        "tool_output",
        "messages",
        "error_message",
    }.intersection(Message.__table__.columns.keys())
    ddl = str(CreateTable(Message.__table__).compile(dialect=mysql.dialect()))
    assert "role IN ('user', 'assistant')" in ddl
    assert "LONGTEXT" in ddl


def test_exported_sql_matches_the_schema_and_has_no_destructive_statements():
    assert SQL_PATH.read_text(encoding="utf-8") == render_schema_sql()
    assert schema_checksum() in render_schema_sql()
    assert "env:%%" not in render_schema_sql()
    assert all(line == line.rstrip() for line in render_schema_sql().splitlines())
    sql = render_schema_sql().upper()
    assert sql.count("CREATE TABLE ") == 9
    for destructive in (
        "DROP TABLE",
        "DROP DATABASE",
        "TRUNCATE ",
        "DELETE FROM",
        "ALTER TABLE",
    ):
        assert destructive not in sql


def test_sql_and_checksum_are_stable_across_independent_processes():
    expected = render_schema_sql()
    for seed in ("1", "2", "42"):
        actual = subprocess.check_output(
            [
                sys.executable,
                "-c",
                'from app.db.migrate import render_schema_sql; print(render_schema_sql(), end="")',
            ],
            env={
                **os.environ,
                "PYTHONPATH": str(SQL_PATH.parents[1]),
                "PYTHONHASHSEED": seed,
            },
            text=True,
        )
        assert actual == expected


def test_database_settings_support_user_supplied_names_and_hide_password(monkeypatch):
    for key in (
        "DB_HOST",
        "DB_USER",
        "DB_PASSWORD",
        "DB_DATABASE",
        "DB_PORT",
        "MYSQL_HOST",
        "MYSQL_USER",
        "MYSQL_PASSWORD",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DB_HOST", "db.internal")
    monkeypatch.setenv("DB_USER", "agentcore_test_user")
    monkeypatch.setenv("DB_PASSWORD", "private@password:/?#")
    settings = DatabaseSettings(_env_file=None)
    assert settings.host == "db.internal" and settings.port == 3306
    assert settings.url.password == "private@password:/?#"
    assert settings.url.database == "agentcore"
    assert "private@password" not in repr(settings)
    assert "private@password" not in str(settings.url)
    assert settings.url.drivername == "mysql+pymysql"


def test_database_settings_reject_other_databases_and_invalid_ports():
    with pytest.raises(ValidationError):
        DatabaseSettings(_env_file=None, database="mysql", port=3306)
    with pytest.raises(ValidationError):
        DatabaseSettings(_env_file=None, port=70000)
