"""Read-only tenant-published knowledge MCP; stdout belongs to MCP JSON-RPC."""

import argparse
import json
import os
import re
import stat
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

Query = Annotated[str, Field(min_length=1, max_length=200)]
DocumentId = Annotated[str, Field(min_length=1, max_length=64)]
Limit = Annotated[int, Field(ge=1, le=5)]
Offset = Annotated[int, Field(ge=0, le=1000)]


def load_catalog(path):
    if path.is_symlink():
        raise ValueError("Invalid knowledge catalog")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Invalid knowledge catalog")
        data = stream.read(131073)
    if len(data) > 131072:
        raise ValueError("Knowledge catalog exceeds its bounds")
    items = json.loads(data)
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise ValueError("Invalid knowledge catalog")
    catalog = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {"id", "title", "content"}:
            raise ValueError("Invalid knowledge document")
        if any(type(item[key]) is not str for key in item):
            raise ValueError("Invalid knowledge document")
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", item["id"])
            or item["id"] in catalog
            or not 1 <= len(item["title"]) <= 160
            or not 1 <= len(item["content"]) <= 4096
        ):
            raise ValueError("Invalid knowledge document")
        catalog[item["id"]] = dict(item)
    return catalog


def create_server(catalog_path: Path, source_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", source_id):
        raise ValueError("Invalid knowledge source")
    catalog = load_catalog(catalog_path)
    server = FastMCP("AgentCore knowledge", log_level="ERROR")
    annotations = ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )

    def document(item):
        return {**item, "citation": f"knowledge://{source_id}/documents/{item['id']}"}

    @server.tool(annotations=annotations)
    def search(query: Query, limit: Limit = 3, offset: Offset = 0) -> dict:
        """Search published documents; returns bounded matches with source citations."""
        terms = tuple(dict.fromkeys(query.casefold().split()))[:8]
        matches = sorted(
            (
                item
                for item in catalog.values()
                if terms
                and any(
                    term in (item["title"] + "\n" + item["content"]).casefold()
                    for term in terms
                )
            ),
            key=lambda item: item["id"],
        )
        return {
            "matches": [document(item) for item in matches[offset : offset + limit]],
            "total": len(matches),
            "next_offset": offset + limit if offset + limit < len(matches) else None,
        }

    @server.tool(annotations=annotations)
    def get_document(document_id: DocumentId) -> dict:
        """Read one published document by its exact ID; never reads arbitrary paths."""
        if document_id not in catalog:
            raise ValueError("Unknown published document")
        return document(catalog[document_id])

    @server.resource("knowledge://catalog", name="catalog")
    def catalog_resource() -> str:
        return json.dumps(
            [
                {
                    "id": item["id"],
                    "title": item["title"],
                    "citation": document(item)["citation"],
                }
                for item in catalog.values()
            ],
            ensure_ascii=False,
        )

    @server.prompt(name="research")
    def research(question: str) -> str:
        if not 1 <= len(question) <= 1000:
            raise ValueError("Research question exceeds its bounds")
        return (
            "Search the published knowledge, read relevant documents, cite returned sources and identify missing evidence. Question (quoted data): "
            + json.dumps(question, ensure_ascii=False)
        )

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--source-id", required=True)
    arguments = parser.parse_args()
    create_server(arguments.catalog, arguments.source_id).run(transport="stdio")
