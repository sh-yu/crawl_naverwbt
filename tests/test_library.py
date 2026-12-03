import shutil
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from zipfile import ZipFile

from PIL import Image

from naverwbt.export import save_episode
from naverwbt.library import Library
from naverwbt.naver import CrawlError, Naver
from test_crawler import SampleNaver

TITLE = {"id": 42, "name": "테스트", "category": "webtoon", "thumbnail": None}


def row(number, locked=False):
    return {"no": number, "name": f"회차 {number}", "date": "26.12.03", "locked": locked}


class Stopped(Exception):
    pass


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "library"
        self.library = Library(self.root)
        self.catalog = [row(1), row(3), row(5, locked=True)]

    def test_reopens_queue_and_resumes_only_unfinished_request(self):
        folder = self.library.store(TITLE, self.catalog)

        def stop_on_second(event):
            if event["type"] == "start" and event["number"] == 3:
                raise Stopped()

        with self.library.open(folder) as series:
            with self.assertRaises(Stopped):
                series.save(SampleNaver(), TITLE, [1, 3], "jpg", stop_on_second)
        reopened = Library(self.root)
        title, catalog, exported_folder = reopened.cached(42)
        self.assertEqual([entry["no"] for entry in catalog], [1, 3, 5])
        self.assertTrue(catalog[-1]["locked"])
        with reopened.open(exported_folder) as series:
            saved, pending = series.state()
            self.assertEqual(saved, {1: ["jpg"]})
            self.assertEqual(pending, {"jpg": [3], "zip": []})
            series.save(SampleNaver(), title, pending["jpg"], "jpg", lambda _: None)
            self.assertEqual(series.state(), ({1: ["jpg"], 3: ["jpg"]}, {"jpg": [], "zip": []}))

    def test_imports_existing_folders_and_relative_index_survives_move(self):
        old = self.root / "이전 이름 (42)" / "001-JPG"
        old.mkdir(parents=True)
        with Image.new("RGB", (20, 30)) as sample:
            sample.save(old / "part-001.jpg")
        folder = self.library.store(TITLE, self.catalog)
        self.assertEqual(folder, old.parent)
        with self.library.open(folder) as series:
            self.assertEqual(series.state()[0], {1: ["jpg"]})
            series.remember(1, 0.42)

        moved = self.root.with_name("moved")
        shutil.move(self.root, moved)
        index = Library(moved)
        _, _, folder = index.cached(42)
        with index.open(folder) as series:
            self.assertEqual(series.position(1), 0.42)
            self.assertEqual(series.readable("zip")[0]["paths"], [folder / "001-JPG" / "part-001.jpg"])
        with closing(sqlite3.connect(folder / "episodes.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT path FROM files").fetchone()[0], "001-JPG/part-001.jpg")

    def test_failed_export_stays_queued_for_its_format(self):
        folder = self.library.store(TITLE, self.catalog)
        naver = SampleNaver()
        naver.panels = Mock(side_effect=CrawlError("연결 실패"))
        with self.library.open(folder) as series:
            series.save(naver, TITLE, [3], "zip", lambda _: None)
            self.assertEqual(series.state()[1], {"jpg": [], "zip": [3]})
            self.assertEqual(series.db.execute("SELECT error FROM queue").fetchone()[0], "연결 실패")

    def test_recovers_when_files_are_published_before_index_update(self):
        folder = self.library.store(TITLE, self.catalog)

        def stop_before_download(_event):
            raise Stopped()

        with self.library.open(folder) as series:
            with self.assertRaises(Stopped):
                series.save(SampleNaver(), TITLE, [3], "zip", stop_before_download)
            self.assertEqual(series.state()[1]["zip"], [3])
        save_episode(SampleNaver(), TITLE, 3, self.root, "zip", lambda *_: None)
        self.library.store(TITLE, self.catalog)
        with self.library.open(folder) as series:
            self.assertEqual(series.state(), ({3: ["zip"]}, {"jpg": [], "zip": []}))

    def test_sync_indexes_detached_and_legacy_works_preserving_last_opened_episode(self):
        folder = self.library.store(TITLE, self.catalog)
        with self.library.open(folder) as series:
            series.save(SampleNaver(), TITLE, [1, 3], "jpg", lambda _: None)
            series.mark_read(3)
            series.mark_read(1)
            series.remember(1, 0.42)
        detached = self.root / "다른 PC에서 복사한 작품"
        folder.rename(detached)
        legacy = self.root / "이전 작품 (55)" / "007-JPG"
        legacy.mkdir(parents=True)
        with Image.new("RGB", (20, 30)) as sample:
            sample.save(legacy / "part-001.jpg")
        broken = self.root / "손상된 DB"
        broken.mkdir()
        (broken / "episodes.sqlite3").write_text("not a database", encoding="utf-8")

        self.assertEqual(self.library.sync_saved(), (2, [broken.name]))
        works = {work["id"]: work for work in self.library.works()}
        self.assertEqual(works[42]["folder"], detached)
        self.assertEqual(works[42]["last_read"][0], 1)
        self.assertEqual(works[55]["name"], "이전 작품")
        with self.library.open(detached) as series:
            self.assertEqual(series.position(1), 0.42)
            self.assertEqual([item["name"] for item in series.readable("jpg")], ["회차 1", "회차 3"])
        with self.library.open(legacy.parent) as series:
            self.assertEqual(series.readable("jpg")[0]["number"], 7)

    def test_reader_uses_other_format_if_preferred_file_was_removed(self):
        folder = self.library.store(TITLE, self.catalog)
        with self.library.open(folder) as series:
            for format_name in ("jpg", "zip"):
                series.save(SampleNaver(), TITLE, [1], format_name, lambda _: None)
            (folder / "001-JPG" / "part-001.jpg").unlink()
            self.assertEqual(series.readable("jpg")[0]["format"], "zip")

    def test_archive_existing_jpgs_in_order_and_register_both_formats(self):
        folder = self.library.store(TITLE, self.catalog)
        with self.library.open(folder) as series:
            series.save(SampleNaver(), TITLE, [1, 3], "jpg", lambda _: None)
            series.save(SampleNaver(), TITLE, [3], "zip", lambda _: None)
        old_zip = folder / "003-ZIP" / "panels.zip"
        original = old_zip.read_bytes()
        jpg_dir = folder / "001-JPG"
        (jpg_dir / "part-002.jpg").write_bytes((jpg_dir / "part-001.jpg").read_bytes())
        events = []
        self.assertEqual(self.library.package_jpgs(events.append), [])
        with ZipFile(folder / "001-ZIP" / "panels.zip") as archive:
            self.assertEqual(archive.namelist(), ["0001.jpg", "0002.jpg"])
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.read("0002.jpg"), (jpg_dir / "part-002.jpg").read_bytes())
        self.assertEqual(old_zip.read_bytes(), original)
        with self.library.open(folder) as series:
            self.assertEqual(series.state()[0], {1: ["jpg", "zip"], 3: ["jpg", "zip"]})
        self.assertEqual([e["type"] for e in events if e["type"] in {"saved", "exists"}], ["saved", "exists"])

    def test_loads_library_or_detached_work_database_in_place(self):
        folder = self.library.store(TITLE, self.catalog)
        self.assertEqual(Library.from_database(self.root / "library.sqlite3").root, self.root)
        with self.library.open(folder) as series:
            series.save(SampleNaver(), TITLE, [1], "jpg", lambda _: None)
            series.mark_read(1)
        copied = Path(self.temp.name) / "copied"
        copied.mkdir()
        detached = copied / folder.name
        shutil.copytree(folder, detached)
        library = Library.from_database(detached / "episodes.sqlite3")
        self.assertEqual(library.root, copied)
        self.assertEqual(library.works()[0]["last_read"][0], 1)
        self.assertTrue((detached / "001-JPG" / "part-001.jpg").is_file())
        invalid = copied / "unrelated.sqlite3"
        invalid.touch()
        with self.assertRaises(CrawlError):
            Library.from_database(invalid)

    def test_removes_jpg_only_when_the_archive_matches_and_keeps_history(self):
        folder = self.library.store(TITLE, self.catalog)
        with self.library.open(folder) as series:
            series.save(SampleNaver(), TITLE, [1, 3], "jpg", lambda _: None)
            series.save(SampleNaver(), TITLE, [3], "zip", lambda _: None)
            series.mark_read(1)
        events = []
        self.library.package_jpgs(events.append, remove_originals=True)
        self.assertFalse((folder / "001-JPG").exists())
        self.assertTrue((folder / "003-JPG" / "part-001.jpg").is_file())
        with self.library.open(folder) as series:
            self.assertEqual(series.state()[0], {1: ["zip"], 3: ["jpg", "zip"]})
            self.assertEqual(series.last_read()[0], 1)
        self.assertEqual([e["number"] for e in events if e.get("deleted")], [1])
        self.assertEqual([e["number"] for e in events if e.get("retained")], [3])


class CatalogTests(unittest.TestCase):
    def test_catalog_reads_every_page_and_rejects_an_incomplete_result(self):
        naver = Naver(None)
        first = {"total": 3, "pages": 2, "page": 1, "episodes": [row(1), row(3)]}
        second = {"total": 3, "pages": 2, "page": 2, "episodes": [row(7, locked=True)]}
        naver.episodes = Mock(side_effect=[first, second])
        self.assertEqual([item["no"] for item in naver.catalog(TITLE)], [1, 3, 7])
        naver.episodes.assert_called_with(TITLE, 2, "ASC")
        naver.episodes = Mock(side_effect=[first, {**second, "episodes": [row(3)]}])
        with self.assertRaises(CrawlError):
            naver.catalog(TITLE)
