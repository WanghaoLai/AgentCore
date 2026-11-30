"""Platform identity, configuration and conversation tables."""

from datetime import datetime
from decimal import Decimal
from typing import ClassVar
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.mysql import BIGINT, CHAR, DATETIME, DECIMAL, LONGTEXT, VARCHAR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.task_schema_v1 import (
    SESSION_MODE_CHECK,
    SESSION_MODES,
    SESSION_SCOPE,
    SESSION_SCOPE_KEY,
)

OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}
ID = CHAR(36, charset="ascii", collation="ascii_bin")
CODE = VARCHAR(32, charset="ascii", collation="ascii_bin")
UTC = DATETIME(fsp=6)


def args(*constraints):
    return (*constraints, OPTIONS.copy())


class Base(DeclarativeBase):
    # MySQL has no INSERT RETURNING; fetch defaults inside awaited flush.
    __mapper_args__: ClassVar[dict] = {"eager_defaults": True}


class Identity:
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=lambda: str(uuid4()))


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(
        UTC, server_default=text("CURRENT_TIMESTAMP(6)")
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTC,
        server_default=text("CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"),
    )


class User(Identity, Timestamps, Base):
    __tablename__ = "users"
    __table_args__ = args(
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_users_status"),
    )
    email: Mapped[str] = mapped_column(String(254))
    display_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str | None] = mapped_column(
        String(255), comment="Password hash only; never plaintext"
    )
    status: Mapped[str] = mapped_column(String(16), server_default=text("'active'"))
    last_login_at: Mapped[datetime | None] = mapped_column(UTC)


class Role(Timestamps, Base):
    __tablename__ = "roles"
    __table_args__ = args()
    code: Mapped[str] = mapped_column(CODE, primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(String(255))


class Tenant(Identity, Timestamps, Base):
    __tablename__ = "tenants"
    __table_args__ = args(
        UniqueConstraint("slug", name="uq_tenants_slug"),
        CheckConstraint("status IN ('active', 'suspended')", name="ck_tenants_status"),
    )
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'active'"))


class Membership(Timestamps, Base):
    __tablename__ = "memberships"
    __table_args__ = args(
        Index("ix_memberships_user_status", "user_id", "status"),
        Index("ix_memberships_role_code", "role_code"),
        CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_memberships_status"
        ),
    )
    tenant_id: Mapped[str] = mapped_column(
        ID,
        ForeignKey("tenants.id", name="fk_memberships_tenant", ondelete="RESTRICT"),
        primary_key=True,
    )
    user_id: Mapped[str] = mapped_column(
        ID,
        ForeignKey("users.id", name="fk_memberships_user", ondelete="RESTRICT"),
        primary_key=True,
    )
    role_code: Mapped[str] = mapped_column(
        CODE, ForeignKey("roles.code", name="fk_memberships_role", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(String(16), server_default=text("'active'"))


class ModelCredential(Identity, Timestamps, Base):
    __tablename__ = "model_credentials"
    __table_args__ = args(
        UniqueConstraint(
            "tenant_id", "owner_user_id", "id", name="uq_credentials_owner_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_credentials_membership",
            ondelete="RESTRICT",
        ),
    )
    tenant_id: Mapped[str] = mapped_column(ID)
    owner_user_id: Mapped[str] = mapped_column(ID)
    ciphertext: Mapped[str] = mapped_column(Text)
    key_version: Mapped[str] = mapped_column(String(16), server_default=text("'v1'"))
    key_hint: Mapped[str] = mapped_column(String(16))


class ModelConfig(Identity, Timestamps, Base):
    __tablename__ = "model_configs"
    __table_args__ = args(
        UniqueConstraint("tenant_id", "id", name="uq_model_configs_tenant_id"),
        UniqueConstraint("tenant_id", "name", name="uq_model_configs_tenant_name"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_models_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_user_id", "credential_id"],
            [
                "model_credentials.tenant_id",
                "model_credentials.owner_user_id",
                "model_credentials.id",
            ],
            name="fk_models_credential",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "credential_id IS NULL OR (owner_user_id IS NOT NULL AND credential_ref IS NULL)",
            name="ck_models_credential_owner",
        ),
        CheckConstraint(
            "temperature IS NULL OR temperature BETWEEN 0 AND 2",
            name="ck_model_configs_temperature",
        ),
        CheckConstraint(
            "top_p IS NULL OR top_p BETWEEN 0 AND 1", name="ck_model_configs_top_p"
        ),
        CheckConstraint(
            "max_tokens IS NULL OR max_tokens > 0", name="ck_model_configs_max_tokens"
        ),
        CheckConstraint("is_enabled IN (0, 1)", name="ck_model_configs_enabled"),
        CheckConstraint(
            "credential_ref IS NULL OR credential_ref LIKE 'env:%' OR credential_ref LIKE 'secret:%'",
            name="ck_model_configs_credential_ref",
        ),
    )
    tenant_id: Mapped[str] = mapped_column(
        ID,
        ForeignKey("tenants.id", name="fk_model_configs_tenant", ondelete="RESTRICT"),
    )
    name: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(64))
    owner_user_id: Mapped[str | None] = mapped_column(ID)
    credential_id: Mapped[str | None] = mapped_column(ID)
    model: Mapped[str] = mapped_column(String(255))
    base_url: Mapped[str | None] = mapped_column(String(2048))
    credential_ref: Mapped[str | None] = mapped_column(
        String(255), comment="env:NAME or secret:reference; no credential value"
    )
    temperature: Mapped[Decimal | None] = mapped_column(DECIMAL(4, 3))
    top_p: Mapped[Decimal | None] = mapped_column(DECIMAL(4, 3))
    max_tokens: Mapped[int | None] = mapped_column(BIGINT(unsigned=True))
    is_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("1"))


