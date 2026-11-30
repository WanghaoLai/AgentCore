"""Descriptor-relative custody of the pinned nanobot 0.4.1 session namespace."""

import fcntl
import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID

from app.runtime.storage import runtime_parts, storage_key

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_DATABASE = "sessions.sqlite3"
_SQLITE_FILES = (
    _DATABASE,
    _DATABASE + "-wal",
    _DATABASE + "-journal",
    _DATABASE + "-shm",
)
_NAMESPACE_FILES = frozenset((*_SQLITE_FILES, ".workspace"))
_STAGE_PREFIX = ".agentcore-delete-"
_MAX_COPY_BYTES = 128 * 1024 * 1024
_QUARANTINED_LOCKS = []


class StorageUnsafe(RuntimeError):
    """Storage is missing provenance or is unsafe to mutate."""


class StorageBusy(RuntimeError):
    """A runtime or an earlier deletion still owns this workspace."""


def quarantine_storage_lock(lock):
    """Keep the descriptor through ASGI lifespan changes until process exit."""
    _QUARANTINED_LOCKS.append(lock)


@contextmanager
def directory(root, *parts, create=False):
    """Open each path segment without following symlinks, including ancestors."""
    path = Path(root).absolute()
    fd = os.open(path.anchor, _DIRECTORY)
    try:
        for part in (*path.parts[1:], *parts):
            if part in {"", ".", ".."} or "/" in part:
                raise StorageUnsafe()
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, _DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _try_lock(root, name):
    with directory(root, "runtimes", ".locks", create=True) as locks:
        fd = os.open(name, _FILE | os.O_CREAT, 0o600, dir_fd=locks)
        lock = os.fdopen(fd, "rb")
        try:
            _check_private_file(os.fstat(fd))
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return None
        except BaseException:
            lock.close()
            raise
        return lock


def _check_private_file(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.geteuid()
    ):
        raise StorageUnsafe()


class ChatStorage:
    def __init__(self, root, tenant_id, agent_id, user_id, session_id):
        self.root = Path(root).absolute()
        self.parts = runtime_parts(tenant_id, agent_id, user_id)
        self.session_id = str(UUID(session_id))
        self.stage = _STAGE_PREFIX + UUID(session_id).hex

    @classmethod
    def for_session(cls, root, session):
        return cls(
            root, session.tenant_id, session.agent_id, session.user_id, session.id
        )

    def session_lock(self):
        name = storage_key([self.parts[-1], self.session_id])
        return _try_lock(self.root, "session-" + name)

    def workspace_lock(self):
        return _try_lock(self.root, "workspace-" + self.parts[-1])

    def check_runtime_admission(self):
        fd = _open_sessions(self)
        if fd is not None:
            try:
                if any(name.startswith(_STAGE_PREFIX) for name in os.listdir(fd)):
                    raise StorageBusy()
            finally:
                os.close(fd)


def _open_sessions(scope):
    try:
        with directory(scope.root, *scope.parts, "sessions") as fd:
            return os.dup(fd)
    except FileNotFoundError:
        return None


def _entry_exists(fd, name):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _same_entry(fd, name, opened):
    actual = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not os.path.samestat(actual, os.fstat(opened)):
        raise StorageUnsafe()


def _read_small(fd, name, limit=4096):
    with os.fdopen(os.open(name, _FILE, dir_fd=fd), "rb") as stream:
        _check_private_file(os.fstat(stream.fileno()))
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise StorageUnsafe()
    return value


def _shape(fd, allowed):
    names = set(os.listdir(fd))
    if not names <= allowed:
        raise StorageUnsafe()
    for name in names:
        _check_private_file(os.stat(name, dir_fd=fd, follow_symlinks=False))
    return names


def _open_owned_directory(parent, name):
    fd = os.open(name, _DIRECTORY, dir_fd=parent)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        os.close(fd)
        raise StorageUnsafe()
    return fd


@contextmanager
def _owned_directory(parent, name):
    fd = _open_owned_directory(parent, name)
    try:
        yield fd
    finally:
        os.close(fd)


def _remove_owned_directory(parent, name, allowed):
    if not _entry_exists(parent, name):
        return
    with _owned_directory(parent, name) as fd:
        names = _shape(fd, allowed)
        _same_entry(parent, name, fd)
        for entry in sorted(names, key=lambda entry: entry == ".workspace"):
            os.unlink(entry, dir_fd=fd)
        _same_entry(parent, name, fd)
        os.rmdir(name, dir_fd=parent)
        os.fsync(parent)


def _copy_file(source, target, name):
    with os.fdopen(os.open(name, _FILE, dir_fd=source), "rb") as incoming:
        before = os.fstat(incoming.fileno())
        _check_private_file(before)
        remaining = before.st_size
        if remaining > _MAX_COPY_BYTES:
            raise StorageUnsafe()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(name, flags, 0o600, dir_fd=target), "wb") as outgoing:
            while remaining:
                data = incoming.read(min(65536, remaining))
                if not data:
                    raise StorageUnsafe()
                outgoing.write(data)
                remaining -= len(data)
            after = os.fstat(incoming.fileno())
            if (before.st_size, before.st_mtime_ns) != (
                after.st_size,
                after.st_mtime_ns,
            ):
                raise StorageUnsafe()
            outgoing.flush()
            os.fsync(outgoing.fileno())


