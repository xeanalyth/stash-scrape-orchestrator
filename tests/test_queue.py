import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory()
os.environ["SCRAPE_ORCHESTRATOR_STATE"] = str(Path(TMP.name) / "state.json")
os.environ["SCRAPE_ORCHESTRATOR_APPLIED"] = str(Path(TMP.name) / "applied.json")
os.environ["SCRAPE_ORCHESTRATOR_SKIPPED"] = str(Path(TMP.name) / "skipped.json")
os.environ["SCRAPE_ORCHESTRATOR_DELETED"] = str(Path(TMP.name) / "deleted.json")
os.environ["SCRAPE_ORCHESTRATOR_QUEUE"] = str(Path(TMP.name) / "queue.json")
os.environ["SCRAPE_ORCHESTRATOR_HISTORY"] = str(Path(TMP.name) / "history.jsonl")
os.environ["SCRAPE_ORCHESTRATOR_OVERRIDES"] = str(
    Path(TMP.name) / "scene-overrides.json")

sys.path.insert(0, str(ROOT / "plugin"))
import ScrapeOrchestrator as plugin  # noqa: E402


def scene_metadata_scene(scene_id="42"):
    """Minimal findScene reply for the apply metadata before/after logs."""
    return {"data": {"findScene": {
        "id": scene_id, "title": "", "code": "", "date": None,
        "details": "", "organized": False, "urls": [], "files": [],
        "studio": None, "performers": [], "tags": [], "stash_ids": [],
    }}}


class FirstPassPhaseTests(unittest.TestCase):
    def _preview(self, args):
        from unittest import mock

        scrapers = [
            plugin.core.Scraper("pornhub", "Pornhub", [], ["FRAGMENT"]),
            plugin.core.Scraper("sec", "Secondary", [], ["FRAGMENT"]),
        ]
        tiers = [
            ("primary", [plugin.core.Candidate(
                scrapers[0], "primary", "configured primary site")]),
            ("secondary", [plugin.core.Candidate(
                scrapers[1], "secondary", "configured secondary site")]),
        ]
        calls = []

        def fake_run_tier(base_url, tier_name, candidates, title, url,
                          timeout, concurrency, **kwargs):
            calls.append(tier_name)
            return []

        current = {"id": "42", "title": "Some Scene", "urls": [],
                   "files": [{"path": "/media/Some Scene.mp4"}]}
        with mock.patch.object(plugin.core, "load_config", return_value={
                "orchestrator": {}, "priority": {"primary": ["pornhub"],
                                                 "secondary": ["sec"]}}), \
                mock.patch.object(plugin.core, "list_scrapers",
                                  return_value=scrapers), \
                mock.patch.object(plugin.core, "build_tiers",
                                  return_value=tiers), \
                mock.patch.object(plugin.core, "run_tier",
                                  side_effect=fake_run_tier), \
                mock.patch.object(plugin.core, "config_warnings",
                                  return_value=[]):
            plugin.preview_scene("http://stash", current, {}, args)
        return calls

    def test_first_pass_runs_only_the_primary_phase(self):
        self.assertEqual(self._preview({}), ["primary"])

    def test_explicit_deep_scan_still_runs_every_phase(self):
        self.assertEqual(self._preview({"deep_scan": True}),
                         ["primary", "secondary"])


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

        def fake_preview(base_url, current, config, args, progress=None):
            captured.update(args)
            return {"candidates": [], "tried_scrapers": []}

        fallback = plugin.core.Scraper(
            "fallback1", "Fallback", [], ["FRAGMENT"])
        state = {"items": {"42": {"status": "pending", "preview": stored}}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "get_scene", return_value={"id": "42"}), \
                mock.patch.object(plugin.core, "list_scrapers",
                                  return_value=[fallback]), \
                mock.patch.object(plugin, "preview_scene", side_effect=fake_preview):
            result = plugin.deepen({}, {"scene_id": "42"})

        # The search still prefers the original filename...
        self.assertTrue(captured.get("prefer_filename"))
        self.assertTrue(captured.get("ignore_existing_urls"))
        # ...but the resulting review must not reset the scene on apply.
        self.assertFalse(captured.get("filename_only"))
        self.assertFalse(result["preview"]["filename_only"])
        # The dig advanced to the fallback phase.
        self.assertEqual(result["preview"]["dig_phase_name"], "fallback")


    def test_dig_replaces_candidates_but_keeps_history(self):
        from unittest import mock

        old_history = {"id": "scan-1", "ts": "2026-01-01 00:00:00",
                       "kind": "scan", "candidates": 1}
        stored = {
            "scene": {"id": "42"},
            "candidates": [{"scraper": "pornhub", "score": 0.9}],
            "tried_scrapers": ["pornhub"],
            "history": [old_history],
            "deepened": 0,
        }

        def fake_preview(base_url, current, config, args, progress=None):
            self.assertNotIn("builtin_a", args.get("skip_scrapers") or [])
            return {
                "candidates": [{"scraper": "builtin_a", "score": 0.4}],
                "tried_scrapers": ["pornhub", "builtin_a"],
                "scrapers": [], "attempted_scrapers": ["builtin_a"],
            }

        scrapers = [
            plugin.core.Scraper("builtin_a", "Builtin A", [], ["FRAGMENT"]),
            plugin.core.Scraper("builtin_b", "Builtin B", [], ["FRAGMENT"]),
        ]
        state = {"items": {"42": {"status": "pending", "preview": stored}}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "get_scene", return_value={"id": "42"}), \
                mock.patch.object(plugin.core, "list_scrapers",
                                  return_value=scrapers), \
                mock.patch.object(plugin, "preview_scene", side_effect=fake_preview):
            result = plugin.deepen({}, {"scene_id": "42"})

        candidates = result["preview"]["candidates"]
        self.assertEqual([item["scraper"] for item in candidates], ["builtin_a"])
        history = result["preview"]["history"]
        self.assertEqual(history[0]["id"], "scan-1")
        self.assertTrue(history[-1]["replaced"])


class DeepSearchPhaseTests(unittest.TestCase):
    def _scrapers(self):
        return [
            plugin.core.Scraper("pornhub", "Pornhub", [], ["FRAGMENT"]),
            plugin.core.Scraper("sec", "Secondary", [], ["FRAGMENT"]),
        ]

    def _run(self, stored, args, fresh, captured):
        from unittest import mock

        def fake_preview(base_url, current, config, call_args, progress=None):
            captured.update(call_args)
            return fresh

        state = {"items": {"42": {"status": "pending", "preview": stored}}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin.core, "load_config", return_value={
                    "priority": {"primary": ["pornhub"],
                                 "secondary": ["sec"]},
                    "orchestrator": {}}), \
                mock.patch.object(plugin, "get_scene", return_value={"id": "42"}), \
                mock.patch.object(plugin.core, "list_scrapers",
                                  return_value=self._scrapers()), \
                mock.patch.object(plugin, "preview_scene",
                                  side_effect=fake_preview):
            return plugin.deepen({}, {"scene_id": "42", **args})

    def test_new_title_search_restarts_at_phase_one(self):
        stored = {"scene": {"id": "42"}, "candidates": [],
                  "tried_scrapers": ["pornhub", "sec"]}
        captured = {}
        fresh = {"candidates": [{"scraper": "pornhub", "score": 0.9}],
                 "attempted_scrapers": ["pornhub"], "scrapers": []}
        result = self._run(stored, {"search_title": "Some Query"}, fresh,
                           captured)
        preview = result["preview"]
        # Phase 1 (primary) runs again even though the scan already tried it.
        self.assertEqual(captured["search_title"], "Some Query")
        self.assertIn("sec", captured["skip_scrapers"])
        self.assertNotIn("pornhub", captured["skip_scrapers"])
        self.assertEqual(preview["search_active"], True)
        self.assertEqual(preview["search_title"], "Some Query")
        self.assertEqual(preview["tried_scrapers"], ["pornhub"])
        self.assertEqual(preview["dig_phase_name"], "secondary")
        self.assertEqual(preview["history"][-1]["tier"], "primary")

    def test_dig_after_search_continues_same_query(self):
        stored = {"scene": {"id": "42"}, "candidates": [],
                  "tried_scrapers": ["pornhub"], "search_active": True,
                  "search_title": "Some Query", "search_url": ""}
        captured = {}
        fresh = {"candidates": [{"scraper": "sec", "score": 0.8}],
                 "attempted_scrapers": ["sec"], "scrapers": []}
        result = self._run(stored, {}, fresh, captured)
        preview = result["preview"]
        self.assertEqual(captured["search_title"], "Some Query")
        self.assertNotIn("sec", captured["skip_scrapers"])
        self.assertIn("pornhub", captured["skip_scrapers"])
        self.assertEqual(preview["tried_scrapers"], ["pornhub", "sec"])
        self.assertEqual(preview["history"][-1]["tier"], "secondary")



    def test_filename_only_preview_still_shows_current_metadata(self):
        preview = {
            "filename_only": True,
            "scene": {"title": "Existing title"},
            "candidates": [],
        }
        result = plugin.review_preview_for_ui(preview)
        self.assertEqual(result["scene"]["title"], "Existing title")

    def test_duplicate_tags_are_removed_from_preview(self):
        preview = {
            "filename_only": False,
            "scene": {"tags": [
                {"name": "Big Tits"}, {"name": "big-tits"}]},
            "candidates": [{
                "tags": [{"name": "Cumshot"}, {"name": "cum-shot"}],
                "tag_matches": [
                    {"name": "Cumshot", "matched_name": "Cumshot"},
                    {"name": "Cum Shots", "matched_name": "Cumshot"},
                ],
            }],
        }
        result = plugin.review_preview_for_ui(preview)
        self.assertEqual(
            [tag["name"] for tag in result["scene"]["tags"]], ["Big Tits"])
        self.assertEqual(
            [tag["name"] for tag in result["candidates"][0]["tags"]],
            ["Cumshot"])
        self.assertEqual(
            len(result["candidates"][0]["tag_matches"]), 1)


class UrlDeepenTests(unittest.TestCase):
    def test_url_deep_search_adds_url_and_runs_url_only(self):
        from unittest import mock

        stored = {"scene": {"id": "42"}, "candidates": [],
                  "tried_scrapers": [], "filename_only": False}
        captured = {}

        def fake_preview(base_url, current, config, args, progress=None):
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
                       url_only=False, **kwargs):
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
            if "findScene" in query:
                return scene_metadata_scene()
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
                "fields": ["performers", "tags"],
                "performers": ["Jane Doe"],
                "tags": ["Big Tits"],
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
            if "findScene" in query:
                return scene_metadata_scene()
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
            if "findScene" in query:
                return scene_metadata_scene()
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
                "performers": [], "tags": [],
            })

        update = captured["input"]
        self.assertEqual(update["performer_ids"], [])
        self.assertEqual(update["tag_ids"], [])


