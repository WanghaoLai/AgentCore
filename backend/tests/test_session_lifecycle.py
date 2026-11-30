"""Offline SDK cleanup and cross-process recovery on the pinned session store."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from app.runtime import lifecycle_storage as storage
from app.services import session_lifecycle
from nanobot.session.manager import SessionManager

PRIVATE = "SESSION-DELETION-UNIQUE-TARGET"


def make_storage(root, tenant, agent, owner, session):
    scope = storage.ChatStorage(root, tenant, agent, owner, session)
    instance = root.joinpath(*scope.parts)
    manager = SessionManager(
        instance / "workspace", sessions_root=instance / "sessions"
    )
    return scope, instance, manager


def persist(manager, key, content):
    session = manager.get_or_create(key)
    session.add_message("user", content)
    manager.save(session)


@pytest.fixture
def native(tmp_path):
    scope, instance, manager = make_storage(
        tmp_path, "tenant", "agent", "owner", str(uuid4())
    )
    key = "agentcore:" + scope.session_id
    persist(manager, key, PRIVATE)
    persist(manager, "agentcore:other", "session that must survive")
    return scope, instance, manager, key


def test_delete_exact_native_session_and_keep_shared_files(native):
    scope, instance, manager, key = native
    workspace = instance / "workspace"
    shared = [
        workspace / name
        for name in (
            "memory/MEMORY.md",
            "skills/shared/SKILL.md",
            ".nanobot/tool-results/shared.txt",
        )
    ]
    for path in shared:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("shared evidence")
    with scope.workspace_lock():
        storage.erase_chat_history(scope)
        storage.erase_chat_history(scope)
    assert manager.get_existing(key) is None
    assert (
        manager.get_existing("agentcore:other").messages[0]["content"]
        == "session that must survive"
    )
    assert all(path.read_text() == "shared evidence" for path in shared)
    assert (
        PRIVATE.encode() not in (manager.sessions_dir / "sessions.sqlite3").read_bytes()
    )


@pytest.mark.parametrize("entry", ["database", "sidecar", "namespace", "hardlink"])
def test_storage_rejects_links_without_mutating_the_target(native, tmp_path, entry):
    scope, _, manager, _key = native
    outside = tmp_path / "outside"
    outside.mkdir()
    untouched = outside / "sessions.sqlite3"
    untouched.write_bytes(b"outside sentinel")
    if entry == "namespace":
        manager.sessions_dir.rename(manager.sessions_dir.with_suffix(".original"))
        manager.sessions_dir.symlink_to(outside, target_is_directory=True)
    elif entry == "sidecar":
        (manager.sessions_dir / "sessions.sqlite3-wal").symlink_to(untouched)
    else:
        target = manager.sessions_dir / "sessions.sqlite3"
        target.unlink()
        if entry == "hardlink":
            os.link(untouched, target)
        else:
            target.symlink_to(untouched)
    with scope.workspace_lock(), pytest.raises((storage.StorageUnsafe, OSError)):
        storage.erase_chat_history(scope)
    assert untouched.read_bytes() == b"outside sentinel"
    assert {p.name for p in outside.iterdir()} == {"sessions.sqlite3"}


def test_replacing_a_namespace_during_cleanup_never_touches_replacement(
    native, tmp_path, monkeypatch
):
    scope, _, manager, _key = native
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "sessions.sqlite3"
    target.write_text("outside sentinel")
    original = storage._clean_copy

    def substitute(*args):
        original(*args)
        manager.sessions_dir.rename(manager.sessions_dir.with_suffix(".original"))
        manager.sessions_dir.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(storage, "_clean_copy", substitute)
    with scope.workspace_lock(), pytest.raises(storage.StorageUnsafe):
        storage.erase_chat_history(scope)
    assert target.read_text() == "outside sentinel"


def test_process_exit_after_first_rename_is_compensated(native):
    scope, instance, manager, key = native
    script = """
import os, sys
from app.runtime import lifecycle_storage as s
scope = s.ChatStorage(sys.argv[1], "tenant", "agent", "owner", sys.argv[2])
publish = s._publish
def terminate_after_move(fd, namespace, prepared, backup, workspace):
    if s._entry_exists(fd, backup):
        os._exit(33)
    publish(fd, namespace, prepared, backup, workspace)
s._publish = terminate_after_move
with scope.workspace_lock():
    s.erase_chat_history(scope)
"""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", script, str(scope.root), scope.session_id],
        env={**os.environ, "PYTHONPATH": str(root)},
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 33, result.stderr.decode()
    with scope.workspace_lock():
        with pytest.raises(storage.StorageBusy):
            scope.check_runtime_admission()
        storage.erase_chat_history(scope)
        scope.check_runtime_admission()
    assert manager.get_existing(key) is None
    assert manager.get_existing("agentcore:other") is not None
    assert not any(
        p.name.startswith(scope.stage) for p in (instance / "sessions").iterdir()
    )


def test_committed_wal_from_a_killed_runtime_is_kept_for_other_sessions(native):
    scope, instance, manager, key = native
    script = """
import os, sqlite3, sys
from pathlib import Path
from nanobot.session.manager import SessionManager
instance = Path(sys.argv[1])
manager = SessionManager(instance / 'workspace', sessions_root=instance / 'sessions')
keep_open = sqlite3.connect(manager.sessions_dir / 'sessions.sqlite3')
keep_open.execute('SELECT 1 FROM sessions').fetchone()
other = manager.get_or_create('agentcore:other')
other.add_message('user', 'committed in WAL')
manager.save(other)
os._exit(34)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(instance)],
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 34, result.stderr.decode()
    assert (manager.sessions_dir / "sessions.sqlite3-wal").stat().st_size > 0
    with scope.workspace_lock():
        storage.erase_chat_history(scope)
    assert manager.get_existing(key) is None
    assert (
        manager.get_existing("agentcore:other").messages[-1]["content"]
        == "committed in WAL"
    )


@pytest.mark.asyncio
async def test_http_cancellation_cannot_release_the_cleaners_workspace_lock(
    native, monkeypatch
):
    scope, _, _, _ = native
    started, release, finished = Event(), Event(), Event()

    def erase(_):
        started.set()
        release.wait(5)
        finished.set()

    monkeypatch.setattr(session_lifecycle, "erase_chat_history", erase)
    with scope.workspace_lock() as lock:
        task = asyncio.create_task(session_lifecycle._erase_with_lock(scope, lock))
        async with asyncio.timeout(3):
            while not started.is_set():
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    try:
        assert scope.workspace_lock() is None
    finally:
        release.set()
    async with asyncio.timeout(3):
        while (unlocked := scope.workspace_lock()) is None:
            await asyncio.sleep(0.01)
    with unlocked:
        assert finished.is_set()
