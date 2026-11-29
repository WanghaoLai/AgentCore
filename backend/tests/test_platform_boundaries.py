import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from app.api.contracts import LoginInput, ModelInput
from app.auth import password_hasher, verify_password
from app.runtime.configured import ConfiguredNanobotRuntime
from app.runtime.types import RunRequest, RuntimeConfig
from app.settings import Settings
from pydantic import ValidationError


def test_passwords_preserve_whitespace_and_use_argon2id():
    password = " passphrase with spaces "
    login = LoginInput(email="local@example.test", password=password)
    encoded = password_hasher.hash(password)
    assert encoded.startswith("$argon2id$")
    assert login.password == password
    assert verify_password(encoded, password)
    assert not verify_password(encoded, password.strip())
    assert not verify_password(None, password)


def test_model_contract_rejects_plaintext_credentials_and_unsupported_fields():
    for changes in (
        {"credential_ref": "plaintext-key"},
        {"credential_ref": "secret:future"},
        {"base_url": "https://user:password@example.test"},
        {"top_p": 0.8},
    ):
        with pytest.raises(ValidationError):
            ModelInput(name="model", provider="OpenAI", model="test", **changes)


def test_signing_key_is_private_and_reused(tmp_path):
    settings = Settings(data_dir=tmp_path, auth_secret="")
    first = settings.signing_key()
    assert len(first) >= 32 and settings.signing_key() == first
    assert (tmp_path / "jwt.key").stat().st_mode & 0o777 == 0o600
    with pytest.raises(RuntimeError):
        Settings(data_dir=tmp_path, auth_secret="short").signing_key()


def test_configured_runtime_setup_failure_has_a_valid_sanitized_protocol(
    tmp_path, monkeypatch
):
    async def scenario():
        monkeypatch.delenv("AGENTCORE_MISSING_MODEL_KEY", raising=False)
        runtime = ConfiguredNanobotRuntime(tmp_path)
        request = RunRequest(
            "hi",
            "session",
            user_id="owner",
            config=RuntimeConfig(
                "tenant",
                "agent",
                "openai",
                "model",
                credential_ref="env:AGENTCORE_MISSING_MODEL_KEY",
            ),
        )
        events = [event async for event in runtime.stream(request)]
        assert [event.type for event in events if event.type != "budget.updated"] == [
            "run.started",
            "run.failed",
        ]
        assert events[-1].data == {
            "code": "agent_execution_failed",
            "message": "Agent execution failed",
        }
        assert not runtime._lock.locked()

    asyncio.run(scenario())


def test_reference_sources_match_the_recorded_snapshots():
    root = Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, str(root / "scripts/verify_upstreams.py"), "--check-install"],
        cwd=root,
        check=True,
        capture_output=True,
    )