class ExactEntityReplacementTests(unittest.TestCase):
    def test_writes_only_the_reviewed_tags_and_performers(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
            captured["input"] = (variables or {}).get("input") or {}
            return {"data": {"sceneUpdate": {"id": "42"}}}

        def fake_resolve(base_url, entity, name, url, timeout):
            return {
                ("Performer", "New Performer"): "p2",
                ("Tag", "New Tag"): "t2",
            }.get((entity, name))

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
                                  return_value=([{
                                      "title": "Result",
                                      "performers": [{"name": "Unseen"}],
                                      "tags": [{"name": "Unseen Tag"}],
                                  }], "", 0)), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value=existing), \
                mock.patch.object(plugin.core, "resolve_entity",
                                  side_effect=fake_resolve), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "append_apply_history"):
            result = plugin.apply_selected({}, {
                "scene_id": "42", "scraper": "test", "title": "x",
                "url": "https://example.com/v",
                "fields": ["performers", "tags"],
                "performers": ["New Performer"],
                "tags": ["New Tag"],
            })

        update = captured["input"]
        # The fresh scrape's unseen values are ignored: the reviewed list is
        # the complete result, not an addition to the scene.
        self.assertEqual(update["performer_ids"], ["p2"])
        self.assertEqual(update["tag_ids"], ["t2"])
        self.assertEqual(result["changes"]["performers_removed"],
                         ["Old Performer"])
        self.assertEqual(result["changes"]["tags_removed"], ["Old Tag"])


class ClearCoverTests(unittest.TestCase):
    def test_clear_cover_sets_null(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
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
            current = (variables or {}).get("input")
            if current is not None:
                captured["input"] = current
            if "sceneGenerateScreenshot" in query:
                return {"data": {"sceneGenerateScreenshot": "thumb-1"}}
            if "findScene" in query:
                return {"data": {"findScene": {"paths": {"screenshot": ""}}}}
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
                mock.patch.object(plugin, "screenshot_probe",
                                  return_value={"etag": "", "length": "",
                                                "error": "offline"}), \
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

    def test_clear_takes_a_new_thumbnail(self):
        from unittest import mock
        queries = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            queries.append(query)
            if "sceneUpdate" in query:
                return {"data": {"sceneUpdate": {"id": "42"}}}
            if "sceneGenerateScreenshot" in query:
                return {"data": {"sceneGenerateScreenshot": "thumb-1"}}
            return {"data": {"findScene": {"paths": {"screenshot": ""}}}}

        saved = {"id": "42", "title": "", "urls": []}
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "scene_existing", return_value={
                    "urls": [],
                }), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "get_scene", return_value=saved), \
                mock.patch.object(plugin, "load_scan_state", return_value={}), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin, "screenshot_probe",
                                  return_value={"etag": "", "length": "",
                                                "error": "offline"}), \
                mock.patch.object(plugin, "mark_scene_status"):
            result = plugin.clear_current({}, {"scene_id": "42"})

        self.assertTrue(any("sceneGenerateScreenshot" in query
                            for query in queries))
        self.assertTrue(result["thumbnail"].startswith("/scene/42/screenshot"))
        self.assertEqual(result["scene"]["thumbnail"], result["thumbnail"])


class BrokenCoverTests(unittest.TestCase):
    def test_dead_cover_does_not_fail_the_apply(self):
        from unittest import mock
        captured = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
            current = (variables or {}).get("input") or {}
            captured.append(dict(current))
            if len(captured) == 1:
                return {"errors": [{
                    "message": "processing cover image: http error 404",
                    "path": ["sceneUpdate"]}]}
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
                mock.patch.object(plugin, "canonical_scraper",
                                  return_value=("test", "https://example.com/v")), \
                mock.patch.object(plugin.core, "scrape_scene_results",
                                  return_value=([{"title": "Result",
                                                  "image": "https://img/dead.jpg"}],
                                                "", 0)), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value=existing), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "append_apply_history"):
            result = plugin.apply_selected({}, {
                "scene_id": "42", "scraper": "test", "title": "x",
                "url": "https://example.com/v", "fields": ["title", "cover"],
            })

        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0]["cover_image"], "https://img/dead.jpg")
        self.assertNotIn("cover_image", captured[1])
        self.assertEqual(captured[1]["title"], "Result")
        self.assertFalse(result["cover_updated"])
        self.assertIn("cover_skipped", result["changes"])


class OrganizedOnlyTests(unittest.TestCase):
    def test_organised_without_scraper_does_not_scrape(self):
        from unittest import mock
        captured = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
            captured.append(dict((variables or {}).get("input") or {}))
            return {"data": {"sceneUpdate": {"id": "42"}}}

        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(
                    plugin.core, "scrape_scene_results",
                    side_effect=AssertionError("keep-as-is must not scrape")), \
                mock.patch.object(plugin.core, "graphql", side_effect=fake_graphql):
            result = plugin.apply_selected({}, {
                "scene_id": "42", "fields": [], "organized": True,
            })

        self.assertEqual(captured, [{"id": "42", "organized": True}])
        self.assertTrue(result["organized"])


class KeepAsIsTests(unittest.TestCase):
    def setUp(self):
        for name in ("apply-history.jsonl", "state.json", "applied.json"):
            path = Path(TMP.name) / name
            if path.exists():
                path.unlink()

    def test_keep_as_is_is_logged_in_history(self):
        from unittest import mock
        updates = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
            updates.append(dict((variables or {}).get("input") or {}))
            return {"data": {"sceneUpdate": {"id": "42"}}}

        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql):
            result = plugin.apply_selected({}, {
                "scene_id": "42", "fields": [], "organized": True,
                "keep_as_is": True,
            })

        self.assertEqual(result["action"], "keep")
        self.assertEqual(updates, [{"id": "42", "organized": True}])
        entries = plugin.apply_history({}, {"scene_id": "42"})["entries"]
        self.assertEqual(entries[-1]["action"], "keep")
        self.assertTrue(entries[-1]["organized_only"])
        self.assertEqual(entries[-1]["before"]["organized"], False)
        self.assertEqual(entries[-1]["update"],
                         {"id": "42", "organized": True})

    def test_keep_as_is_can_leave_scene_unorganised(self):
        from unittest import mock
        updates = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
            updates.append(dict((variables or {}).get("input") or {}))
            return {"data": {"sceneUpdate": {"id": "42"}}}

        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql):
            result = plugin.apply_selected({}, {
                "scene_id": "42", "fields": [], "organized": False,
                "keep_as_is": True,
            })

        self.assertEqual(result["action"], "keep")
        self.assertEqual(result["changes"], {})
        self.assertFalse(result["organized"])
        # No sceneUpdate: keeping as is must not touch the scene.
        self.assertEqual(updates, [])
        entries = plugin.apply_history({}, {"scene_id": "42"})["entries"]
        self.assertEqual(entries[-1]["action"], "keep")
        self.assertFalse(entries[-1]["organized_only"])
        self.assertEqual(entries[-1]["changes"], {})
        self.assertEqual(entries[-1]["update"], {"id": "42"})

    def test_keep_current_applies_edited_current_values(self):
        from unittest import mock
        updates = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
            updates.append(dict((variables or {}).get("input") or {}))
            return {"data": {"sceneUpdate": {"id": "42"}}}

        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql):
            result = plugin.apply_selected({}, {
                "scene_id": "42", "scraper": "",
                "fields": ["title", "code"], "keep_as_is": True,
                "allow_empty_manual": True,
                "manual_values": {"title": "", "code": "ABC-123"},
            })

        # The reviewer cleared the title and typed a code: both are written
        # even though no scraper was involved.
        self.assertEqual(updates, [{"id": "42", "title": "", "code": "ABC-123"}])
        self.assertEqual(result["update"]["title"], "")
        self.assertEqual(result["update"]["code"], "ABC-123")
        entries = plugin.apply_history({}, {"scene_id": "42"})["entries"]
        self.assertEqual(entries[-1]["action"], "keep")
        self.assertEqual(entries[-1]["fields"], ["code", "title"])

    def test_keep_current_can_clear_the_studio(self):
        from unittest import mock
        updates = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
            updates.append(dict((variables or {}).get("input") or {}))
            return {"data": {"sceneUpdate": {"id": "42"}}}

        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql):
            result = plugin.apply_selected({}, {
                "scene_id": "42", "scraper": "", "fields": ["studio"],
                "keep_as_is": True, "clear_studio": True,
            })

        self.assertIsNone(result["changes"]["studio"])
        self.assertEqual(updates, [{"id": "42", "studio_id": None}])

    def test_kept_flag_survives_and_clears_on_rereview(self):
        plugin.save_scan_state({
            "items": {"42": {"status": "pending"}}, "order": ["42"],
            "applied": [],
        })
        plugin.review_mark({}, {
            "scene_id": "42", "status": "applied", "kept": True,
        })
        item = plugin.load_scan_state()["items"]["42"]
        self.assertTrue(item["kept"])
        self.assertTrue(item["kept_at"])
        plugin.review_mark({}, {"scene_id": "42", "status": "pending"})
        item = plugin.load_scan_state()["items"]["42"]
        self.assertFalse(item.get("kept"))
        self.assertFalse(item.get("kept_at"))


class ClearCurrentRevisionTests(unittest.TestCase):
    """Clearing data must hand the UI a revision it can Keep Current from."""

    def setUp(self):
        for path in (plugin.SCAN_STATE_PATH, plugin.APPLIED_PATH,
                     plugin.SKIPPED_PATH, plugin.SCENE_OVERRIDES_PATH):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def test_clear_current_returns_refreshed_revision(self):
        from unittest import mock
        plugin.save_scan_state({
            "items": {"42": {
                "status": "applied",
                "preview": {"rev": "18f0000000000000-1",
                             "candidates": []},
            }},
            "order": ["42"], "applied": ["42"],
        })
        saved = {"id": "42", "title": "", "urls": []}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "sceneUpdate" in query:
                return {"data": {"sceneUpdate": {"id": "42"}}}
            return {"data": {"findScene": {"paths": {"screenshot": ""}}}}

        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value={"urls": []}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "get_scene", return_value=saved), \
                mock.patch.object(plugin, "screenshot_probe",
                                  return_value={"etag": "", "length": "",
                                                "error": "offline"}):
            result = plugin.clear_current({}, {"scene_id": "42"})

        stored_rev = (plugin.load_scan_state()["items"]["42"]
                      ["preview"]["rev"])
        # The item is returned to review, which stamps a new revision; the UI
        # must be told it so a Keep Current from the open pane is accepted.
        self.assertTrue(stored_rev)
        self.assertNotEqual(stored_rev, "18f0000000000000-1")
        self.assertEqual(result["preview_rev"], stored_rev)


