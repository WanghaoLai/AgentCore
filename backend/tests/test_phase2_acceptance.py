"""Phase 2 deterministic ablations and combined failures on the actual SDK."""

import ast
import asyncio
import json
import re
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import pytest
from app.harness import HarnessConfig, current_run_context, current_run_controller
from app.observability.service import Observability, RunTrace
from app.runtime import configured
from app.runtime.types import RunRequest, RuntimeConfig
from app.settings import Settings
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage, ToolCallRequest
from pydantic import SecretStr

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = "PRIVATE-COMBINED-OBSERVER-TOOL-CLEANUP-FAILURE"


def test_isolated_native_ablation_matrix_and_safe_reproducible_report(tmp_path):
    output = tmp_path / "experiments.json"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/harness_experiments.py"),
            "--output",
            str(output),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(output.read_text())
    archived = json.loads((ROOT / "docs/baselines/phase2.json").read_text())
    assert report["source_sha256"] == archived["source_sha256"], (
        "Regenerate the Phase 2 baseline after source changes"
    )
    assert report["repetitions"] == 5 and len(report["samples"]) == 420
    assert len(report["groups"]) == 84
    assert all(
        g["samples"] == 5 and g["all_assertions_passed"] for g in report["groups"]
    )
    rows = report["samples"]
    assert all(r["pairs_valid"] and r["resources_released"] for r in rows)
    assert all(r["terminal_count"] == 1 for r in rows if r["mode"] == "stream")
    for scenario in {r["scenario"] for r in rows}:
        assert (
            len({r["initial_state_sha256"] for r in rows if r["scenario"] == scenario})
            == 1
        )
    for row in rows:
        if row["scenario"] == "cross_target":
            assert row["tool_executions"] == (1 if row["profile"] == "baseline" else 0)
        if row["scenario"] == "stable_failure" and row["profile"] == "full":
            assert row["provider_requests"] == 8 and row["tool_executions"] == 5
            assert row["stop_reason"] == "loop_detected"
        if row["scenario"] == "repeated_writes" and row["profile"] == "full":
            assert row["stop_reason"] == "budget_exceeded"
        if row["scenario"] in {
            "plain",
            "normal_tool",
            "changing_arguments",
            "large_result",
        }:
            assert row["answer_equivalent"] and row["stop_reason"] == "completed"
        if row["scenario"] == "large_result" and row["profile"] in {"context", "full"}:
            assert 0 < row["max_tool_content_chars"] <= 512
    assert "PRIVATE-EXPERIMENT" not in output.read_text()
    assert (
        "api_key" not in output.read_text()
        and "fixture-1.txt" not in output.read_text()
    )


