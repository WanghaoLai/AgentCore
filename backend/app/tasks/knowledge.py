"""Immutable snapshots of the audited, bundled read-only MCP tools."""

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from app.harness.managers import MCPConfigError, MCPManager, MCPSnapshot

TOOL_NAMES = frozenset({"search", "get_document"})
# Bump when the allowed code or its execution contract changes.
CONTRACT_VERSION = b"agentcore-bundled-knowledge-v1"


@dataclass(frozen=True, slots=True)
class TaskKnowledge:
    snapshot: MCPSnapshot
    agent_id: str
    catalogs: tuple[tuple[str, bytes], ...] = field(repr=False)
    capabilities: Mapping[tuple[str, str, str], tuple[str, str]]

    @classmethod
    def load(cls, data_dir, tenant_id, agent_id):
        from business_mcp import knowledge_server

        current = MCPManager(data_dir).snapshot(tenant_id, agent_id)
        source_digest = hashlib.sha256(
            Path(knowledge_server.__file__).read_bytes()
        ).digest()
        servers, catalogs, capabilities = [], [], {}
        for server in current.servers:
            names = tuple(sorted(TOOL_NAMES.intersection(server.tools)))
            if server.transport != "knowledge" or not names:
                continue
            try:
                catalog = knowledge_server.load_catalog(
                    current.knowledge_catalog(server)
                )
                content = json.dumps(
                    list(catalog.values()), separators=(",", ":"), ensure_ascii=False
                ).encode()
            except (OSError, ValueError):
                raise MCPConfigError() from None
            revision = hashlib.sha256(
                CONTRACT_VERSION
                + source_digest
                + b"\0"
                + str(server.timeout_s).encode()
                + b"\0"
                + content
            ).hexdigest()
            catalogs.append((server.id, content))
            servers.append(
                server.model_copy(
                    update={"tools": names, "resources": (), "prompts": ()}
                )
            )
            for name in names:
                capabilities[("tool", server.id, name)] = (
                    f"knowledge:{server.id}:{name}",
                    revision,
                )
        return cls(
            MCPSnapshot(tenant_id, current.revision, tuple(servers), data_dir),
            agent_id,
            tuple(catalogs),
            MappingProxyType(capabilities),
        )

    def materialize(self, root):
        paths = {}
        for server_id, content in self.catalogs:
            path = root / f"knowledge-{server_id}.json"
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as file:
                file.write(content)
            paths[server_id] = path
        return paths
