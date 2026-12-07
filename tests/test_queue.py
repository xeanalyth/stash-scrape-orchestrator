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


class DeepenTests(unittest.TestCase):
    def test_dig_deeper_never_inherits_filename_only_reset(self):
        from unittest import mock

        stored = {
            "scene": {"id": "42"},
            "candidates": [{"scraper": "a", "score": 0.5}],
            "tried_scrapers": ["a"],
            "filename_only": True,
            "ignore_existing_urls": True,
            "deepened": 0,
        }
        captured = {}

        def fake_preview(base_url, current, config, args):
            captured.update(args)
            return {"candidates": [], "tried_scrapers": []}

        state = {"items": {"42": {"status": "pending", "preview": stored}}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "get_scene", return_value={"id": "42"}), \
                mock.patch.object(plugin.core, "list_scrapers", return_value=[]), \
                mock.patch.object(plugin, "preview_scene", side_effect=fake_preview):
            result = plugin.deepen({}, {"scene_id": "42"})

        # The search still prefers the original filename...
        self.assertTrue(captured.get("prefer_filename"))
        self.assertTrue(captured.get("ignore_existing_urls"))
        # ...but the resulting review must not reset the scene on apply.
        self.assertFalse(captured.get("filename_only"))
        self.assertFalse(result["preview"]["filename_only"])


class UrlDeepenTests(unittest.TestCase):
    def test_url_deep_search_adds_url_and_runs_url_only(self):
        from unittest import mock

        stored = {"scene": {"id": "42"}, "candidates": [],
                  "tried_scrapers": [], "filename_only": False}
        captured = {}

        def fake_preview(base_url, current, config, args):
            captured.update(args)
            return {"candidates": [], "tried_scrapers": []}

        state = {"items": {"42": {"status": "pending", "preview": stored}}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "get_scene", return_value={"id": "42"}), \
                mock.patch.object(plugin.core, "list_scrapers", return_value=[]), \
                mock.patch.object(plugin, "add_scene_url") as add_url, \
                mock.patch.object(plugin, "preview_scene", side_effect=fake_preview):
            result = plugin.deepen(
                {}, {"scene_id": "42", "search_url": "https://pornhub.com/x"})

        add_url.assert_called_once()
        self.assertTrue(captured.get("url_only"))
        self.assertTrue(captured.get("prefer_filename"))
        self.assertTrue(result["preview"]["url_only"])
        self.assertFalse(result["preview"]["filename_only"])


class UrlPreviewTests(unittest.TestCase):
    def test_pasted_url_survives_ignore_existing_urls(self):
        from unittest import mock
        captured = {}
        scrapers = [plugin.core.Scraper(
            "pornhub", "Pornhub", ["pornhub.com"], ["URL"])]

        def fake_tiers(filename, url, scrapers_, config, urls=None,
                       url_only=False):
            captured.update({"url": url, "urls": urls, "url_only": url_only})
            return []

        current = {
            "id": "42", "title": "old", "urls": ["https://old.example/x"],
            "files": [{"path": "/media/Old Title.mp4"}],
        }
        with mock.patch.object(plugin.core, "load_config", return_value={
                "orchestrator": {}}), \
                mock.patch.object(plugin.core, "list_scrapers",
                                  return_value=scrapers), \
                mock.patch.object(plugin.core, "build_tiers",
                                  side_effect=fake_tiers):
            plugin.preview_scene("http://stash", current, {}, {
                "search_url": "https://www.pornhub.com/view_video.php?viewkey=1",
                "url_only": True,
                "ignore_existing_urls": True,
                "deepen": True,
                "prefer_filename": True,
            })

        self.assertEqual(
            captured["url"], "https://www.pornhub.com/view_video.php?viewkey=1")
        self.assertEqual(
            captured["urls"], ["https://www.pornhub.com/view_video.php?viewkey=1"])
        self.assertTrue(captured["url_only"])


class DeepRequestNoteTests(unittest.TestCase):
    def test_queued_deep_request_is_noted_on_review_record(self):
        from unittest import mock
        state = {"items": {"42": {"preview": {}}}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin, "save_scan_state"):
            job = plugin.queue_enqueue({}, {"job": {
                "type": "deepen", "sceneId": "42",
                "payload": {"scene_id": "42",
                            "search_url": "https://example.com/v/1"},
            }})["job"]
        notes = state["items"]["42"]["preview"]["deep_requests"]
        self.assertEqual(notes[0]["id"], job["key"])
        self.assertEqual(notes[0]["status"], "queued")
        self.assertEqual(notes[0]["search_url"], "https://example.com/v/1")

    def test_deep_request_status_can_be_updated(self):
        from unittest import mock
        state = {"items": {"42": {"preview": {"deep_requests": [
            {"id": "job-1", "status": "queued"}]}}}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin, "save_scan_state"):
            plugin.update_deep_request(
                "42", "job-1", {"status": "done", "candidates": 3})
        note = state["items"]["42"]["preview"]["deep_requests"][0]
        self.assertEqual(note["status"], "done")
        self.assertEqual(note["candidates"], 3)