def test_acceptance_matrix_points_to_real_tests_and_covers_all_dimensions():
    document = (ROOT / "docs/phase2-acceptance.md").read_text()
    assert re.findall(r"^\| (P\d+) ", document, re.MULTILINE) == [
        f"P{i:02}" for i in range(1, 11)
    ]
    references = re.findall(r"\]\(\.\./(backend/tests/[^)#]+)#(test_[^)]+)\)", document)
    assert len(references) >= 35
    for file, symbol in references:
        tree = ast.parse((ROOT / file).read_text())
        assert any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == symbol
            for node in tree.body
        ), (file, symbol)


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("mode", ["budget_cleanup", "cancel_cleanup", "deadline"])
def test_combined_telemetry_failure_preserves_stop_and_resource_ownership(
    tmp_path, monkeypatch, caplog, mode, streaming
):
    from app.harness.progress import RunProgress
    from nanobot.providers import factory

    def broken_budget_projection(*args):
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(RunProgress, "budget", broken_budget_projection)

    async def scenario():
        made, bodies, spans, traces = [], [], [], []
        entered, release = asyncio.Event(), asyncio.Event()

        class Provider(LLMProvider):
            def __init__(self):
                super().__init__(provider_name="custom")
                self.controller = current_run_controller()
                self.calls = 0
                self.closed = False

            def get_default_model(self):
                return "fixture-model"

            async def chat(self, **kwargs):
                self.calls += 1
                if mode == "deadline":
                    entered.set()
                    await release.wait()
                return LLMResponse(
                    content=None,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCallRequest(
                            id=f"fixture-{self.calls}",
                            name="message",
                            arguments={"content": "fixture"},
                        )
                    ],
                    usage=LLMUsage.reported(input_tokens=10, output_tokens=3),
                )

            async def aclose(self):
                if mode != "deadline":
                    await release.wait()
                self.closed = True

        def make(settings):
            provider = Provider()
            made.append(provider)
            return provider

        monkeypatch.setattr(factory, "make_provider", make)
        original = configured.build_bot

        def build(*args, **kwargs):
            bot = original(*args, **kwargs)

            async def execute(**params):
                bodies.append(True)
                if mode == "cancel_cleanup":
                    entered.set()
                    await release.wait()
                return "fixture-ack"

            bot._loop.tools.get("message").execute = execute
            return bot

        monkeypatch.setattr(configured, "build_bot", build)

        class Span:
            def __init__(self):
                self.ends = 0
                self.metadata = {}

            def update(self, *, metadata, **kwargs):
                self.metadata.update(metadata)

            def end(self):
                self.ends += 1

        class BrokenTrace(RunTrace):
            def tool_start(self, *args):
                super().tool_start(*args)
                raise RuntimeError(PRIVATE)

            def tool_end(self, *args):
                super().tool_end(*args)
                raise RuntimeError(PRIVATE)

            def harness_summary(self, *args, **kwargs):
                super().harness_summary(*args, **kwargs)
                raise RuntimeError(PRIVATE)

        observation = Observability(
            Settings(_env_file=None, observability_enabled=False), key="fixture"
        )

        def start(request):
            trace = BrokenTrace(observation, request)
            trace.span = Span()

            def child(kind):
                span = Span()
                spans.append(span)
                return span

            trace.child = child
            traces.append(trace)
            return trace

        observation.start = start
        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path,
            observability=observation,
            harness=HarnessConfig(
                enabled=True,
                max_model_attempts=1,
                execution_timeout_s=0.15 if mode == "deadline" else 2.0,
                cleanup_timeout_s=0.03 if mode != "deadline" else 1.0,
            ),
        )
        request = RunRequest(
            "fixture",
            "fixture-session",
            user_id="owner",
            config=RuntimeConfig(
                "tenant",
                "agent",
                "custom",
                "fixture-model",
                api_key=SecretStr("synthetic"),
            ),
        )

        async def consume():
            if streaming:
                return [e async for e in runtime.stream(request)]
            return await runtime.run(request)

        task = asyncio.create_task(consume())
        expected = {
            "budget_cleanup": "budget_exceeded",
            "cancel_cleanup": "cancelled",
            "deadline": "deadline_exceeded",
        }[mode]
        try:
            if mode == "cancel_cleanup":
                await asyncio.wait_for(entered.wait(), 3)
                task.cancel()
            if mode == "cancel_cleanup":
                # Cleanup errors remain visible to the transport closer. The
                # immutable owner outcome must still preserve cancellation.
                with pytest.raises(Exception) as error:
                    await asyncio.wait_for(task, 3)
                assert getattr(error.value, "reason", None) == (
                    "cleanup_timeout" if streaming else "cancelled"
                )
            elif streaming:
                events = await asyncio.wait_for(task, 3)
                terminals = [
                    e for e in events if e.type in {"run.completed", "run.failed"}
                ]
                assert len(terminals) == 1 and terminals[0].data["code"] == expected
                assert PRIVATE not in json.dumps([e.data for e in events])
            else:
                with pytest.raises(Exception) as error:
                    await asyncio.wait_for(task, 3)
                assert getattr(error.value, "reason", None) == expected
            run = made[0].controller
            snapshot = run.snapshot()
            assert snapshot.outcome.reason.value == expected
            assert snapshot.cleanup_failed == (mode != "deadline")
            assert len(made) == made[0].calls == 1
            assert len(bodies) == (0 if mode == "deadline" else 1)
            assert all(s.ends == 1 for s in spans)
            assert traces[0].span.ends == 1 and not traces[0].tools
            assert snapshot.lifecycle.observer_failures >= 1
            assert snapshot.budget.active_reservations == 0
            assert snapshot.budget.unknown_usage_calls == (
                1 if mode == "deadline" else 0
            )
            assert not runtime._lock.locked() and current_run_context() is None
            if mode != "deadline":
                assert runtime._quarantine is run.resources and run.resources._resources
                # An unrelated flag change cannot release poisoned resources.
                runtime.harness = HarnessConfig(enabled=False)
                from app.harness.resources import WorkerUnavailable

                with pytest.raises(WorkerUnavailable):
                    await runtime.run(request)
                assert len(made) == 1
            else:
                assert runtime._quarantine is None and made[0].closed
                assert run.resources.pending == 0 and not run.resources._resources
        finally:
            release.set()
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            for provider in made:
                await provider.aclose()
                pending = tuple(provider.controller.resources._tasks)
                if pending:
                    await asyncio.wait(pending, timeout=1)

    asyncio.run(scenario())
    assert PRIVATE not in caplog.text
