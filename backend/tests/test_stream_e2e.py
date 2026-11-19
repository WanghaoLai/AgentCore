import asyncio
import socket
from pathlib import Path

import pytest
import uvicorn
from app.main import app
from app.runtime.adapters.nanobot import NanobotRuntimeAdapter

pytestmark = pytest.mark.usefixtures("transport_chat")


def test_fetch_client_over_real_http(sdk, bot_factory, monkeypatch):
    async def scenario():
        class Bot(bot_factory):
            async def run_streamed(self, message, *, session_key):
                self.stall = message == "stall"
                self.error = (
                    "private provider credential" if message == "fail" else None
                )
                self.events = [sdk.StreamEvent(type="text.delta", delta="你好🌍")]
                if not self.stall and not self.error:
                    self.events.append(
                        sdk.StreamEvent(
                            type="run.completed", result=sdk.RunResult(content="你好🌍")
                        )
                    )
                return await super().run_streamed(message, session_key=session_key)

        bot = Bot()
        runtime = NanobotRuntimeAdapter(bot)
        monkeypatch.setattr(app.state, "runtime", runtime, raising=False)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(app, lifespan="off", log_level="error", ws="none")
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        process = None
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                    await asyncio.sleep(0.01)
            root = Path(__file__).resolve().parents[2]
            process = await asyncio.create_subprocess_exec(
                "node",
                str(root / "frontend/tests/e2e-client.mjs"),
                f"http://127.0.0.1:{port}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
            assert process.returncode == 0, (stdout + stderr).decode()
            assert all(task.done() for task in bot.tasks)
            assert any(task.cancelled() for task in bot.tasks)
            assert not runtime._lock.locked()
            assert len(bot.calls) == 4
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)
            sock.close()

    asyncio.run(scenario())
