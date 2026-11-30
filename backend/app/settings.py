import os
import secrets
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.harness import HarnessConfig

ROOT = Path(__file__).resolve().parents[2]


def load_project_environment():
    load_dotenv(ROOT / ".env", override=False)
    load_dotenv(ROOT / "backend/.env", override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ROOT / ".env", ROOT / "backend/.env"),
        extra="ignore",
        hide_input_in_errors=True,
    )
    auth_secret: SecretStr = SecretStr("")
    credential_encryption_key: SecretStr = SecretStr("")
    auth_token_minutes: int = Field(default=60, ge=1, le=1440)
    data_dir: Path = ROOT / ".local"
    observability_enabled: bool = False
    langfuse_public_key: str = ""
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_base_url: str = "http://localhost:3000"
    durable_tasks_enabled: bool = False
    task_workflows_enabled: bool = False
    task_workflow_max_tokens: int = Field(default=32768, ge=1, le=100_000_000)
    task_submissions_paused: bool = False
    task_redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    task_queue_name: str = Field(
        default="agentcore:tasks:v1", pattern=r"^[a-zA-Z0-9:_-]{1,80}$"
    )
    task_queue_timeout_s: int = Field(default=300, ge=1, le=86400)
    task_run_timeout_s: int = Field(default=180, ge=1, le=3600)
    task_storage_retention_days: int = Field(default=30, ge=1, le=3650)
    task_max_runs: int = Field(default=2, ge=1, le=5)
    task_redelivery_s: int = Field(default=30, ge=1, le=600)
    task_heartbeat_s: float = Field(default=5, ge=0.05, le=60)
    task_lease_s: float = Field(default=45, ge=0.2, le=300)
    harness: HarnessConfig = Field(default_factory=HarnessConfig)

    @model_validator(mode="after")
    def validate_task_lease(self):
        if self.task_lease_s <= 2 * self.task_heartbeat_s:
            raise ValueError("Task lease must exceed two heartbeat intervals")
        return self

    def signing_key(self) -> str:
        supplied = self.auth_secret.get_secret_value()
        if supplied:
            if len(supplied.encode()) < 32:
                raise RuntimeError("AUTH_SECRET must contain at least 32 bytes")
            return supplied
        # Local-only persistent signing key, never a shared hard-coded default.
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = self.data_dir / "jwt.key"
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "w") as handle:
                handle.write(secrets.token_urlsafe(48))
        key = path.read_text().strip()
        if len(key.encode()) < 32:
            raise RuntimeError("Invalid local signing key")
        return key
