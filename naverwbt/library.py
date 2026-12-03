import hashlib
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .export import export_episodes, export_files, title_folder
from .naver import CrawlError, naver_url

LIBRARY_DB = "library.sqlite3"
SERIES_DB = "episodes.sqlite3"
SCHEMA_VERSION = 1
LIBRARY_SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
    folder TEXT NOT NULL UNIQUE, thumbnail TEXT, last_opened INTEGER NOT NULL
);
"""
SERIES_SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, thumbnail TEXT
);
CREATE TABLE IF NOT EXISTS episodes (
    number INTEGER PRIMARY KEY, name TEXT NOT NULL, date TEXT NOT NULL DEFAULT '',
    locked INTEGER NOT NULL DEFAULT 0, listed INTEGER NOT NULL DEFAULT 0, thumbnail TEXT
);
CREATE TABLE IF NOT EXISTS exports (
    number INTEGER NOT NULL REFERENCES episodes(number),
    format TEXT NOT NULL CHECK (format IN ('jpg', 'zip')),
    PRIMARY KEY (number, format)
);
CREATE TABLE IF NOT EXISTS files (
    number INTEGER NOT NULL, format TEXT NOT NULL, position INTEGER NOT NULL,
    path TEXT NOT NULL, byte_size INTEGER NOT NULL,
    PRIMARY KEY (number, format, position),
    FOREIGN KEY (number, format) REFERENCES exports(number, format) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS queue (
    number INTEGER NOT NULL REFERENCES episodes(number),
    format TEXT NOT NULL CHECK (format IN ('jpg', 'zip')),
    error TEXT, PRIMARY KEY (number, format)
);
CREATE TABLE IF NOT EXISTS reading_progress (
    number INTEGER PRIMARY KEY REFERENCES episodes(number),
    fraction REAL NOT NULL CHECK (fraction BETWEEN 0 AND 1)
);
"""
EXPORT_DIR = re.compile(r"([0-9]{3,10})-(JPG|ZIP)")
WORK_DIR = re.compile(r"(.+) \(([0-9]{1,10})\)")
READER_HISTORY = """
CREATE TABLE IF NOT EXISTS reader_history (
    position INTEGER PRIMARY KEY CHECK (position = 1),
    number INTEGER NOT NULL REFERENCES episodes(number),
    opened_at INTEGER NOT NULL
)
"""


def archive_matches_jpgs(archive_path, paths):
    names = [f"{index:04}.jpg" for index in range(1, len(paths) + 1)]
    with ZipFile(archive_path) as archive:
        if archive.namelist() != names:
            return False
        for name, path in zip(names, paths):
            with archive.open(name) as member, path.open("rb") as original:
                if hashlib.file_digest(member, "sha256").digest() != hashlib.file_digest(original, "sha256").digest():
                    return False
    return True


