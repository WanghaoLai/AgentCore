"""Tenant MCP configuration, immutable run snapshots, native-client adaptation."""

import fcntl
import os
import re
import stat
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.runtime.storage import private_directory, storage_key

MAX_CONFIG_BYTES = 1048576
MAX_SKILL_BYTES = 16384
CapabilityName = Annotated[
    str, Field(min_length=1, max_length=512, pattern=r"^[^\x00-\x1f*]+$")
]
ServerId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class MCPConfigError(ValueError):
    def __init__(self, code="unavailable"):
        super().__init__("MCP configuration is unavailable")
        self.code = code


class MCPServerSpec(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        strict=True,
        extra="forbid",
        hide_input_in_errors=True,
    )
    name: str = Field(min_length=1, max_length=80)
    transport: Literal["knowledge", "https"]
    url: str | None = Field(default=None, max_length=2048)
    authorization_ref: str | None = Field(default=None, max_length=160, repr=False)
    tools: tuple[CapabilityName, ...] = Field(default=(), max_length=64)
    resources: tuple[CapabilityName, ...] = Field(default=(), max_length=64)
    prompts: tuple[CapabilityName, ...] = Field(default=(), max_length=64)
    timeout_s: int = Field(default=15, ge=1, le=60)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def display_name(cls, value):
        if not value.strip():
            raise ValueError("Invalid MCP display name")
        return value.strip()

    @field_validator("tools", "resources", "prompts", mode="before")
    @classmethod
    def immutable_names(cls, value):
        return tuple(value) if isinstance(value, list) else value

    @field_validator("tools", "resources", "prompts")
    @classmethod
    def unique_names(cls, value):
        return tuple(dict.fromkeys(value))

    @model_validator(mode="after")
    def transport_contract(self):
        if not (self.tools or self.resources or self.prompts):
            raise ValueError("At least one explicit capability is required")
        if self.transport == "knowledge":
            if self.url is not None or self.authorization_ref is not None:
                raise ValueError(
                    "Built-in knowledge does not accept a URL or credentials"
                )
        else:
            parsed = urlsplit(self.url or "")
            if (
                parsed.scheme != "https"
                or any(
                    c.isspace() or ord(c) < 32 or ord(c) == 127 for c in self.url or ""
                )
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "Use an HTTPS endpoint without credentials, query or fragment"
                )
            if parsed.port is not None and not 1 <= parsed.port <= 65535:
                raise ValueError("Invalid MCP endpoint port")
        return self


class MCPServer(MCPServerSpec):
    id: ServerId


SkillName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]


class SkillRelease(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    name: SkillName
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    enabled: bool = True


class CustomSkillContent(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", hide_input_in_errors=True
    )
    description: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=MAX_SKILL_BYTES)
    requires_knowledge_mcp: bool = False

    @field_validator("description")
    @classmethod
    def strip_description(cls, value):
        return value.strip()


class MCPDocument(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", hide_input_in_errors=True
    )
    revision: int = Field(default=0, ge=0)
    servers: tuple[MCPServer, ...] = Field(default=(), max_length=32)
    selections: dict[str, Annotated[tuple[ServerId, ...], Field(max_length=8)]] = Field(
        default_factory=dict, max_length=512
    )
    skills: tuple[SkillRelease, ...] = Field(default=(), max_length=16)
    custom_skills: dict[SkillName, CustomSkillContent] = Field(
        default_factory=dict, max_length=16
    )
    skill_selections: dict[
        str, Annotated[tuple[SkillName, ...], Field(max_length=16)]
    ] = Field(default_factory=dict, max_length=512)


