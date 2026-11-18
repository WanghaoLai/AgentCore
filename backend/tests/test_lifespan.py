import asyncio
import sys
from types import ModuleType

from app import main


def test_startup_redacts_config_credentials_and_shutdown_closes_bot(
    sdk, monkeypatch, tmp_path
):
    async def scenario():
        closed = False

        class Bot:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                nonlocal closed
                closed = True

            async def run(self, message, **kwargs):
                return sdk.RunResult(content="config-secret env-secret")

        class Nanobot:
            @classmethod
            def from_config(cls, *, workspace):
                assert workspace == tmp_path / "workspace"
                assert workspace.is_dir()
                return Bot()

        class Config:
            def model_dump(self):
                return {"tools": {"mcp": {"headers": {"X-Key": "config-secret"}}}}

        loader = ModuleType("nanobot.config.loader")
        loader.load_config = Config
        loader.resolve_config_env_vars = lambda config: config
        monkeypatch.setitem(sys.modules, loader.__name__, loader)
        monkeypatch.setattr(sys.modules["nanobot"], "Nanobot", Nanobot, raising=False)
        monkeypatch.setattr(main, "WORKSPACE", tmp_path / "workspace")
        monkeypatch.setenv("AGENTCORE_TEST_API_KEY", "env-secret")
        monkeypatch.setenv("DB_ENABLED", "false")
        async with main.lifespan(main.app):
            result = await main.app.state.runtime.run(
                main.RunRequest("hello", "session")
            )
            assert result.content == "[REDACTED] [REDACTED]"
            assert not closed
        assert closed

    asyncio.run(scenario())
