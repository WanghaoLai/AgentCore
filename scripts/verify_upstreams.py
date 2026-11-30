"""Hash the tracked vendored snapshots without modifying the reference projects."""

import argparse
import hashlib
import json
import subprocess
from inspect import signature
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs/upstream-versions.json"
PROJECTS = ("nanobot", "learn-claude-code", "deer-flow")


def snapshots():
    result = {}
    for project in PROJECTS:
        prefix = f"references/{project}"
        names = (
            subprocess.check_output(["git", "ls-files", "-z", "--", prefix], cwd=ROOT)
            .decode()
            .split("\0")
        )
        digest = hashlib.sha256()
        count = 0
        for name in sorted(filter(None, names)):
            path = ROOT / name
            digest.update(name.encode() + b"\0" + path.read_bytes() + b"\0")
            count += 1
        result[project] = {
            "tracked_files": count,
            "sha256": digest.hexdigest(),
            "license": "MIT",
        }
    return result


def check_sdk_install():
    import nanobot
    from nanobot.agent.loop import AgentLoop
    from nanobot.agent.tools.mcp import MCPToolWrapper
    from nanobot.agent.tools.registry import ToolRegistry
    from nanobot.providers.base import LLMProvider

    checkout = ROOT / "references/nanobot"
    with (checkout / "pyproject.toml").open("rb") as stream:
        version = tomllib.load(stream)["project"]["version"]
    if (
        Path(nanobot.__file__).resolve() != checkout / "nanobot/__init__.py"
        or nanobot.__version__ != version
    ):
        raise SystemExit("Install the pinned nanobot checkout from references/nanobot")
    if not (
        {"execution_interceptor", "registration_filter"}
        <= signature(ToolRegistry).parameters.keys()
        and {"subagent_registry_factory", "subagent_before_spawn"}
        <= signature(AgentLoop).parameters.keys()
        and callable(getattr(ToolRegistry, "execute_prepared", None))
        and callable(getattr(LLMProvider, "set_llm_call_interceptor", None))
        and isinstance(getattr(MCPToolWrapper, "mcp_identity", None), property)
    ):
        raise SystemExit("Pinned nanobot admission interfaces are unavailable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check-install", action="store_true")
    args = parser.parse_args()
    if args.check_install:
        check_sdk_install()
    current = snapshots()
    if args.write:
        MANIFEST.write_text(json.dumps(current, indent=2) + "\n")
    elif current != json.loads(MANIFEST.read_text()):
        raise SystemExit("Vendored source differs from recorded snapshot")
    print("All three vendored source snapshots verified")


if __name__ == "__main__":
    main()