@dataclass(frozen=True, slots=True)
class MCPSnapshot:
    tenant_id: str
    revision: int
    servers: tuple[MCPServer, ...]
    data_dir: Path = field(repr=False)

    @property
    def grants(self):
        return frozenset(
            (kind, server.id, name)
            for server in self.servers
            for kind, names in (
                ("tool", server.tools),
                ("resource", server.resources),
                ("prompt", server.prompts),
            )
            for name in names
        )

    def knowledge_catalog(self, server):
        catalog = MCPManager(self.data_dir).knowledge_path(self.tenant_id, server.id)
        for entry in (
            catalog.parent.parent.parent,
            catalog.parent.parent,
            catalog.parent,
            catalog,
        ):
            if entry.is_symlink():
                raise MCPConfigError()
        if catalog.exists():
            return catalog
        return (
            Path(__file__).resolve().parents[2]
            / "business_mcp"
            / "sample_knowledge.json"
        )

    def native_configs(self, *, pinned_catalogs=None):
        from nanobot.config.schema import MCPServerConfig

        configurations, secrets = {}, set()
        for server in self.servers:
            if server.transport == "knowledge":
                catalog = (
                    self.knowledge_catalog(server)
                    if pinned_catalogs is None
                    else pinned_catalogs[server.id]
                )
                configurations[server.id] = MCPServerConfig(
                    type="stdio",
                    command=sys.executable,
                    args=[
                        str(
                            Path(__file__).resolve().parents[2]
                            / "business_mcp"
                            / "knowledge_server.py"
                        ),
                        "--catalog",
                        str(catalog),
                        "--source-id",
                        server.id,
                    ],
                    tool_timeout=server.timeout_s,
                    enabled_tools=["*"],
                )
            else:
                headers = {}
                if server.authorization_ref:
                    token = os.environ.get(
                        server.authorization_ref.removeprefix("env:"), ""
                    )
                    if not token or len(token) > 4096 or "\n" in token or "\r" in token:
                        raise MCPConfigError()
                    headers["Authorization"] = "Bearer " + token
                    secrets.update((token, headers["Authorization"]))
                configurations[server.id] = MCPServerConfig(
                    type="streamableHttp",
                    url=server.url,
                    headers=headers,
                    tool_timeout=server.timeout_s,
                    enabled_tools=["*"],
                )
        return configurations, frozenset(secrets)


def server_view(server):
    return {
        "id": server.id,
        "name": server.name,
        "transport": server.transport,
        "enabled": server.enabled,
        "tools": list(server.tools),
        "resources": list(server.resources),
        "prompts": list(server.prompts),
        "has_authorization": bool(server.authorization_ref),
        "timeout_s": server.timeout_s,
    }


