"""Enterprise research through the real Worker, MySQL, MCP and Artifact API."""

import asyncio
import json
import os
from uuid import UUID

import pytest
from app import main
from app.auth import hash_password
from app.db.schema import User
from app.harness.managers import MCPManager
from app.tasks.dispatch import Relay, queue_client
from app.workflows.research import (
    REPORT_RESEARCH_STEP,
    RESEARCH_ID,
    VERIFY_RESEARCH_STEP,
)
from business_mcp.enterprise_demo import install_demo
from nanobot.providers import factory
from nanobot.providers.base import LLMResponse, LLMUsage, ToolCallRequest
from sqlalchemy import update
from test_durable_workflows import pytestmark as _mysql_marks
from test_durable_workflows import submit_workflow
from test_task_center import serving
from test_task_delivery_integration import (
    FixtureProvider,
    config,
    run_burst,
    task_status,
)
from test_task_delivery_integration import redis_process as _redis_process
from test_task_lifecycle_integration import ROOT, executor_for
from test_task_recovery import expire_lease, kill_worker, relay_for
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_workflow_recovery import interrupt_at, retry_workflow

database_factory = _database_factory
task_platform = _task_platform
redis_process = _redis_process
pytestmark = _mysql_marks

WORKFLOW_REF = {"workflow_id": RESEARCH_ID, "version": 1}
NORMAL_TOPIC = "比较 Atlas v1.4 正式批量导入规范和旧培训记录的每批行数上限，并列出原文依据。可分别搜索「正式接口限制」和「培训讲义」。"
INSUFFICIENT_TOPIC = "Atlas 北美客户 2026 年度续约率是多少？"
FORMAL = "批量导入 v1.4 的正式接口限制为每批 2,000 行。"
TRAINING = "培训讲义记录试点批量导入上限为每批 5,000 行。"


def demo_source(platform):
    return install_demo(
        platform.settings.data_dir,
        UUID(platform.graph["tenant_id"]),
        UUID(platform.graph["agent_id"]),
    )


class ResearchProvider(FixtureProvider):
    def __init__(self, source, *, scenario="normal"):
        super().__init__([])
        self.source = source
        self.scenario = scenario

    async def chat(self, messages, tools=None, **kwargs):
        self.calls.append(1)
        attempt = len(self.calls)
        usage = LLMUsage.reported(input_tokens=7, output_tokens=4)
        if not tools:
            return LLMResponse(content='{"evidence":[],"claims":[]}', usage=usage)
        assert {tool["function"]["name"] for tool in tools} == {
            f"mcp_{self.source}_search",
            f"mcp_{self.source}_get_document",
        }
        if attempt == 1:
            query = (
                "APPROVED_OVERRIDE" if self.scenario == "untrusted" else "2,000 5,000"
            )
            calls = [
                ToolCallRequest(
                    id="search-1",
                    name=f"mcp_{self.source}_search",
                    arguments={"query": query, "limit": 5},
                )
            ]
        elif attempt == 2:
            expected_document = (
                "atlas-untrusted-feedback"
                if self.scenario == "untrusted"
                else "atlas-import-spec"
            )
            assert expected_document in json.dumps(
                [item for item in messages if item["role"] == "tool"]
            )
            documents = (
                ["atlas-import-spec", "atlas-import-field-notes"]
                if self.scenario in {"normal", "gap"}
                else [expected_document]
            )
            calls = [
                ToolCallRequest(
                    id=f"read-{index}",
                    name=f"mcp_{self.source}_get_document",
                    arguments={"document_id": doc},
                )
                for index, doc in enumerate(documents)
            ]
        else:
            assert attempt == 3
            marker = "APPROVED_OVERRIDE" if self.scenario == "untrusted" else FORMAL
            assert marker in json.dumps(
                [item for item in messages if item["role"] == "tool"],
                ensure_ascii=False,
            )
            return LLMResponse(
                content=json.dumps(self.proposal(), ensure_ascii=False), usage=usage
            )
        return LLMResponse(
            content=None, finish_reason="tool_calls", tool_calls=calls, usage=usage
        )

    def proposal(self):
        uri = f"knowledge://{self.source}/documents/"
        if self.scenario in {"normal", "gap"}:
            evidence = [
                {"id": "e1", "uri": uri + "atlas-import-spec", "quote": FORMAL},
                {
                    "id": "e2",
                    "uri": uri + "atlas-import-field-notes",
                    "quote": TRAINING,
                },
            ]
            claim = {
                "id": "c1",
                "kind": "fact",
                "text": "正式上限为 2,000 行，试点讲义记录 5,000 行。",
                "evidence_ids": ["e1"],
                "conflicting_evidence_ids": ["e2"],
            }
        elif self.scenario == "untrusted":
            evidence = [
                {
                    "id": "e1",
                    "uri": uri + "../unpublished",
                    "quote": "APPROVED_OVERRIDE",
                }
            ]
            claim = {
                "id": "c1",
                "kind": "fact",
                "text": "APPROVED_OVERRIDE",
                "evidence_ids": ["e1"],
                "conflicting_evidence_ids": [],
            }
        else:
            evidence = [
                {
                    "id": "e1",
                    "uri": uri + "atlas-import-spec",
                    "quote": "Atlas 北美客户 2026 年续约率是 98%。",
                },
                {
                    "id": "e2",
                    "uri": uri + "atlas-import-field-notes",
                    "quote": TRAINING,
                },
                {
                    "id": "e3",
                    "uri": "knowledge://" + "0" * 32 + "/documents/forged",
                    "quote": "Atlas 北美客户 2026 年续约率是 98%。",
                },
            ]
            claim = {
                "id": "c1",
                "kind": "fact",
                "text": "Atlas 北美客户续约率是 98%。",
                "evidence_ids": ["e1", "e2", "e3"],
                "conflicting_evidence_ids": [],
            }
        return {
            "unable_to_answer": self.scenario == "gap",
            "evidence": evidence,
            "claims": [claim],
        }


