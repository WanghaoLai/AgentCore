"""Exercise supervisor lifecycle with real subprocesses; no application/database writes."""

import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("agentcore_dev", ROOT / "scripts/dev.py")
dev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev)


def test_check_environment_rejects_an_unverified_sdk(monkeypatch, tmp_path):
    for name in (".venv/bin/python", "frontend/node_modules/vite/bin/vite.js"):
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    monkeypatch.setattr(dev, "ROOT", tmp_path)
    monkeypatch.setattr(dev.shutil, "which", lambda name: name)
    monkeypatch.setattr(dev.subprocess, "check_output", lambda *a, **kw: "24.0.0")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, int("--check-install" in command))

    monkeypatch.setattr(dev.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="nanobot"):
        dev.check_environment()
    assert calls[-1][1:] == [
        str(tmp_path / "scripts/verify_upstreams.py"),
        "--check-install",
    ]


@pytest.fixture
def launcher(monkeypatch, tmp_path):
    monkeypatch.setattr(dev, "ROOT", tmp_path)
    monkeypatch.setattr(dev, "check_environment", lambda: (sys.executable, "npm"))
    monkeypatch.setattr(dev, "check_ports", lambda _: None)
    monkeypatch.setattr(dev, "healthy", lambda *_: True)
    monkeypatch.delenv("DURABLE_TASKS_ENABLED", raising=False)
    monkeypatch.setattr(
        dev,
        "task_launch_settings",
        lambda _python, env, _socket: (
            env.get("DURABLE_TASKS_ENABLED") == "true",
            False,
        ),
    )
    launcher = dev.Supervisor(18000, 15173, reload=True)
    original_launch = launcher.launch
    commands = []

    def launch(name, command, *, cwd, env):
        commands.append((name, command, env))
        # A real session/process group, with enough lifetime to exercise shutdown.
        return original_launch(
            name,
            [sys.executable, "-c", "import time; time.sleep(60)"],
            cwd=tmp_path,
            env=env,
        )

    monkeypatch.setattr(launcher, "launch", launch)
    return launcher, commands


def start_thread(launcher):
    errors = []

    def run():
        try:
            launcher.run()
        except Exception as error:  # noqa: BLE001 - Collect test thread failures for assertions.
            errors.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, errors


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("Supervisor did not reach the expected state")


def test_start_stop_controls_only_owned_processes_and_aligns_proxy(launcher):
    supervisor, commands = launcher
    thread, errors = start_thread(supervisor)
    try:
        wait_for(lambda: len(supervisor.children) == 2)
        assert commands[0][1][-3:] == [
            "--reload",
            "--reload-dir",
            str(dev.ROOT / "backend/app"),
        ]
        assert commands[1][2]["VITE_PROXY_TARGET"] == "http://127.0.0.1:18000"
        assert commands[1][2]["VITE_DATA_MODE"] == "api"
        dev.stop(supervisor.directory)
    finally:
        supervisor.stopping.set()
        thread.join(5)
    assert not errors and not thread.is_alive()
    assert all(child.poll() is not None for _, child in supervisor.children)
    assert not (supervisor.directory / "state.json").exists()
    assert (supervisor.directory / "backend.log").stat().st_mode & 0o777 == 0o600
    dev.stop(supervisor.directory)  # Idempotent stop with no active instance.


@pytest.mark.parametrize("explicit", [False, True])
def test_task_mode_starts_and_stops_separate_processes(launcher, monkeypatch, explicit):
    supervisor, commands = launcher
    if explicit:
        supervisor.with_tasks = True
    else:
        monkeypatch.setenv("DURABLE_TASKS_ENABLED", "true")
    thread, errors = start_thread(supervisor)
    try:
        wait_for(lambda: len(supervisor.children) == 4)
        assert [name for name, _, _ in commands] == [
            "backend",
            "task-relay",
            "task-worker",
            "frontend",
        ]
        assert commands[1][1][-2:] == ["-m", "app.tasks.dispatch"]
        assert commands[2][1][-2:] == ["-m", "app.tasks.worker"]
        assert all(
            entry[2]["DURABLE_TASKS_ENABLED"] == "true" for entry in commands[:3]
        )
        dev.stop(supervisor.directory)
    finally:
        supervisor.stopping.set()
        thread.join(5)
    assert not errors
    assert all(child.poll() is not None for _, child in supervisor.children)


