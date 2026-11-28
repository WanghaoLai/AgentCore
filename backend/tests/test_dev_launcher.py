"""Exercise supervisor lifecycle with real subprocesses; no application/database writes."""

import importlib.util
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("agentcore_dev", ROOT / "scripts/dev.py")
dev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev)


@pytest.fixture
def launcher(monkeypatch, tmp_path):
    monkeypatch.setattr(dev, "ROOT", tmp_path)
    monkeypatch.setattr(dev, "check_environment", lambda: (sys.executable, "npm"))
    monkeypatch.setattr(dev, "check_ports", lambda _: None)
    monkeypatch.setattr(dev, "healthy", lambda *_: True)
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


def test_task_mode_starts_and_stops_separate_processes(launcher):
    supervisor, commands = launcher
    supervisor.with_tasks = True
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
