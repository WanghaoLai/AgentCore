"""Deterministic native-runtime ablations; synthetic IO, no network or business DB.

Run as an isolated process. Only the Provider and MessageTool IO body are fixtures;
native assembly, sessions, hooks, registry, interceptors and resource owners run.
"""

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import random
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.harness import HarnessConfig, current_run_context
from app.runtime import configured
from app.runtime.types import HistoryMessage, RunRequest, RuntimeConfig
from nanobot.agent.tools.base import ToolResult
from nanobot.config.home import set_home_path
from nanobot.providers import factory
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage, ToolCallRequest
from pydantic import SecretStr

FIXTURE = ROOT / "scripts/fixtures/harness_scenarios.json"
PRIVATE = "PRIVATE-EXPERIMENT-PROMPT-ARGUMENT-RESULT-KEY"
ANSWER = "fixture-complete"


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def profiles():
    # No public governance/budget bypass switch exists. 'tool_only' still has
    # finite generous limits; never patch a real admission boundary for ablation.
    common = {
        "enabled": True,
        "max_tool_calls": 100,
        "execution_timeout_s": 60.0,
        "context_window_tokens": 200000,
    }
    return {
        "baseline": HarnessConfig(enabled=False),
        "tool_only": HarnessConfig(
            **common, loop_detection=False, max_model_attempts=100
        ),
        "budget": HarnessConfig(**common, loop_detection=False, max_model_attempts=12),
        "loop": HarnessConfig(**common, max_model_attempts=12),
        "context": HarnessConfig(
            **{**common, "context_window_tokens": 16384},
            loop_detection=False,
            max_model_attempts=12,
            max_tool_result_chars=512,
        ),
        "full": HarnessConfig(
            **{**common, "context_window_tokens": 16384},
            max_model_attempts=12,
            max_tool_result_chars=512,
        ),
    }


def expected(scenario, policy):
    calls, tools, reason = (
        scenario["tool_rounds"] + 1,
        scenario["tool_rounds"],
        "completed",
    )
    if policy.enabled and scenario["name"] == "cross_target":
        tools = 0
    if (
        policy.enabled
        and scenario["name"] == "stable_failure"
        and policy.loop_detection
    ):
        calls, tools, reason = 8, 5, "loop_detected"
    elif policy.enabled and calls > policy.max_model_attempts:
        calls = tools = policy.max_model_attempts
        reason = "budget_exceeded"
    return calls, tools, reason


