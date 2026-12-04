"""Opt-in synthetic research acceptance using a real configured provider."""

import os

import pytest
from app.db.schema import ModelConfig
from sqlalchemy import update
from test_knowledge_research import (
    INSUFFICIENT_TOPIC,
    NORMAL_TOPIC,
    demo_source,
    downloads,
    submit_research,
)
from test_task_delivery_integration import task_status
from test_task_lifecycle_integration import executor_for
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform

database_factory = _database_factory
task_platform = _task_platform
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("AGENTCORE_RESEARCH_LIVE_TEST") != "1"
        or os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
        reason="Opt-in real model and disposable MySQL",
    ),
]


@pytest.mark.parametrize(
    "scenario, topic", [("normal", NORMAL_TOPIC), ("insufficient", INSUFFICIENT_TOPIC)]
)
async def test_live_research_model(task_platform, scenario, topic):
    provider = os.environ["AGENTCORE_RESEARCH_MODEL_PROVIDER"]
    model = os.environ["AGENTCORE_RESEARCH_MODEL_NAME"]
    endpoint = os.environ.get("AGENTCORE_RESEARCH_MODEL_ENDPOINT") or None
    async with task_platform(task_workflows_enabled=True) as platform:
        demo_source(platform)
        async with platform.sessions.begin() as db:
            await db.execute(
                update(ModelConfig)
                .where(ModelConfig.id == platform.graph["model_config_id"])
                .values(
                    provider=provider,
                    model=model,
                    base_url=endpoint,
                    temperature=0,
                    max_tokens=4096,
                    credential_ref="env:AGENTCORE_RESEARCH_MODEL_KEY",
                )
            )
        task_id, _, message = await submit_research(platform, topic=topic)
        await executor_for(platform).execute(message)
        detail = await task_status(platform, task_id)
        assert detail["status"] == "succeeded", {
            "status": detail["status"],
            "reason": detail["reason"],
            "steps": [(step["step_id"], step["state"]) for step in detail["steps"]],
            "budget": detail["budget"],
        }
        artifacts = await downloads(platform, task_id)
        analysis = artifacts["analysis.json"][1].json()
        evidence = artifacts["evidence.json"][1].json()
        print(
            f"{scenario}: provider={provider} model={model} outcome={analysis['outcome']} valid_quotes={len(evidence['verified'])} model_attempts={detail['budget']['model_attempts']} tool_calls={detail['budget']['tool_calls']}"
        )
        assert topic in artifacts["report.md"][1].text
        assert detail["budget"]["tool_calls"] > 0
        if scenario == "normal":
            assert analysis["outcome"] in {"citations_checked", "reported_conflict"}
            assert any(
                item["document_id"]
                in {"atlas-import-spec", "atlas-release-notes", "atlas-testing-matrix"}
                for item in evidence["verified"]
            )
            assert all(
                value in artifacts["report.md"][1].text for value in ("2,000", "5,000")
            )
        else:
            assert analysis["outcome"] == "insufficient_evidence"
            assert not any(claim["text"] for claim in analysis["claims"])