class GenericUrlTests(unittest.TestCase):
    def test_generic_scene_parses_open_graph(self):
        from unittest import mock
        html = """
        <html><head>
        <meta property="og:title" content="Example Video - ExampleSite">
        <meta property="og:site_name" content="ExampleSite">
        <meta property="og:image" content="/preview.jpg">
        <meta name="description" content="A description">
        <meta property="video:release_date" content="2024-05-06T12:00:00Z">
        <script type="application/ld+json">
        {"@type":"VideoObject","actor":[{"@type":"Person","name":"Jane Doe"}]}
        </script>
        </head></html>
        """
        with mock.patch.object(plugin.core, "http_text", return_value=html):
            scene = plugin.generic_scene("https://example.com/v/1", 10)
        self.assertEqual(scene["title"], "Example Video")
        self.assertEqual(scene["image"], "https://example.com/preview.jpg")
        self.assertEqual(scene["details"], "A description")
        self.assertEqual(scene["date"], "2024-05-06")
        self.assertEqual(scene["studio"], {"name": "ExampleSite"})
        self.assertEqual(scene["performers"], [{"name": "Jane Doe"}])

    def test_preview_falls_back_to_generic_when_no_scraper_matches(self):
        from unittest import mock
        current = {"id": "42", "title": "old", "urls": [],
                   "files": [{"path": "/media/old.mp4"}]}
        html = '<meta property="og:title" content="Generic Title">'
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin.core, "list_scrapers", return_value=[]), \
                mock.patch.object(plugin.core, "build_tiers", return_value=[]), \
                mock.patch.object(plugin.core, "http_text", return_value=html):
            preview = plugin.preview_scene("http://stash", current, {}, {
                "search_url": "https://example.com/v/1",
                "url_only": True,
                "deepen": True,
                "ignore_existing_urls": True,
            })
        candidate = preview["candidates"][0]
        self.assertEqual(candidate["scraper"], "generic-url")
        self.assertTrue(candidate["generic"])
        self.assertEqual(candidate["title"], "Generic Title")


class UrlDeepSearchHistoryTests(unittest.TestCase):
    def test_url_deep_search_replaces_candidates_and_records_history(self):
        from unittest import mock
        stored = {
            "scene": {"id": "42"},
            "candidates": [{"scraper": "old", "title": "old result"}],
            "tried_scrapers": ["old"],
            "deepened": 0,
        }
        fresh = {
            "candidates": [{"scraper": "new", "title": "new result",
                            "score": 1.0}],
            "tried_scrapers": ["new"],
            "scrapers": [{"scraper": "new", "results": 1,
                          "best_score": 1.0}],
            "url_only": True,
        }
        state = {"items": {"42": {"status": "pending", "preview": stored}}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin.core, "list_scrapers", return_value=[]), \
                mock.patch.object(plugin, "get_scene", return_value={"id": "42"}), \
                mock.patch.object(plugin, "add_scene_url"), \
                mock.patch.object(plugin, "preview_scene", return_value=fresh):
            result = plugin.deepen({}, {
                "scene_id": "42", "search_url": "https://example.com/v/1",
                "_job_key": "job-1",
            })
        preview = result["preview"]
        self.assertEqual([c["scraper"] for c in preview["candidates"]], ["new"])
        entry = preview["history"][-1]
        self.assertEqual(entry["id"], "job-1")
        self.assertEqual(entry["kind"], "deep-url")
        self.assertEqual(entry["search_url"], "https://example.com/v/1")
        self.assertEqual(entry["scrapers"][0]["scraper"], "new")


class UrlOnlyCandidateTests(unittest.TestCase):
    def test_pasted_url_is_included_in_candidate_urls(self):
        from unittest import mock
        scraper = plugin.core.Scraper(
            "example", "Example", ["example.com"], ["URL"])
        candidate = plugin.core.Candidate(
            scraper, "source", "URL match",
            url="https://example.com/watch/1", result_index=0,
            result_url="https://example.com/canonical")
        scored = plugin.core.Scored(
            candidate, {"title": "Result",
                        "urls": ["https://example.com/canonical"]},
            0.9, 0.9, [], 0.1)
        current = {"id": "42", "title": "old", "urls": [],
                   "files": [{"path": "/media/old.mp4"}]}
        with mock.patch.object(plugin.core, "load_config",
                               return_value={"orchestrator": {}}), \
                mock.patch.object(plugin.core, "list_scrapers",
                                  return_value=[scraper]), \
                mock.patch.object(plugin.core, "build_tiers",
                                  return_value=[("source", [candidate])]), \
                mock.patch.object(plugin.core, "run_tier",
                                  return_value=[scored]), \
                mock.patch.object(plugin.core, "config_warnings",
                                  return_value=[]):
            preview = plugin.preview_scene("http://stash", current, {}, {
                "search_url": "https://example.com/watch/1",
                "url_only": True,
                "deepen": True,
                "ignore_existing_urls": True,
            })
        urls = preview["candidates"][0]["urls"]
        self.assertEqual(urls[0], "https://example.com/watch/1")
        self.assertIn("https://example.com/canonical", urls)


