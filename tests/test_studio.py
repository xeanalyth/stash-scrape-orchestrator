import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
_SPEC = importlib.util.spec_from_file_location(
    "ScrapeOrchestratorStudio", ROOT / "plugin" / "ScrapeOrchestrator.py")
plugin = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(plugin)

APPLY = {
    "studio_aliases": ["Old4K = Old 4K Studio"],
    "banned_studios": ["Agency X"],
}


class StudioMetaTests(unittest.TestCase):
    def test_empty_name(self):
        self.assertEqual(plugin.studio_meta("http://x", "  ", APPLY, 1), {})

    def test_existing_studio_is_a_match(self):
        found = {"id": "5", "name": "Old 4K Studio"}
        with mock.patch.object(plugin.core, "find_one", return_value=found) as find:
            meta = plugin.studio_meta("http://x", "Old4K", APPLY, 1)
        find.assert_called_once_with("http://x", "Studio", "Old 4K Studio", 1)
        self.assertTrue(meta["exists"])
        self.assertFalse(meta["will_create"])
        self.assertEqual(meta["id"], "5")
        self.assertEqual(meta["matched_name"], "Old 4K Studio")

    def test_unknown_studio_will_create(self):
        with mock.patch.object(plugin.core, "find_one", return_value=None):
            meta = plugin.studio_meta("http://x", "Brand New", APPLY, 1)
        self.assertFalse(meta["exists"])
        self.assertTrue(meta["will_create"])
        self.assertIsNone(meta["id"])

    def test_banned_studio_skips_lookup(self):
        with mock.patch.object(plugin.core, "find_one") as find:
            meta = plugin.studio_meta("http://x", "Agency X", APPLY, 1)
        find.assert_not_called()
        self.assertTrue(meta["banned"])
        self.assertFalse(meta["exists"])
        self.assertFalse(meta["will_create"])

    def test_cache_is_shared_with_scan_annotation(self):
        cache = {}
        found = {"id": "7", "name": "Cached"}
        with mock.patch.object(
                plugin.core, "find_one", return_value=found) as find:
            first = plugin.studio_meta("http://x", "Cached", APPLY, 1, cache)
            second = plugin.studio_meta("http://x", "Cached", APPLY, 1, cache)
        self.assertEqual(find.call_count, 1)
        self.assertEqual(first["id"], second["id"])


if __name__ == "__main__":
    unittest.main()
