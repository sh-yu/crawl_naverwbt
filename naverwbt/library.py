import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import time_ns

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

    def find(self, title_id=None):
        path = self.root / LIBRARY_DB
        if not path.is_file():
            return None
        with database(path, LIBRARY_SCHEMA) as db:
            if title_id is None:
                return db.execute("SELECT * FROM series ORDER BY last_opened DESC LIMIT 1").fetchone()
            return db.execute("SELECT * FROM series WHERE id = ?", (title_id,)).fetchone()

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
        with database(self.root / LIBRARY_DB, LIBRARY_SCHEMA) as db, db:
            db.execute(
                """INSERT INTO series(id, name, category, thumbnail, folder, last_opened)
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                   name=excluded.name, category=excluded.category, thumbnail=excluded.thumbnail,
                   folder=excluded.folder, last_opened=excluded.last_opened""",
                (*values, folder.name, time_ns()),
            )
        return folder

    def cached(self, title_id):
        row = self.find(title_id)
        if not row or Path(row["folder"]).name != row["folder"]:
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
        rows = self.db.execute(
            """SELECT e.number, e.name, f.format, f.path
               FROM files f JOIN episodes e ON e.number = f.number
               ORDER BY e.number, f.format = ? DESC, f.format, f.position""",
            (preferred,),
        )
        for row in rows:
            item = items.setdefault(row["number"], {"number": row["number"], "name": row["name"],
                                                    "format": row["format"], "paths": []})
            if row["format"] == item["format"]:
                path = self.folder / row["path"]
                if path.is_relative_to(self.folder) and ".." not in Path(row["path"]).parts:
                    item["paths"].append(path)
        return [item for item in items.values() if item["paths"]]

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