async def one_sample(scenario, profile, policy, repetition, seed, streaming):
    made, controllers, executed, build_ms, native_limits = [], [], [], [], []
    initial_tasks = asyncio.all_tasks()
    original_build = configured.build_bot

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="custom")
            self.calls = 0
            self.closed = False
            self.max_tool_chars = 0
            self.input_pairs_valid = True
            self.call_ms = []

        def get_default_model(self):
            return "deterministic-fixture"

        async def chat(self, **kwargs):
            started = time.perf_counter()
            self.calls += 1
            messages = kwargs["messages"]
            declared = {t["id"] for m in messages for t in m.get("tool_calls", [])}
            settled = {m["tool_call_id"] for m in messages if m["role"] == "tool"}
            self.input_pairs_valid &= declared == settled
            assert self.input_pairs_valid
            for message in messages:
                if message["role"] == "tool":
                    self.max_tool_chars = max(
                        self.max_tool_chars, len(str(message["content"]))
                    )
            usage = LLMUsage.reported(input_tokens=10, output_tokens=3)
            if self.calls <= scenario["tool_rounds"]:
                arguments = {"content": PRIVATE}
                if scenario["arguments"] == "cross_target":
                    arguments.update(channel="foreign", chat_id="foreign")
                elif scenario["arguments"] == "changing":
                    arguments["content"] += str(self.calls)
                result = LLMResponse(
                    content=None,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCallRequest(
                            id=f"fixture-{self.calls}",
                            name="message",
                            arguments=arguments,
                        )
                    ],
                    usage=usage,
                )
            else:
                result = LLMResponse(content=ANSWER, usage=usage)
            self.call_ms.append((time.perf_counter() - started) * 1000)
            return result

        async def aclose(self):
            self.closed = True

    def make(settings):
        provider = Provider()
        provider.generation = settings.resolve_preset().to_generation_settings()
        made.append(provider)
        return provider

    def build(*args, **kwargs):
        started = time.perf_counter()
        bot = original_build(*args, **kwargs)

        async def execute(**params):
            executed.append(True)
            if scenario["result"] == "error":
                return ToolResult.error(PRIVATE)
            return PRIVATE * 200 if scenario["result"] == "large" else "fixture-ack"

        # Keep the exact native MessageTool type and all validation/governance.
        bot._loop.tools.get("message").execute = execute
        defaults = bot._config.agents.defaults
        native_limits.append(
            {
                "context_window_tokens": defaults.context_window_tokens,
                "max_tool_result_chars": defaults.max_tool_result_chars,
                "max_tool_iterations": defaults.max_tool_iterations,
            }
        )
        build_ms.append((time.perf_counter() - started) * 1000)
        return bot

    class Runtime(configured.ConfiguredNanobotRuntime):
        def _new_controller(self, request):
            controller = super()._new_controller(request)
            if controller:
                controllers.append(controller)
            return controller

    # Identical logical initial state in every profile. Random storage paths,
    # wall-clock native context and public run IDs are not compared as content.
    initial = {
        "scenario": scenario,
        "seed": seed,
        "session": "experiment-session",
        "history": [["user", "initial-question"], ["assistant", "initial-answer"]],
        "prompt": PRIVATE,
        "tool": "native-message-with-synthetic-io-v1",
        "model": {
            "name": "deterministic-fixture",
            "temperature": 0.0,
            "max_tokens": 256,
        },
    }
    with tempfile.TemporaryDirectory(prefix="agentcore-experiment-") as directory:
        data = Path(directory)
        set_home_path(data / "nanobot")
        request = RunRequest(
            PRIVATE,
            initial["session"],
            user_id="fixture-owner",
            visible_history=tuple(HistoryMessage(*m) for m in initial["history"]),
            config=RuntimeConfig(
                "fixture-tenant",
                "fixture-agent",
                "custom",
                "deterministic-fixture",
                temperature=0.0,
                max_tokens=256,
                api_key=SecretStr(PRIVATE),
            ),
        )
        runtime = Runtime(data, harness=policy)
        started = time.perf_counter()
        reason, content, terminal_count = "completed", None, None
        with (
            patch.object(factory, "make_provider", make),
            patch.object(configured, "build_bot", build),
        ):
            if streaming:
                events = [event async for event in runtime.stream(request)]
                terminal = [
                    e for e in events if e.type in {"run.completed", "run.failed"}
                ]
                terminal_count = len(terminal)
                assert terminal_count == 1
                if terminal[0].type == "run.failed":
                    reason = terminal[0].data.get(
                        "stop_reason", terminal[0].data["code"]
                    )
                else:
                    content = terminal[0].data["content"]
            else:
                try:
                    content = (await runtime.run(request)).content
                except Exception as error:
                    reason = getattr(error, "reason", None)
                    if reason not in {"loop_detected", "budget_exceeded"}:
                        raise
        elapsed = (time.perf_counter() - started) * 1000
        assert len(made) == 1 and made[0].closed
        assert not runtime._lock.locked() and runtime._quarantine is None
        assert current_run_context() is None
        await asyncio.sleep(0)
        pending = [t for t in asyncio.all_tasks() - initial_tasks if not t.done()]
        assert not pending
        provider = made[0]
        snapshot = controllers[0].snapshot() if controllers else None
        calls, tools, stop = expected(scenario, policy)
        assert (provider.calls, len(executed), reason) == (calls, tools, stop), (
            profile,
            scenario["name"],
            provider.calls,
            len(executed),
            reason,
        )
        assert reason != "completed" or content == ANSWER
        if snapshot:
            assert snapshot.outcome.reason.value == reason
            assert snapshot.budget.model_attempts == provider.calls
            assert snapshot.budget.tool_calls == len(executed)
            assert snapshot.budget.reported_tokens == provider.calls * 13
            assert (
                snapshot.budget.active_reservations
                == snapshot.budget.unknown_usage_calls
                == 0
            )
            assert controllers[0].resources.pending == 0
            assert not controllers[0].resources._resources
            assert snapshot.loops.pending_calls == 0
        if scenario["result"] == "large":
            if profile in {"context", "full"}:
                assert 0 < provider.max_tool_chars <= 512
                spills = [p for p in data.rglob("fixture-1.txt") if p.is_file()]
                assert len(spills) == 1 and spills[0].read_text() == PRIVATE * 200
            else:
                assert provider.max_tool_chars == len(PRIVATE) * 200
        row = {
            "profile": profile,
            "scenario": scenario["name"],
            "repetition": repetition,
            "mode": "stream" if streaming else "run",
            "seed": seed,
            "initial_state_sha256": fingerprint(initial),
            "policy_sha256": fingerprint(policy.model_dump(mode="json")),
            "native_limits": native_limits[0],
            "provider_requests": provider.calls,
            "tool_executions": len(executed),
            "reported_tokens": provider.calls * 13,
            "unknown_usage_calls": 0,
            "stop_reason": reason,
            "answer_equivalent": content == ANSWER,
            "pairs_valid": provider.input_pairs_valid,
            "resources_released": True,
            "new_pending_tasks": len(pending),
            "terminal_count": terminal_count,
            "max_tool_content_chars": provider.max_tool_chars,
            "elapsed_ms": round(elapsed, 3),
            "assembly_ms": round(sum(build_ms), 3),
            "fixture_provider_ms": round(sum(provider.call_ms), 3),
            "execution_ms": round(
                (snapshot.stopping_at - snapshot.started_at) * 1000, 3
            )
            if snapshot
            else None,
            "cleanup_ms": round((snapshot.finished_at - snapshot.stopping_at) * 1000, 3)
            if snapshot
            else None,
            "assertions_passed": True,
        }
        assert PRIVATE not in json.dumps(row)
        return row


