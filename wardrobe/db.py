import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL DEFAULT '',
  type TEXT NOT NULL DEFAULT 'other',
  colors TEXT NOT NULL DEFAULT '[]',
  pattern TEXT NOT NULL DEFAULT '',
  material TEXT NOT NULL DEFAULT '',
  formality INTEGER,
  seasons TEXT NOT NULL DEFAULT '[]',
  size TEXT NOT NULL DEFAULT '',
  size_fit TEXT NOT NULL DEFAULT '',
  retailer_name TEXT NOT NULL DEFAULT '',
  retailer_url TEXT NOT NULL DEFAULT '',
  price REAL,
  purchased_on TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  favorite INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'draft',        -- draft | active | archived | sold
  original_file TEXT NOT NULL DEFAULT '',
  crop_file TEXT NOT NULL DEFAULT '',
  vision_status TEXT NOT NULL DEFAULT 'none',  -- none | ok | partial | failed
  vision_error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS picks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT (datetime('now')),
  request TEXT NOT NULL, weather TEXT, outfits TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outfit_feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, pick_id INTEGER NOT NULL, outfit_index INTEGER NOT NULL,
  item_ids TEXT NOT NULL, accepted INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS outfits_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL DEFAULT '',
  worn_date TEXT NOT NULL,
  occasion TEXT NOT NULL DEFAULT '',
  item_ids TEXT NOT NULL DEFAULT '[]',
  notes TEXT NOT NULL DEFAULT '',
  weather TEXT,
  source TEXT NOT NULL DEFAULT 'manual',       -- manual | pick | agent
  pick_id INTEGER,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS packing_lists (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL DEFAULT '',
  destination TEXT NOT NULL DEFAULT '',
  start_date TEXT NOT NULL DEFAULT '',
  end_date TEXT NOT NULL DEFAULT '',
  days INTEGER NOT NULL DEFAULT 3,
  luggage TEXT NOT NULL DEFAULT 'carry-on',
  occasions TEXT NOT NULL DEFAULT '',
  weather TEXT,
  capsule_ids TEXT NOT NULL DEFAULT '[]',
  checked_ids TEXT NOT NULL DEFAULT '[]',
  extras TEXT NOT NULL DEFAULT '[]',
  daily_plan TEXT NOT NULL DEFAULT '[]',
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

ITEM_MIGRATIONS = {
    "size_fit": "TEXT NOT NULL DEFAULT ''",
    "retailer_name": "TEXT NOT NULL DEFAULT ''",
    "purchased_on": "TEXT NOT NULL DEFAULT ''",
}


def init_db():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(items)")}
        for col, ddl in ITEM_MIGRATIONS.items():
            if col not in cols:
                c.execute(f"ALTER TABLE items ADD COLUMN {col} {ddl}")


@contextmanager
def connect():
    c = sqlite3.connect(config.db_path(), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    try:
        yield c
        c.commit()
    finally:
        c.close()
