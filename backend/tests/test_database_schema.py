import hashlib
import os
import subprocess
import sys

import pytest
from app.db.migrate import (
    ALL_TABLES,
    SQL_PATH,
    VERSION,
    render_schema_sql,
    schema_checksum,
)
from app.db.schema import Agent, Base, ChatSession, Message, ModelConfig
from app.db.settings import DatabaseSettings
from pydantic import ValidationError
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
    }
    assert len(ALL_TABLES) == 9
    assert VERSION == "0001_initial"
    assert len(schema_checksum()) == hashlib.sha256().digest_size * 2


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
        assert all(key.ondelete == "RESTRICT" for key in table.foreign_key_constraints)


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