class StalePreviewApplyTests(unittest.TestCase):
    def test_apply_from_replaced_preview_is_rejected(self):
        from unittest import mock
        state = {"items": {"42": {
            "status": "pending",
            "preview": {"rev": "new-rev", "candidates": []},
        }}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin.core, "graphql") as graphql:
            with self.assertRaises(plugin.core.OrchestratorError) as raised:
                plugin.apply_selected({}, {
                    "scene_id": "42",
                    "fields": [],
                    "organized": True,
                    "preview_rev": "old-rev",
                })
        self.assertIn("older review snapshot", str(raised.exception))
        graphql.assert_not_called()

    def test_apply_without_revision_is_still_allowed(self):
        from unittest import mock
        state = {"items": {"42": {
            "status": "pending",
            "preview": {"rev": "new-rev", "candidates": []},
        }}}
        with mock.patch.object(plugin, "load_scan_state", return_value=state), \
                mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value={"before": {}}), \
                mock.patch.object(plugin.core, "graphql", return_value={
                    "data": {"sceneUpdate": {"id": "42"}}}), \
                mock.patch.object(plugin, "append_apply_history"), \
                mock.patch.object(plugin, "refresh_stored_scene"):
            result = plugin.apply_selected({}, {
                "scene_id": "42", "fields": [], "organized": True,
            })
        self.assertTrue(result["organized"])



    def _call(self, scenes, error=""):
        from unittest import mock

        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "canonical_scraper",
                                  return_value=("test", "https://example.com/v")), \
                mock.patch.object(plugin.core, "scrape_scene_results",
                                  return_value=(scenes, error, 0)):
            return plugin.candidate_image({}, {
                "scene_id": "42", "scraper": "test", "title": "x",
                "url": "https://example.com/v",
            })

    def test_missing_scene_does_not_raise(self):
        result = self._call([], "TimeoutError('timed out')")
        self.assertEqual(result["image"], "")
        self.assertIn("timed out", result["error"])

    def test_scene_without_image_returns_empty(self):
        result = self._call([{"title": "Result"}])
        self.assertEqual(result["image"], "")

    def test_scene_image_is_returned(self):
        result = self._call([{"title": "Result", "image": "https://img/a.jpg"}])
        self.assertEqual(result["image"], "https://img/a.jpg")


class StoredPreviewFallbackTests(unittest.TestCase):
    def test_apply_uses_stored_candidate_when_scraper_fails(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "findScene" in query:
                return scene_metadata_scene()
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
        stored = {"items": {"42": {"preview": {"candidates": [{
            "scraper": "eporner", "result_index": 0,
            "result_url": "", "title": "Stored Title",
            "urls": [], "performers": [], "tags": [],
        }]}}}}
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin, "canonical_scraper",
                                  return_value=("eporner", None)), \
                mock.patch.object(plugin.core, "scrape_scene_results",
                                  return_value=(
                                      [], "curl: (22) ... error: 429", 0)), \
                mock.patch.object(plugin, "load_scan_state",
                                  return_value=stored), \
                mock.patch.object(plugin, "scene_existing",
                                  return_value=existing), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "append_apply_history"):
            result = plugin.apply_selected({}, {
                "scene_id": "42",
                "scraper": "eporner",
                "title": "Iris Rose Gets Gangbanged By Many BBC",
                "fields": ["title"],
            })

        self.assertEqual(result["changes"]["title"], "Stored Title")
        self.assertEqual(captured["input"]["title"], "Stored Title")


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

    def test_old_run_writer_cannot_revert_new_run_metadata(self):
        plugin.SCAN_STATE_PATH.write_text(json.dumps({
            "status": "done", "started_at": "2026-12-13 15:02:00",
            "finished_at": "2026-12-13 15:03:00", "scanned": 5,
            "total": 5, "pid": 456, "order": ["1"], "items": {},
        }), encoding="utf-8")
        stale = {
            "status": "done", "started_at": "2026-12-13 14:57:00",
            "finished_at": "2026-12-13 14:58:50", "scanned": 18,
            "total": 6, "pid": 123, "order": ["1"], "items": {},
        }
        plugin.save_scan_state(stale)
        state = plugin.load_scan_state()
        self.assertEqual(state["started_at"], "2026-12-13 15:02:00")
        self.assertEqual(state["total"], 5)
        self.assertEqual(state["scanned"], 5)
        self.assertEqual(state["pid"], 456)

    def test_stale_save_does_not_drop_items_or_final_status(self):
        plugin.SCAN_STATE_PATH.write_text(json.dumps({
            "status": "done", "started_at": "2026-12-13 14:26:31",
            "scanned": 20, "pid": 123, "order": ["1", "2"],
            "items": {"1": {"preview": {}}, "2": {"preview": {}}},
        }), encoding="utf-8")
        stale = {
            "status": "running", "started_at": "2026-12-13 14:26:31",
            "scanned": 18, "pid": 123, "order": ["1"],
            "items": {"1": {"preview": {}}},
        }
        plugin.save_scan_state(stale)
        state = plugin.load_scan_state()
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["scanned"], 20)
        self.assertIn("2", state["items"])
        self.assertIn("2", state["order"])


class ReturnToReviewTests(unittest.TestCase):
    """Returning an applied item must survive stale scan/dig snapshots."""

    def setUp(self):
        for name in ("state.json", "applied.json", "skipped.json",
                     "queue.json"):
            path = Path(TMP.name) / name
            if path.exists():
                path.unlink()

    def _applied_state(self):
        plugin.atomic_json_write(plugin.SCAN_STATE_PATH, {
            "order": ["42"],
            "items": {"42": {
                "id": "42", "status": "applied", "kept": True,
                "preview": {
                    "rev": "1-1", "tried_scrapers": ["a"],
                    "attempted_scrapers": ["a"], "can_dig": True,
                    "dig_phase": 2, "dig_phases": 3,
                    "dig_phase_name": "secondary",
                },
            }},
            "applied": ["42"],
        })
        plugin.save_applied_ids({"42"})

    def test_returns_item_and_restarts_at_phase_one(self):
        self._applied_state()
        plugin.mark_scene_status("42", "pending")
        state = plugin.load_scan_state()
        item = state["items"]["42"]
        self.assertEqual(item["status"], "pending")
        self.assertNotIn("42", state["applied"])
        self.assertNotIn("42", plugin.load_applied_ids())
        self.assertNotIn("tried_scrapers", item["preview"])
        self.assertNotIn("attempted_scrapers", item["preview"])
        self.assertNotIn("can_dig", item["preview"])
        self.assertNotEqual(item["preview"]["rev"], "1-1")

    def test_stale_save_cannot_restore_returned_item(self):
        self._applied_state()
        plugin.mark_scene_status("42", "pending")
        # A scan/dig task that started before the return writes its old copy.
        plugin.save_scan_state({
            "order": ["42"],
            "items": {"42": {
                "id": "42", "status": "applied", "kept": True,
                "preview": {
                    "rev": "1-1", "tried_scrapers": ["a"],
                    "can_dig": True, "dig_phase": 2,
                },
            }},
            "applied": ["42"],
        })
        status = plugin.scan_status({}, {})
        entry = next(row for row in status["items"] if row["id"] == "42")
        self.assertEqual(entry["status"], "pending")
        self.assertFalse(entry["kept"])
        state = plugin.load_scan_state()
        self.assertNotIn("42", state["applied"])
        self.assertNotIn("tried_scrapers", state["items"]["42"]["preview"])


class ScanStatusSearchTermsTests(unittest.TestCase):
    """The Current Queue shows what the scrapers were asked for."""

    def setUp(self):
        for name in ("state.json", "applied.json", "skipped.json",
                     "queue.json"):
            path = Path(TMP.name) / name
            if path.exists():
                path.unlink()

    def _status_item(self, item, **state_extra):
        plugin.atomic_json_write(plugin.SCAN_STATE_PATH, {
            "order": ["42"],
            "items": {"42": {"id": "42", **item}},
            **state_extra,
        })
        status = plugin.scan_status({}, {})
        return next(row for row in status["items"] if row["id"] == "42")

    def test_preview_search_terms_are_exposed(self):
        entry = self._status_item({
            "title": "Scene Title",
            "file": "Scene.File.mp4",
            "preview": {
                "source_title": "Search Title",
                "source_url": "https://example.com/watch/1",
            },
        })
        self.assertEqual(entry["search_title"], "Search Title")
        self.assertEqual(entry["search_url"], "https://example.com/watch/1")

    def test_unscanned_item_falls_back_to_filename_title(self):
        entry = self._status_item({
            "title": "",
            "file": "Some_Scene_Name.mp4",
            "preview": None,
        })
        self.assertEqual(entry["search_title"], "Some Scene Name")
        self.assertEqual(entry["search_url"], "")

    def test_unscanned_item_uses_current_title_for_a_normal_scan(self):
        entry = self._status_item({
            "title": "Current Scraped Title",
            "file": "Some_Scene_Name.mp4",
            "preview": None,
        })
        self.assertEqual(entry["search_title"], "Current Scraped Title")

    def test_unscanned_item_uses_filename_for_a_filename_only_scan(self):
        entry = self._status_item({
            "title": "Current Scraped Title",
            "file": "Some_Scene_Name.mp4",
            "preview": None,
        }, last_args={"filename_only": True, "prefer_filename": True})
        # A filename-only scan will search the file name, not the current title.
        self.assertEqual(entry["search_title"], "Some Scene Name")

    def test_unscanned_item_uses_filename_when_scan_prefers_filename(self):
        entry = self._status_item({
            "title": "Current Scraped Title",
            "file": "Some_Scene_Name.mp4",
            "preview": None,
        }, last_args={"prefer_filename": True})
        self.assertEqual(entry["search_title"], "Some Scene Name")

    def test_applied_item_keeps_the_current_scene_title(self):
        entry = self._status_item({
            "title": "Current Scene Title",
            "file": "Scene.File.mp4",
            "preview": {"source_title": "Old Search"},
        })
        # scan_status reports the scene title separately for applied rows.
        self.assertEqual(entry["title"], "Current Scene Title")


