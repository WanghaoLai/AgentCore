"""Check Phase 4 audit citations and the pinned SDK's admission and recovery seams."""

import ast
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from test_phase2_source_audit import real_sdk_probe, source_tree

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs/phase4-task4.1.md"
ROADMAP = ROOT / "docs/architecture/AgentCore_Redesign_Roadmap.md"
PHASE42 = ROOT / "docs/phase4/Phase_4_2_Unified_Security_Governance.md"
PHASE43 = ROOT / "docs/phase4/Phase_4_3_Data_Lifecycle_Management.md"
PHASE44 = ROOT / "docs/phase4/Phase_4_4_Task_Review_Management.md"
PHASE45 = ROOT / "docs/phase4/Phase_4_5_Final_Acceptance.md"


def test_phase4_audit_evidence_matches_current_symbols_and_links():
    document = AUDIT.read_text()
    anchors = re.findall(
        r"\| (E\d+) \| \[[^\]]+\]\(\.\./([^#)]+)#L(\d+)\) \| \x60([^\x60]+)\x60 \|",
        document,
    )
    assert [key for key, *_ in anchors] == [f"E{n:02}" for n in range(1, 17)]
    for key, path, line, symbol in anchors:
        node = source_symbol(source_tree(path), symbol)
        assert node.lineno == int(line), f"{key}: {path}:{symbol}"
    assert_local_links(AUDIT, document)


def source_symbol(node, symbol):
    for part in symbol.split("."):
        node = next(
            (
                child
                for child in node.body
                if isinstance(
                    child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                )
                and child.name == part
            ),
            None,
        )
        assert node is not None, symbol
    return node


def assert_local_links(document_path, document):
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", document):
        parts = urlsplit(target)
        if parts.scheme or not parts.path:
            continue
        path = (document_path.parent / unquote(parts.path)).resolve()
        assert path.is_relative_to(ROOT) and path.is_file(), target
        if re.fullmatch(r"L\d+", parts.fragment):
            assert 1 <= int(parts.fragment[1:]) <= len(path.read_text().splitlines())


def test_redesign_roadmap_links_and_nanobot_patch_symbols():
    document = ROADMAP.read_text()
    assert_local_links(ROADMAP, document)
    patch_table = document.split(
        "| 补丁 | 修改文件与当前符号 | 实际用途、后续处置 |\n", 1
    )[1]
    patch_table = patch_table.split("\n\n", 1)[0]
    patches = re.findall(
        r"^\| [^|]+ \| \[[^\]]+\]\(([^)]+)\) · ([^|]+) \|",
        patch_table,
        re.MULTILINE,
    )
    patch_paths = {path for path, _ in patches}
    assert len(patches) == len(patch_paths) == 10
    for path, symbols in patches:
        source_path = (ROADMAP.parent / path).resolve().relative_to(ROOT)
        assert source_path.is_relative_to("references/nanobot/nanobot")
        tree = source_tree(str(source_path))
        names = re.findall(r"`([\w.]+)`", symbols)
        assert names, source_path
        for name in names:
            source_symbol(tree, name)


def test_phase42_report_links():
    assert_local_links(PHASE42, PHASE42.read_text())


def test_phase43_report_links():
    assert_local_links(PHASE43, PHASE43.read_text())


def test_phase44_report_links():
    assert_local_links(PHASE44, PHASE44.read_text())


def test_phase45_report_links():
    assert_local_links(PHASE45, PHASE45.read_text())


def test_pinned_registry_rechecks_prepared_object_and_honors_admission():
    real_sdk_probe("""
        import asyncio
        from nanobot.agent.tools.base import Tool
        from nanobot.agent.tools.registry import ToolExecutionAborted, ToolRegistry

        class Probe(Tool):
            name = "approval_audit_probe"
            description = "In-memory counter"
            parameters = {
                "type": "object",
                "properties": {"value": {"type": "integer"}},
                "required": ["value"],
                "additionalProperties": False,
            }

            def __init__(self):
                self.calls = 0

            async def execute(self, **params):
                self.calls += 1
                return params["value"]

        async def scenario():
            tool = Probe()
            allow = False
            admitted_ids = []

            async def control(candidate, arguments, call_id):
                admitted_ids.append(call_id)
                if not allow:
                    raise ToolExecutionAborted("fixture admission refused")
                return await candidate.execute(**arguments)

            registry = ToolRegistry(execution_interceptor=control)
            registry.register(tool)
            candidate, arguments, error = registry.prepare_call(tool.name, {"value": 7})
            assert candidate is tool and arguments == {"value": 7} and error is None
            try:
                await registry.execute_prepared(candidate, arguments, call_id="denied")
            except ToolExecutionAborted:
                pass
            else:
                raise AssertionError("fixture rejection did not reach the tool caller")
            assert tool.calls == 0
            allow = True
            assert await registry.execute_prepared(candidate, arguments, call_id="accepted") == 7
            replacement = Probe()
            registry.register(replacement)
            try:
                await registry.execute_prepared(candidate, arguments, call_id="stale")
            except ToolExecutionAborted:
                pass
            else:
                raise AssertionError("replaced tool was executable")
            assert tool.calls == 1 and replacement.calls == 0
            assert admitted_ids == ["denied", "accepted"]

        asyncio.run(scenario())
    """)


def test_pinned_checkpoint_materializes_unknown_tool_outcome_once():
    real_sdk_probe("""
        from nanobot.session.manager import Session
        from nanobot.session.recovery import (
            RUNTIME_CHECKPOINT_KEY, restore_runtime_checkpoint,
            runtime_checkpoint_is_well_formed,
        )

        tool = {
            "id": "audit-pending-call",
            "type": "function",
            "function": {"name": "audit_tool", "arguments": "{}"},
        }
        pending = {
            "phase": "awaiting_tools",
            "preceding_messages": [],
            "assistant_message": {"role": "assistant", "content": None, "tool_calls": [tool]},
            "pending_tool_calls": [tool],
            "completed_tool_results": [],
        }
        state = Session(key="audit:pending")
        state.metadata[RUNTIME_CHECKPOINT_KEY] = pending

        assert runtime_checkpoint_is_well_formed(pending)
        assert restore_runtime_checkpoint(state)
        assert RUNTIME_CHECKPOINT_KEY not in state.metadata
        assistant, outcome = state.messages
        assert assistant["tool_calls"][0]["id"] == outcome["tool_call_id"] == tool["id"]
        assert outcome["role"] == "tool" and outcome["_recovery_interrupted"]
        assert "outcome is unknown" in outcome["content"]
        assert restore_runtime_checkpoint(state) is False
        assert len(state.messages) == 2
    """)
