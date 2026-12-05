import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory()
os.environ["SCRAPE_ORCHESTRATOR_STATE"] = str(Path(TMP.name) / "state.json")
os.environ["SCRAPE_ORCHESTRATOR_APPLIED"] = str(Path(TMP.name) / "applied.json")
os.environ["SCRAPE_ORCHESTRATOR_SKIPPED"] = str(Path(TMP.name) / "skipped.json")
os.environ["SCRAPE_ORCHESTRATOR_QUEUE"] = str(Path(TMP.name) / "queue.json")
os.environ["SCRAPE_ORCHESTRATOR_HISTORY"] = str(Path(TMP.name) / "history.jsonl")

sys.path.insert(0, str(ROOT / "plugin"))
import ScrapeOrchestrator as plugin  # noqa: E402


class QueueTests(unittest.TestCase):
    def setUp(self):
        for name in ("queue.json", "state.json", "applied.json",
                     "skipped.json", "history.jsonl"):
            path = Path(TMP.name) / name
            if path.exists():
                path.unlink()

    def test_enqueue_list_retry_clear(self):
        job = plugin.queue_enqueue({}, {"job": {
            "type": "deepen", "sceneId": "42", "label": "test",
            "payload": {"scene_id": "42"},
        }})["job"]
        self.assertEqual(job["status"], "queued")
        self.assertEqual(len(plugin.queue_list({}, {})["jobs"]), 1)

        job["status"] = "error"
        job["error"] = "boom"
        data = plugin.load_queue()
        data["jobs"][0].update(job)
        plugin.save_queue(data)
        plugin.queue_retry({}, {"key": job["key"]})
        self.assertEqual(plugin.queue_list({}, {})["jobs"][0]["status"], "queued")

        result = plugin.queue_clear({}, {"statuses": ["queued"]})
        self.assertEqual(result["removed"], 1)
        self.assertEqual(plugin.queue_list({}, {})["jobs"], [])

    def test_merge_values(self):
        self.assertEqual(
            plugin.merge_values(["a", "b"], ["b", "c"]), ["a", "b", "c"])


if __name__ == "__main__":
    unittest.main()
