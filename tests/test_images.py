import base64
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory()
# Load the backend under its own module name with an isolated image cache, so
# this suite neither reads nor reshapes the state paths the queue tests set up.
os.environ["SCRAPE_ORCHESTRATOR_IMAGES"] = str(Path(TMP.name) / "images")
sys.path.insert(0, str(ROOT / "plugin"))
_SPEC = importlib.util.spec_from_file_location(
    "ScrapeOrchestratorImages", ROOT / "plugin" / "ScrapeOrchestrator.py")
plugin = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(plugin)

# 1x1 transparent PNG.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")


def image_args(**overrides):
    args = {
        "scene_id": "42",
        "scraper": "xnxx",
        "title": "Example title",
        "url": "https://www.xnxx.com/video-abc/example",
        "result_index": 0,
        "result_url": "https://www.xnxx.com/video-abc/example",
        "generic": False,
        "url_only": False,
    }
    args.update(overrides)
    return args


class UuEncodeTests(unittest.TestCase):
    def test_round_trip(self):
        text = plugin.uuencode_image(PNG, "image.png")
        self.assertTrue(text.startswith("begin 644 image.png\n"))
        self.assertTrue(text.rstrip().endswith("end"))
        self.assertEqual(plugin.uudecode_image(text), PNG)

    def test_round_trip_empty_and_long_payloads(self):
        for size in (0, 1, 44, 45, 46, 2000):
            payload = bytes(range(256)) * (size // 256) + bytes(range(size % 256))
            text = plugin.uuencode_image(payload, "image.bin")
            self.assertEqual(plugin.uudecode_image(text), payload)

    def test_mime_type_sniffing(self):
        self.assertEqual(plugin.image_mime_type(PNG), "image/png")
        self.assertEqual(plugin.image_mime_type(b"\xff\xd8\xff\xe0rest"),
                         "image/jpeg")
        self.assertEqual(plugin.image_mime_type(b"GIF89a...."), "image/gif")
        self.assertEqual(plugin.image_mime_type(b"RIFF\0\0\0\0WEBPVP8 "),
                         "image/webp")
        self.assertEqual(plugin.image_mime_type(b"not an image"), "")


class ImageCacheTests(unittest.TestCase):
    def setUp(self):
        for path in plugin.IMAGE_CACHE_DIR.glob("*.uu"):
            path.unlink()

    def test_store_and_load(self):
        key = plugin.image_cache_key(image_args())
        self.assertTrue(plugin.store_cached_image(key, PNG_DATA_URL))
        path = plugin.image_cache_path(key)
        self.assertTrue(path.exists())
        # Stored as ASCII text, not binary.
        self.assertTrue(path.read_text(encoding="ascii").startswith("begin "))
        self.assertEqual(plugin.load_cached_image(key), PNG_DATA_URL)

    def test_missing_and_invalid_keys_return_empty(self):
        self.assertEqual(plugin.load_cached_image(""), "")
        self.assertEqual(plugin.load_cached_image("../../etc/passwd"), "")
        self.assertEqual(plugin.load_cached_image("0" * 32), "")

    def test_rejects_non_image_payloads(self):
        key = plugin.image_cache_key(image_args())
        self.assertFalse(plugin.store_cached_image(
            key, "data:image/png;base64," + base64.b64encode(b"junk").decode()))
        self.assertFalse(plugin.store_cached_image(key, "https://example/x.png"))

    def test_key_is_stable_and_result_specific(self):
        first = plugin.image_cache_key(image_args())
        second = plugin.image_cache_key(image_args())
        self.assertEqual(first, second)
        other = plugin.image_cache_key(image_args(result_url="https://x/2"))
        self.assertNotEqual(first, other)

    def test_candidate_images_reads_cache_without_network(self):
        key = plugin.image_cache_key(image_args())
        plugin.store_cached_image(key, PNG_DATA_URL)
        reply = plugin.candidate_images(None, {
            "scene_id": "42",
            "candidates": [image_args(), image_args(result_url="https://x/2")],
        })
        self.assertEqual(reply["fetched"], 0)
        self.assertEqual(reply["images"][0]["key"], key)
        self.assertEqual(reply["images"][0]["image"], PNG_DATA_URL)
        self.assertEqual(reply["images"][1]["image"], "")

    def test_candidate_images_fetches_missing_in_one_batch(self):
        from unittest import mock
        candidates = [image_args(result_url=f"https://fetch/{index}",
                                 image_url=f"https://img/{index}.png")
                      for index in range(6)]
        calls = []

        def fake_download(url, timeout=10.0, referer=""):
            calls.append(url)
            return PNG_DATA_URL

        with mock.patch.object(plugin, "download_image_data_url",
                               side_effect=fake_download):
            reply = plugin.candidate_images(None, {
                "scene_id": "42", "candidates": candidates,
                "fetch": True, "limit": 4,
            })

        self.assertEqual(reply["fetched"], 4)
        self.assertEqual(len(calls), 4)
        images = {entry["index"]: entry["image"] for entry in reply["images"]}
        for index in range(4):
            self.assertEqual(images[index], PNG_DATA_URL)
        for index in (4, 5):
            self.assertEqual(images[index], "")
        # The fetched images are now cached without another download.
        with mock.patch.object(plugin, "download_image_data_url",
                               side_effect=AssertionError("should not download")):
            again = plugin.candidate_images(None, {
                "scene_id": "42", "candidates": candidates,
                "fetch": True, "limit": 4,
            })
        self.assertEqual(again["fetched"], 0)
        self.assertEqual(again["images"][0]["image"], PNG_DATA_URL)

    def test_prune_keeps_newest_files(self):
        for index in range(5):
            plugin.store_cached_image(
                plugin.image_cache_key(image_args(result_url=f"https://x/{index}")),
                PNG_DATA_URL)
        plugin.prune_image_cache(max_files=2)
        self.assertEqual(len(list(plugin.IMAGE_CACHE_DIR.glob("*.uu"))), 2)


if __name__ == "__main__":
    unittest.main()