@contextmanager
def database(path, schema):
    try:
        with closing(sqlite3.connect(path, timeout=8)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SCHEMA_VERSION):
                raise CrawlError("이 버전에서 열 수 없는 저장소 DB입니다.")
            if version == 0:
                db.executescript(f"BEGIN IMMEDIATE; {schema} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
            yield db
    except sqlite3.Error as exc:
        raise CrawlError("저장소 DB에 접근하지 못했습니다. 저장 폴더를 확인해 주세요.") from exc


class Library:
    def __init__(self, root):
        self.root = root

    @classmethod
    def from_database(cls, path):
        if path.name not in {LIBRARY_DB, SERIES_DB} or not path.is_file() or path.is_symlink():
            raise CrawlError("library.sqlite3 또는 작품 폴더의 episodes.sqlite3를 선택해 주세요.")
        root = path.parent if path.name == LIBRARY_DB else path.parent.parent
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                    raise CrawlError("지원되는 웹툰 저장소 DB를 선택해 주세요.")
                if path.name == LIBRARY_DB:
                    db.execute("SELECT id, name, category, folder, thumbnail, last_opened FROM series LIMIT 1")
                else:
                    db.execute("SELECT number, format, position, path, byte_size FROM files LIMIT 1")
                    title = db.execute("SELECT id, name, category, thumbnail FROM series LIMIT 1").fetchone()
                    if not title:
                        raise CrawlError("작품 정보가 없는 DB입니다.")
        except sqlite3.Error as exc:
            raise CrawlError("웹툰 저장소 DB를 읽을 수 없습니다.") from exc
        library = cls(root)
        if path.name == SERIES_DB:
            with library.open(path.parent) as series:
                series.reconcile()
            library.register(title, path.parent, touch=False)
        return library

    def find(self, title_id=None):
        path = self.root / LIBRARY_DB
        if not path.is_file():
            return None
        with database(path, LIBRARY_SCHEMA) as db:
            if title_id is None:
                return db.execute("SELECT * FROM series ORDER BY last_opened DESC LIMIT 1").fetchone()
            return db.execute("SELECT * FROM series WHERE id = ?", (title_id,)).fetchone()

    def works(self):
        path = self.root / LIBRARY_DB
        if not path.is_file():
            return []
        with database(path, LIBRARY_SCHEMA) as db:
            rows = db.execute("SELECT id, name, folder FROM series ORDER BY name, id").fetchall()
        result = []
        for row in rows:
            if Path(row["folder"]).name != row["folder"]:
                continue
            folder = self.root / row["folder"]
            if not folder.is_dir() or folder.is_symlink() or not (folder / SERIES_DB).is_file():
                continue
            try:
                with self.open(folder) as series:
                    if series.db.execute("SELECT 1 FROM exports LIMIT 1").fetchone():
                        result.append({**dict(row), "folder": folder, "last_read": series.last_read()})
            except CrawlError:
                # Other works remain available if one local database is unreadable.
                continue
        return result

    def sync_saved(self):
        indexed = set()
        errors = []
        if not self.root.is_dir():
            return 0, errors
        for folder in sorted(self.root.iterdir()):
            if not folder.is_dir() or folder.is_symlink():
                continue
            try:
                title_id = self.sync_folder(folder, indexed)
            except (CrawlError, OSError):
                errors.append(folder.name)
            else:
                if title_id is not None:
                    indexed.add(title_id)
        return len(indexed), errors

    def package_jpgs(self, emit, *, remove_originals=False):
        _, failures = self.sync_saved()
        jobs = []
        for work in self.works():
            with self.open(work["folder"]) as series:
                jobs.extend((work["folder"], item) for item in series.readable("jpg") if item["format"] == "jpg")
        for index, (folder, item) in enumerate(jobs, 1):
            number = item["number"]
            info = {"index": index, "total": len(jobs), "number": number}
            emit({"type": "start", **info})
            try:
                destination = folder / f"{number:03}-ZIP"
                status = "exists"
                if not export_files(destination, "zip"):
                    with TemporaryDirectory(prefix=".episode-", dir=folder) as temp:
                        staging = Path(temp) / "complete"
                        staging.mkdir()
                        archive_path = staging / "panels.zip"
                        with ZipFile(archive_path, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
                            for i, path in enumerate(item["paths"]):
                                emit({"type": "progress", "panels": i, "panelTotal": len(item["paths"]), **info})
                                archive.write(path, f"{i + 1:04}.jpg")
                        with archive_path.open("r+b") as archive_file:
                            os.fsync(archive_file.fileno())
                        if not archive_matches_jpgs(archive_path, item["paths"]):
                            raise CrawlError("ZIP이 원본 JPG와 일치하지 않습니다.")
                        emit({"type": "progress", "panels": len(item["paths"]), "panelTotal": len(item["paths"]), **info})
                        try:
                            staging.rename(destination)
                            status = "saved"
                        except OSError:
                            if not export_files(destination, "zip"):
                                raise
                deleted = False
                with self.open(folder) as series:
                    series.record({"type": status, "number": number, "path": str(destination)}, "zip")
                    if remove_originals:
                        original = folder / f"{number:03}-JPG"
                        if original.is_symlink() or any(path.parent != original or path.is_symlink() for path in item["paths"]):
                            raise CrawlError("원본 JPG 위치를 확인하지 못해 삭제하지 않았습니다.")
                        emit({"type": "progress", "panels": len(item["paths"]), "panelTotal": len(item["paths"]), **info})
                        if archive_matches_jpgs(destination / "panels.zip", item["paths"]):
                            for path in item["paths"]:
                                path.unlink()
                            if not any(original.iterdir()):
                                original.rmdir()
                            series.remove_jpg(number)
                            deleted = True
            except (BadZipFile, CrawlError, OSError) as exc:
                emit({"type": "failed", "message": f"{folder.name}: {exc}", **info})
            else:
                emit({"type": status, "deleted": deleted, "retained": remove_originals and not deleted, **info})
        return failures

    def sync_folder(self, folder, indexed):
        name_match = WORK_DIR.fullmatch(folder.name)
        path = folder / SERIES_DB
        if path.is_symlink():
            return None
        if not path.is_file() and (not name_match or not any(
            part.is_dir() and not part.is_symlink() and EXPORT_DIR.fullmatch(part.name)
            for part in folder.iterdir()
        )):
            return None
        with self.open(folder) as series:
            title = series.db.execute("SELECT id, name, category, thumbnail FROM series LIMIT 1").fetchone()
            if title is None and name_match and int(name_match[2]) > 0:
                title = (int(name_match[2]), name_match[1], "", None)
                with series.db:
                    series.db.execute("INSERT OR IGNORE INTO series VALUES (?, ?, ?, ?)", title)
            if title is None or title[0] <= 0 or title[0] in indexed:
                return None
            known = self.find(title[0])
            if (known and known["folder"] != folder.name and Path(known["folder"]).name == known["folder"]
                and (self.root / known["folder"] / SERIES_DB).is_file()):
                return None
            series.reconcile()
        self.register(title, folder, touch=False)
        return title[0]

    def folder_for(self, title):
        known = self.find(title["id"])
        if known and Path(known["folder"]).name == known["folder"]:
            folder = self.root / known["folder"]
            if folder.is_dir() and not folder.is_symlink():
                return folder
        wanted = title_folder(self.root, title)
        if wanted.is_dir() and not wanted.is_symlink():
            return wanted
        suffix = f' ({title["id"]})'
        for candidate in sorted(self.root.iterdir()):
            if candidate.name.endswith(suffix) and candidate.is_dir() and not candidate.is_symlink():
                return candidate
        return wanted

    def store(self, title, catalog):
        self.root.mkdir(parents=True, exist_ok=True)
        folder = self.folder_for(title)
        folder.mkdir(exist_ok=True)
        if folder.is_symlink():
            raise CrawlError("작품 폴더가 다른 위치를 가리키고 있습니다. 저장 폴더를 확인해 주세요.")
        values = (title["id"], title["name"], title["category"], title.get("thumbnail"))
        with self.open(folder) as series:
            series.sync(values, catalog)
            series.reconcile()
        self.register(values, folder)
        return folder

    def register(self, values, folder, *, touch=True):
        with database(self.root / LIBRARY_DB, LIBRARY_SCHEMA) as db, db:
            db.execute(
                """INSERT INTO series(id, name, category, thumbnail, folder, last_opened)
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                   name=excluded.name, category=excluded.category, thumbnail=excluded.thumbnail,
                   folder=excluded.folder,
                   last_opened=CASE WHEN excluded.last_opened=0 THEN series.last_opened ELSE excluded.last_opened END""",
                (*values, folder.name, time_ns() if touch else 0),
            )

    def cached(self, title_id):
        row = self.find(title_id)
        if not row or not row["category"] or Path(row["folder"]).name != row["folder"]:
            return None
        folder = self.root / row["folder"]
        if not (folder / SERIES_DB).is_file() or folder.is_symlink():
            return None
        title = {key: row[key] for key in ("id", "name", "category", "thumbnail")}
        title["url"] = naver_url(title["category"], title_id)
        with self.open(folder) as series:
            return title, series.catalog(title), folder

    @staticmethod
    @contextmanager
    def open(folder):
        with database(folder / SERIES_DB, SERIES_SCHEMA) as db:
            db.execute(READER_HISTORY)
            yield Series(db, folder)


class Series:
    def __init__(self, db, folder):
        self.db = db
        self.folder = folder

    def sync(self, values, catalog):
        with self.db:
            self.db.execute(
                """INSERT INTO series VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                   name=excluded.name, category=excluded.category, thumbnail=excluded.thumbnail""", values,
            )
            self.db.execute("UPDATE episodes SET listed = 0 WHERE listed = 1")
            self.db.executemany(
                """INSERT INTO episodes(number, name, date, locked, listed, thumbnail)
                   VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT(number) DO UPDATE SET
                   name=excluded.name, date=excluded.date, locked=excluded.locked,
                   listed=1, thumbnail=excluded.thumbnail""",
                ((row["no"], row["name"], row["date"], row["locked"], row.get("thumbnail")) for row in catalog),
            )

    def catalog(self, title):
        return [
            {"no": row["number"], "name": row["name"], "date": row["date"], "locked": bool(row["locked"]),
             "thumbnail": row["thumbnail"], "url": naver_url(title["category"], title["id"], row["number"])}
            for row in self.db.execute("SELECT * FROM episodes WHERE listed = 1 ORDER BY number")
        ]

    def _index(self, number, format_name, paths):
        self.db.execute("INSERT OR IGNORE INTO episodes(number, name) VALUES (?, ?)",
                        (number, f"{number}번 회차"))
        self.db.execute("INSERT OR IGNORE INTO exports VALUES (?, ?)", (number, format_name))
        self.db.execute("DELETE FROM files WHERE number = ? AND format = ?", (number, format_name))
        self.db.executemany(
            "INSERT INTO files VALUES (?, ?, ?, ?, ?)",
            ((number, format_name, index, path.relative_to(self.folder).as_posix(), path.stat().st_size)
             for index, path in enumerate(paths, 1)),
        )

    def reconcile(self):
        """Index v2.0.0 folders and recover exports published before an interrupted DB update."""
        found = set()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for folder in self.folder.iterdir():
                match = EXPORT_DIR.fullmatch(folder.name)
                if not match or not folder.is_dir() or folder.is_symlink():
                    continue
                number, format_name = int(match[1]), match[2].lower()
                paths = export_files(folder, format_name)
                if not paths:
                    continue
                found.add((number, format_name))
                self._index(number, format_name, paths)
                self.db.execute("DELETE FROM queue WHERE number = ? AND format = ?", (number, format_name))
            stale = {tuple(row) for row in self.db.execute("SELECT number, format FROM exports")} - found
            self.db.executemany("DELETE FROM exports WHERE number = ? AND format = ?", stale)

    def state(self):
        saved = {}
        for row in self.db.execute("SELECT number, format FROM exports ORDER BY number, format"):
            saved.setdefault(row["number"], []).append(row["format"])
        pending = {"jpg": [], "zip": []}
        for row in self.db.execute("SELECT number, format FROM queue ORDER BY number"):
            pending[row["format"]].append(row["number"])
        return saved, pending

    def record(self, event, format_name):
        kind, number = event["type"], event["number"]
        if kind not in {"saved", "exists", "failed"}:
            return
        with self.db:
            if kind == "failed":
                self.db.execute("UPDATE queue SET error = ? WHERE number = ? AND format = ?",
                                (event["message"], number, format_name))
                return
            paths = export_files(Path(event["path"]), format_name)
            if not paths:
                raise CrawlError("저장한 파일을 DB에 등록하지 못했습니다.")
            self._index(number, format_name, paths)
            self.db.execute("DELETE FROM queue WHERE number = ? AND format = ?", (number, format_name))

    def remove_jpg(self, number):
        with self.db:
            self.db.execute("DELETE FROM exports WHERE number = ? AND format = 'jpg'", (number,))

    def save(self, naver, title, numbers, format_name, emit):
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO episodes(number, name) VALUES (?, ?)",
                                ((number, f"{number}번 회차") for number in numbers))
            self.db.executemany("INSERT OR IGNORE INTO queue(number, format) VALUES (?, ?)",
                                ((number, format_name) for number in numbers))

        def track(event):
            self.record(event, format_name)
            emit(event)

        export_episodes(naver, title, numbers, self.folder.parent, format_name, track, series_folder=self.folder)

    def readable(self, preferred):
        items = {}
        root = self.folder.resolve()
        rows = self.db.execute(
            """SELECT e.number, e.name, f.format, f.path
               FROM files f JOIN episodes e ON e.number = f.number
               ORDER BY e.number, f.format = ? DESC, f.format, f.position""",
            (preferred,),
        )
        for row in rows:
            key = row["number"], row["format"]
            item = items.setdefault(key, {"number": row["number"], "name": row["name"],
                                          "format": row["format"], "paths": []})
            item["paths"].append(self.folder / row["path"])
        readable = {}
        for item in items.values():
            if item["number"] not in readable and all(
                path.is_file() and path.resolve().is_relative_to(root) for path in item["paths"]
            ):
                readable[item["number"]] = item
        return list(readable.values())

    def last_read(self):
        row = self.db.execute("SELECT number, opened_at FROM reader_history WHERE position = 1").fetchone()
        return tuple(row) if row else (None, 0)

    def mark_read(self, number):
        with self.db:
            self.db.execute(
                """INSERT INTO reader_history VALUES (1, ?, ?)
                   ON CONFLICT(position) DO UPDATE SET number=excluded.number, opened_at=excluded.opened_at""",
                (number, time_ns()),
            )

    def position(self, number):
        row = self.db.execute("SELECT fraction FROM reading_progress WHERE number = ?", (number,)).fetchone()
        return row["fraction"] if row else 0

    def remember(self, number, fraction):
        with self.db:
            self.db.execute(
                """INSERT INTO reading_progress VALUES (?, ?)
                   ON CONFLICT(number) DO UPDATE SET fraction=excluded.fraction""",
                (number, fraction),
            )