def _clean_copy(scratch, key):
    from nanobot.session.sqlite_store import SqliteSessionStore

    store = SqliteSessionStore(scratch)
    with store.transaction() as db:
        if (
            db.execute("PRAGMA user_version").fetchone()[0] != 6
            or db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'trigger' LIMIT 1"
            ).fetchone()
            is not None
        ):
            raise StorageUnsafe()
        db.execute("PRAGMA secure_delete = ON")
        # The API owns this exact key. A linked native child has independent provenance.
        store.delete(key)
    with closing(sqlite3.connect(store.path, isolation_level=None)) as db:
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise StorageUnsafe()
        if db.execute("PRAGMA journal_mode = DELETE").fetchone()[0] != "delete":
            raise StorageUnsafe()
        db.execute("PRAGMA temp_store = MEMORY")
        db.execute("VACUUM")
        if db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise StorageUnsafe()


def _namespace_id(scope, sessions):
    try:
        with directory(scope.root, *scope.parts, "workspace", ".nanobot") as workspace:
            marker = _read_small(workspace, "workspace-id", 64).decode("ascii").strip()
    except FileNotFoundError:
        if any(re.fullmatch("[a-f0-9]{32}", name) for name in os.listdir(sessions)):
            raise StorageUnsafe() from None
        return None
    if not re.fullmatch("[a-f0-9]{32}", marker):
        raise StorageUnsafe()
    return marker


def _verify_namespace(fd, workspace):
    names = _shape(fd, _NAMESPACE_FILES)
    if _read_small(fd, ".workspace").strip() != os.fsencode(workspace):
        raise StorageUnsafe()
    return names


def _publish(sessions, namespace, prepared, backup, workspace):
    # Recover after either rename without opening an original SQLite path for writing.
    if _entry_exists(sessions, backup):
        with _owned_directory(sessions, backup) as old:
            _shape(old, _NAMESPACE_FILES)
        if not _entry_exists(sessions, namespace):
            with _owned_directory(sessions, prepared) as new:
                _verify_namespace(new, workspace)
                os.rename(prepared, namespace, src_dir_fd=sessions, dst_dir_fd=sessions)
                _same_entry(sessions, namespace, new)
                os.fsync(sessions)
        with _owned_directory(sessions, namespace) as new:
            _verify_namespace(new, workspace)
        _remove_owned_directory(sessions, backup, _NAMESPACE_FILES)


def erase_chat_history(scope):
    """Run under the workspace lock. Publish cleaned SQLite and reap the old files."""
    # A retry must find scratch left by a killed process even if TMPDIR changes.
    temporary = Path("/tmp").resolve(strict=True)
    with directory(temporary) as temp_fd:
        identity = os.fstat(temp_fd)
        with directory(scope.root, "runtimes", ".locks") as lock_dir:
            root_id = os.fstat(lock_dir)
        scratch_name = "agentcore-history-" + storage_key(
            [
                str(identity.st_dev),
                str(root_id.st_dev),
                str(root_id.st_ino),
                scope.session_id,
            ]
        )
        _remove_owned_directory(temp_fd, scratch_name, frozenset(_SQLITE_FILES))
        sessions = _open_sessions(scope)
        if sessions is None:
            return
        try:
            prepared, backup = scope.stage + "-new", scope.stage + "-old"
            if any(
                name.startswith(_STAGE_PREFIX) and name not in {prepared, backup}
                for name in os.listdir(sessions)
            ):
                raise StorageBusy()
            workspace = scope.root.joinpath(*scope.parts, "workspace")
            namespace = _namespace_id(scope, sessions)
            if namespace is None:
                if _entry_exists(sessions, prepared) or _entry_exists(sessions, backup):
                    raise StorageUnsafe()
                return
            _publish(sessions, namespace, prepared, backup, workspace)
            _remove_owned_directory(sessions, prepared, _NAMESPACE_FILES)
            if not _entry_exists(sessions, namespace):
                raise StorageUnsafe()
            with _owned_directory(sessions, namespace) as live:
                names = _verify_namespace(live, workspace)
                if _DATABASE not in names:
                    if names.intersection(_SQLITE_FILES):
                        raise StorageUnsafe()
                    return
                os.mkdir(scratch_name, 0o700, dir_fd=temp_fd)
                try:
                    with _owned_directory(temp_fd, scratch_name) as scratch:
                        for name in _SQLITE_FILES[
                            :-1
                        ]:  # SQLite rebuilds the WAL index.
                            if name in names:
                                _copy_file(live, scratch, name)
                        _same_entry(temp_fd, scratch_name, scratch)
                        _clean_copy(
                            temporary / scratch_name, f"agentcore:{scope.session_id}"
                        )
                        os.mkdir(prepared, 0o700, dir_fd=sessions)
                        with _owned_directory(sessions, prepared) as new:
                            _copy_file(scratch, new, _DATABASE)
                            _copy_file(live, new, ".workspace")
                            os.fsync(new)
                        os.fsync(sessions)
                finally:
                    _remove_owned_directory(
                        temp_fd, scratch_name, frozenset(_SQLITE_FILES)
                    )
                _same_entry(sessions, namespace, live)
                os.rename(namespace, backup, src_dir_fd=sessions, dst_dir_fd=sessions)
                _same_entry(sessions, backup, live)
                os.fsync(sessions)
            _publish(sessions, namespace, prepared, backup, workspace)
        finally:
            os.close(sessions)