def test_tasks_can_be_disabled_for_one_launch(launcher, monkeypatch):
    supervisor, commands = launcher
    monkeypatch.setenv("DURABLE_TASKS_ENABLED", "true")
    supervisor.with_tasks = False
    thread, errors = start_thread(supervisor)
    try:
        wait_for(lambda: len(supervisor.children) == 2)
        assert [name for name, _, _ in commands] == ["backend", "frontend"]
        assert commands[0][2]["DURABLE_TASKS_ENABLED"] == "false"
    finally:
        supervisor.stopping.set()
        thread.join(5)
    assert not errors


def test_configured_project_redis_starts_before_back_end(launcher, monkeypatch):
    supervisor, commands = launcher
    monkeypatch.setattr(dev, "task_launch_settings", lambda *_: (True, True))
    launches = []

    def prepare(path, env):
        assert commands == []
        launches.append((path, env["TASK_REDIS_URL"]))
        return True

    monkeypatch.setattr(supervisor, "prepare_redis", prepare)
    thread, errors = start_thread(supervisor)
    try:
        wait_for(lambda: len(supervisor.children) == 4)
        path = supervisor.directory / "redis/redis.sock"
        assert launches == [(path, f"unix://{path}")]
        assert [name for name, _, _ in commands] == [
            "backend",
            "task-relay",
            "task-worker",
            "frontend",
        ]
        assert all(
            command[2]["TASK_REDIS_URL"] == launches[0][1] for command in commands[:3]
        )
    finally:
        supervisor.stopping.set()
        thread.join(5)
    assert not errors


@pytest.mark.parametrize(
    "enabled, url, expected",
    [
        ("true", "unix:///tmp/AgentCore/redis.sock", [True, True]),
        ("true", "unix:///tmp/AgentCore/redis.sock?db=1", [True, False]),
        ("true", "redis://127.0.0.1:6379/0", [True, False]),
        ("false", "unix:///tmp/AgentCore/redis.sock", [False, False]),
    ],
)
def test_task_launch_settings_uses_backend_flag_and_exact_project_socket(
    enabled, url, expected
):
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "backend"),
        "DURABLE_TASKS_ENABLED": enabled,
        "TASK_REDIS_URL": url,
    }
    assert (
        dev.task_launch_settings(sys.executable, env, Path("/tmp/AgentCore/redis.sock"))
        == expected
    )


def test_redis_setup_does_not_replace_non_socket_files(tmp_path):
    path = tmp_path / "redis.sock"
    path.write_text("leave this file in place")
    with pytest.raises(RuntimeError, match="其他文件占用"):
        dev.Supervisor().prepare_redis(path, os.environ)
    assert path.read_text() == "leave this file in place"


