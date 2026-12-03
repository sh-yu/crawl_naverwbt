import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from naverwbt.export import episode_numbers, episode_range, export_episodes, save_episode
from naverwbt.naver import CrawlError, panel_urls, parse_source


class SourceTests(unittest.TestCase):
    def test_supported_inputs(self):
        self.assertEqual(parse_source("651673"), (651673, None))
        self.assertEqual(
            parse_source("https://m.comic.naver.com/bestChallenge/detail.nhn?titleId=810260&no=4"),
            (810260, 4),
        )
        self.assertEqual(parse_source("comic.naver.com/challenge/list?titleId=701704"), (701704, None))

    def test_rejects_foreign_addresses_and_invalid_numbers(self):
        for value in (
            "https://comic.naver.com.example.org/webtoon/list?titleId=651673",
            "https://comic.naver.com@elsewhere.example/webtoon/list?titleId=651673",
            "https://comic.naver.com/webtoon/detail?titleId=651673&no=0",
        ):
            with self.subTest(value=value), self.assertRaises(CrawlError):
                parse_source(value)
        self.assertEqual(episode_numbers([7, "2", 7]), [2, 7])
        self.assertEqual(list(episode_range(2, 4)), [2, 3, 4])
        self.assertEqual(len(episode_range(1, 514)), 514)
        for values in [(5, 2), (True, 4)]:
            with self.subTest(values=values), self.assertRaises(CrawlError):
                episode_range(*values)

    def test_only_ordered_viewer_panels_are_collected(self):
        first = "https://image-comic.pstatic.net/panel-a.png"
        second = "https://shared-comic.pstatic.net/panel-b.jpg"
        markup = f"""
            <img id="content_image_ad" src="{second}">
            <div class="wt_viewer">
              <img src="{second}">
              <img id="content_image_0" src="/spinner.gif" data-src="{first}">
              <img id="content_image_1" src="{second}">
              <img id="content_image_2" src="{first}">
            </div>
        """
        self.assertEqual(panel_urls(markup), [first, second])
        with self.assertRaises(CrawlError):
            panel_urls('<div class="wt_viewer"><img id="content_image_0" src="https://elsewhere.example/file"></div>')


class SampleNaver:
    def panels(self, title, episode):
        return "viewer", ["first", "second"]

    def download_panel(self, url, referer, target):
        color = "red" if url == "first" else "blue"
        with Image.new("RGB", (20, 40), color) as panel:
            panel.save(target, format="PNG")


class ExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name)
        self.title = {"id": 42, "name": "테스트: 작품"}
        self.naver = SampleNaver()

    def test_jpg_splits_and_keeps_panel_order(self):
        with patch("naverwbt.export.JPEG_MAX_HEIGHT", 50):
            status, folder = save_episode(self.naver, self.title, 7, self.output, "jpg", lambda *_: None)
        self.assertEqual(status, "saved")
        first, second = sorted(folder.glob("*.jpg"))
        with Image.open(first) as page, Image.open(second) as next_page:
            self.assertEqual(page.size, (20, 50))
            self.assertEqual(next_page.size, (20, 30))
            self.assertGreater(page.getpixel((10, 10))[0], 240)
            self.assertGreater(next_page.getpixel((10, 10))[2], 240)

    def test_zip_preserves_format_and_reuses_output(self):
        status, folder = save_episode(self.naver, self.title, 7, self.output, "zip", lambda *_: None)
        self.assertEqual(status, "saved")
        with ZipFile(folder / "panels.zip") as archive:
            self.assertEqual(archive.namelist(), ["0001.png", "0002.png"])
            self.assertTrue(archive.read("0002.png").startswith(b"\x89PNG"))
        status, same_folder = save_episode(self.naver, self.title, 7, self.output, "zip", lambda *_: None)
        self.assertEqual((status, same_folder), ("exists", folder))

    def test_bad_image_has_no_partial_result(self):
        def corrupt_panel(url, referer, target):
            target.write_text("not an image")

        events = []
        with patch.object(self.naver, "download_panel", corrupt_panel):
            export_episodes(self.naver, self.title, [7], self.output, "jpg", events.append)
        self.assertEqual([event["type"] for event in events], ["start", "progress", "failed"])
        self.assertEqual(list(self.output.glob("*/*")), [])


if __name__ == "__main__":
    unittest.main()
