from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", PROJECT_ROOT / "backend/.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    host: str = Field(
        default="localhost", validation_alias=AliasChoices("DB_HOST", "MYSQL_HOST")
    )
    port: int = Field(
        default=3306,
        ge=1,
        le=65535,
        validation_alias=AliasChoices("DB_PORT", "MYSQL_PORT"),
    )
    enabled: bool = Field(default=True, validation_alias="DB_ENABLED")
    user: str | None = Field(
        default=None,
        min_length=1,
        validation_alias=AliasChoices("DB_USER", "MYSQL_USER"),
    )
    password: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("DB_PASSWORD", "MYSQL_PASSWORD"),
    )
    database: Literal["agentcore"] = Field(
        default="agentcore",
        validation_alias=AliasChoices("DB_DATABASE", "MYSQL_DATABASE"),
    )
    unix_socket: str = Field(
        default="", validation_alias=AliasChoices("DB_UNIX_SOCKET", "MYSQL_UNIX_SOCKET")
    )

    @property
    def url(self) -> URL:
        return URL.create(
            "mysql+pymysql",
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.database,
            query={
                "charset": "utf8mb4",
                **({"unix_socket": self.unix_socket} if self.unix_socket else {}),
            },
        )