class PreviewDriftWarningTests(unittest.TestCase):
    def _warnings(self, scene, reviewed, **overrides):
        options = {
            "fields": {"title", "tags", "performers", "urls", "studio"},
            "extra_urls": [],
            "manual_values": {},
            "manual_studio": "",
        }
        options.update(overrides)
        return plugin.preview_drift_warnings(
            scene, reviewed, options["fields"], options["extra_urls"],
            options["manual_values"], options["manual_studio"],
            options.get("existing"))

    def _reviewed(self):
        return {
            "title": "Old Title",
            "code": "OLD",
            "date": "2024-01-01",
            "details": "Old details",
            "urls": ["https://site/scene/1"],
            "studio": {"name": "Studio One"},
            "performers": [{"name": "Penny Pax"}],
            "tags": [{"name": "Bondage"}],
        }

    def test_new_values_warn(self):
        scene = {
            "title": "New Title",
            "code": "NEW",
            "date": "2024-01-02",
            "details": "New details",
            "urls": ["https://site/scene/1", "https://other/scene/2"],
            "studio": {"name": "Studio Two"},
            "performers": [{"name": "Penny Pax"}, {"name": "New Performer"}],
            "tags": [{"name": "Bondage"}, {"name": "New Tag"}],
        }
        warnings = self._warnings(scene, self._reviewed())
        joined = " | ".join(warnings)
        # Tags and performers are written from the reviewed list, so a fresh
        # scrape cannot introduce them unseen.
        self.assertNotIn("New Tag", joined)
        self.assertNotIn("New Performer", joined)
        self.assertIn("https://other/scene/2", joined)
        self.assertIn("title changed", joined)
        self.assertIn("studio changed", joined)

    def test_manual_values_are_not_warnings(self):
        scene = self._reviewed()
        scene["title"] = "Manually Typed"
        warnings = self._warnings(
            scene, self._reviewed(),
            manual_values={"title": "Manually Typed"})
        self.assertEqual(warnings, [])

    def test_values_already_on_the_scene_are_not_drift(self):
        scene = self._reviewed()
        scene["urls"].append("https://existing/scene")
        warnings = self._warnings(
            scene, self._reviewed(),
            existing={"urls": ["https://existing/scene"]})
        self.assertEqual(warnings, [])

    def test_no_review_snapshot_is_quiet(self):
        self.assertEqual(self._warnings({"title": "X"}, {}), [])


class XScrapePackageTests(unittest.TestCase):
    def test_plan_matches_ids_case_insensitively(self):
        missing, outdated = plugin.xscrape_package_plan(
            [{"package_id": "BoyFriendTV", "version": "2"},
             {"package_id": "NewSite", "version": "1"}],
            [{"package_id": "boyfriendtv", "version": "1"}])
        self.assertEqual([p["package_id"] for p in missing], ["NewSite"])
        self.assertEqual([p["package_id"] for p in outdated],
                         ["BoyFriendTV"])

    def _status(self, sources, installed, available, args=None):
        from unittest import mock
        calls = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append((query, variables))
            if "configureGeneral" in query:
                return {"data": {"configureGeneral": {"general": {
                    "scraperPackageSources": (variables or {}).get(
                        "input", {}).get("scraperPackageSources") or []
                }}}}
            if "configuration" in query:
                return {"data": {"configuration": {"general": {
                    "scrapersPath": "/stash/scrapers",
                    "scraperPackageSources": sources,
                }}}}
            if "installedPackages" in query:
                return {"data": {"installedPackages": installed}}
            if "availablePackages" in query:
                return {"data": {"availablePackages": available}}
            if "installPackages" in query:
                return {"data": {"installPackages": "job-1"}}
            return {"data": {}}

        with mock.patch.object(plugin.core, "graphql",
                               side_effect=fake_graphql):
            return plugin.xscrape_status({}, args or {}), calls

    def test_status_reports_missing_source(self):
        status, _calls = self._status(
            [{"name": "Community", "url": "https://example/community.yml",
              "local_path": "community"}],
            [{"package_id": "A", "version": "1"}],
            [{"package_id": "A", "version": "1"},
             {"package_id": "B", "version": "1"}])
        self.assertFalse(status["configured"])
        self.assertTrue(status["needs_setup"])
        self.assertEqual(status["available"], 2)
        self.assertEqual(status["missing"], ["B"])

    def test_status_accepts_configured_source(self):
        status, _calls = self._status(
            [plugin.XSCRAPE_PACKAGE_SOURCE],
            [{"package_id": "A", "version": "1"}],
            [{"package_id": "A", "version": "1"}])
        self.assertTrue(status["configured"])
        self.assertFalse(status["needs_setup"])
        self.assertEqual(status["installed"], 1)
        self.assertEqual(status["outdated"], [])

    def test_status_accepts_a_partial_collection(self):
        status, _calls = self._status(
            [plugin.XSCRAPE_PACKAGE_SOURCE],
            [{"package_id": "A", "version": "1"}],
            [{"package_id": "A", "version": "1"},
             {"package_id": "B", "version": "1"}])
        self.assertTrue(status["configured"])
        self.assertFalse(status["needs_setup"])
        self.assertFalse(status["needs_update"])
        self.assertEqual(status["installed"], 1)
        self.assertEqual(status["missing"], ["B"])

    def test_status_asks_for_install_when_none_are_installed(self):
        status, _calls = self._status(
            [plugin.XSCRAPE_PACKAGE_SOURCE], [],
            [{"package_id": "A", "version": "1"}])
        self.assertTrue(status["needs_setup"])
        self.assertEqual(status["installed"], 0)

    def test_setup_updates_only_installed_packages(self):
        from unittest import mock
        calls = []
        sources = [plugin.XSCRAPE_PACKAGE_SOURCE]
        available = [
            {"package_id": "A", "version": "2",
             "sourceURL": plugin.XSCRAPE_PACKAGE_SOURCE["url"]},
            {"package_id": "B", "version": "1",
             "sourceURL": plugin.XSCRAPE_PACKAGE_SOURCE["url"]},
        ]

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append((query, variables))
            if "configuration" in query:
                return {"data": {"configuration": {"general": {
                    "scrapersPath": "/stash/scrapers",
                    "scraperPackageSources": sources}}}}
            if "installedPackages" in query:
                return {"data": {"installedPackages": [
                    {"package_id": "A", "version": "1"}]}}
            if "availablePackages" in query:
                return {"data": {"availablePackages": available}}
            if "installPackages" in query:
                return {"data": {"installPackages": "job-1"}}
            return {"data": {}}

        with mock.patch.object(plugin.core, "graphql",
                               side_effect=fake_graphql):
            result = plugin.xscrape_setup({}, {})

        install = next(variables for query, variables in calls
                       if "installPackages" in query)
        self.assertEqual([p["id"] for p in install["packages"]], ["A"])
        self.assertEqual(result["job_id"], "job-1")

    def test_setup_adds_source_and_installs_packages(self):
        from unittest import mock
        calls = []
        sources = [{"name": "Community",
                    "url": "https://example/community.yml",
                    "local_path": "community"}]
        available = [{"package_id": "A", "version": "1",
                      "sourceURL": plugin.XSCRAPE_PACKAGE_SOURCE["url"]},
                     {"package_id": "B", "version": "1",
                      "sourceURL": plugin.XSCRAPE_PACKAGE_SOURCE["url"]}]

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append((query, variables))
            if "configureGeneral" in query:
                sources.extend((variables or {})["input"][
                    "scraperPackageSources"])
                return {"data": {"configureGeneral": {"general": {
                    "scraperPackageSources": sources}}}}
            if "configuration" in query:
                return {"data": {"configuration": {"general": {
                    "scrapersPath": "/stash/scrapers",
                    "scraperPackageSources": sources}}}}
            if "installedPackages" in query:
                return {"data": {"installedPackages": []}}
            if "availablePackages" in query:
                return {"data": {"availablePackages": available}}
            if "installPackages" in query:
                return {"data": {"installPackages": "job-1"}}
            return {"data": {}}

        with mock.patch.object(plugin.core, "graphql",
                               side_effect=fake_graphql):
            result = plugin.xscrape_setup({}, {})

        self.assertEqual(result["job_id"], "job-1")
        self.assertTrue(any("Metadata Providers" in action
                            for action in result["actions"]))
        configure = next(variables for query, variables in calls
                         if "configureGeneral" in query)
        added = configure["input"]["scraperPackageSources"]
        self.assertEqual(added[-1]["url"],
                         plugin.XSCRAPE_PACKAGE_SOURCE["url"])
        install = next(variables for query, variables in calls
                       if "installPackages" in query)
        self.assertEqual([p["id"] for p in install["packages"]],
                         ["A", "B"])
        self.assertEqual(result["status"]["available"], 2)


class TagAnnotationTests(unittest.TestCase):
    def test_alias_matches_collapse_to_one_canonical_tag(self):
        from unittest import mock
        candidate = {
            "studio": {},
            "performers": [],
            "tags": [
                {"name": "Babe"},
                {"name": "Babes"},
                {"name": "Group"},
                {"name": "GroupSex"},
                {"name": "Hardcore"},
            ],
        }
        matched = {
            "Babe": {"id": "29", "name": "Babes"},
            "Babes": {"id": "29", "name": "Babes"},
            "Group": {"id": "95", "name": "Group Sex"},
            "GroupSex": {"id": "95", "name": "Group Sex"},
            "Hardcore": None,
        }

        def fake_find(base_url, entity, name, timeout, index=None):
            return matched.get(name)

        with mock.patch.object(plugin.core, "find_one",
                               side_effect=fake_find):
            plugin.annotate_candidate(
                "http://stash", candidate, {}, 5, {})

        names = [tag["name"] for tag in candidate["tags"]]
        self.assertEqual(names, ["Babes", "Group Sex", "Hardcore"])
        self.assertEqual(len(candidate["tag_matches"]), 3)
        hardcore = next(entry for entry in candidate["tag_matches"]
                        if entry["name"] == "Hardcore")
        self.assertTrue(hardcore["will_create"])


class PriorityDefaultTests(unittest.TestCase):
    def test_new_xscrape_scraper_joins_the_third_pass(self):
        config = {"priority": {"xscrape": ["old"]}}
        result = plugin.apply_xscrape_defaults(config, {
            "old": "xscrape/old",
            "new": "xscrape/new-site",
            "community": "community/site",
        })
        self.assertEqual(result["priority"]["xscrape"], ["old", "new"])

    def test_assigned_and_non_xscrape_scrapers_are_left_alone(self):
        config = {"priority": {"primary": ["new"], "exclude": ["gone"],
                               "xscrape": ["kept"]}}
        result = plugin.apply_xscrape_defaults(config, {
            "new": "xscrape/new",
            "gone": "xscrape/gone",
            "kept": "xscrape/kept",
            "other": "community/other",
        })
        self.assertEqual(result["priority"]["xscrape"], ["kept"])


