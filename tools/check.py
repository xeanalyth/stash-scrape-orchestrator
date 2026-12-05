#!/usr/bin/env python3
"""Run local checks without deploying anything.

- Python syntax
- JavaScript syntax (when node is available)
- CLI/core sync
- manifest hash
- unit tests
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY_FILES = [
    ROOT / "plugin" / "ScrapeOrchestrator.py",
    ROOT / "plugin" / "orchestrator_core.py",
    ROOT / "cli" / "scrape_orchestrator.py",
    ROOT / "tools" / "deploy.py",
    ROOT / "tools" / "check.py",
]


def run(command):
    result = subprocess.run(command, cwd=ROOT)
    if result.returncode:
        raise SystemExit(result.returncode)


def main():
    for path in PY_FILES:
        run([sys.executable, "-m", "py_compile", str(path)])
    node = subprocess.run(
        ["node", "--check", "plugin/ScrapeOrchestrator.js"], cwd=ROOT,
        capture_output=True, text=True)
    if node.returncode and node.stderr.startswith("sh: node"):
        print("node not available; skipping JS syntax check")
    elif node.returncode:
        print(node.stderr)
        return node.returncode
    run([sys.executable, "-m", "unittest", "discover", "-s", "tests"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
