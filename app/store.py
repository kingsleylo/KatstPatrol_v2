"""Local data layout, stable IDs and SQLite transactions."""

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env", encoding="utf-8-sig")
HOME = Path(os.getenv("KARST_HOME") or ROOT).resolve()
DATA, WORK, OUT = (HOME / x for x in ("data", "work", "outputs"))
DB = WORK / "patrol.sqlite3"
FOLDERS = ("images", "models", "geometry", "AT", "kml")
PICTURES = {".jpg", ".jpeg", ".png", ".webp", ".tiff", ".tif"}
CLOUD = {".las", ".xyz", ".csv", ".ply", ".obj"}


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def dump(x):
    return json.dumps(x, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def uid(*v):
    return hashlib.sha256(dump(v).encode()).hexdigest()[:24]


def hashfile(f):
    h = hashlib.sha256()
    with f.open("rb") as src:
        for part in iter(lambda: src.read(2**20), b""):
            h.update(part)
    return h.hexdigest()


def name(s):
    if not re.fullmatch(r"[\w\-\u4e00-\u9fff]{1,64}", s) or re.fullmatch(
        r"(con|prn|aux|nul|com\d|lpt\d)", s, re.I
    ):
        raise ValueError("编号仅支持中英文、数字、下划线与短横线，最多 64 字")
    return s


def under(root, rel):
    path = (root / rel).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_relative_to(DATA.resolve()):
        raise ValueError("文件位置不在数据目录内")
    return path


def folder(m):
    return under(DATA, name(m["pit"]) + "/" + name(m["batch"]))


def read_json(f, fallback):
    if not f.is_file():
        return fallback
    return json.loads(f.read_text(encoding="utf-8-sig"))


def rows(db, sql, *args):
    return [dict(r) for r in db.execute(sql, args)]


def get(db, table, key):
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
    if row is None:
        raise ValueError("未找到相应记录，请刷新")
    return dict(row)


@contextmanager
def connect(write=False):
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def event(db, issue, op, actor, note="", extra=None):
    db.execute(
        "INSERT INTO logs(issue,op,actor,note,extra,at) VALUES(?,?,?,?,?,?)",
        (issue, op, actor, note, dump(extra or {}), now()),
    )


def init():
    for f in (WORK, DATA, OUT):
        f.mkdir(exist_ok=True, parents=True)
    with connect() as db:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS pits(id TEXT PRIMARY KEY, title TEXT, region TEXT, owner TEXT, note TEXT);
        CREATE TABLE IF NOT EXISTS missions(id TEXT PRIMARY KEY, pit TEXT REFERENCES pits(id),
          batch TEXT, meta TEXT, assets TEXT, warnings TEXT, active INTEGER, UNIQUE(pit,batch));
        CREATE TABLE IF NOT EXISTS images(id TEXT PRIMARY KEY, mid TEXT REFERENCES missions(id),
          path TEXT, sha TEXT, w INTEGER,h INTEGER, quality TEXT, meta TEXT, active INTEGER, last_run TEXT);
        CREATE TABLE IF NOT EXISTS issues(id INTEGER PRIMARY KEY AUTOINCREMENT, pit TEXT REFERENCES pits(id),
          mid TEXT REFERENCES missions(id), label TEXT, state TEXT, owner TEXT, due TEXT,
          point TEXT, volume TEXT, created TEXT, updated TEXT);
        CREATE TABLE IF NOT EXISTS boxes(id INTEGER PRIMARY KEY AUTOINCREMENT,
          image TEXT REFERENCES images(id), label TEXT, bbox TEXT, reason TEXT, source TEXT,
          state TEXT, issue INTEGER REFERENCES issues(id), created TEXT, original TEXT);
        CREATE TABLE IF NOT EXISTS box_edits(id INTEGER PRIMARY KEY,box INTEGER REFERENCES boxes(id), actor TEXT,action TEXT,label TEXT,bbox TEXT,note TEXT, at TEXT);
        CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY, issue INTEGER REFERENCES issues(id),
          op TEXT,actor TEXT,note TEXT,extra TEXT,at TEXT);
        CREATE TABLE IF NOT EXISTS runs(key TEXT PRIMARY KEY, result TEXT, created TEXT);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, mid TEXT, state TEXT, done INTEGER,
          total INTEGER, info TEXT, created TEXT);
        CREATE INDEX IF NOT EXISTS img_mid ON images(mid);
        CREATE INDEX IF NOT EXISTS box_image ON boxes(image);
        CREATE INDEX IF NOT EXISTS idx_issues ON issues(pit);
        UPDATE jobs SET state='中断' WHERE state IN ('排队','运行中');
        """)
