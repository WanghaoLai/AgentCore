"""Keep the review evidence and manual model fixture executable."""

import os
import re
from pathlib import Path

import httpx
import pytest
from app.db.schema import ModelConfig
from app.tasks.dispatch import RunMessage
from sqlalchemy import update
from test_task_center import serving
from test_task_delivery_integration import task_status
from test_task_lifecycle_integration import executor_for
from test_task_schema_mysql import new_id
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import submit
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import configure_knowledge

from scripts.fixtures import phase3_manual_model as model

ROOT = Path(__file__).resolve().parents[2]
REVIEW = ROOT / "docs/phase3-review-manual.md"
database_factory = _database_factory
task_platform = _task_platform


def test_manual_review_covers_the_23_requirements_and_links_to_local_evidence():
    document = REVIEW.read_text()
    assert [
        int(item) for item in re.findall(r"^\| (\d+) \|", document, re.MULTILINE)
    ] == list(range(1, 24))
    for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)", document):
        if "://" in link:
            continue
        file, _, line = link.partition("#L")
        path = (REVIEW.parent / file).resolve()
        assert path.is_relative_to(ROOT) and path.is_file(), link
        if line:
            assert 1 <= int(line) <= len(path.read_text().splitlines())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "delay"), [("normal", 3), ("[slow]", 20), ("[timeout]", 45)]
)
async def test_manual_model_has_repeatable_stream_and_delay(monkeypatch, mode, delay):
    recorded = []

    async def wait(seconds):
        recorded.append(seconds)

    monkeypatch.setattr(model, "sleep", wait)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=model.app), base_url="http://fixture"
    ) as client:
        before = (await client.get("/health")).json()["calls"]
        response = await client.post(
            "/v1/chat/completions",
            json={
                "messages": [{"role": "user", "content": mode + " private-canary"}],
                "stream": True,
            },
        )
        assert (await client.get("/health")).json()["calls"] == before + 1
    assert recorded == [delay]
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.index("演练第一段。") < response.text.index(
        "Phase 3 演练完成。"
    )
    assert response.text.endswith("data: [DONE]\n\n")
    assert "private-canary" not in response.text


@pytest.mark.asyncio
async def test_manual_model_only_selects_bundled_knowledge_fixture():
    tool = "mcp_" + "a" * 32 + "_get_document"
    body = {
        "messages": [{"role": "user", "content": "[knowledge]"}],
        "tools": [
            {"function": {"name": "untrusted_get_document"}},
            {"function": {"name": tool}},
        ],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=model.app), base_url="http://fixture"
    ) as client:
        choice = (await client.post("/v1/chat/completions", json=body)).json()[
            "choices"
        ][0]
        assert choice["finish_reason"] == "tool_calls"
        [call] = choice["message"]["tool_calls"]
        assert call["function"]["name"] == tool
        body["messages"].append({"role": "tool", "content": "fixture"})
        result = (await client.post("/v1/chat/completions", json=body)).json()[
            "choices"
        ][0]
    assert result["message"]["content"] == "已完成内置知识读取。"


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)
async def test_manual_model_runs_through_fixed_sdk_and_persists_tool_receipt(
    task_platform, monkeypatch
):
    async def fast_fixture(_delay):
        return None

    monkeypatch.setattr(model, "sleep", fast_fixture)
    async with task_platform() as platform, serving(model.app) as url:
        configure_knowledge(platform)
        async with platform.sessions.begin() as db:
            await db.execute(
                update(ModelConfig)
                .where(ModelConfig.id == platform.graph["model_config_id"])
                .values(base_url=f"{url}/v1", provider="custom", model=model.MODEL)
            )
        initial_calls = model.app.state.calls
        worker = executor_for(platform)
        for prompt, calls in (("[slow] SSE 回放", 1), ("[knowledge] 读取内置文档", 3)):
            accepted = (await submit(platform, new_id(), message=prompt)).json()
            task_id = accepted["task_id"]
            await worker.execute(
                RunMessage(
                    version=1,
                    tenant_id=platform.graph["tenant_id"],
                    task_id=task_id,
                    generation=1,
                )
            )
            detail = await task_status(platform, task_id)
            assert detail["status"] == "succeeded", detail
            assert model.app.state.calls - initial_calls == calls
            [run] = detail["runs"]
            assert run["checkpoints"][-1]["kind"] == "result_committed"
            if calls == 3:
                [receipt] = run["tool_executions"]
                assert receipt["state"] == "succeeded"
                assert receipt["capability_id"].endswith(":get_document")