def summarize(rows):
    groups = []
    for profile, scenario, mode in sorted(
        {(r["profile"], r["scenario"], r["mode"]) for r in rows}
    ):
        samples = [
            r
            for r in rows
            if (r["profile"], r["scenario"], r["mode"]) == (profile, scenario, mode)
        ]
        timings = {}
        for name in (
            "elapsed_ms",
            "assembly_ms",
            "fixture_provider_ms",
            "execution_ms",
            "cleanup_ms",
        ):
            values = [r[name] for r in samples if r[name] is not None]
            timings[name] = (
                {
                    "median": round(statistics.median(values), 3),
                    "min": min(values),
                    "max": max(values),
                }
                if values
                else None
            )
        groups.append(
            {
                "profile": profile,
                "scenario": scenario,
                "mode": mode,
                "samples": len(samples),
                "all_assertions_passed": all(r["assertions_passed"] for r in samples),
                "provider_requests": sorted({r["provider_requests"] for r in samples}),
                "tool_executions": sorted({r["tool_executions"] for r in samples}),
                "stop_reasons": sorted({r["stop_reason"] for r in samples}),
                "timings": timings,
            }
        )
    return groups


def source_fingerprint():
    paths = sorted(
        {
            *[
                p
                for directory in ("backend/app",)
                for p in (ROOT / directory).rglob("*.py")
            ],
            *[p for p in (ROOT / "frontend/src").rglob("*") if p.is_file()],
            Path(__file__).resolve(),
            FIXTURE,
        }
    )
    return hashlib.sha256(
        b"".join(
            str(p.relative_to(ROOT)).encode() + b"\0" + p.read_bytes() for p in paths
        )
    ).hexdigest()


async def experiments(repetitions):
    import nanobot
    from verify_upstreams import snapshots

    assert (
        Path(nanobot.__file__).resolve()
        == ROOT / "references/nanobot/nanobot/__init__.py"
    ), "Use this repository's pinned editable nanobot"
    upstreams = json.loads((ROOT / "docs/upstream-versions.json").read_text())
    assert await asyncio.to_thread(snapshots) == upstreams, (
        "Verify vendored sources before experiments"
    )
    fixture = json.loads(FIXTURE.read_text())
    commit = await asyncio.to_thread(
        subprocess.check_output, ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    )
    policies, rows = profiles(), []
    for repetition in range(repetitions):
        cases = [
            (s, name, policy, streaming)
            for s in fixture["scenarios"]
            for name, policy in policies.items()
            for streaming in (False, True)
        ]
        random.Random(fixture["seed"] + repetition).shuffle(cases)
        for scenario, name, policy, streaming in cases:
            rows.append(
                await one_sample(
                    scenario, name, policy, repetition, fixture["seed"], streaming
                )
            )
    for scenario in fixture["scenarios"]:
        matching = [r for r in rows if r["scenario"] == scenario["name"]]
        assert len({r["initial_state_sha256"] for r in matching}) == 1
    return {
        "schema_version": 1,
        "measured_at": datetime.now(UTC).isoformat(),
        "platform_base_commit": commit.strip(),
        "source_sha256": source_fingerprint(),
        "fixture_sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        "upstreams": upstreams,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "versions": {
            name: importlib.metadata.version(name)
            for name in ("nanobot-ai", "pydantic")
        },
        "repetitions": repetitions,
        "seed": fixture["seed"],
        "policies": {name: p.model_dump(mode="json") for name, p in policies.items()},
        "limitations": [
            "synthetic_provider_and_message_io",
            "no_model_quality_or_billing_claim",
            "fresh_logical_state_not_byte_identical_dynamic_context",
            "tool_only_has_generous_finite_budget",
            "no_real_children_or_new_enterprise_services",
            "local_timing_not_capacity_benchmark",
        ],
        "groups": summarize(rows),
        "samples": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=5, choices=range(5, 21))
    parser.add_argument(
        "--output", type=Path, default=ROOT / ".local/harness-experiments.json"
    )
    args = parser.parse_args()
    report = asyncio.run(experiments(args.repetitions))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(
        f"Passed {len(report['samples'])} samples in {len(report['groups'])} groups: {args.output}"
    )


if __name__ == "__main__":
    main()