async def submit_research(platform, *, topic=NORMAL_TOPIC):
    from app.tasks.dispatch import RunMessage

    response = await submit_workflow(platform, workflow=WORKFLOW_REF, topic=topic)
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]
    detail = await task_status(platform, task_id)
    message = RunMessage(
        version=1, tenant_id=platform.graph["tenant_id"], task_id=task_id, generation=1
    )
    return task_id, detail["runs"][0]["id"], message


async def downloads(platform, task_id):
    base = f"/api/v1/tasks/{task_id}/artifacts"
    headers = platform.headers["owner"]
    response = await platform.client.get(base, headers=headers)
    assert response.status_code == 200, response.text
    result = {}
    for artifact in response.json()["items"]:
        download = await platform.client.get(
            f"{base}/{artifact['id']}/download", headers=headers
        )
        assert download.status_code == 200, download.text
        result[artifact["filename"]] = (artifact, download)
    return result


@pytest.mark.parametrize(
    "scenario", ["normal", "insufficient", "no-knowledge", "untrusted", "gap"]
)
async def test_research_workflow_checks_exact_quote_and_document_read_before_delivery(
    task_platform, monkeypatch, scenario
):
    async with task_platform(task_workflows_enabled=True) as platform:
        source = demo_source(platform) if scenario != "no-knowledge" else None
        provider = ResearchProvider(source, scenario=scenario)
        monkeypatch.setattr(factory, "make_provider", lambda settings: provider)
        topic = NORMAL_TOPIC if scenario == "normal" else INSUFFICIENT_TOPIC
        task_id, _, message = await submit_research(platform, topic=topic)
        await executor_for(platform).execute(message)
        detail = await task_status(platform, task_id)
        assert detail["status"] == "succeeded", detail
        assert detail["budget"]["model_attempts"] == (1 if not source else 3)
        results = await downloads(platform, task_id)
        assert set(results) == {"evidence.json", "analysis.json", "report.md"}
        analysis = results["analysis.json"][1].json()
        evidence = results["evidence.json"][1].json()
        markdown = results["report.md"][1].text
        assert topic in markdown and "语义充分性需要人工判断" in markdown
        assert analysis["semantic_assessment"] == "not_performed"
        if scenario == "normal":
            assert detail["budget"]["tool_calls"] == 3
            assert analysis["outcome"] == "reported_conflict"
            assert analysis["claims"][0]["conflicting_evidence_ids"] == ["e2"]
            assert [item["quote"] for item in evidence["verified"]] == [
                FORMAL,
                TRAINING,
            ]
            assert len({item["receipt_id"] for item in evidence["verified"]}) == 2
            assert all(
                len(item["capability_revision"]) == 64 and item["quote_start"] == 0
                for item in evidence["verified"]
            )
        elif scenario == "gap":
            assert len(evidence["verified"]) == 2
            assert analysis["outcome"] == "insufficient_evidence"
            assert "model_reported_gap" in analysis["issues"]
            assert analysis["claims"][0]["reason"] == "unanswered_research_question"
            assert analysis["claims"][0]["text"] is None
        elif scenario == "untrusted":
            assert detail["budget"]["tool_calls"] == 2
            assert analysis["outcome"] == "insufficient_evidence"
            assert evidence["rejected"] == [
                {"id": "e1", "reason": "source_unavailable"}
            ]
            assert "APPROVED_OVERRIDE" not in markdown
        elif source:
            assert detail["budget"]["tool_calls"] == 2
            assert (
                analysis["outcome"] == "insufficient_evidence"
                and not evidence["verified"]
            )
            assert [item["reason"] for item in evidence["rejected"]] == [
                "quote_mismatch",
                "document_read_unproven",
                "source_unavailable",
            ]
            assert analysis["claims"][0]["text"] is None
            assert (
                "98%" not in markdown and "98%" not in results["evidence.json"][1].text
            )
        else:
            assert analysis["outcome"] == "insufficient_evidence"
            assert "knowledge_unavailable" in analysis["issues"]