class MCPManager:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir

    def _path(self, tenant):
        return (
            self.data_dir.resolve()
            / "mcp"
            / "registry"
            / (storage_key([tenant]) + ".json")
        )

    def knowledge_path(self, tenant, server_id):
        return (
            self.data_dir.resolve()
            / "mcp"
            / "knowledge"
            / storage_key([tenant, server_id])
            / "documents.json"
        )

    def read(self, tenant):
        path = self._path(tenant)
        for entry in (path.parent.parent, path.parent, path):
            if entry.is_symlink():
                raise MCPConfigError()
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return MCPDocument()
        try:
            with os.fdopen(descriptor, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise MCPConfigError()
                data = stream.read(MAX_CONFIG_BYTES + 1)
            if len(data) > MAX_CONFIG_BYTES:
                raise MCPConfigError()
            document = MCPDocument.model_validate_json(data)
            if len({s.id for s in document.servers}) != len(document.servers):
                raise MCPConfigError()
            if len({s.name for s in document.skills}) != len(document.skills):
                raise MCPConfigError()
            for server in document.servers:
                self._validate_reference(tenant, server)
            return document
        except (ValueError, OSError):
            raise MCPConfigError() from None

    @contextmanager
    def _lock(self, tenant):
        directory = private_directory(self.data_dir, "mcp", "registry")
        path = directory / (storage_key([tenant]) + ".lock")
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise MCPConfigError()
                    time.sleep(0.01)
            yield
        finally:
            os.close(descriptor)

    def _change(self, tenant, revision, operation):
        with self._lock(tenant):
            current = self.read(tenant)
            if current.revision != revision:
                raise MCPConfigError("revision_conflict")
            changes, result = operation(current)
            updated = MCPDocument.model_validate(
                {**current.model_dump(), **changes, "revision": current.revision + 1}
            )
            data = updated.model_dump_json(
                exclude=None if updated.custom_skills else {"custom_skills"}
            ).encode()
            if len(data) > MAX_CONFIG_BYTES:
                raise MCPConfigError("limit")
            target = self._path(tenant)
            temporary = target.with_name("." + uuid4().hex + ".tmp")
            try:
                descriptor = os.open(
                    temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                )
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            return current.revision + 1, result

    def save(self, tenant, revision, spec, server_id=None):
        self._validate_reference(tenant, spec)

        def operation(current):
            if not server_id and len(current.servers) >= 32:
                raise MCPConfigError("limit")
            if server_id and server_id not in {s.id for s in current.servers}:
                raise MCPConfigError("unknown_server")
            server = MCPServer(**spec.model_dump(), id=server_id or uuid4().hex)
            return (
                {
                    "servers": tuple(s for s in current.servers if s.id != server.id)
                    + (server,)
                },
                server,
            )

        return self._change(tenant, revision, operation)

    @staticmethod
    def _validate_reference(tenant, spec):
        if spec.authorization_ref:
            prefix = "env:AGENTCORE_MCP_" + tenant.replace("-", "").upper() + "_"
            if not re.fullmatch(
                re.escape(prefix) + r"[A-Z0-9_]{1,32}_(TOKEN|KEY|SECRET)",
                spec.authorization_ref,
            ):
                raise MCPConfigError("invalid_reference")

    def delete(self, tenant, revision, server_id):
        def operation(current):
            if server_id not in {s.id for s in current.servers}:
                raise MCPConfigError("unknown_server")
            return (
                {
                    "servers": tuple(s for s in current.servers if s.id != server_id),
                    "selections": {
                        a: tuple(s for s in ids if s != server_id)
                        for a, ids in current.selections.items()
                    },
                },
                None,
            )

        return self._change(tenant, revision, operation)[0]

    def select(self, tenant, agent, revision, server_ids, *, skill_names=None):
        ids = tuple(dict.fromkeys(server_ids))
        if len(ids) > 8:
            raise MCPConfigError("limit")

        def operation(current):
            available = {s.id: s for s in current.servers if s.enabled}
            if any(s not in available for s in ids):
                raise MCPConfigError("unknown_server")
            if (
                sum(
                    len(available[s].tools)
                    + len(available[s].resources)
                    + len(available[s].prompts)
                    for s in ids
                )
                > 128
            ):
                raise MCPConfigError("limit")
            selections = dict(current.selections)
            if ids and agent not in selections and len(selections) >= 512:
                raise MCPConfigError("limit")
            if ids:
                selections[agent] = ids
            else:
                selections.pop(agent, None)
            changes = {"selections": selections}
            if skill_names is not None:
                names = tuple(dict.fromkeys(skill_names))
                if len(names) > 16:
                    raise MCPConfigError("limit")
                if any(
                    n not in {s.name for s in current.skills if s.enabled}
                    for n in names
                ):
                    raise MCPConfigError("unknown_skill")
                skills = dict(current.skill_selections)
                if names:
                    if agent not in skills and len(skills) >= 512:
                        raise MCPConfigError("limit")
                    skills[agent] = names
                else:
                    skills.pop(agent, None)
                changes["skill_selections"] = skills
            return changes, None

        return self._change(tenant, revision, operation)[0]

    def snapshot(self, tenant, agent, *, document=None):
        current = document if document is not None else self.read(tenant)
        available = {s.id: s for s in current.servers if s.enabled}
        ids = current.selections.get(agent, ())
        if any(s not in available for s in ids):
            raise MCPConfigError()
        snapshot = MCPSnapshot(
            tenant, current.revision, tuple(available[s] for s in ids), self.data_dir
        )
        if len(snapshot.grants) > 128:
            raise MCPConfigError()
        return snapshot