class GeneralSettingsTests(unittest.TestCase):
    def _config_dir(self):
        folder = Path(tempfile.mkdtemp(dir=TMP.name))
        (folder / "priority.toml").write_text(
            "[priority]\nprimary = [\"pornhub\"]\n[apply]\n"
            "[general]\nexclude_tags = [\"HD Porn\"]\n"
            "keep_url_prefixes = [\"http://jellyfin:8096\"]\n",
            encoding="utf-8")
        (folder / "scraper-settings.json").write_text(
            json.dumps({"primary": ["old"], "secondary": ["sec"],
                        "exclude_tags": ["HD Porn"],
                        "keep_url_prefixes": ["http://jellyfin:8096"]}),
            encoding="utf-8")
        return folder

    def test_general_save_preserves_priority(self):
        from unittest import mock
        folder = self._config_dir()
        with mock.patch.object(plugin, "CONFIG_PATH", folder / "priority.toml"):
            result = plugin.general_settings_save({}, {
                "exclude_tags": ["HD Porn", "bad tag"],
                "keep_url_prefixes": ["http://jellyfin:8096"],
            })
            saved = json.loads(
                (folder / "scraper-settings.json").read_text(encoding="utf-8"))
        self.assertEqual(result["exclude_tags"], ["HD Porn", "bad tag"])
        self.assertEqual(saved["primary"], ["old"])
        self.assertEqual(saved["secondary"], ["sec"])
        self.assertEqual(saved["keep_url_prefixes"],
                         ["http://jellyfin:8096"])

    def test_priority_save_preserves_general_settings(self):
        from unittest import mock
        folder = self._config_dir()
        with mock.patch.object(plugin, "CONFIG_PATH", folder / "priority.toml"):
            plugin.priority_save({}, {
                "primary": ["a"], "secondary": ["b"],
                "tertiary": ["c"], "exclude": ["d"],
            })
            saved = json.loads(
                (folder / "scraper-settings.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["primary"], ["a"])
        self.assertEqual(saved["exclude_tags"], ["HD Porn"])
        self.assertEqual(saved["keep_url_prefixes"],
                         ["http://jellyfin:8096"])

    def test_clear_current_keeps_configured_prefix(self):
        from unittest import mock
        captured = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            current = (variables or {}).get("input")
            if current is not None:
                captured["input"] = current
            if "sceneGenerateScreenshot" in query:
                return {"data": {"sceneGenerateScreenshot": "thumb-1"}}
            if "findScene" in query:
                return {"data": {"findScene": {"paths": {"screenshot": ""}}}}
            return {"data": {"sceneUpdate": {"id": "42"}}}

        config = {"general": {"keep_url_prefixes": ["https://stash.example.net"]}}
        with mock.patch.object(plugin.core, "load_config", return_value=config), \
                mock.patch.object(plugin, "scene_existing", return_value={
                    "urls": ["https://stash.example.net/scene/1",
                             "https://www.pornhub.com/view_video.php?viewkey=1"],
                }), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "get_scene",
                                  return_value={"id": "42", "urls": []}), \
                mock.patch.object(plugin, "load_scan_state", return_value={}), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin, "screenshot_probe",
                                  return_value={"etag": "", "length": "",
                                                "error": "offline"}), \
                mock.patch.object(plugin, "mark_scene_status"):
            result = plugin.clear_current({}, {"scene_id": "42"})
        self.assertEqual(captured["input"]["urls"],
                         ["https://stash.example.net/scene/1"])
        self.assertEqual(result["kept_urls"],
                         ["https://stash.example.net/scene/1"])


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

    def test_worker_waits_for_the_first_scrape_pass(self):
        from unittest import mock
        plugin.save_queue({"pid": None, "jobs": [{
            "key": "job-1", "type": "apply", "sceneId": "42",
            "status": "queued", "payload": {"scene_id": "42", "fields": []},
        }]})
        applied = []

        def fake_apply(connection, payload):
            applied.append(payload)
            return {"changes": {}}

        with mock.patch.object(
                plugin, "scan_task_running",
                side_effect=[True, True, False]), \
                mock.patch.object(plugin.time, "sleep", lambda seconds: None), \
                mock.patch.object(plugin, "apply_selected",
                                  side_effect=fake_apply), \
                mock.patch.object(plugin, "mark_scene_status"), \
                mock.patch.object(plugin, "QUEUE_IDLE_EXIT_SECONDS", 0), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "worker.lock"):
            result = plugin.queue_process({}, {})

        # The queued apply only ran once the scan pass reported finished.
        self.assertEqual(result["processed"], 1)
        self.assertEqual(len(applied), 1)

    def test_failed_apply_is_recorded_in_apply_history(self):
        from unittest import mock

        plugin.save_queue({"pid": None, "jobs": [{
            "key": "job-1", "type": "apply", "sceneId": "42",
            "status": "queued", "payload": {
                "scene_id": "42", "scraper": "xnxx",
                "fields": ["title", "tags"], "keep_as_is": False,
            },
        }]})

        with mock.patch.object(plugin, "scan_task_running",
                               return_value=False), \
                mock.patch.object(plugin, "apply_selected",
                                  side_effect=RuntimeError("sceneUpdate failed")), \
                mock.patch.object(plugin, "mark_scene_status"), \
                mock.patch.object(plugin, "QUEUE_IDLE_EXIT_SECONDS", 0), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "worker.lock"):
            result = plugin.queue_process({}, {})

        self.assertEqual(result["processed"], 1)
        job = plugin.load_queue()["jobs"][0]
        self.assertEqual(job["status"], "error")
        self.assertIn("sceneUpdate failed", job["error"])
        entries = plugin.apply_history({}, {"scene_id": "42"})["entries"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["status"], "failed")
        self.assertIn("sceneUpdate failed", entries[0]["error"])
        self.assertEqual(entries[0]["action"], "apply")
        self.assertEqual(entries[0]["fields"], ["tags", "title"])
        self.assertEqual(entries[0]["queue_key"], "job-1")

    def test_undo_ignores_failed_apply_entries(self):
        from unittest import mock

        plugin.append_apply_history({
            "ts": "2026-01-01 00:00:00", "scene_id": "42",
            "action": "apply", "before": {"title": "Old Title"},
        })
        plugin.append_apply_history({
            "ts": "2026-01-01 00:00:10", "scene_id": "42",
            "action": "apply", "status": "failed", "error": "boom",
        })
        captured = {}

        def fake_graphql(base_url, mutation, variables, timeout=None):
            captured.update(variables)
            return {"data": {"sceneUpdate": {"id": "42"}}}

        with mock.patch.object(plugin.core, "graphql",
                               side_effect=fake_graphql), \
                mock.patch.object(plugin, "mark_scene_status"), \
                mock.patch.object(plugin, "clear_scene_override"), \
                mock.patch.object(plugin, "refresh_stored_scene"):
            plugin.undo_apply({}, {"scene_id": "42"})

        self.assertEqual(captured["input"]["title"], "Old Title")

    def test_sigusr1_sets_the_drain_flag(self):
        import signal as signal_module

        plugin._drain_requested = False
        plugin._sigusr1_handler(signal_module.SIGUSR1, None)
        self.assertTrue(plugin._drain_requested)
        plugin._drain_requested = False

    def test_sigusr1_drains_a_worker_waiting_for_the_first_scrape_pass(self):
        from unittest import mock

        plugin.save_queue({"pid": None, "jobs": [{
            "key": "job-1", "type": "apply", "sceneId": "42",
            "status": "queued", "payload": {"scene_id": "42", "fields": []},
        }]})
        applied = []

        def fake_apply(connection, payload):
            applied.append(payload)
            return {"changes": {}}

        def fake_sleep(seconds):
            # Simulate SIGUSR1 arriving while the worker idles on the gate.
            plugin._drain_requested = True

        with mock.patch.object(plugin, "scan_task_running",
                               return_value=True), \
                mock.patch.object(plugin.time, "sleep", fake_sleep), \
                mock.patch.object(plugin, "apply_selected",
                                  side_effect=fake_apply), \
                mock.patch.object(plugin, "mark_scene_status"), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "worker.lock"):
            result = plugin.queue_process({}, {})

        # Nothing was processed, and the gated claim went back to queued.
        self.assertEqual(result["processed"], 0)
        self.assertEqual(applied, [])
        queue = plugin.load_queue()
        self.assertEqual(queue["jobs"][0]["status"], "queued")
        self.assertIsNone(queue["pid"])
        plugin._drain_requested = False

    def test_sigusr1_lets_the_running_job_finish(self):
        from unittest import mock

        plugin.save_queue({"pid": None, "jobs": [{
            "key": "job-1", "type": "apply", "sceneId": "42",
            "status": "queued", "payload": {"scene_id": "42", "fields": []},
        }, {
            "key": "job-2", "type": "apply", "sceneId": "43",
            "status": "queued", "payload": {"scene_id": "43", "fields": []},
        }]})
        applied = []

        def fake_apply(connection, payload):
            applied.append(payload)
            # Signal arrives while the first apply is in flight.
            plugin._drain_requested = True
            return {"changes": {}}

        with mock.patch.object(plugin, "scan_task_running",
                               return_value=False), \
                mock.patch.object(plugin, "apply_selected",
                                  side_effect=fake_apply), \
                mock.patch.object(plugin, "mark_scene_status"), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "worker.lock"):
            result = plugin.queue_process({}, {})

        # Exactly one job ran (the in-flight one); the next stayed queued.
        self.assertEqual(result["processed"], 1)
        self.assertEqual([payload["scene_id"] for payload in applied], ["42"])
        statuses = {job["key"]: job["status"]
                    for job in plugin.load_queue()["jobs"]}
        self.assertEqual(statuses, {"job-1": "done", "job-2": "queued"})
        plugin._drain_requested = False

    def test_scan_task_running_ignores_a_dead_scan_process(self):
        state = plugin.load_scan_state()
        state.update({
            "status": "running", "pid": 999999999,
            "items": {}, "order": [],
        })
        plugin.save_scan_state(state)
        self.assertFalse(plugin.scan_task_running())
        state["status"] = "done"
        plugin.save_scan_state(state)
        self.assertFalse(plugin.scan_task_running())

    def test_apply_worker_leaves_scrape_jobs_for_the_scrape_worker(self):
        from unittest import mock

        plugin.save_queue({"pid": None, "scrape_pid": None, "jobs": [{
            "key": "job-deepen", "type": "deepen", "sceneId": "42",
            "status": "queued", "payload": {"scene_id": "42"},
        }]})
        deepen_calls = []

        def fake_deepen(connection, payload):
            deepen_calls.append(payload)
            return {"added": [], "candidates": 0}

        with mock.patch.object(plugin, "scan_task_running",
                               return_value=False), \
                mock.patch.object(plugin, "deepen", side_effect=fake_deepen), \
                mock.patch.object(plugin, "update_deep_request"), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "worker.lock"), \
                mock.patch.object(plugin, "SCRAPE_QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "scraper.lock"):
            result = plugin.queue_process({}, {})

        self.assertEqual(result["processed"], 0)
        self.assertEqual(deepen_calls, [])
        self.assertEqual(plugin.load_queue()["jobs"][0]["status"], "queued")

        with mock.patch.object(plugin, "scan_task_running",
                               return_value=False), \
                mock.patch.object(plugin, "deepen", side_effect=fake_deepen), \
                mock.patch.object(plugin, "update_deep_request"), \
                mock.patch.object(plugin, "QUEUE_IDLE_EXIT_SECONDS", 0), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "worker.lock"), \
                mock.patch.object(plugin, "SCRAPE_QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "scraper.lock"):
            result = plugin.queue_process({}, {"lane": "scrape"})

        self.assertEqual(result["processed"], 1)
        self.assertEqual(len(deepen_calls), 1)
        queue = plugin.load_queue()
        self.assertEqual(queue["jobs"][0]["status"], "done")
        self.assertIsNone(queue["scrape_pid"])
        self.assertIsNone(queue["pid"])

    def test_scrape_worker_leaves_apply_jobs_for_the_apply_worker(self):
        from unittest import mock

        plugin.save_queue({"pid": None, "scrape_pid": None, "jobs": [{
            "key": "job-apply", "type": "apply", "sceneId": "42",
            "status": "queued", "payload": {"scene_id": "42", "fields": []},
        }]})
        apply_calls = []

        def fake_apply(connection, payload):
            apply_calls.append(payload)
            return {"changes": {}}

        with mock.patch.object(plugin, "scan_task_running",
                               return_value=False), \
                mock.patch.object(plugin, "apply_selected",
                                  side_effect=fake_apply), \
                mock.patch.object(plugin, "mark_scene_status"), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "worker.lock"), \
                mock.patch.object(plugin, "SCRAPE_QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "scraper.lock"):
            result = plugin.queue_process({}, {"lane": "scrape"})

        self.assertEqual(result["processed"], 0)
        self.assertEqual(apply_calls, [])
        self.assertEqual(plugin.load_queue()["jobs"][0]["status"], "queued")

    def test_idle_worker_exits_after_the_idle_timeout(self):
        from unittest import mock
        plugin.save_queue({"pid": None, "scrape_pid": None, "jobs": []})
        with mock.patch.object(plugin, "QUEUE_IDLE_EXIT_SECONDS", 0), \
                mock.patch.object(plugin, "scan_task_running",
                                  return_value=False), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "idle-exit.lock"):
            result = plugin.queue_process({}, {})
        self.assertEqual(result["processed"], 0)
        # The worker released the lane and no longer owns the queue.
        self.assertIsNone(plugin.load_queue()["pid"])

    def test_idle_worker_claims_a_job_queued_while_waiting(self):
        from unittest import mock
        plugin.save_queue({"pid": None, "scrape_pid": None, "jobs": []})
        clock = [1000.0]
        enqueued = []
        applied = []

        def fake_monotonic():
            return clock[0]

        def fake_sleep(seconds):
            if not enqueued:
                enqueued.append(True)
                clock[0] += 3
                data = plugin.load_queue()
                data["jobs"].append({
                    "key": "job-1", "type": "apply", "sceneId": "42",
                    "status": "queued", "payload": {"scene_id": "42"},
                })
                plugin.save_queue(data)
            else:
                # Jump past the idle deadline after the job finishes.
                clock[0] += 200

        def fake_apply(connection, payload):
            applied.append(payload)
            return {"changes": {}}

        with mock.patch.object(plugin, "QUEUE_IDLE_EXIT_SECONDS", 120), \
                mock.patch.object(plugin, "QUEUE_IDLE_POLL_SECONDS", 3), \
                mock.patch.object(plugin.time, "monotonic", fake_monotonic), \
                mock.patch.object(plugin.time, "sleep", fake_sleep), \
                mock.patch.object(plugin, "scan_task_running",
                                  return_value=False), \
                mock.patch.object(plugin, "apply_selected",
                                  side_effect=fake_apply), \
                mock.patch.object(plugin, "mark_scene_status"), \
                mock.patch.object(plugin, "QUEUE_WORKER_LOCK_PATH",
                                  Path(TMP.name) / "idle-poll.lock"):
            result = plugin.queue_process({}, {})

        self.assertEqual(result["processed"], 1)
        self.assertEqual([payload["scene_id"] for payload in applied], ["42"])

    def test_ensure_queue_runners_starts_sleeping_lanes_with_work(self):
        from unittest import mock
        plugin.save_queue({"pid": None, "scrape_pid": None, "jobs": [
            {"key": "a", "type": "apply", "status": "queued"},
            {"key": "b", "type": "deepen", "status": "queued"},
        ]})
        spawned = []

        def fake_spawn(connection, lane):
            spawned.append(lane)
            return {"started": True, "pid": 1}

        with mock.patch.object(plugin, "queue_worker_running",
                               return_value=False), \
                mock.patch.object(plugin, "_spawn_queue_worker",
                                  side_effect=fake_spawn):
            plugin.ensure_queue_runners({})
            # A second poll inside the cooldown must not spawn duplicates.
            plugin.ensure_queue_runners({})

        self.assertEqual(sorted(spawned), ["apply", "scrape"])

    def test_ensure_queue_runners_skips_a_running_lane(self):
        from unittest import mock
        plugin.save_queue({"pid": None, "scrape_pid": None, "jobs": [
            {"key": "a", "type": "apply", "status": "queued"},
            {"key": "b", "type": "deepen", "status": "queued"},
        ]})
        spawned = []

        def fake_spawn(connection, lane):
            spawned.append(lane)
            return {"started": True, "pid": 1}

        with mock.patch.object(plugin, "queue_worker_running",
                               side_effect=lambda lane: lane == "apply"), \
                mock.patch.object(plugin, "_spawn_queue_worker",
                                  side_effect=fake_spawn):
            plugin.ensure_queue_runners({})

        self.assertEqual(spawned, ["scrape"])

    def test_scan_status_restarts_a_sleeping_runner(self):
        from unittest import mock
        plugin.save_queue({"pid": None, "scrape_pid": None, "jobs": [
            {"key": "a", "type": "apply", "status": "queued"},
        ]})
        spawned = []

        def fake_spawn(connection, lane):
            spawned.append(lane)
            return {"started": True, "pid": 1}

        with mock.patch.object(plugin, "queue_worker_running",
                               return_value=False), \
                mock.patch.object(plugin, "_spawn_queue_worker",
                                  side_effect=fake_spawn):
            status = plugin.scan_status({}, {})

        self.assertEqual(spawned, ["apply"])
        # The response already reflects the lane as starting, not SLEEPING.
        self.assertTrue(status["queue_running"])

    def test_queue_start_spawns_one_worker_per_lane(self):
        from unittest import mock

        spawned = []

        def fake_spawn(connection, lane):
            spawned.append(lane)
            return {"started": True,
                    "pid": {"apply": 111, "scrape": 222}[lane]}

        with mock.patch.object(plugin, "queue_worker_running",
                               return_value=False), \
                mock.patch.object(plugin, "_spawn_queue_worker",
                                  side_effect=fake_spawn):
            result = plugin.queue_start({}, {})

        self.assertEqual(sorted(spawned), ["apply", "scrape"])
        self.assertTrue(result["started"])
        self.assertTrue(result["scrape_started"])
        self.assertEqual(result["pid"], 111)
        self.assertEqual(result["scrape_pid"], 222)

    def test_scan_enqueue_creates_a_scan_job(self):
        from unittest import mock

        with mock.patch.object(plugin, "scan_task_running",
                               return_value=False), \
                mock.patch.object(plugin, "queue_start",
                                  return_value={"started": True,
                                                "scrape_started": True}):
            result = plugin.scan_enqueue({}, {"mode": "scan",
                                              "scope": "missing",
                                              "limit": "5"})

        job = result["job"]
        self.assertEqual(job["type"], "scan")
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["payload"], {"scope": "missing", "limit": "5"})
        self.assertFalse(result["already_queued"])

        # A second request while the scan is still queued does not add another.
        with mock.patch.object(plugin, "scan_task_running",
                               return_value=False), \
                mock.patch.object(plugin, "queue_start",
                                  return_value={"started": False}):
            again = plugin.scan_enqueue({}, {"scope": "all"})
        self.assertTrue(again["already_queued"])
        self.assertEqual(len(plugin.load_queue()["jobs"]), 1)

    def test_scan_enqueue_rejects_a_running_scan(self):
        from unittest import mock

        with mock.patch.object(plugin, "scan_task_running",
                               return_value=True):
            with self.assertRaises(plugin.core.OrchestratorError):
                plugin.scan_enqueue({}, {})

    def test_scan_stop_removes_a_queued_scan_job(self):
        plugin.save_queue({"pid": None, "scrape_pid": None, "jobs": [
            {"key": "scan-1", "type": "scan", "status": "queued",
             "sceneId": "", "payload": {}},
            {"key": "dig-1", "type": "deepen", "status": "queued",
             "sceneId": "42", "payload": {}},
        ]})
        result = plugin.scan_stop({}, {})
        self.assertEqual(result["removed_jobs"], 1)
        keys = [job["key"] for job in plugin.load_queue()["jobs"]]
        self.assertEqual(keys, ["dig-1"])

    def test_queue_lane_state_reports_busy_and_stuck(self):
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        old = time.strftime("%Y-%m-%d %H:%M:%S",
                            time.localtime(time.time() - 400))
        data = {"jobs": [
            {"key": "a", "type": "apply", "status": "queued"},
            {"key": "b", "type": "apply", "status": "applying",
             "started_at": now},
            {"key": "c", "type": "deepen", "status": "applying",
             "started_at": old},
        ]}
        apply_state = plugin.queue_lane_state("apply", data, running=True)
        self.assertTrue(apply_state["busy"])
        self.assertFalse(apply_state["stuck"])
        scrape_state = plugin.queue_lane_state("scrape", data, running=True)
        self.assertTrue(scrape_state["busy"])
        self.assertTrue(scrape_state["stuck"])

    def test_queue_restart_clears_dead_runner_and_errors_interrupted_job(self):
        from unittest import mock
        import signal

        plugin.save_queue({"pid": 999999999, "scrape_pid": None, "jobs": [
            {"key": "a", "type": "apply", "status": "applying",
             "sceneId": "42", "started_at": "2026-01-01 00:00:00"},
        ]})
        alive = {"value": True}

        def fake_kill(pid, sig):
            if sig == signal.SIGTERM:
                alive["value"] = False

        with mock.patch.object(plugin, "pid_alive",
                               side_effect=lambda pid: alive["value"]), \
                mock.patch.object(plugin.os, "kill", side_effect=fake_kill), \
                mock.patch.object(plugin.time, "sleep"), \
                mock.patch.object(plugin, "queue_start",
                                  return_value={"started": True}):
            result = plugin.queue_restart({}, {"lane": "apply"})

        self.assertEqual(result["lane"], "apply")
        self.assertTrue(result["stopped_pid"])
        queue = plugin.load_queue()
        self.assertIsNone(queue["pid"])
        self.assertEqual(queue["jobs"][0]["status"], "error")
        self.assertIn("restart", queue["jobs"][0]["error"])

    def test_reset_all_stops_busy_runners_and_starts_fresh_ones(self):
        from unittest import mock

        plugin.save_queue({"pid": 111, "scrape_pid": 222, "jobs": [
            {"key": "a", "type": "apply", "status": "applying",
             "sceneId": "42"},
            {"key": "b", "type": "scan", "status": "queued", "sceneId": ""},
        ]})
        (Path(TMP.name) / "applied.json").write_text('["7"]')
        killed = []

        def fake_kill(pid, sig):
            killed.append((pid, sig))

        with mock.patch.object(plugin, "pid_alive", return_value=True), \
                mock.patch.object(plugin.os, "kill", side_effect=fake_kill), \
                mock.patch.object(plugin.time, "sleep"), \
                mock.patch.object(plugin, "queue_start",
                                  return_value={"started": True}) as started:
            result = plugin.reset_all({}, {})

        self.assertTrue(result["reset"])
        self.assertEqual(sorted(result["stopped"]), ["apply", "scrape"])
        self.assertTrue(result["stopped"]["apply"]["forced"])
        self.assertTrue(result["stopped"]["scrape"]["forced"])
        # Both lanes were signalled, not just the apply one.
        self.assertEqual(sorted({pid for pid, _ in killed}), [111, 222])
        started.assert_called_once_with({}, {})
        self.assertFalse((Path(TMP.name) / "queue.json").exists())
        self.assertFalse((Path(TMP.name) / "applied.json").exists())

    def test_reset_all_still_requires_stopping_a_running_scan(self):
        from unittest import mock

        with mock.patch.object(plugin, "load_scan_state",
                               return_value={"status": "running", "pid": 123}), \
                mock.patch.object(plugin, "pid_alive", return_value=True):
            with self.assertRaises(plugin.core.OrchestratorError):
                plugin.reset_all({}, {})


