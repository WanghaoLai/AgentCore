"""Run the Phase 3 drills with isolated MySQL, Redis and Chromium fixtures."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]


def drill_environment(database, redis_server, environ):
    if not database.enabled or database.user is None:
        raise ValueError("Configure a local MySQL test account first.")
    if database.host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Fault drills require local MySQL.")
    redis_server = (
        redis_server
        or environ.get("AGENTCORE_REDIS_SERVER")
        or shutil.which("redis-server")
    )
    if (
        not redis_server
        or not Path(redis_server).is_file()
        or not os.access(redis_server, os.X_OK)
    ):
        raise ValueError(
            "Provide an executable via --redis-server or AGENTCORE_REDIS_SERVER."
        )
    environment = {
        key: value
        for key, value in environ.items()
        if not key.startswith("TASK_") and key not in {"HARNESS", "PYTEST_ADDOPTS"}
    }
    environment.update(
        {
            "AGENTCORE_MYSQL_TEST": "1",
            "AGENTCORE_REDIS_TEST": "1",
            "AGENTCORE_BROWSER_TEST": "1",
            "AGENTCORE_REDIS_SERVER": str(Path(redis_server).resolve()),
            "VITE_DATA_MODE": "api",
            "VITE_API_BASE_URL": "/api/v1",
            "PLAYWRIGHT_BROWSERS_PATH": environ.get(
                "PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".local/playwright")
            ),
        }
    )
    return environment


def junit_totals(path):
    # Pytest writes this report in the runner's own temporary directory.
    root = ElementTree.parse(path).getroot()
    counts = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    for suite in suites:
        for key in counts:
            counts[key] += int(suite.get(key, 0))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--full", action="store_true", help="Also run the entire repository regression."
    )
    parser.add_argument(
        "--redis-server", metavar="PATH", help="Override the local Redis test binary."
    )
    parser.add_argument(
        "--output", type=Path, help="Write only aggregate test counters to JSON."
    )
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "backend"))
    from app.db.settings import DatabaseSettings
    from pydantic import ValidationError

    try:
        environment = drill_environment(
            DatabaseSettings(), args.redis_server, os.environ
        )
    except ValidationError:
        parser.error("MySQL configuration is invalid.")
    except ValueError as error:
        parser.error(str(error))
    if shutil.which("npm") is None:
        parser.error("npm is required to build the Vue app for Chromium.")

    mode = "full" if args.full else "phase3"
    report = {"mode": mode, "checks": {}}

    def check(name, command):
        result = subprocess.run(command, cwd=ROOT, env=environment, check=False)
        report["checks"][name] = result.returncode == 0
        return result.returncode == 0

    def validate():
        if not check("frontend_build", ["npm", "--prefix", "frontend", "run", "build"]):
            return False
        selection = (
            []
            if args.full
            else [
                str(path.relative_to(ROOT))
                for path in sorted((ROOT / "backend/tests").glob("test_task_*.py"))
            ]
        )
        with tempfile.TemporaryDirectory(prefix="agentcore-task-drills-") as directory:
            junit = Path(directory) / "pytest.xml"
            passed = check(
                "pytest",
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "--tb=short",
                    f"--junitxml={junit}",
                    *selection,
                ],
            )
            if junit.is_file():
                report["pytest"] = counts = junit_totals(junit)
                report["checks"]["no_skips"] = (
                    bool(counts["tests"]) and not counts["skipped"]
                )
            if not passed or not report["checks"].get("no_skips"):
                return False
        if args.full:
            for name, command in (
                ("frontend_tests", ["npm", "--prefix", "frontend", "test"]),
                (
                    "frontend_format",
                    ["npm", "--prefix", "frontend", "run", "format:check"],
                ),
                ("upstream_snapshots", [sys.executable, "scripts/verify_upstreams.py"]),
                (
                    "alembic_heads",
                    [
                        sys.executable,
                        "-m",
                        "alembic",
                        "-c",
                        "backend/alembic.ini",
                        "heads",
                    ],
                ),
            ):
                if not check(name, command):
                    return False
        return True

    report["passed"] = passed = validate()
    summary = json.dumps(report, indent=2, sort_keys=True)
    print(summary)
    if args.output:
        args.output.write_text(summary + "\n", encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
