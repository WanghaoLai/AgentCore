"""Hash the tracked vendored snapshots without modifying the reference projects."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs/upstream-versions.json"
PROJECTS = ("nanobot", "learn-claude-code", "deer-flow")


def snapshots():
    result = {}
    for project in PROJECTS:
        prefix = f"references/{project}"
        names = (
            subprocess.check_output(["git", "ls-files", "-z", "--", prefix], cwd=ROOT)
            .decode()
            .split("\0")
        )
        digest = hashlib.sha256()
        count = 0
        for name in sorted(filter(None, names)):
            path = ROOT / name
            digest.update(name.encode() + b"\0" + path.read_bytes() + b"\0")
            count += 1
        result[project] = {
            "tracked_files": count,
            "sha256": digest.hexdigest(),
            "license": "MIT",
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    current = snapshots()
    if args.write:
        MANIFEST.write_text(json.dumps(current, indent=2) + "\n")
    elif current != json.loads(MANIFEST.read_text()):
        raise SystemExit("Vendored source differs from recorded snapshot")
    print("All three vendored source snapshots verified")


if __name__ == "__main__":
    main()