class ThumbnailCacheTests(unittest.TestCase):
    def test_generate_thumbnail_records_queued_job_and_etag(self):
        from unittest import mock
        old = "/scene/42/screenshot?t=old"
        state = {"items": {"42": {"preview": {
            "scene": {"id": "42", "thumbnail": old}}}}}
        saved = {}

        def fake_graphql(base_url, query, variables=None, timeout=60):
            if "sceneGenerateScreenshot" in query:
                return {"data": {"sceneGenerateScreenshot": "job-1"}}
            return {"data": {"findJob": {"status": "READY"}}}

        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "load_scan_state",
                                  return_value=state), \
                mock.patch.object(plugin, "save_scan_state",
                                  side_effect=lambda data: saved.update(
                                      json.loads(json.dumps(data)))), \
                mock.patch.object(plugin, "load_scene_overrides",
                                  return_value={}), \
                mock.patch.object(plugin, "save_scene_overrides"), \
                mock.patch.object(plugin, "screenshot_probe",
                                  side_effect=lambda *a, **k: {
                                      "etag": "aaaa1111", "length": "1",
                                      "error": ""}):
            result = plugin.generate_thumbnail({}, {"scene_id": "42"})

        self.assertFalse(result["ready"])
        self.assertTrue(result["pending"])
        self.assertEqual(result["screenshot_id"], "job-1")
        preview = saved["items"]["42"]["preview"]
        self.assertGreater(preview["thumbnail_generated_at"], 0)
        self.assertTrue(preview["thumbnail_pending"])
        self.assertEqual(preview["thumbnail_job"], "job-1")
        self.assertEqual(preview["thumbnail_etag_before"], "aaaa1111")
        # The stale image stays until thumbnail_status reports ready.
        self.assertEqual(preview["scene"]["thumbnail"], old)

    def test_generate_thumbnail_reuses_queued_job(self):
        from unittest import mock
        state = {"items": {"42": {"preview": {
            "scene": {"id": "42", "thumbnail": "/scene/42/screenshot?t=old"},
            "thumbnail_generated_at": 900.0,
            "thumbnail_pending": True,
            "thumbnail_job": "job-1",
            "thumbnail_etag_before": "aaaa1111",
        }}}}
        queries = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            queries.append(query)
            return {"data": {"findJob": {"status": "READY"}}}

        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql), \
                mock.patch.object(plugin, "load_scan_state",
                                  return_value=state), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin, "load_scene_overrides",
                                  return_value={}), \
                mock.patch.object(plugin, "save_scene_overrides"), \
                mock.patch.object(plugin, "screenshot_probe",
                                  return_value={"etag": "aaaa1111",
                                                "length": "1", "error": ""}):
            result = plugin.generate_thumbnail({}, {"scene_id": "42"})
        self.assertTrue(result["pending"])
        self.assertTrue(result["reused"])
        self.assertEqual(result["screenshot_id"], "job-1")
        # No second screenshot job was queued behind the running one.
        self.assertFalse(any("sceneGenerateScreenshot" in query
                             for query in queries))

    def test_status_stays_pending_while_job_is_queued(self):
        from unittest import mock
        state = {"items": {"42": {"preview": {
            "scene": {"id": "42", "thumbnail": "/scene/42/screenshot?t=old"},
            "thumbnail_generated_at": 900.0,
            "thumbnail_pending": True,
            "thumbnail_job": "job-1",
            "thumbnail_etag_before": "aaaa1111",
        }}}}
        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  return_value={"data": {"findJob": {
                                      "status": "READY"}}}), \
                mock.patch.object(plugin, "load_scan_state",
                                  return_value=state), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin, "load_scene_overrides",
                                  return_value={}), \
                mock.patch.object(plugin, "save_scene_overrides"), \
                mock.patch.object(plugin, "screenshot_probe",
                                  return_value={"etag": "aaaa1111",
                                                "length": "1", "error": ""}):
            result = plugin.thumbnail_status({}, {"scene_id": "42"})
        self.assertFalse(result["ready"])
        self.assertTrue(result["pending"])

    def test_status_is_ready_when_etag_changes(self):
        from unittest import mock
        state = {"items": {"42": {"preview": {
            "scene": {"id": "42", "thumbnail": "/scene/42/screenshot?t=old"},
            "thumbnail_generated_at": 900.0,
            "thumbnail_pending": True,
            "thumbnail_job": "job-1",
            "thumbnail_etag_before": "aaaa1111",
        }}}}
        saved = {}
        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  return_value={"data": {"findJob": {
                                      "status": "FINISHED"}}}), \
                mock.patch.object(plugin, "load_scan_state",
                                  return_value=state), \
                mock.patch.object(plugin, "save_scan_state",
                                  side_effect=lambda data: saved.update(
                                      json.loads(json.dumps(data)))), \
                mock.patch.object(plugin, "load_scene_overrides",
                                  return_value={}), \
                mock.patch.object(plugin, "save_scene_overrides"), \
                mock.patch.object(plugin, "screenshot_probe",
                                  return_value={"etag": "bbbb2222",
                                                "length": "2", "error": ""}):
            result = plugin.thumbnail_status({}, {"scene_id": "42"})
        self.assertTrue(result["ready"])
        self.assertFalse(result["pending"])
        # The URL is keyed to the new image's ETag, not the old one.
        self.assertIn("t=", result["image"])
        self.assertNotIn("t=old", result["image"])
        self.assertEqual(
            saved["items"]["42"]["preview"]["scene"]["thumbnail"],
            result["image"])
        self.assertFalse(saved["items"]["42"]["preview"]["thumbnail_pending"])


