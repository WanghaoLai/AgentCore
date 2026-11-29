import asyncio

from app import main
from app.runtime.types import RunRequest, RuntimeConfig


def test_actual_sdk_startup_uses_project_home_without_global_config(
    monkeypatch, tmp_path
):
    async def scenario():
        from nanobot.config.home import get_selected_home_path, set_home_path

        previous = get_selected_home_path()
        monkeypatch.setenv("DB_ENABLED", "false")
        monkeypatch.setenv("HARNESS", '{"enabled":true}')
        monkeypatch.setattr(
            main,
            "Settings",
            lambda: __import__("app.settings", fromlist=["Settings"]).Settings(
                data_dir=tmp_path
            ),
        )
        try:
            async with main.lifespan(main.app):
                assert main.app.state.sdk_version == "0.4.1"
                assert main.app.state.db_sessions is None
                assert main.app.state.runtime.harness.enabled
                assert not list(tmp_path.rglob("config.json"))
                assert (tmp_path / "jwt.key").stat().st_mode & 0o777 == 0o600
        finally:
            set_home_path(previous)

    asyncio.run(scenario())


def test_actual_sdk_config_disables_dangerous_tools_and_applies_prompt(
    monkeypatch, tmp_path
):
    from app.runtime.configured import ConfiguredNanobotRuntime

    async def scenario():
        monkeypatch.setenv("TEST_MODEL_API_KEY", "private-test-model-key")
        config = RuntimeConfig(
            "tenant",
            "agent",
            "openai",
            "test-model",
            credential_ref="env:TEST_MODEL_API_KEY",
            system_prompt="Answer in concise Chinese.",
        )
        runtime = ConfiguredNanobotRuntime(tmp_path)
        async with runtime.adapter(
            RunRequest("hello", "session", config=config, user_id="owner")
        ) as adapter:
            bot = adapter.bot
            # Inspection verifies the actual SDK assembly; platform code uses only public APIs.
            assert not {"exec", "write_file", "edit_file", "cli_apps"}.intersection(
                bot._loop.tools.tool_names
            )
            assert bot.runtime.model == "test-model"
            assert (
                "Answer in concise Chinese." in bot._loop.context.build_system_prompt()
            )
            assert "private-test-model-key" not in str(
                [
                    file.read_text(errors="ignore")
                    for file in tmp_path.rglob("*")
                    if file.is_file()
                ]
            )
        assert not runtime._lock.locked()

    asyncio.run(scenario())
