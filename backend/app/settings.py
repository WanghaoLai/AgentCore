import os
import secrets
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.harness import HarnessConfig

ROOT = Path(__file__).resolve().parents[2]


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
    harness: HarnessConfig = Field(default_factory=HarnessConfig)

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