class DeleteSceneTests(unittest.TestCase):
    def test_delete_marks_item_deleted_and_drops_queued_jobs(self):
        from unittest import mock
        state = {"items": {"42": {"status": "pending", "file": "x.mp4"}}}
        saved = {}
        queue = {"pid": None, "jobs": [
            {"key": "a", "sceneId": "42", "status": "queued"},
            {"key": "b", "sceneId": "43", "status": "queued"},
            {"key": "c", "sceneId": "42", "status": "done"},
        ]}
        saved_queue = {}
        history = []
        with mock.patch.object(plugin.core, "load_config", return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  return_value={"data": {
                                      "sceneDestroy": True}}), \
                mock.patch.object(plugin, "load_scan_state",
                                  return_value=state), \
                mock.patch.object(plugin, "save_scan_state",
                                  side_effect=lambda data: saved.update(
                                      json.loads(json.dumps(data)))), \
                mock.patch.object(plugin, "load_deleted_ids",
                                  return_value=set()), \
                mock.patch.object(plugin, "save_deleted_ids") as save_deleted, \
                mock.patch.object(plugin, "load_skipped_ids",
                                  return_value={"42"}), \
                mock.patch.object(plugin, "save_skipped_ids") as save_skipped, \
                mock.patch.object(plugin, "load_queue",
                                  return_value=queue), \
                mock.patch.object(plugin, "save_queue",
                                  side_effect=lambda data: saved_queue.update(
                                      json.loads(json.dumps(data)))), \
                mock.patch.object(plugin, "clear_scene_override"), \
                mock.patch.object(plugin, "append_apply_history",
                                  side_effect=history.append):
            result = plugin.delete_scene({}, {"scene_id": "42"})

        self.assertTrue(result["deleted"])
        self.assertEqual(saved["items"]["42"]["status"], "deleted")
        self.assertIn("deleted_at", saved["items"]["42"])
        save_deleted.assert_called_once_with({"42"})
        save_skipped.assert_called_once_with(set())
        self.assertEqual([job["key"] for job in saved_queue["jobs"]],
                         ["b", "c"])
        self.assertEqual(history[0]["action"], "delete")


class BulkListResumeTests(unittest.TestCase):
    def _scenes(self, ids, variables):
        start = (variables["page"] - 1) * variables["per"]
        chunk = ids[start:start + variables["per"]]
        return [{"id": str(scene_id), "title": "t", "urls": [],
                 "files": [{"path": f"/media/{scene_id}.mp4"}],
                 "studio": {"id": "1", "name": "s"},
                 "performers": [{"id": "1", "name": "p"}],
                 "tags": [], "organized": False, "date": "2024-01-01"}
                for scene_id in chunk]

    def test_resume_returns_every_requested_scene_in_order(self):
        from unittest import mock
        ids = list(range(1, 31))
        calls = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append(dict(variables))
            return {"data": {"findScenes": {
                "scenes": self._scenes(ids, variables)}}}

        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql):
            result = plugin.bulk_list({}, {
                "scope": "all", "limit": 5,
                "scene_ids": [str(value) for value in ids],
            })
        self.assertEqual(result["count"], len(ids))
        self.assertEqual([row["id"] for row in result["items"]],
                         [str(value) for value in ids])
        # Accepted per-page cap, not the small UI limit.
        self.assertEqual(calls[0]["per"], len(ids))

    def test_more_than_500_ids_are_paged(self):
        from unittest import mock
        ids = list(range(1, 601))
        calls = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append(dict(variables))
            return {"data": {"findScenes": {
                "scenes": self._scenes(ids, variables)}}}

        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql):
            result = plugin.bulk_list({}, {
                "scope": "all", "limit": 5,
                "scene_ids": [str(value) for value in ids],
            })
        self.assertEqual(result["count"], len(ids))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["per"], 500)
        self.assertEqual(calls[1]["page"], 2)