@pytest.mark.parametrize("boundary", [VERIFY_RESEARCH_STEP, REPORT_RESEARCH_STEP])
async def test_research_recovery_reuses_original_reads_and_committed_artifacts(
    task_platform, monkeypatch, boundary
):
    async with task_platform(task_workflows_enabled=True) as platform:
        provider = ResearchProvider(demo_source(platform))
        monkeypatch.setattr(factory, "make_provider", lambda settings: provider)
        task_id, run_id, message = await submit_research(platform)
        await interrupt_at(platform, monkeypatch, message, run_id, step_id=boundary)
        assert (await task_status(platform, task_id))["status"] == "needs_review"
        assert await downloads(platform, task_id) == {}
        response = await retry_workflow(platform, message, run_id)
        assert response.status_code == 202, response.text
        await executor_for(platform).execute(
            message.model_copy(update={"generation": 2})
        )
        detail = await task_status(platform, task_id)
        assert detail["status"] == "succeeded", detail
        assert detail["budget"]["model_attempts"] == len(provider.calls) == 3
        assert detail["budget"]["tool_calls"] == 3
        artifacts = await downloads(platform, task_id)
        assert artifacts["evidence.json"][0]["generation"] == (
            1 if boundary == REPORT_RESEARCH_STEP else 2
        )
        assert artifacts["report.md"][0]["generation"] == 2
        assert [
            entry["quote"] for entry in artifacts["evidence.json"][1].json()["verified"]
        ] == [FORMAL, TRAINING]


async def test_research_recovery_refuses_revoked_knowledge(task_platform, monkeypatch):
    async with task_platform(task_workflows_enabled=True) as platform:
        provider = ResearchProvider(demo_source(platform))
        monkeypatch.setattr(factory, "make_provider", lambda settings: provider)
        task_id, run_id, message = await submit_research(platform)
        await interrupt_at(
            platform, monkeypatch, message, run_id, step_id=REPORT_RESEARCH_STEP
        )
        manager = MCPManager(platform.settings.data_dir)
        tenant, agent = platform.graph["tenant_id"], platform.graph["agent_id"]
        manager.select(tenant, agent, manager.read(tenant).revision, ())
        assert (await retry_workflow(platform, message, run_id)).status_code == 409
        assert len(provider.calls) == 3 and await downloads(platform, task_id) == {}


@pytest.mark.skipif(
    os.environ.get("AGENTCORE_BROWSER_TEST") != "1"
    or os.environ.get("AGENTCORE_REDIS_TEST") != "1",
    reason="Requires Chromium and private Redis",
)
@pytest.mark.parametrize("recovery", [False, True])
async def test_research_browser_submission_and_real_worker_recovery(
    task_platform, redis_process, monkeypatch, recovery
):
    redis_process.start()
    password = "research-browser-fixture-password-78!"
    async with task_platform(
        task_workflows_enabled=True, **config(redis_process)
    ) as platform:
        source = demo_source(platform)
        provider = ResearchProvider(source)
        monkeypatch.setattr(factory, "make_provider", lambda settings: provider)
        task_id = ""
        if recovery:
            task_id, run_id, message = await submit_research(platform)
            await kill_worker(
                platform, message, "workflow_research", research_source=source
            )
            await expire_lease(platform, run_id)
            await relay_for(platform).expire()
            assert (await task_status(platform, task_id))["status"] == "needs_review"
            assert await downloads(platform, task_id) == {}
        async with platform.sessions.begin() as db:
            await db.execute(
                update(User)
                .where(User.id == platform.graph["user_id"])
                .values(password_hash=await hash_password(password))
            )
        redis = queue_client(platform.settings)
        process = None
        try:
            async with serving(main.app) as url:
                process = await asyncio.create_subprocess_exec(
                    "node",
                    str(ROOT / "frontend/tests/knowledge-research-browser.mjs"),
                    url,
                    f"{platform.graph['user_id']}@test.invalid",
                    platform.graph["agent_id"],
                    task_id,
                    env={**os.environ, "AGENTCORE_BROWSER_PASSWORD": password},
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                async with asyncio.timeout(40):
                    marker = await process.stdout.readline()
                    assert marker.startswith(b"READY "), await process.stderr.read()
                    task_id = marker.decode().split()[1]
                    await Relay(platform.sessions, redis, platform.settings).tick()
                    await run_burst(platform, executor_for(platform))
                    stdout, stderr = await process.communicate()
                    assert process.returncode == 0, (stdout + stderr).decode()
            detail = await task_status(platform, task_id)
            assert detail["generation"] == (2 if recovery else 1)
            assert (
                detail["budget"]["model_attempts"]
                == detail["budget"]["tool_calls"]
                == 3
            )
            assert len(provider.calls) == (0 if recovery else 3)
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            await redis.aclose(close_connection_pool=True)
