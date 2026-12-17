import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))

import orchestrator_core as core  # noqa: E402


def scraper(sid, name, supported=None):
    return core.Scraper(sid, name, [], supported or ["NAME"])


class TitleScoreTests(unittest.TestCase):
    def test_wrong_performer_scores_low(self):
        source = ("Busty Slave Is Tormented In A Suspension By Master "
                  "With Penny Pa")
        wrong = ("Tattooed little Latina slave Vanessa Vega is tight bound "
                 "to wooden post with legs spreaded and gets pussy vibrated "
                 "then fucked with dildo in suspension by master The Pope "
                 "on hogtied")
        score, reasons = core.title_score(source, wrong)
        self.assertLessEqual(score, 0.35)
        self.assertTrue(any("distinctive" in reason for reason in reasons))

    def test_correct_performer_scores_high(self):
        source = ("Busty Slave Is Tormented In A Suspension By Master "
                  "With Penny Pa")
        right = "Busty slave Penny Pax is tormented in a suspension by master"
        score, _ = core.title_score(source, right)
        self.assertGreaterEqual(score, 0.7)

    def test_generic_words_do_not_match(self):
        score, reasons = core.title_score(
            "slave suspension master", "slave suspension master")
        self.assertLessEqual(score, 0.65)


class KeepUrlTests(unittest.TestCase):
    def test_local_urls_are_kept(self):
        self.assertTrue(core.is_kept_url("http://jellyfin:8096/x"))
        self.assertTrue(core.is_kept_url("http://jellyfin:8096/web"))
        self.assertTrue(core.is_kept_url(
            "https://stash.example.net/scene/1",
            ["https://stash.example.net"]))
        self.assertFalse(core.is_kept_url(
            "https://www.pornhub.com/view_video.php?viewkey=1",
            ["https://stash.example.net"]))

    def test_load_config_merges_general_settings(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            config_path = Path(folder) / "priority.toml"
            config_path.write_text(
                "[apply]\ndennied = []\n[general]\n"
                'exclude_tags = ["HD Porn"]\n'
                'keep_url_prefixes = ["http://jellyfin:8096"]\n',
                encoding="utf-8")
            (Path(folder) / "scraper-settings.json").write_text(
                json.dumps({"exclude_tags": ["Bad Tag"],
                            "keep_url_prefixes": ["https://stash.local"]}),
                encoding="utf-8")
            config = core.load_config(config_path)
        self.assertEqual(config["general"]["exclude_tags"], ["Bad Tag"])
        self.assertEqual(config["general"]["keep_url_prefixes"],
                         ["https://stash.local"])
        self.assertEqual(config["apply"]["denied_tags"], ["Bad Tag"])
        self.assertEqual(core.keep_url_prefixes(config), ["https://stash.local"])


class NameTests(unittest.TestCase):
    def test_space_camel_case(self):
        self.assertEqual(core.space_camel_case("JaneDoe"), "Jane Doe")
        self.assertEqual(core.space_camel_case("AJApplegate"), "AJ Applegate")
        self.assertEqual(core.space_camel_case("Jane Doe"), "Jane Doe")
        self.assertEqual(core.space_camel_case("MILF"), "MILF")

    def test_alias_lookup_tries_a_lower_case_spelling(self):
        # An alias stored as "teen" must be found for an incoming "Teen".
        self.assertIn("teen", core.lookup_spellings("Teen"))


class FilenameTitleTests(unittest.TestCase):
    def test_resolution_tokens_are_removed(self):
        cases = {
            "Studio_Scene_720p.mp4": "Studio Scene",
            "Studio_Scene_1080.mp4": "Studio Scene",
            "Studio_Scene_1080p.mkv": "Studio Scene",
            "Studio_Scene_HD.mp4": "Studio Scene",
            "Studio Scene 720P.avi": "Studio Scene",
            "Studio.Scene.1080p.mp4": "Studio Scene",
        }
        for filename, expected in cases.items():
            with self.subTest(filename=filename):
                self.assertEqual(
                    core.title_from_path(f"/media/{filename}"), expected)


class SupportedScrapeTests(unittest.TestCase):
    def test_title_scraping_accepts_name_or_fragment(self):
        self.assertTrue(core.supports_title(
            core.Scraper("a", "A", [], ["FRAGMENT", "NAME", "URL"])))
        self.assertTrue(core.supports_title(
            core.Scraper("b", "B", [], ["NAME", "URL"])))
        self.assertTrue(core.supports_title(
            core.Scraper("f", "F", [], ["FRAGMENT"])))
        self.assertFalse(core.supports_title(
            core.Scraper("c", "C", [], ["URL"])))
        self.assertFalse(core.supports_title(
            core.Scraper("e", "E", [], [])))

    def test_utility_and_broken_fragment_scrapers_are_not_title_scraped(self):
        self.assertFalse(core.supports_title(
            core.Scraper("builtin_autotag", "Auto Tag", [], ["FRAGMENT"])))
        self.assertFalse(core.supports_title(
            core.Scraper("AnalVids", "AnalVids", [], ["FRAGMENT", "URL"])))


class RunTierSupportTests(unittest.TestCase):
    def test_url_only_scraper_is_skipped_without_url(self):
        from unittest import mock
        candidate = core.Candidate(
            core.Scraper("urlonly", "URL Only", [], ["URL"]),
            "fallback", "test")
        with mock.patch.object(core, "scrape_scene_results") as scrape:
            scored = core.run_tier(
                "http://stash", "fallback", [candidate], "Title", None,
                10, 1)
        scrape.assert_not_called()
        self.assertEqual(len(scored), 1)
        self.assertIn("cannot search by title", scored[0].error)

    def test_name_only_scraper_is_called_for_a_title_search(self):
        from unittest import mock
        candidate = core.Candidate(
            core.Scraper("nameonly", "Name Only", [], ["NAME"]),
            "xscrape", "test")
        with mock.patch.object(core, "scrape_scene_results",
                               return_value=([], "", 0.1)) as scrape:
            core.run_tier(
                "http://stash", "xscrape", [candidate], "Title", None,
                10, 1)
        scrape.assert_called_once()

    def test_progress_reports_each_completed_scraper(self):
        from unittest import mock
        candidates = [
            core.Candidate(core.Scraper("a", "A", [], ["FRAGMENT"]),
                           "xscrape", "test"),
            core.Candidate(core.Scraper("b", "B", [], ["FRAGMENT"]),
                           "xscrape", "test"),
        ]
        calls = []
        with mock.patch.object(core, "scrape_scene_results",
                               return_value=([], "", 0.0)):
            core.run_tier(
                "http://stash", "xscrape", candidates, "Title", None,
                10, 5, False,
                on_progress=lambda done, total: calls.append((done, total)))
        self.assertEqual(calls, [(1, 2), (2, 2)])


class TagRulesTests(unittest.TestCase):
    def test_no_tag_names_are_dropped_without_configuration(self):
        self.assertEqual(core.normalize_tag("Hardcore"), "Hardcore")
        self.assertEqual(core.normalize_tag("XXX"), "Xxx")
        # Short tags are a separate, configurable rule.
        self.assertIsNone(core.normalize_tag("HD"))
        self.assertEqual(
            core.normalize_tag("HD", {"allowed_short_tags": ["hd"]}), "HD")

    def test_configured_denied_tags_are_dropped(self):
        config = {"denied_tags": ["HD", "XXX", "Hardcore"]}
        self.assertIsNone(core.normalize_tag("HD", config))
        self.assertIsNone(core.normalize_tag("XXX", config))
        self.assertIsNone(core.normalize_tag("Hardcore", config))

    def test_configured_denied_tags_are_case_insensitive(self):
        self.assertIsNone(core.normalize_tag(
            "Hardcore", {"denied_tags": ["hardcore"]}))


class PreviewBudgetTests(unittest.TestCase):
    def _config(self, **overrides):
        orchestrator = {
            "preview_budget_seconds": 60,
            "preview_seconds_per_scraper": 2,
            "preview_max_seconds": 210,
        }
        orchestrator.update(overrides)
        return {"orchestrator": orchestrator}

    def test_budget_grows_with_the_scraper_count(self):
        self.assertEqual(core.preview_budget(0, self._config()), 60)
        self.assertEqual(core.preview_budget(20, self._config()), 100)

    def test_budget_is_capped(self):
        self.assertEqual(core.preview_budget(500, self._config()), 210)

    def test_missing_settings_fall_back_to_defaults(self):
        self.assertEqual(core.preview_budget(0, {}), 60)
        self.assertEqual(core.preview_budget(10, {"orchestrator": {}}), 80)


class TierHygieneTests(unittest.TestCase):
    def tearDown(self):
        core.UNSUPPORTED_SCRAPERS.clear()

    def test_foreign_scene_url_is_not_sent_to_a_scraper(self):
        from unittest import mock
        candidate = core.Candidate(
            core.Scraper("xnxx", "XNXX", ["xnxx.com"], ["URL", "FRAGMENT"]),
            "fallback", "test")
        with mock.patch.object(core, "scrape_scene_results",
                               return_value=([], "", 0.1)) as scrape:
            core.run_tier(
                "http://stash", "fallback", [candidate], "Title",
                "https://www.xvideos.com/video-1", 10, 1)
        scrape.assert_called_once()
        self.assertIsNone(scrape.call_args.args[3])

    def test_matching_scene_url_is_still_sent(self):
        from unittest import mock
        candidate = core.Candidate(
            core.Scraper("xnxx", "XNXX", ["xnxx.com"], ["URL", "FRAGMENT"]),
            "primary", "test")
        url = "https://www.xnxx.com/video-1"
        with mock.patch.object(core, "scrape_scene_results",
                               return_value=([], "", 0.1)) as scrape:
            core.run_tier(
                "http://stash", "primary", [candidate], "Title", url, 10, 1)
        self.assertEqual(scrape.call_args.args[3], url)

    def test_utility_scraper_is_never_called(self):
        from unittest import mock
        candidate = core.Candidate(
            core.Scraper("builtin_autotag", "Auto Tag", [], ["FRAGMENT"]),
            "fallback", "test")
        with mock.patch.object(core, "scrape_scene_results") as scrape:
            scored = core.run_tier(
                "http://stash", "fallback", [candidate], "Title", None, 10, 1)
        scrape.assert_not_called()
        self.assertIn("utility", scored[0].error)

    def test_scrape_scene_results_refuses_utility_scrapers(self):
        scenes, error, _seconds = core.scrape_scene_results(
            "http://localhost:1", "builtin_autotag", "Title", None, 1)
        self.assertEqual(scenes, [])
        self.assertIn("utility", error)

    def test_unsupported_scraper_is_skipped_after_the_first_error(self):
        from unittest import mock
        candidate = core.Candidate(
            core.Scraper("broken", "Broken", [], ["FRAGMENT"]),
            "fallback", "test")
        with mock.patch.object(
                core, "scrape_scene_results",
                return_value=([], "scraper operation not supported", 0.1)):
            core.run_tier(
                "http://stash", "fallback", [candidate], "Title", None, 10, 1)
        self.assertIn("broken", core.UNSUPPORTED_SCRAPERS)
        with mock.patch.object(core, "scrape_scene_results") as scrape:
            scored = core.run_tier(
                "http://stash", "fallback", [candidate], "Title", None, 10, 1)
        scrape.assert_not_called()
        self.assertIn("not supported", scored[0].error)

    def test_build_tiers_drops_scrapers_that_are_unsupported(self):
        core.UNSUPPORTED_SCRAPERS.add("gone")
        tiers = core.build_tiers(
            None, None,
            [scraper("gone", "Gone"), scraper("ok", "OK")],
            {"priority": {}, "orchestrator": {"max_fallback": 10}})
        ids = [candidate.scraper.id
               for _name, candidates in tiers for candidate in candidates]
        self.assertNotIn("gone", ids)
        self.assertIn("ok", ids)


class ScrapeInputModeTests(unittest.TestCase):
    def test_name_scraper_uses_query_input(self):
        from unittest import mock
        calls = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append(variables)
            return {"data": {"scrapeSingleScene": []}}

        with mock.patch.object(core, "graphql", side_effect=fake_graphql):
            core.scrape_scene_results(
                "http://stash", "nameonly", "My Title", None, 5,
                title_query=True)
        self.assertEqual(calls[0]["input"], {"query": "My Title"})

    def test_fragment_scraper_uses_scene_input(self):
        from unittest import mock
        calls = []

        def fake_graphql(base_url, query, variables=None, timeout=60):
            calls.append(variables)
            return {"data": {"scrapeSingleScene": []}}

        with mock.patch.object(core, "graphql", side_effect=fake_graphql):
            core.scrape_scene_results(
                "http://stash", "frag", "My Title", None, 5)
        self.assertEqual(calls[0]["input"], {"scene_input": {
            "title": "My Title"}})


class ResolveEntryTests(unittest.TestCase):
    def test_exact_id_wins_over_case_collision(self):
        scrapers = [
            scraper("xhamster", "xHamster"),
            scraper("Xhamster", "xhamster"),
        ]
        resolved = core.resolve_entries(["xhamster"], scrapers)
        self.assertEqual([s.id for s in resolved], ["xhamster"])
        resolved = core.resolve_entries(["Xhamster"], scrapers)
        self.assertEqual([s.id for s in resolved], ["Xhamster"])

    def test_display_name_resolves(self):
        scrapers = [scraper("pornhub", "Pornhub")]
        resolved = core.resolve_entries(["Pornhub"], scrapers)
        self.assertEqual([s.id for s in resolved], ["pornhub"])

    def test_ambiguous_display_name_skipped(self):
        scrapers = [
            scraper("a", "Same Name"),
            scraper("b", "Same Name"),
        ]
        self.assertEqual(core.resolve_entries(["Same Name"], scrapers), [])

    def test_legacy_script_ids_map_to_xscrape(self):
        scrapers = [
            scraper("xnxx", "XNXX"),
            scraper("fuxxx", "Fuxxx"),
            scraper("01tube", "01Tube"),
        ]
        self.assertEqual(
            [s.id for s in core.resolve_entries(
                ["xnxx-script", "fuxxx-script", "01tube-script"], scrapers)],
            ["xnxx", "fuxxx", "01tube"])
        # Exact current ids still win over any legacy mapping.
        self.assertEqual(
            [s.id for s in core.resolve_entries(["xnxx"], scrapers)],
            ["xnxx"])

    def test_current_id_resolves_on_legacy_script_install(self):
        scrapers = [scraper("xnxx-script", "XNXX")]
        self.assertEqual(
            [s.id for s in core.resolve_entries(["xnxx"], scrapers)],
            ["xnxx-script"])

    def test_legacy_script_id_resolves_for_apply(self):
        from unittest import mock
        scrapers = [scraper("xnxx", "XNXX")]
        with mock.patch.object(core, "list_scrapers", return_value=scrapers):
            resolved = core.resolve_scraper("http://stash", "xnxx-script")
        self.assertEqual(resolved.id, "xnxx")

    def test_current_id_resolves_against_legacy_install(self):
        from unittest import mock
        scrapers = [scraper("xnxx-script", "XNXX")]
        with mock.patch.object(core, "list_scrapers", return_value=scrapers):
            resolved = core.resolve_scraper("http://stash", "xnxx")
        self.assertEqual(resolved.id, "xnxx-script")


class ChooseSceneTests(unittest.TestCase):
    def test_select_by_url_then_index(self):
        scenes = [{"urls": ["https://a/1"]}, {"urls": ["https://b/2"]}]
        self.assertEqual(
            core.choose_scene(scenes, 1), scenes[1])
        self.assertEqual(
            core.choose_scene(scenes, 0, "https://b/2"), scenes[1])
        self.assertEqual(
            core.choose_scene(scenes, 99), scenes[0])


class UrlOnlyTierTests(unittest.TestCase):
    def test_url_only_runs_only_matching_scrapers(self):
        scrapers = [
            core.Scraper("pornhub", "Pornhub", ["pornhub.com"], ["URL"]),
            core.Scraper("xvideos", "XVideos", ["xvideos.com"], ["URL"]),
        ]
        config = {"priority": {
            "primary": ["pornhub"], "secondary": ["xvideos"]}}
        tiers = core.build_tiers(
            "some file.mp4", "https://www.pornhub.com/view_video.php?viewkey=1",
            scrapers, config, urls=[], url_only=True)
        self.assertEqual([name for name, _ in tiers], ["source"])
        self.assertEqual(
            [candidate.scraper.id for candidate in tiers[0][1]], ["pornhub"])
        self.assertNotIn("primary", [name for name, _ in tiers])
        self.assertNotIn("fallback", [name for name, _ in tiers])


class ExcludedUrlTierTests(unittest.TestCase):
    def setUp(self):
        self.scrapers = [
            core.Scraper("pornhub", "Pornhub", ["pornhub.com"], ["FRAGMENT"]),
            core.Scraper("blocked", "Blocked", ["blocked.com"], ["FRAGMENT"]),
        ]
        self.config = {
            "priority": {"primary": ["pornhub"], "exclude": ["blocked"]},
            "orchestrator": {"max_fallback": 24},
        }

    def test_excluded_scraper_runs_when_the_scene_url_matches(self):
        tiers = core.build_tiers(
            "clip.mp4", "https://www.blocked.com/video/1",
            self.scrapers, self.config, include_fallback=False)
        source = dict((name, candidates) for name, candidates in tiers)
        self.assertEqual(
            [candidate.scraper.id for candidate in source["source"]], ["blocked"])

    def test_excluded_scraper_is_skipped_for_title_and_filename_matches(self):
        tiers = core.build_tiers(
            "clip.mp4", None, self.scrapers, self.config,
            include_fallback=True)
        ids = {candidate.scraper.id
               for _name, candidates in tiers for candidate in candidates}
        self.assertNotIn("blocked", ids)
        self.assertIn("pornhub", ids)


class TierOrderTests(unittest.TestCase):
    def setUp(self):
        self.scrapers = [
            core.Scraper("pornhub", "Pornhub", ["pornhub.com"], ["FRAGMENT"]),
            core.Scraper("xvideos", "XVideos", ["xvideos.com"], ["FRAGMENT"]),
            core.Scraper("eporner", "Eporner", ["eporner.com"], ["FRAGMENT"]),
            core.Scraper("builtin_a", "Builtin A", ["a.com"], ["FRAGMENT"]),
            core.Scraper("builtin_b", "Builtin B", ["b.com"], ["FRAGMENT"]),
        ]
        self.config = {
            "priority": {
                "primary": ["pornhub"],
                "secondary": ["xvideos"],
                "xscrape": ["eporner"],
            },
            "orchestrator": {"max_fallback": 24},
        }

    def test_xscrape_runs_between_secondary_and_fallback(self):
        tiers = core.build_tiers(
            "clip.mp4", None, self.scrapers, self.config,
            include_fallback=True)
        self.assertEqual(
            [name for name, _ in tiers],
            ["primary", "secondary", "xscrape", "fallback"])
        fallback = tiers[-1][1]
        self.assertEqual(
            sorted(candidate.scraper.id for candidate in fallback),
            ["builtin_a", "builtin_b"])

    def test_first_pass_skips_fallback_scrapers(self):
        tiers = core.build_tiers(
            "clip.mp4", None, self.scrapers, self.config,
            include_fallback=False)
        self.assertNotIn("fallback", [name for name, _ in tiers])

    def test_dig_runs_only_non_xscrape_scrapers(self):
        tiers = core.build_tiers(
            "clip.mp4", None, self.scrapers, self.config,
            fallback_only=True)
        self.assertEqual([name for name, _ in tiers], ["fallback"])
        self.assertEqual(
            sorted(candidate.scraper.id for candidate in tiers[0][1]),
            ["builtin_a", "builtin_b"])

    def test_dig_phase_status_advances_and_exhausts(self):
        status = core.dig_phase_status(
            self.scrapers, self.config, ["pornhub"])
        self.assertEqual(status["dig_phase"], 2)
        self.assertEqual(status["dig_phases"], 4)
        self.assertEqual(status["dig_phase_name"], "secondary")
        self.assertTrue(status["can_dig"])

        status = core.dig_phase_status(
            self.scrapers, self.config,
            ["pornhub", "xvideos", "eporner"])
        self.assertEqual(status["dig_phase"], 4)
        self.assertEqual(status["dig_phase_name"], "fallback")
        self.assertTrue(status["can_dig"])

        status = core.dig_phase_status(
            self.scrapers, self.config,
            ["pornhub", "xvideos", "eporner", "builtin_a", "builtin_b"])
        self.assertEqual(status["dig_phase"], 4)
        self.assertFalse(status["can_dig"])

    def test_next_dig_phase_returns_untried_scrapers(self):
        name, group = core.next_dig_phase(
            self.scrapers, self.config, ["pornhub"])
        self.assertEqual(name, "secondary")
        self.assertEqual([scraper.id for scraper in group], ["xvideos"])

        name, group = core.next_dig_phase(
            self.scrapers, self.config, ["pornhub", "xvideos"])
        self.assertEqual(name, "xscrape")
        self.assertEqual([scraper.id for scraper in group], ["eporner"])

        name, group = core.next_dig_phase(
            self.scrapers, self.config,
            ["pornhub", "xvideos", "eporner", "builtin_a", "builtin_b"])
        self.assertEqual((name, group), ("", []))


class ResolveEntityTests(unittest.TestCase):
    def test_find_one_scan_index_matches_without_extra_queries(self):
        from unittest import mock
        items = [
            {"id": "1", "name": "Big Tits", "aliases": []},
            {"id": "2", "name": "Other Tag", "aliases": ["Big Tits"]},
        ]
        response = {"data": {"findTags": {"tags": items}}}
        index = {}
        with mock.patch.object(core, "graphql",
                               return_value=response) as graphql:
            self.assertEqual(
                core.find_one("http://stash", "Tag", "Big Tits", 10,
                              index=index)["id"], "1")
            # Alias-only lookups use the same loaded index.
            self.assertEqual(
                core.find_one("http://stash", "Tag", "Unknown Alias", 10,
                              index=index), None)
            self.assertEqual(graphql.call_count, 1)
            self.assertIn("Tag", index)

    def test_ambiguous_normalized_names_prefer_exact_spelling(self):
        from unittest import mock
        items = [
            {"id": "1468", "name": "Big Tits", "aliases": []},
            {"id": "10738", "name": "big-tits", "aliases": []},
        ]
        response = {"data": {"findTags": {"tags": items}}}
        with mock.patch.object(core, "graphql", return_value=response):
            self.assertEqual(
                core.find_one("http://stash", "Tag", "Big Tits", 10)["id"],
                "1468")
            self.assertEqual(
                core.find_by_normalized_name(
                    "http://stash", "Tag", "Big Tits", 10)["id"],
                "1468")

    def test_tag_create_race_falls_back_to_normalized_lookup(self):
        from unittest import mock
        with mock.patch.object(core, "find_one", return_value=None), \
                mock.patch.object(core, "find_by_normalized_name",
                                  return_value={"id": "77"}), \
                mock.patch.object(core, "create_entity",
                                  side_effect=core.OrchestratorError(
                                      "tag already exists")):
            self.assertEqual(
                core.resolve_entity("http://stash", "Tag", "Big Tits",
                                    None, 10), "77")


class ConfigWarningTests(unittest.TestCase):
    def test_unresolved_reported(self):
        scrapers = [scraper("pornhub", "Pornhub")]
        config = {"priority": {"primary": ["pornhub", "missing"]}}
        warnings = core.config_warnings(config, scrapers)
        self.assertTrue(any("missing" in w for w in warnings))


class MetadataRankingTests(unittest.TestCase):
    TITLE = ("Busty Slave Is Tormented In A Suspension By Master "
             "With Penny Pa")
    MATCH = "Busty slave Penny Pax is tormented in a suspension by master"

    def _scene(self, **extra):
        scene = {"title": self.MATCH}
        scene.update(extra)
        return scene

    def test_richer_metadata_scores_higher(self):
        sparse = self._scene()
        rich = self._scene(
            date="2024-01-01",
            code="ABC123",
            details="Penny Pax in a long suspension scene.",
            urls=["https://example.com/scene"],
            studio={"name": "Studio X"},
            performers=[{"name": "Penny Pax"}],
            tags=[{"name": "Bondage"}],
            image="https://example.com/cover.jpg",
        )
        sparse_score, _, _ = core.score_scene(self.TITLE, None, sparse)
        rich_score, _, _ = core.score_scene(self.TITLE, None, rich)
        self.assertGreater(rich_score, sparse_score)
        self.assertGreater(core.scene_completeness(rich),
                           core.scene_completeness(sparse))

    def test_completeness_is_normalised(self):
        self.assertEqual(core.scene_completeness({}), 0.0)
        full = self._scene(
            date="2024-01-01",
            code="ABC123",
            details="Details.",
            urls=["https://example.com/scene"],
            studio={"name": "Studio X"},
            performers=[{"name": "Penny Pax"}],
            tags=[{"name": "Bondage"}],
            image="https://example.com/cover.jpg",
        )
        self.assertAlmostEqual(core.scene_completeness(full), 1.0)

    def test_metadata_does_not_rescue_generic_title(self):
        # A generic-only title match must stay weak even with every field.
        generic = {
            "title": "slave suspension master",
            "date": "2024-01-01",
            "code": "ABC123",
            "details": "Details.",
            "urls": ["https://example.com/scene"],
            "studio": {"name": "Studio X"},
            "performers": [{"name": "Someone"}],
            "tags": [{"name": "Bondage"}],
            "image": "https://example.com/cover.jpg",
        }
        score, title_value, _ = core.score_scene(
            "slave suspension master", None, generic)
        self.assertLessEqual(title_value, 0.65)
        self.assertLess(score, 0.58)


if __name__ == "__main__":
    unittest.main()
