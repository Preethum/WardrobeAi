"""Backup / restore: a zip with a consistent SQLite snapshot, all photos, and a readable items.json.
API keys are NOT included in backups."""
import io
import json
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

from . import catalog, config, db

SECRETS = config.SECRET_KEYS


class BadBackup(Exception):
    pass


def _snapshot_db(dest: Path):
    """Consistent copy of the live DB (works while the app is running), with secrets blanked."""
    with db.connect() as src:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
            for k in SECRETS:
                out.execute("DELETE FROM settings WHERE key=?", (k,))
            out.commit()
        finally:
            out.close()


def export_zip(dest: Path) -> dict:
    """Write a backup zip to dest; returns counts."""
    items = catalog.list_items(status="all", limit=1000)
    with tempfile.TemporaryDirectory() as td:
        snap = Path(td) / "wardrobe.db"
        _snapshot_db(snap)
        photos = config.photos_dir()
        used = {f for i in items for f in (i["original_file"], i["crop_file"]) if f}
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, "wardrobe.db")
            n = 0
            for f in sorted(used):
                p = photos / f
                if p.exists():
                    z.write(p, f"photos/{f}"); n += 1
            readable = [{k: v for k, v in i.items() if k not in ("image_url", "original_url")} for i in items]
            z.writestr("items.json", json.dumps(readable, indent=2))
            manifest = {"app": "wardrobe", "format": 1, "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "items": len(items), "photos": n}
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
    return manifest


def auto_backup(keep: int = 7, every_hours: int = 24) -> Path | None:
    """Daily safety backup into DATA_DIR/backups; keeps the newest `keep`."""
    d = config.DATA_DIR / "backups"
    d.mkdir(parents=True, exist_ok=True)
    existing = sorted(d.glob("wardrobe-*.zip"))
    if existing and time.time() - existing[-1].stat().st_mtime < every_hours * 3600:
        return None
    if not catalog.list_items(status="all", limit=1):
        return None  # nothing worth backing up yet
    dest = d / f"wardrobe-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    export_zip(dest)
    for old in sorted(d.glob("wardrobe-*.zip"))[:-keep]:
        old.unlink(missing_ok=True)
    return dest


def restore_zip(data: bytes) -> dict:
    """Replace the catalog with the one in the backup zip. Photos are added/overwritten, API keys are kept.
    A safety backup of the current state is written first."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise BadBackup("not a valid zip file") from e
    names = set(z.namelist())
    if "wardrobe.db" not in names:
        raise BadBackup("not a Wardrobe backup (wardrobe.db missing)")
    if any(n.startswith("/") or ".." in Path(n).parts for n in names):
        raise BadBackup("unsafe paths in zip")
    with tempfile.TemporaryDirectory() as td:
        incoming = Path(td) / "in.db"
        incoming.write_bytes(z.read("wardrobe.db"))
        try:
            chk = sqlite3.connect(incoming)
            ok = chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            has = chk.execute("SELECT name FROM sqlite_master WHERE name='items'").fetchone()
            count = chk.execute("SELECT COUNT(*) FROM items").fetchone()[0] if has else 0
            chk.close()
        except sqlite3.DatabaseError as e:
            raise BadBackup(f"corrupt database in backup: {e}") from e
        if not ok or not has:
            raise BadBackup("backup database is corrupt or has no items table")

        d = config.DATA_DIR / "backups"
        d.mkdir(parents=True, exist_ok=True)
        safety = d / f"pre-restore-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        export_zip(safety)

        with db.connect() as live:
            keys = {k: live.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone() for k in SECRETS}
        src = sqlite3.connect(incoming)
        try:
            with db.connect() as live:
                src.backup(live)                      # replaces the live DB contents in place
        finally:
            src.close()
        db.init_db()                                   # add any tables newer than the backup
        with db.connect() as live:
            for k, row in keys.items():
                if row:
                    live.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (k, row[0]))
        photos = config.photos_dir()
        n = 0
        for name in names:
            if name.startswith("photos/") and not name.endswith("/"):
                target = photos / Path(name).name
                target.write_bytes(z.read(name)); n += 1
    return {"ok": True, "items": count, "photos": n, "safety_backup": safety.name}
