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


class NameTests(unittest.TestCase):
    def test_space_camel_case(self):
        self.assertEqual(core.space_camel_case("JaneDoe"), "Jane Doe")
        self.assertEqual(core.space_camel_case("AJApplegate"), "AJ Applegate")
        self.assertEqual(core.space_camel_case("Jane Doe"), "Jane Doe")
        self.assertEqual(core.space_camel_case("MILF"), "MILF")


class SupportedScrapeTests(unittest.TestCase):
    def test_title_scraping_requires_fragment(self):
        self.assertTrue(core.supports_title(
            core.Scraper("a", "A", [], ["FRAGMENT", "NAME", "URL"])))
        self.assertFalse(core.supports_title(
            core.Scraper("b", "B", [], ["NAME", "URL"])))
        self.assertFalse(core.supports_title(
            core.Scraper("c", "C", [], [])))


class RunTierSupportTests(unittest.TestCase):
    def test_name_only_scraper_is_skipped_without_url(self):
        from unittest import mock
        candidate = core.Candidate(
            core.Scraper("nameonly", "Name Only", [], ["NAME", "URL"]),
            "fallback", "test")
        with mock.patch.object(core, "scrape_scene_results") as scrape:
            scored = core.run_tier(
                "http://stash", "fallback", [candidate], "Title", None,
                10, 1)
        scrape.assert_not_called()
        self.assertEqual(len(scored), 1)
        self.assertIn("cannot scrape by title", scored[0].error)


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


class ResolveEntityTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
