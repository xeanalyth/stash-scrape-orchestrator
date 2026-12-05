#!/usr/bin/env python3
"""Bump the plugin manifest and deploy it into the Stash container.

Usage:
    python3 tools/deploy.py
    python3 tools/deploy.py --no-reload
    STASH_CONTAINER=stash STASH_GRAPHQL=http://10.10.10.6:9999/graphql \
        python3 tools/deploy.py
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin"
CONTAINER_PLUGIN = "/root/.stash/plugins/ScrapeOrchestrator"

# Same file list and order as the historical manifest hash.
HASH_FILES = [
    "ScrapeOrchestrator.yml",
    "ScrapeOrchestrator.py",
    "orchestrator_core.py",
    "priority.toml",
    "ScrapeOrchestrator.js",
    "README.md",
]
DEPLOY_FILES = [
    "ScrapeOrchestrator.yml",
    "ScrapeOrchestrator.py",
    "orchestrator_core.py",
    "priority.toml",
    "ScrapeOrchestrator.js",
    "README.md",
    "manifest",
]


def bump_manifest() -> str:
    digest = hashlib.sha256()
    for name in HASH_FILES:
        digest.update((PLUGIN / name).read_bytes())
    version = digest.hexdigest()[:8]
    manifest = PLUGIN / "manifest"
    text = manifest.read_text(encoding="utf-8")
    text = re.sub(r"^version: .*$", f"version: {version}", text, flags=re.M)
    text = re.sub(
        r"^date: .*$",
        'date: "{}"'.format(
            dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
        text,
        flags=re.M,
    )
    manifest.write_text(text, encoding="utf-8")
    return version


def deploy(container: str) -> None:
    for name in DEPLOY_FILES:
        source = PLUGIN / name
        target = f"{container}:{CONTAINER_PLUGIN}/{name}"
        subprocess.run(["docker", "cp", str(source), target], check=True)


def reload_plugins(url: str) -> None:
    body = json.dumps({"query": "mutation { reloadPlugins }"}).encode()
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    # Local/private Stash host: never send it through an external proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=30) as response:
        json.load(response)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--container", default=os.environ.get("STASH_CONTAINER", "stash"))
    parser.add_argument(
        "--graphql",
        default=os.environ.get(
            "STASH_GRAPHQL", "http://10.10.10.6:9999/graphql"))
    parser.add_argument("--no-reload", action="store_true")
    args = parser.parse_args()

    version = bump_manifest()
    deploy(args.container)
    print(f"deployed version {version} to {args.container}:{CONTAINER_PLUGIN}")
    if not args.no_reload:
        reload_plugins(args.graphql)
        print("reloaded plugins")
    return 0


if __name__ == "__main__":
    sys.exit(main())