class FolderListTests(unittest.TestCase):
    def test_roots_are_folders_without_a_parent(self):
        from unittest import mock
        calls = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append(dict(variables or {}))
            return {"data": {"findFolders": {
                "count": 2,
                "folders": [
                    {"id": "4", "path": "/media/2020", "basename": "2020"},
                    {"id": "3", "path": "/media/NP", "basename": "NP"},
                ],
            }}}

        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql):
            result = plugin.folder_list({}, {})

        self.assertIsNone(result["folder"])
        self.assertEqual([row["basename"] for row in result["folders"]],
                         ["2020", "NP"])
        self.assertEqual(calls[0]["parent"]["modifier"], "IS_NULL")

    def test_path_resolves_folder_and_lists_children(self):
        from unittest import mock
        calls = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append(dict(variables or {}))
            if "ids: $ids" in query:
                return {"data": {"findFolders": {"folders": [{
                    "id": "4", "path": "/media/2020", "basename": "2020",
                    "parent_folders": [],
                }]}}}
            return {"data": {"findFolders": {
                "count": 1,
                "folders": [{"id": "5", "path": "/media/2020/Gay",
                             "basename": "Gay"}],
            }}}

        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  side_effect=fake_graphql):
            result = plugin.folder_list({}, {"path": "/media/2020"})

        self.assertEqual(result["folder"]["id"], "4")
        self.assertEqual(result["folders"][0]["basename"], "Gay")
        self.assertEqual(calls[1]["parent"]["value"], ["4"])

    def test_unknown_path_raises(self):
        from unittest import mock

        with mock.patch.object(plugin.core, "load_config",
                               return_value={}), \
                mock.patch.object(plugin.core, "graphql",
                                  return_value={"data": {"findFolders": {
                                      "folders": []}}}):
            with self.assertRaises(plugin.core.OrchestratorError):
                plugin.folder_list({}, {"path": "/nope"})


class ScanResumeSearchModeTests(unittest.TestCase):
    def test_resume_keeps_saved_filename_only_search_mode(self):
        from unittest import mock
        captured = {}
        rows = [{"id": "1", "title": "Current Scraped Title",
                 "file": "Original_File.mp4",
                 "path": "/media/Original_File.mp4"}]
        existing = {
            "order": ["1"],
            "items": {},
            "last_args": {"filename_only": True, "prefer_filename": True},
        }

        def fake_preview(base_url, current, config, args, progress=None):
            captured.update(args)
            return {"candidates": []}

        with mock.patch.object(plugin, "load_scan_state",
                               return_value=dict(existing)), \
                mock.patch.object(plugin, "save_scan_state"), \
                mock.patch.object(plugin, "applied_scene_ids",
                                  return_value=set()), \
                mock.patch.object(plugin, "bulk_list", return_value={
                    "items": rows, "requested": 1, "total": 1,
                    "scope": "all", "folder": ""}), \
                mock.patch.object(plugin, "get_scene", return_value={
                    "id": "1", "title": "Current Scraped Title", "urls": [],
                    "files": [{"path": "/media/Original_File.mp4"}],
                    "organized": False}), \
                mock.patch.object(plugin, "preview_scene",
                                  side_effect=fake_preview), \
                mock.patch.object(plugin, "append_history"), \
                mock.patch.object(plugin, "clear_scene_override"), \
                mock.patch.object(plugin.core, "load_config",
                                  return_value={}):
            plugin.scan({}, {"resume": 1})

        # A resume sends only ``resume``; the saved filename-only mode must
        # survive into the scraper search instead of using the current title.
        self.assertTrue(captured.get("filename_only"))
        self.assertTrue(captured.get("prefer_filename"))


class ScanWarningTests(unittest.TestCase):
    def test_short_result_set_records_a_scan_warning(self):
        from unittest import mock
        rows = [{"id": "1", "title": "t", "file": "f.mp4",
                 "path": "/media/f.mp4", "organized": False}]
        saved = {}

        with mock.patch.object(plugin, "load_scan_state", return_value={}), \
                mock.patch.object(plugin, "applied_scene_ids",
                                  return_value=set()), \
                mock.patch.object(plugin, "bulk_list", return_value={
                    "items": rows, "requested": 5, "total": 9,
                    "scope": "all", "folder": "/media"}), \
                mock.patch.object(plugin, "save_scan_state",
                                  side_effect=lambda state: saved.update(state)), \
                mock.patch.object(plugin, "get_scene", return_value={
                    "id": "1", "title": "t", "urls": [],
                    "files": [{"path": "/media/f.mp4"}],
                    "organized": False}), \
                mock.patch.object(plugin, "preview_scene",
                                  return_value={"candidates": []}), \
                mock.patch.object(plugin, "append_history"), \
                mock.patch.object(plugin, "clear_scene_override"), \
                mock.patch.object(plugin.core, "load_config",
                                  return_value={}):
            plugin.scan({}, {"scope": "all", "limit": 5})

        self.assertIn("Only 1 of 5", saved.get("scan_warning", ""))
        self.assertIn("9 matched", saved.get("scan_warning", ""))
        # A preview with no candidates must be stored as no_match, not error
        # (the scan-result log used to index candidates[0] unconditionally).
        item = saved["items"]["1"]
        self.assertEqual(item["status"], "no_match")
        self.assertEqual(item["error"], "")


class RefreshStoredSceneTests(unittest.TestCase):
    def test_refresh_updates_preview_scene_and_thumbnail(self):
        from unittest import mock
        state = {"items": {"42": {
            "title": "old",
            "preview": {
                "scene": {"id": "42", "title": "old"},
                "thumbnail_pending": True,
                "thumbnail_job": "job-1",
                "thumbnail_etag_before": "aaaa1111",
            },
        }}}
        saved = {}
        scene = {
            "id": "42", "title": "New Title", "code": "c",
            "date": "2024-01-01", "details": "d", "urls": ["https://x/1"],
            "studio": {"id": "1", "name": "S"},
            "performers": [{"id": "1", "name": "P"}],
            "tags": [], "stash_ids": [], "organized": True,
        }
        with mock.patch.object(plugin, "load_scan_state",
                               return_value=state), \
                mock.patch.object(plugin, "save_scan_state",
                                  side_effect=lambda data: saved.update(
                                      json.loads(json.dumps(data)))), \
                mock.patch.object(plugin, "get_scene",
                                  return_value=scene), \
                mock.patch.object(plugin, "screenshot_probe",
                                  return_value={"etag": "bbbb2222"}):
            plugin.refresh_stored_scene("http://stash", "42", 10)

        item = saved["items"]["42"]
        preview = item["preview"]
        self.assertEqual(preview["scene"]["title"], "New Title")
        self.assertTrue(preview["scene"]["thumbnail"].startswith(
            "/scene/42/screenshot?t="))
        self.assertFalse(preview["thumbnail_pending"])
        self.assertNotIn("thumbnail_job", preview)
        self.assertNotIn("thumbnail_etag_before", preview)
        self.assertEqual(item["title"], "New Title")


class WorkerLogForwardingTests(unittest.TestCase):
    """Worker output is replayed into Stash's log stream on plugin calls."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.offsets = self.tmp / "worker-log-offsets.json"
        self.logs = {
            "apply": self.tmp / "queue-worker.log",
            "scrape": self.tmp / "queue-scraper.log",
        }
        env = mock.patch.dict(os.environ, {
            plugin.QUEUE_LANE_LOG_ENV["apply"]: str(self.logs["apply"]),
            plugin.QUEUE_LANE_LOG_ENV["scrape"]: str(self.logs["scrape"]),
        })
        env.start()
        self.addCleanup(env.stop)
        offsets = mock.patch.object(
            plugin, "WORKER_LOG_OFFSETS_PATH", self.offsets)
        offsets.start()
        self.addCleanup(offsets.stop)

    def _run(self):
        out = io.StringIO()
        with redirect_stderr(out):
            forwarded = plugin.forward_worker_logs()
        return forwarded, out.getvalue()

    def _append(self, lane, text):
        with self.logs[lane].open("a", encoding="utf-8") as handle:
            handle.write(text)

    def test_first_call_skips_existing_history(self):
        self._append("apply", "[ScrapeOrchestrator] old line\n")
        forwarded, out = self._run()
        self.assertEqual(forwarded, 0)
        self.assertEqual(out, "")
        sizes = json.loads(self.offsets.read_text(encoding="utf-8"))
        self.assertEqual(sizes["apply"], self.logs["apply"].stat().st_size)

    def test_new_lines_are_forwarded_once_with_lane_tag(self):
        self._run()
        self._append("apply", "[ScrapeOrchestrator] apply scene=1 changes: {}\n")
        forwarded, out = self._run()
        self.assertEqual(forwarded, 1)
        self.assertEqual(
            out, "[ScrapeOrchestrator] queue apply: apply scene=1 changes: {}\n")
        forwarded, out = self._run()
        self.assertEqual(forwarded, 0)
        self.assertEqual(out, "")

    def test_both_lanes_are_forwarded(self):
        self._run()
        self._append("apply", "[ScrapeOrchestrator] applied\n")
        self._append("scrape", "[ScrapeOrchestrator] scraped\n")
        forwarded, out = self._run()
        self.assertEqual(forwarded, 2)
        self.assertIn("[ScrapeOrchestrator] queue apply: applied\n", out)
        self.assertIn("[ScrapeOrchestrator] queue scrape: scraped\n", out)

    def test_progress_markers_are_consumed_but_not_replayed(self):
        self._run()
        self._append("apply", "\x01p\x020.500\n")
        forwarded, out = self._run()
        self.assertEqual(forwarded, 0)
        self.assertEqual(out, "")
        sizes = json.loads(self.offsets.read_text(encoding="utf-8"))
        self.assertEqual(sizes["apply"], self.logs["apply"].stat().st_size)

    def test_partial_line_waits_for_its_newline(self):
        self._run()
        self._append("apply", "partial")
        forwarded, out = self._run()
        self.assertEqual(forwarded, 0)
        self.assertEqual(out, "")
        self._append("apply", " done\n")
        forwarded, out = self._run()
        self.assertEqual(forwarded, 1)
        self.assertEqual(
            out, "[ScrapeOrchestrator] queue apply: partial done\n")

    def test_truncated_log_restarts_from_the_beginning(self):
        self._append("apply", "[ScrapeOrchestrator] before truncate\n")
        self._run()
        self.logs["apply"].write_text("", encoding="utf-8")
        self._append("apply", "[ScrapeOrchestrator] fresh\n")
        forwarded, out = self._run()
        self.assertEqual(forwarded, 1)
        self.assertEqual(out, "[ScrapeOrchestrator] queue apply: fresh\n")

    def test_line_cap_continues_on_the_next_call(self):
        self._run()
        self._append("apply", "".join(
            f"[ScrapeOrchestrator] line {index}\n" for index in range(5)))
        with mock.patch.object(plugin, "WORKER_LOG_MAX_LINES", 2):
            forwarded, _ = self._run()
            self.assertEqual(forwarded, 2)
            forwarded, _ = self._run()
            self.assertEqual(forwarded, 2)
            forwarded, _ = self._run()
            self.assertEqual(forwarded, 1)

    def test_oversized_line_is_emitted_in_pieces(self):
        self._run()
        self._append("apply", "x" * 40)
        with mock.patch.object(plugin, "WORKER_LOG_MAX_BYTES", 16):
            forwarded, out = self._run()
        self.assertEqual(forwarded, 1)
        self.assertTrue(out.startswith("[ScrapeOrchestrator] queue apply: x"))


if __name__ == "__main__":
    unittest.main()
