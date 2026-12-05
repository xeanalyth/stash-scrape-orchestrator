import hashlib
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin"
FILES = [
    "ScrapeOrchestrator.yml",
    "ScrapeOrchestrator.py",
    "orchestrator_core.py",
    "priority.toml",
    "ScrapeOrchestrator.js",
    "README.md",
]


class ManifestTests(unittest.TestCase):
    def test_manifest_hash_matches_files(self):
        digest = hashlib.sha256()
        for name in FILES:
            digest.update((PLUGIN / name).read_bytes())
        expected = digest.hexdigest()[:8]
        manifest = (PLUGIN / "manifest").read_text()
        version = re.search(r"^version: (\S+)$", manifest, re.M).group(1)
        self.assertEqual(version, expected)

    def test_cli_core_matches_plugin_core(self):
        self.assertEqual(
            (PLUGIN / "orchestrator_core.py").read_bytes(),
            (ROOT / "cli" / "scrape_orchestrator.py").read_bytes(),
        )


if __name__ == "__main__":
    unittest.main()