class NoGenericWhenScraperExistsTests(unittest.TestCase):
    def test_failed_url_scraper_is_not_replaced_by_generic(self):
        from unittest import mock
        scraper = plugin.core.Scraper(
            "example", "Example", ["example.com"], ["URL"])
        candidate = plugin.core.Candidate(
            scraper, "source", "URL match",
            url="https://example.com/watch/1")
        failed = plugin.core.Scored(
            candidate, {}, 0.0, 0.0, [], 0.2, "blocked")
        current = {"id": "42", "title": "old", "urls": [],
                   "files": [{"path": "/media/old.mp4"}]}
        with mock.patch.object(plugin.core, "load_config",
                               return_value={"orchestrator": {}}), \
                mock.patch.object(plugin.core, "list_scrapers",
                                  return_value=[scraper]), \
                mock.patch.object(plugin.core, "build_tiers",
                                  return_value=[("source", [candidate])]), \
                mock.patch.object(plugin.core, "run_tier",
                                  return_value=[failed]), \
                mock.patch.object(plugin.core, "config_warnings",
                                  return_value=[]), \
                mock.patch.object(plugin, "generic_scene") as generic:
            preview = plugin.preview_scene("http://stash", current, {}, {
                "search_url": "https://example.com/watch/1",
                "url_only": True,
                "deepen": True,
                "ignore_existing_urls": True,
            })
        generic.assert_not_called()
        self.assertFalse(preview["generic_used"])
        self.assertEqual(preview["attempted_scrapers"], ["example"])
        self.assertEqual(preview["candidates"], [])


class ManualExtrasApplyTests(unittest.TestCase):
    def test_apply_adds_manual_performer_tag_studio_and_url(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            captured["input"] = (variables or {}).get("input") or {}
            return {"data": {"sceneUpdate": {"id": "42"}}}

        def fake_resolve(base_url, entity, name, url, timeout):
            return {
                ("Performer", "Jane Doe"): "p1",
                ("Tag", "Big Tits"): "t1",
                ("Studio", "Example Studio"): "s1",
            }.get((entity, name))

        existing = {
            "before": {"title": "", "code": "", "details": "", "date": None,
                       "organized": False, "urls": [],
                       "studio_id": None, "performer_ids": [], "tag_ids": []},
            "urls": [], "studio_id": "", "studio_name": "",
            "performer_ids": [], "performer_names": {},
            "tag_ids": [], "tag_names": {},
        }
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "canonical_scraper",
                                  return_value=("test", "https://example.com/v")), \
                mock.patch.object(plugin.core, "scrape_scene_results",
                                  return_value=([{"title": "Result"}], "", 0)), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value=existing), \
                mock.patch.object(plugin.core, "resolve_entity",
                                  side_effect=fake_resolve), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "append_apply_history"):
            plugin.apply_selected({}, {
                "scene_id": "42",
                "scraper": "test",
                "title": "x",
                "url": "https://example.com/v",
                "extra_performers": ["Jane Doe"],
                "extra_tags": ["Big Tits"],
                "extra_urls": ["https://example.com/v"],
                "manual_studio": "Example Studio",
            })

        update = captured["input"]
        self.assertEqual(update["performer_ids"], ["p1"])
        self.assertEqual(update["tag_ids"], ["t1"])
        self.assertEqual(update["studio_id"], "s1")
        self.assertIn("https://example.com/v", update["urls"])


class ManualValuesApplyTests(unittest.TestCase):
    def test_apply_manual_values_without_scraper(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            captured["input"] = (variables or {}).get("input") or {}
            return {"data": {"sceneUpdate": {"id": "42"}}}

        existing = {
            "before": {"title": "", "code": "", "details": "", "date": None,
                       "organized": False, "urls": [],
                       "studio_id": None, "performer_ids": [], "tag_ids": []},
            "urls": [], "studio_id": "", "studio_name": "",
            "performer_ids": [], "performer_names": {},
            "tag_ids": [], "tag_names": {},
        }
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value=existing), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "append_apply_history"):
            result = plugin.apply_selected({}, {
                "scene_id": "42",
                "fields": ["title", "date", "details"],
                "manual_values": {
                    "title": "Manual Title",
                    "date": "2024-05-06",
                    "details": "Manual details",
                },
            })

        update = captured["input"]
        self.assertEqual(update["title"], "Manual Title")
        self.assertEqual(update["date"], "2024-05-06")
        self.assertEqual(update["details"], "Manual details")
        self.assertEqual(result["changes"]["title"], "Manual Title")


