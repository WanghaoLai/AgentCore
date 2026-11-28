"""Private native runtime locations; never infer ownership of legacy files."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

HISTORY_MESSAGES = 64
HISTORY_MESSAGE_CHARS = 4096
HISTORY_CHARS = 32768


def storage_key(parts):
    if any(type(part) is not str or not part or len(part) > 128 for part in parts):
        raise ValueError("Runtime storage identity is unavailable")
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()


def private_directory(root: Path, *parts: str) -> Path:
    path = root.resolve()
    path.mkdir(parents=True, exist_ok=True)
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("Runtime storage must not use symbolic links")
        path.mkdir(mode=0o700, exist_ok=True)
        if not path.is_dir():
            raise ValueError("Runtime storage is not a directory")
    return path


@dataclass(frozen=True, slots=True)
class RuntimeLocation:
    workspace: Path
    source: Path


def runtime_location(data_dir: Path, request) -> RuntimeLocation:
    config = request.config
    if config is None:
        raise ValueError("Agent configuration is required")
    owner = (
        ["user", request.user_id]
        if request.user_id
        else ["anonymous", request.session_id]
    )
    namespace = storage_key([config.tenant_id, config.agent_id, *owner])
    if request.task_id is None:
        instance = private_directory(data_dir, "runtimes", "private-v1", namespace)
    else:
        if request.user_id is None:
            raise ValueError("Durable execution requires a resolved owner")
        run_namespace = storage_key([namespace, request.task_id, request.run_id])
        instance = private_directory(data_dir, "runtimes", "durable-v1", run_namespace)
    workspace = private_directory(instance, "workspace")
    private_directory(instance, "sessions")
    # Existing operator-managed entries may not redirect native reads/writes to
    # another namespace. This is not an OS sandbox for hostile local processes.
    for name in (
        "SOUL.md",
        "AGENTS.md",
        "USER.md",
        "memory",
        "memory/MEMORY.md",
        "memory/history.jsonl",
        "skills",
        ".nanobot",
        ".nanobot/tool-results",
    ):
        if (workspace / name).is_symlink():
            raise ValueError("Runtime content must not use symbolic links")
    return RuntimeLocation(workspace, instance / "config.json")


async def restore_visible_history(bot, request):
    """Seed a fresh private store from authenticated API-visible messages only."""
    if not request.visible_history:
        return
    from nanobot.sdk.types import SessionSnapshot

    key = f"agentcore:{request.session_id}"
    existing = await bot.sessions.get(key)
    if existing is not None and (
        existing.messages or existing.metadata.get("agentcore_history_seeded")
    ):
        return
    if len(request.visible_history) > HISTORY_MESSAGES:
        raise ValueError("History continuation exceeds its bounds")
    messages, size = [], 0
    for message in request.visible_history:
        if (
            message.role not in {"user", "assistant"}
            or type(message.content) is not str
        ):
            raise ValueError("Invalid public history continuation")
        size += len(message.content)
        if size > HISTORY_CHARS or len(message.content) > HISTORY_MESSAGE_CHARS:
            raise ValueError("History continuation exceeds its bounds")
        messages.append({"role": message.role, "content": message.content})
    await bot.sessions.restore(
        SessionSnapshot(
            key,
            messages,
            metadata={"agentcore_history_seeded": True},
        )
    )
