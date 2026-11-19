import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class Input(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True
    )


class LoginInput(Input):
    model_config = ConfigDict(
        extra="forbid", hide_input_in_errors=True, str_strip_whitespace=False
    )
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024, repr=False)

    @field_validator("email")
    @classmethod
    def email_address(cls, value):
        value = value.strip()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Invalid email")
        return value.strip().lower()

    @field_validator("password", mode="before")
    @classmethod
    def preserve_password(cls, value):
        return value


class ProfileInput(Input):
    display_name: str = Field(min_length=1, max_length=100)


class PasswordInput(Input):
    model_config = ConfigDict(
        extra="forbid", hide_input_in_errors=True, str_strip_whitespace=False
    )
    current_password: str = Field(min_length=1, max_length=1024, repr=False)
    new_password: str = Field(min_length=12, max_length=128, repr=False)


class UserInput(LoginInput):
    password: str = Field(min_length=12, max_length=128, repr=False)
    display_name: str = Field(min_length=1, max_length=100)
    role_code: Literal["admin", "member", "viewer"] = "member"


class MembershipUpdate(Input):
    role_code: Literal["admin", "member", "viewer"] | None = None
    status: Literal["active", "inactive"] | None = None


class ModelInput(Input):
    name: str = Field(min_length=1, max_length=100)
    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=255)
    base_url: str | None = Field(default=None, max_length=2048)
    credential_ref: str | None = Field(
        default=None, pattern=r"^env:[A-Za-z_][A-Za-z0-9_]*$", max_length=255
    )
    api_key: SecretStr | None = Field(default=None, max_length=4096, repr=False)
    clear_api_key: bool = False
    temperature: float | None = Field(default=0.7, ge=0, le=2)
    max_tokens: int | None = Field(default=8192, ge=1, le=1000000)
    is_enabled: bool = True

    @field_validator("api_key", mode="before")
    @classmethod
    def private_key(cls, value):
        if value is None:
            return None
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if not isinstance(raw, str) or any(c in raw for c in ("\r", "\n", "${")):
            raise ValueError("Invalid API key")
        return raw.strip() or None

    @field_validator("provider")
    @classmethod
    def provider_name(cls, value):
        aliases = {
            "openai": "openai",
            "anthropic": "anthropic",
            "deepseek": "deepseek",
            "qwen": "dashscope",
            "dashscope": "dashscope",
            "openai compatible": "custom",
            "custom": "custom",
            "openrouter": "openrouter",
            "ollama": "ollama",
        }
        if value.lower() not in aliases:
            raise ValueError("Unsupported provider in Phase 1")
        return aliases[value.lower()]

    @field_validator("base_url")
    @classmethod
    def safe_url(cls, value):
        from urllib.parse import urlsplit

        if value:
            parts = urlsplit(value)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.username
                or parts.password
                or parts.query
                or parts.fragment
            ):
                raise ValueError(
                    "Use an HTTP(S) base URL without credentials, query or fragment"
                )
        return value or None


class ModelProbe(ModelInput):
    # Discovery needs a connection, but doesn't need a selected model/name yet.
    name: str = "probe"
    model: str = ""
    config_id: UUID | None = None


class AgentInput(Input):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=4000)
    category: str = Field(default="通用助手", min_length=1, max_length=64)
    icon: Literal["general", "code", "write", "data"] = "general"
    model_config_id: UUID | None = None
    system_prompt: str = Field(default="", max_length=20000)
    is_enabled: bool = True


class SessionInput(Input):
    agent_id: UUID


class SessionUpdate(Input):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    status: Literal["active", "archived"] | None = None
    starred: bool | None = None


class ChatRequest(Input):
    message: str = Field(min_length=1, max_length=20000)
    session_id: UUID | None = None
    agent_id: UUID | None = None