class ClearEntityRowsTests(unittest.TestCase):
    def test_checked_empty_rows_clear_old_performers_and_tags(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            captured["input"] = (variables or {}).get("input") or {}
            return {"data": {"sceneUpdate": {"id": "42"}}}

        existing = {
            "before": {"title": "", "code": "", "details": "", "date": None,
                       "organized": False, "urls": [], "studio_id": None,
                       "performer_ids": ["oldp"], "tag_ids": ["oldt"]},
            "urls": [], "studio_id": "", "studio_name": "",
            "performer_ids": ["oldp"], "performer_names": {"oldp": "Old Performer"},
            "tag_ids": ["oldt"], "tag_names": {"oldt": "Old Tag"},
        }
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "canonical_scraper",
                                  return_value=("test", "https://example.com/v")), \
                mock.patch.object(plugin.core, "scrape_scene_results",
                                  return_value=([{"title": "Result"}], "", 0)), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value=existing), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "append_apply_history"):
            plugin.apply_selected({}, {
                "scene_id": "42", "scraper": "test", "title": "x",
                "url": "https://example.com/v",
                "fields": ["performers", "tags"],
                "clear_tags": True, "clear_performers": True,
            })

        update = captured["input"]
        self.assertEqual(update["performer_ids"], [])
        self.assertEqual(update["tag_ids"], [])


class ClearCoverTests(unittest.TestCase):
    def test_clear_cover_sets_null(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            captured["input"] = (variables or {}).get("input") or {}
            return {"data": {"sceneUpdate": {"id": "42"}}}

        existing = {
            "before": {"title": "", "code": "", "details": "", "date": None,
                       "organized": False, "urls": [], "studio_id": None,
                       "performer_ids": [], "tag_ids": []},
            "urls": [], "studio_id": "", "studio_name": "",
            "performer_ids": [], "performer_names": {},
            "tag_ids": [], "tag_names": {},
        }
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "canonical_scraper",
                                  return_value=("test", "https://example.com/v")), \
                mock.patch.object(plugin.core, "scrape_scene_results",
                                  return_value=([{"title": "Result",
                                                  "image": "https://img/x.jpg"}],
                                                "", 0)), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value=existing), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "append_apply_history"):
            plugin.apply_selected({}, {
                "scene_id": "42", "scraper": "test", "title": "x",
                "url": "https://example.com/v", "fields": ["cover"],
                "clear_cover": True,
            })
        self.assertIsNone(captured["input"]["cover_image"])


class ClearCurrentTests(unittest.TestCase):
    def test_clear_keeps_local_urls_and_hashes(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            captured["input"] = (variables or {}).get("input") or {}
            return {"data": {"sceneUpdate": {"id": "42"}}}

        saved = {"id": "42", "title": "", "urls": ["http://jellyfin:8096/x"]}
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "scene_existing", return_value={
                    "urls": ["http://jellyfin:8096/x",
                             "https://www.pornhub.com/view_video.php?viewkey=1"],
                }), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "get_scene", return_value=saved), \
                mock.patch.object(plugin, "load_scan_state", return_value={}), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin, "mark_scene_status"):
            result = plugin.clear_current({}, {"scene_id": "42"})

        update = captured["input"]
        self.assertEqual(update["urls"], ["http://jellyfin:8096/x"])
        self.assertEqual(update["title"], "")
        self.assertEqual(update["performer_ids"], [])
        self.assertEqual(update["tag_ids"], [])
        self.assertEqual(update["stash_ids"], [])
        self.assertIsNone(update["cover_image"])
        self.assertEqual(result["kept_urls"], ["http://jellyfin:8096/x"])


class ScanStateRecoveryTests(unittest.TestCase):
    def test_trailing_writer_tail_is_recovered(self):
        plugin.SCAN_STATE_PATH.write_text(
            '{"items": {"1": {"status": "pending"}}} "}',
            encoding="utf-8")
        state = plugin.load_scan_state()
        self.assertEqual(state["items"]["1"]["status"], "pending")

    def test_atomic_write_produces_valid_json(self):
        plugin.atomic_json_write(
            plugin.SCAN_STATE_PATH, {"items": {"2": {"status": "pending"}}})
        raw = plugin.SCAN_STATE_PATH.read_text(encoding="utf-8")
        self.assertEqual(json.loads(raw)["items"]["2"]["status"], "pending")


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
