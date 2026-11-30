"""The tracked environment template is usable without copying local secrets."""

from collections import Counter
from io import StringIO
from pathlib import Path

import pytest
from app.db.settings import DatabaseSettings
from app.harness import HarnessConfig
from app.settings import Settings
from dotenv import dotenv_values
from dotenv.parser import parse_stream
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]


def test_environment_example_parses_real_settings_with_safe_defaults(monkeypatch):
    path = ROOT / ".env.example"
    bindings = list(parse_stream(StringIO(path.read_text())))
    assert not any(binding.error for binding in bindings)
    counts = Counter(binding.key for binding in bindings if binding.key)
    assert all(count == 1 for count in counts.values())
    values = dotenv_values(path, interpolate=False)
    # Keep inherited shell credentials/configuration out of template validation.
    for name in (
        *values,
        *(name.upper() for name in Settings.model_fields),
        "MYSQL_HOST",
        "MYSQL_PORT",
        "MYSQL_USER",
        "MYSQL_PASSWORD",
        "MYSQL_DATABASE",
        "MYSQL_UNIX_SOCKET",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=path)
    database = DatabaseSettings(_env_file=path)
    assert settings.harness == HarnessConfig()
    assert not settings.observability_enabled
    assert not settings.durable_tasks_enabled
    assert not settings.task_workflows_enabled
    assert settings.task_workflow_max_tokens == 32768
    assert settings.task_redis_url.get_secret_value() == "redis://127.0.0.1:6379/0"
    assert settings.task_redelivery_s < settings.task_queue_timeout_s
    assert settings.task_heartbeat_s == 5
    assert settings.task_lease_s == 45
    assert settings.auth_token_minutes == 60
    assert database.enabled and database.database == "agentcore"
    assert database.port == 3306 and database.unix_socket == ""
    assert values["LANGFUSE_TRACING_ENVIRONMENT"] == "development"


def test_environment_example_does_not_contain_local_credentials():
    values = dotenv_values(ROOT / ".env.example", interpolate=False)
    for name in (
        "DB_PASSWORD",
        "AUTH_SECRET",
        "OPENAI_API_KEY",
        "CREDENTIAL_ENCRYPTION_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
    ):
        assert values[name] == "", f"Keep {name} empty in the tracked template"


def test_lease_requires_enough_time_to_confirm_the_next_heartbeat():
    with pytest.raises(ValidationError, match="lease must exceed two heartbeat"):
        Settings(_env_file=None, task_heartbeat_s=5, task_lease_s=10)