@pytest.mark.skipif(
    os.environ.get("AGENTCORE_REDIS_TEST") != "1",
    reason="Requires a Redis test executable",
)
def test_managed_redis_cold_start_persistence_and_reuse():
    from redis import Redis

    executable = os.environ.get("AGENTCORE_REDIS_SERVER") or shutil.which(
        "redis-server"
    )
    assert executable
    with tempfile.TemporaryDirectory(prefix="ac-dev-redis-", dir="/tmp") as directory:
        base = Path(directory)
        path = base / "redis/redis.sock"
        path.parent.mkdir(mode=0o700)
        (path.parent / "redis-server").symlink_to(Path(executable).resolve())
        # A stale socket may be left after an abrupt stop.
        with socket.socket(socket.AF_UNIX) as stale:
            stale.bind(str(path))
        assert dev.redis_socket_status(path) == "absent"

        owned = dev.Supervisor()
        reused = dev.Supervisor()
        owned.directory = reused.directory = base
        try:
            assert owned.prepare_redis(path, os.environ)
            assert reused.prepare_redis(path, os.environ)
            assert not reused.children
            reused.cleanup()
            with Redis(unix_socket_path=str(path)) as client:
                assert client.ping() and client.set("launcher:test", "saved")
        finally:
            owned.cleanup()
        assert dev.redis_socket_status(path) == "absent"

        restarted = dev.Supervisor()
        restarted.directory = base
        try:
            assert restarted.prepare_redis(path, os.environ)
            with Redis(unix_socket_path=str(path)) as client:
                assert client.get("launcher:test") == b"saved"
        finally:
            restarted.cleanup()


def test_duplicate_start_cannot_clean_up_another_instance(launcher):
    supervisor, _ = launcher
    thread, errors = start_thread(supervisor)
    try:
        wait_for(lambda: len(supervisor.children) == 2)
        with pytest.raises(RuntimeError, match="已有一键启动"):
            dev.Supervisor().run()
        assert (
            dev.read_json(supervisor.directory / "state.json")["instance"]
            == supervisor.instance
        )
        assert all(child.poll() is None for _, child in supervisor.children)
        # A stale request must not stop a new run.
        dev.write_json(supervisor.directory / "stop.json", {"instance": "old-instance"})
        assert not supervisor.requested_stop()
    finally:
        supervisor.stopping.set()
        thread.join(5)
    assert not errors


def test_child_failure_stops_peer_and_removes_state(launcher):
    supervisor, _ = launcher
    thread, errors = start_thread(supervisor)
    try:
        wait_for(lambda: len(supervisor.children) == 2)
        supervisor.children[1][1].terminate()
        thread.join(5)
    finally:
        supervisor.stopping.set()
        thread.join(5)
    assert len(errors) == 1 and "frontend 已退出" in str(errors[0])
    assert all(child.poll() is not None for _, child in supervisor.children)
    assert not (supervisor.directory / "state.json").exists()


def test_early_startup_failure_cleans_up_owned_child(launcher, monkeypatch):
    supervisor, _ = launcher

    def fail(*_):
        raise RuntimeError("controlled startup failure")

    monkeypatch.setattr(supervisor, "ready", fail)
    with pytest.raises(RuntimeError, match="controlled startup failure"):
        supervisor.run()
    assert len(supervisor.children) == 1
    assert supervisor.children[0][1].poll() is not None
    assert not (supervisor.directory / "state.json").exists()


def test_occupied_port_is_reported_without_signalling_its_owner():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        with pytest.raises(RuntimeError, match="已占用"):
            dev.check_ports([port])
        assert listener.fileno() >= 0
    with pytest.raises(RuntimeError, match="不能相同"):
        dev.check_ports([12345, 12345])


def test_stop_ignores_stale_pid_metadata(tmp_path, capsys):
    dev.write_json(tmp_path / "state.json", {"instance": "stale", "pid": os.getpid()})
    dev.stop(tmp_path)
    assert "没有正在运行" in capsys.readouterr().out
    assert not (tmp_path / "stop.json").exists()


@pytest.mark.parametrize("content", ["invalid json", "[]", '"invalid shape"', "null"])
def test_corrupt_control_files_are_ignored(tmp_path, content):
    path = tmp_path / "stop.json"
    path.write_text(content)
    assert dev.read_json(path) == {}


def test_start_wrapper_works_from_another_working_directory(tmp_path):
    result = subprocess.run(
        [str(ROOT / "start.sh"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0 and "--backend-port" in result.stdout
    result = subprocess.run(
        [str(ROOT / "start.sh"), "--backend-port", "70000"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "1–65535" in result.stderr
