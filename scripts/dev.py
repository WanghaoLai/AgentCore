"""Local macOS/Linux frontend/backend supervisor. Uses only the Python standard library."""

import argparse
import fcntl
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def write_json(path, value):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            os.chmod(temporary, 0o600)
            json.dump(value, handle)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def check_environment():
    python = ROOT / ".venv/bin/python"
    npm, node = shutil.which("npm"), shutil.which("node")
    if not python.is_file() or not npm or not node:
        raise RuntimeError(
            "缺少 .venv、Node.js 或 npm，请先按 docs/phase1.md 安装依赖。"
        )
    version = subprocess.check_output(
        [node, "-p", "process.versions.node"], text=True
    ).strip()
    if tuple(map(int, version.split("."))) < (22, 13, 0):
        raise RuntimeError("前端要求 Node.js 22.13 或更新的兼容版本。")
    if not (ROOT / "frontend/node_modules/vite/bin/vite.js").is_file():
        raise RuntimeError("缺少前端依赖，请执行 npm ci --prefix frontend。")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "backend")}
    result = subprocess.run(
        [str(python), "-c", "import uvicorn, nanobot, app.main"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            "后端依赖不完整，请按 docs/phase1.md 安装仓库 SDK 与 Python 依赖。"
        )
    return str(python), npm


def check_ports(ports):
    if len(set(ports)) != len(ports):
        raise RuntimeError("前后端端口不能相同。")
    for port in ports:
        with socket.socket() as listener:
            try:
                listener.bind(("127.0.0.1", port))
            except OSError:
                raise RuntimeError(
                    f"端口 {port} 已占用或不可用；请停止已有服务或指定其他端口。"
                ) from None


def healthy(port, path):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        body = response.read(65536)
        if path == "/health":
            payload = json.loads(body)
            return (
                response.status == 200
                and isinstance(payload, dict)
                and payload.get("status") == "ok"
            )
        return response.status == 200 and b"/@vite/client" in body
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()


class Supervisor:
    def __init__(
        self, backend_port=8000, frontend_port=5173, *, reload=False, with_tasks=False
    ):
        self.backend_port, self.frontend_port = backend_port, frontend_port
        self.reload = reload
        self.with_tasks = with_tasks
        self.directory = ROOT / ".local/dev"
        self.instance = uuid4().hex
        self.stopping = threading.Event()
        self.children = []
        self.logs = []

    def requested_stop(self):
        return (
            self.stopping.is_set()
            or read_json(self.directory / "stop.json").get("instance") == self.instance
        )

    def launch(self, name, command, *, cwd, env):
        log = (self.directory / f"{name}.log").open("ab", buffering=0)
        os.chmod(log.name, 0o600)
        self.logs.append(log)
        child = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self.children.append((name, child))
        return child

    def ready(self, child, port, path):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if self.requested_stop():
                return False
            if child.poll() is not None:
                raise RuntimeError(
                    "服务启动失败，请查看 .local/dev/ 中对应日志（检查数据库配置和迁移版本）。"
                )
            if healthy(port, path):
                return True
            self.stopping.wait(0.2)
        raise RuntimeError("等待服务就绪超时，请查看 .local/dev/ 中对应日志。")

    def cleanup(self):
        # Signal only the process groups created by this supervisor, never port owners or PID files.
        for _, child in self.children:
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + 10
        for _, child in self.children:
            try:
                child.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        # Reloaders/npm may exit before their child. Ensure the entire owned group is gone.
        for _, child in self.children:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
        for log in self.logs:
            log.close()
        for name in ("state.json", "stop.json"):
            path = self.directory / name
            if read_json(path).get("instance") == self.instance:
                path.unlink(missing_ok=True)

    def run(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "supervisor.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(
                    "已有一键启动实例运行，请先执行 ./stop.sh。"
                ) from None
            try:
                python, npm = check_environment()
                check_ports([self.backend_port, self.frontend_port])
                write_json(
                    self.directory / "state.json",
                    {"instance": self.instance, "pid": os.getpid()},
                )
                backend_env = {
                    **os.environ,
                    "PYTHONPATH": str(ROOT / "backend"),
                    "PYTHONUNBUFFERED": "1",
                }
                if self.with_tasks:
                    backend_env["DURABLE_TASKS_ENABLED"] = "true"
                command = [
                    python,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(self.backend_port),
                ]
                if self.reload:
                    command += ["--reload", "--reload-dir", str(ROOT / "backend/app")]
                print(
                    f"正在启动后端（{self.backend_port}）… 日志：{self.directory / 'backend.log'}",
                    flush=True,
                )
                backend = self.launch("backend", command, cwd=ROOT, env=backend_env)
                if not self.ready(backend, self.backend_port, "/health"):
                    return
                if self.with_tasks:
                    for name, module in (
                        ("task-relay", "dispatch"),
                        ("task-worker", "worker"),
                    ):
                        self.launch(
                            name,
                            [python, "-m", f"app.tasks.{module}"],
                            cwd=ROOT,
                            env=backend_env,
                        )
                print(f"正在启动前端（{self.frontend_port}）…", flush=True)
                frontend_env = {
                    **os.environ,
                    "VITE_PROXY_TARGET": f"http://127.0.0.1:{self.backend_port}",
                    "VITE_DATA_MODE": "api",
                }
                frontend = self.launch(
                    "frontend",
                    [
                        npm,
                        "run",
                        "dev",
                        "--",
                        "--port",
                        str(self.frontend_port),
                        "--strictPort",
                    ],
                    cwd=ROOT / "frontend",
                    env=frontend_env,
                )
                if not self.ready(frontend, self.frontend_port, "/app/"):
                    return
                if not healthy(self.frontend_port, "/health"):
                    raise RuntimeError("前端代理未能连接后端，请查看前端日志。")
                print(
                    f"启动完成：http://127.0.0.1:{self.frontend_port}/app/\nAPI 文档：http://127.0.0.1:{self.backend_port}/docs\n按 Ctrl+C 或另开终端运行 ./stop.sh 停止前后端。",
                    flush=True,
                )
                while not self.requested_stop():
                    for name, child in self.children:
                        if child.poll() is not None:
                            raise RuntimeError(
                                f"{name} 已退出，请查看 {self.directory / (name + '.log')}。"
                            )
                    self.stopping.wait(0.2)
            finally:
                self.cleanup()


def stop(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "supervisor.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            print("没有正在运行的一键启动实例。")
            return
    state = read_json(directory / "state.json")
    if not state.get("instance"):
        raise RuntimeError("实例正在初始化，请稍后再次停止或在启动终端按 Ctrl+C。")
    # A nonce-scoped request avoids sending signals to unrelated/reused PIDs.
    write_json(directory / "stop.json", {"instance": state["instance"]})
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if read_json(directory / "state.json").get("instance") != state["instance"]:
            print("前后端已停止。")
            return
        time.sleep(0.2)
    raise RuntimeError("停止超时，请在原启动终端检查状态；未终止其他进程。")


def port(value):
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("端口范围为 1–65535")
    return number


def main():
    parser = argparse.ArgumentParser(
        description="AgentCore 一键启动/停止（本地 macOS/Linux）"
    )
    commands = parser.add_subparsers(dest="action", required=True)
    start_parser = commands.add_parser(
        "start", help="启动 FastAPI 和 Vite，Ctrl+C 停止"
    )
    start_parser.add_argument("--backend-port", type=port, default=8000)
    start_parser.add_argument("--frontend-port", type=port, default=5173)
    start_parser.add_argument(
        "--reload", action="store_true", help="启用后端代码热重载"
    )
    start_parser.add_argument(
        "--with-tasks",
        action="store_true",
        help="启用任务 API 并启动独立 Relay 和 Worker",
    )
    commands.add_parser("stop", help="停止当前项目的一键启动实例")
    args = parser.parse_args()
    try:
        if args.action == "stop":
            stop(ROOT / ".local/dev")
        else:
            supervisor = Supervisor(
                args.backend_port,
                args.frontend_port,
                reload=args.reload,
                with_tasks=args.with_tasks,
            )
            for signum in (signal.SIGINT, signal.SIGTERM):
                signal.signal(signum, lambda *_: supervisor.stopping.set())
            supervisor.run()
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"启动器：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
