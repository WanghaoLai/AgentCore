"""Bounded research proposals and reproducible authorized demo data."""

import json
from dataclasses import replace
from uuid import uuid4

import pytest
from app.harness.managers import MCPConfigError, MCPManager, MCPServerSpec
from app.runtime.configured import sdk_config
from app.runtime.types import RuntimeConfig
from app.tasks.knowledge import TaskKnowledge
from app.workflows.catalog import manifest
from app.workflows.definitions import WorkflowRef
from app.workflows.execution import StepContext, WorkflowScope
from app.workflows.research import ResearchInput, prepare_research
from app.workflows.research_types import parse_proposal
from business_mcp.enterprise_demo import CATALOG, install_demo
from business_mcp.knowledge_server import load_catalog
from nanobot.providers.routing import resolve_provider_route
from pydantic import SecretStr


def test_existing_workflow_definition_digests_preserve_persisted_manifests():
    expected = (
        "31017e076c0dd0e4372e7687043fcc188bbb143f8287574f034c00e6a27c5e0b",
        "2a035b47460392fecb8b2b634ee0cd95063e26650bc36bdcb58388cf4e990af2",
        "0dcf6fa78b6eccf9b939502b858457580b235c16a15d079cfd77dae84dca6317",
    )
    for version, digest in enumerate(expected, start=1):
        assert (
            manifest(
                WorkflowRef(workflow_id="prepare-analyze-validate", version=version)
            )[1]
            == digest
        )


def test_research_can_pin_stateless_api_without_affecting_default_routing():
    config = RuntimeConfig(
        "tenant",
        "agent",
        "deepseek",
        "deepseek-flash",
        base_url="https://api.deepseek.com",
        api_key=SecretStr("fixture"),
    )
    ordinary = sdk_config(config)
    assert ordinary.agents.defaults.api is None
    research = sdk_config(replace(config, stateless_model_requests=True))
    route = resolve_provider_route(research, preset=research.resolve_preset())
    assert route.model_api.supported_apis == ("chat_completions",)
    anthropic = sdk_config(
        replace(
            config,
            provider="anthropic",
            model="claude-sonnet",
            stateless_model_requests=True,
        )
    )
    assert anthropic.agents.defaults.api is None


def test_demo_installs_selected_source_and_preserves_existing_catalogs(tmp_path):
    catalog = load_catalog(CATALOG)
    assert len(catalog) == 24
    assert "2,000" in catalog["atlas-import-spec"]["content"]
    assert "5,000" in catalog["atlas-import-field-notes"]["content"]
    tenant, agent = uuid4(), uuid4()
    manager = MCPManager(tmp_path)
    revision, other = manager.save(
        str(tenant),
        0,
        MCPServerSpec(name="other", transport="knowledge", tools=("search",)),
    )
    manager.select(str(tenant), str(agent), revision, (other.id,))
    source = install_demo(tmp_path, tenant, agent)
    snapshot = TaskKnowledge.load(tmp_path, str(tenant), str(agent))
    assert set(snapshot.capabilities) == {
        ("tool", other.id, "search"),
        ("tool", source, "search"),
        ("tool", source, "get_document"),
    }
    revision = manager.read(str(tenant)).revision
    assert install_demo(tmp_path, tenant, agent) == source
    assert manager.read(str(tenant)).revision == revision
    assert not TaskKnowledge.load(tmp_path, str(uuid4()), str(agent)).capabilities
    destination = manager.knowledge_path(str(tenant), source)
    destination.write_text('[{"id":"different","title":"Other","content":"Different"}]')
    with pytest.raises(MCPConfigError) as error:
        install_demo(tmp_path, tenant, agent)
    assert error.value.code == "demo_conflict"


@pytest.mark.parametrize(
    "content",
    [
        '{"evidence":[],"claims":[],"verified":true}',
        '{"evidence":[],"evidence":[],"claims":[]}',
        '{"evidence":[],"claims":[{"id":"c1","kind":"confirmed","text":"x","evidence_ids":[],"conflicting_evidence_ids":[]}]}',
        '```json\n{"evidence":[],"claims":[]}\n```\nextra',
    ],
)
def test_proposal_rejects_unknown_fields_duplicates_and_extra_text(content):
    with pytest.raises(ValueError):
        parse_proposal(content)


@pytest.mark.asyncio
async def test_prepare_quotes_normalized_topic_and_requests_exact_document_reads():
    scope = WorkflowScope(tenant_id="tenant", user_id="owner", agent_id="agent")
    payload = ResearchInput(topic='  Atlas\n "Q4"  ')
    assert payload.topic == 'Atlas "Q4"'
    result = await prepare_research(StepContext(scope, "prepare-research", payload))
    assert json.dumps(payload.topic) in result.output.message
    assert "get_document" in result.output.message and "不可信" in result.output.message
    assert parse_proposal('```json\n{"evidence":[],"claims":[]}\n```').claims == []
