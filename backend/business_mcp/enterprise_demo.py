"""Install the synthetic enterprise catalog for a chosen local tenant and Agent."""

import argparse
import os
from pathlib import Path
from uuid import UUID, uuid4

from app.harness.managers import MCPConfigError, MCPManager, MCPServerSpec
from app.runtime.storage import private_directory, storage_key
from app.settings import Settings, load_project_environment
from business_mcp.knowledge_server import load_catalog

CATALOG = Path(__file__).with_name("enterprise_research_knowledge.json")
SPEC = MCPServerSpec(
    name="enterprise-research-demo",
    transport="knowledge",
    tools=("search", "get_document"),
)


def install_demo(data_dir: Path, tenant: UUID, agent: UUID) -> str:
    """Run as a local operator. Preserve existing catalogs and Agent selections."""
    load_catalog(CATALOG)
    sample = CATALOG.read_bytes()
    tenant_id, agent_id = str(tenant), str(agent)
    manager = MCPManager(data_dir)
    document = manager.read(tenant_id)
    revision = document.revision
    matches = [server for server in document.servers if server.name == SPEC.name]
    if matches:
        if (
            len(matches) != 1
            or matches[0].model_dump(exclude={"id"}) != SPEC.model_dump()
        ):
            raise MCPConfigError("demo_conflict")
        [server] = matches
    else:
        revision, server = manager.save(tenant_id, revision, SPEC)

    root = private_directory(
        data_dir, "mcp", "knowledge", storage_key([tenant_id, server.id])
    )
    destination = manager.knowledge_path(tenant_id, server.id)
    temporary = root / f".{uuid4().hex}.tmp"
    descriptor = os.open(
        temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(sample)
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if load_catalog(destination) != load_catalog(CATALOG):
                raise MCPConfigError("demo_conflict") from None
    finally:
        temporary.unlink(missing_ok=True)

    selected = document.selections.get(agent_id, ())
    if server.id not in selected:
        manager.select(tenant_id, agent_id, revision, (*selected, server.id))
    return server.id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", type=UUID, required=True)
    parser.add_argument("--agent", type=UUID, required=True)
    arguments = parser.parse_args()
    load_project_environment()
    try:
        source = install_demo(Settings().data_dir, arguments.tenant, arguments.agent)
    except (OSError, ValueError):
        parser.exit(
            1,
            "Enterprise demo installation failed. Check the local catalog and MCP configuration.\n",
        )
    print(f"Enterprise demo knowledge source: {source}")