class Agent(Identity, Timestamps, Base):
    __tablename__ = "agents"
    __table_args__ = args(
        UniqueConstraint("tenant_id", "id", name="uq_agents_tenant_id"),
        UniqueConstraint("tenant_id", "name", name="uq_agents_tenant_name"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_agents_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "model_config_id"],
            ["model_configs.tenant_id", "model_configs.id"],
            name="fk_agents_model_config",
            ondelete="RESTRICT",
        ),
        Index("ix_agents_tenant_model", "tenant_id", "model_config_id"),
        CheckConstraint("is_enabled IN (0, 1)", name="ck_agents_enabled"),
    )
    tenant_id: Mapped[str] = mapped_column(
        ID, ForeignKey("tenants.id", name="fk_agents_tenant", ondelete="RESTRICT")
    )
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(64), server_default=text("'通用助手'"))
    icon: Mapped[str] = mapped_column(String(16), server_default=text("'general'"))
    runtime: Mapped[str] = mapped_column(String(32), server_default=text("'nanobot'"))
    owner_user_id: Mapped[str | None] = mapped_column(ID)
    model_config_id: Mapped[str | None] = mapped_column(ID)
    system_prompt: Mapped[str | None] = mapped_column(
        Text, comment="Internal configuration; never expose as a chat message"
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("1"))


class ChatSession(Identity, Timestamps, Base):
    __tablename__ = "sessions"
    __table_args__ = args(
        UniqueConstraint("tenant_id", "id", name="uq_sessions_tenant_id"),
        UniqueConstraint(*SESSION_SCOPE, name=SESSION_SCOPE_KEY),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_sessions_membership",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "agent_id"],
            ["agents.tenant_id", "agents.id"],
            name="fk_sessions_agent",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_sessions_owner_recent",
            "tenant_id",
            "user_id",
            "status",
            "last_message_at",
            "id",
        ),
        Index("ix_sessions_tenant_agent", "tenant_id", "agent_id"),
        CheckConstraint("status IN ('active', 'archived')", name="ck_sessions_status"),
        CheckConstraint(SESSION_MODES, name=SESSION_MODE_CHECK),
        CheckConstraint("next_message_sequence > 0", name="ck_sessions_next_sequence"),
    )
    tenant_id: Mapped[str] = mapped_column(ID)
    user_id: Mapped[str] = mapped_column(ID)
    agent_id: Mapped[str] = mapped_column(ID)
    title: Mapped[str] = mapped_column(String(255), server_default=text("'新会话'"))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'active'"))
    execution_mode: Mapped[str] = mapped_column(
        VARCHAR(16, charset="ascii", collation="ascii_bin"), server_default="chat"
    )
    starred: Mapped[bool] = mapped_column(Boolean, server_default=text("0"))
    next_message_sequence: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), server_default=text("1")
    )
    last_message_at: Mapped[datetime | None] = mapped_column(UTC)


class Message(Identity, Timestamps, Base):
    __tablename__ = "messages"
    __table_args__ = args(
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["sessions.tenant_id", "sessions.id"],
            name="fk_messages_session",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "session_id", "sequence", name="uq_messages_session_sequence"
        ),
        UniqueConstraint(
            "tenant_id", "session_id", "run_id", "role", name="uq_messages_run_role"
        ),
        CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        CheckConstraint(
            "status IN ('streaming', 'completed', 'failed', 'cancelled')",
            name="ck_messages_status",
        ),
        CheckConstraint(
            "role = 'assistant' OR status = 'completed'", name="ck_messages_user_status"
        ),
        CheckConstraint("sequence > 0", name="ck_messages_sequence"),
        CheckConstraint(
            "total_tokens IS NULL OR total_tokens >= COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)",
            name="ck_messages_token_total",
        ),
        CheckConstraint(
            "error_code IS NULL OR (status IN ('failed', 'cancelled') AND error_code IN ('agent_execution_failed', 'client_disconnected', 'server_shutdown', 'command_not_available', 'budget_exceeded', 'deadline_exceeded', 'usage_unavailable', 'queue_timeout', 'cleanup_timeout', 'worker_unavailable', 'loop_detected'))",
            name="ck_messages_error_code",
        ),
        CheckConstraint(
            "(status = 'streaming' AND finished_at IS NULL) OR (status <> 'streaming' AND finished_at IS NOT NULL)",
            name="ck_messages_finished_at",
        ),
    )
    tenant_id: Mapped[str] = mapped_column(ID)
    session_id: Mapped[str] = mapped_column(ID)
    run_id: Mapped[str] = mapped_column(ID)
    sequence: Mapped[int] = mapped_column(BIGINT(unsigned=True))
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(
        LONGTEXT,
        server_default=text("('')"),
        comment="Sanitized user-visible text only; no reasoning or tool payloads",
    )
    status: Mapped[str] = mapped_column(String(16), server_default=text("'completed'"))
    input_tokens: Mapped[int | None] = mapped_column(BIGINT(unsigned=True))
    output_tokens: Mapped[int | None] = mapped_column(BIGINT(unsigned=True))
    total_tokens: Mapped[int | None] = mapped_column(BIGINT(unsigned=True))
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))
    finished_at: Mapped[datetime | None] = mapped_column(UTC)
