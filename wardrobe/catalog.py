"""Service layer: the single place that reads/writes items. Used by both REST and MCP."""
import base64
import json
import re
import uuid
from collections import Counter

import httpx

from . import config, db, scraper, vision

JSON_FIELDS = ("colors", "seasons")
EDITABLE = {"name", "type", "colors", "pattern", "material", "formality", "seasons", "size",
            "size_fit", "retailer_name", "retailer_url", "price", "purchased_on", "notes", "favorite", "status"}
STATUSES = {"draft", "active", "archived", "sold"}


class NotFound(Exception):
    pass


class Invalid(Exception):
    pass


def _wear_stats(c) -> dict[int, tuple[int, str]]:
    """Map item_id -> (wear_count, last_worn_date) from outfits_log."""
    counts: dict[int, int] = {}
    last: dict[int, str] = {}
    for r in c.execute("SELECT worn_date, item_ids FROM outfits_log"):
        d = r["worn_date"] or ""
        for iid in json.loads(r["item_ids"] or "[]"):
            counts[iid] = counts.get(iid, 0) + 1
            if d > last.get(iid, ""):
                last[iid] = d
    return {k: (counts[k], last.get(k, "")) for k in counts}


def _row(r, stats: dict[int, tuple[int, str]] | None = None) -> dict:
    d = dict(r)
    for f in JSON_FIELDS:
        d[f] = json.loads(d[f] or "[]")
    d["favorite"] = bool(d["favorite"])
    d.setdefault("size_fit", "")
    d.setdefault("retailer_name", "")
    d.setdefault("purchased_on", "")
    d["image_url"] = f"{config.PUBLIC_URL}/photos/{d['crop_file'] or d['original_file']}" if (d["crop_file"] or d["original_file"]) else None
    d["original_url"] = f"{config.PUBLIC_URL}/photos/{d['original_file']}" if d["original_file"] else None
    wc, lw = (stats or {}).get(d["id"], (0, ""))
    d["wear_count"] = wc
    d["last_worn"] = lw
    return d


def card(d: dict) -> dict:
    """Compact form for agents."""
    return {k: d[k] for k in ("id", "name", "type", "colors", "formality", "size", "retailer_name", "favorite", "status", "wear_count")}


def get_item(item_id: int) -> dict:
    with db.connect() as c:
        r = c.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if not r:
            raise NotFound(f"item {item_id} not found")
        stats = _wear_stats(c)
    return _row(r, stats)


def list_items(type=None, color=None, season=None, favorite=None, q=None, status=None, limit=200) -> list[dict]:
    where, args = [], []
    if status == "all":
        pass
    elif status:
        where.append("status=?"); args.append(status)
    else:
        where.append("status IN ('draft','active')")
    if type:
        where.append("type=?"); args.append(type.lower())
    if favorite is not None:
        where.append("favorite=?"); args.append(1 if favorite else 0)
    if color:
        where.append("colors LIKE ?"); args.append(f'%"{color.lower()}"%')
    if season:
        where.append("seasons LIKE ?"); args.append(f'%"{season.lower()}"%')
    if q:
        where.append("(name LIKE ? OR notes LIKE ? OR material LIKE ? OR pattern LIKE ? OR retailer_name LIKE ? OR size_fit LIKE ?)")
        args += [f"%{q}%"] * 6
    sql = "SELECT * FROM items" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
    with db.connect() as c:
        rows = c.execute(sql, (*args, max(1, min(int(limit), 1000)))).fetchall()
        stats = _wear_stats(c)
    return [_row(r, stats) for r in rows]


def _clean(fields: dict) -> dict:
    out = {}
    for k, v in fields.items():
        if k not in EDITABLE or v is None:
            continue
        if k in JSON_FIELDS:
            if isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()]
            v = json.dumps([str(x).lower() for x in v])
        elif k == "favorite":
            v = 1 if v in (True, 1, "1", "true", "True") else 0
        elif k == "formality":
            v = int(v) if str(v) != "" else None
            if v is not None and not 1 <= v <= 5:
                raise Invalid("formality must be 1-5")
        elif k == "price":
            v = float(v) if str(v) != "" else None
        elif k == "status" and v not in STATUSES:
            raise Invalid(f"status must be one of {sorted(STATUSES)}")
        elif k == "type":
            v = str(v).lower()
        out[k] = v
    return out


def update_item(item_id: int, **fields) -> dict:
    get_item(item_id)
    data = _clean(fields)
    if data:
        sets = ", ".join(f"{k}=?" for k in data)
        with db.connect() as c:
            c.execute(f"UPDATE items SET {sets}, updated_at=datetime('now') WHERE id=?", (*data.values(), item_id))
    return get_item(item_id)


def archive_item(item_id: int) -> dict:
    return update_item(item_id, status="archived")


def _save_file(data: bytes, suffix: str) -> str:
    name = f"{uuid.uuid4().hex}{suffix}"
    (config.photos_dir() / name).write_bytes(data)
    return name


def _fetch(url: str) -> bytes:
    r = httpx.get(url, follow_redirects=True, timeout=30, headers=scraper.HEADERS)
    r.raise_for_status()
    return r.content


def _decode_b64(b64: str) -> bytes:
    raw = b64.split(",", 1)[1] if b64.startswith("data:") and "," in b64 else b64
    return base64.b64decode(raw.strip())


def add_item(photo: bytes | None = None, photo_path: str | None = None, photo_url: str | None = None,
             photo_base64: str | None = None, listing_text: str | None = None,
             scrape_listing: bool = True, auto_activate: bool = False,
             run_vision: bool = True, **fields) -> dict:
    """Create an item from a photo (bytes, local path, URL, base64, or retailer_url product image),
    optionally scraping retailer_url metadata + passing listing details into the vision LLM."""
    scraped = {}
    scrape_warn = ""
    r_url = (fields.get("retailer_url") or "").strip()
    if r_url and scrape_listing:
        try:
            scraped = scraper.scrape_url(r_url)
        except Exception as e:  # noqa: BLE001
            scrape_warn = f"listing fetch: {e}"

    if photo is None:
        if photo_base64:
            try:
                photo = _decode_b64(photo_base64)
            except Exception as e:
                raise Invalid(f"invalid photo_base64: {e}") from e
        elif photo_path:
            with open(photo_path, "rb") as f:
                photo = f.read()
        elif photo_url:
            photo = _fetch(photo_url)
        elif scraped.get("image_urls"):
            for img_u in scraped["image_urls"][:3]:
                try:
                    photo = _fetch(img_u)
                    break
                except Exception:  # noqa: BLE001
                    continue
        elif r_url and scrape_warn:
            raise Invalid(f"could not pull image from retailer_url ({scrape_warn}); provide photo_path, photo_url, or photo_base64")

    if photo is None:
        raise Invalid("a photo is required (photo upload, photo_path, photo_url, photo_base64, or a retailer_url with a product image)")

    ctx_parts = [p for p in (scraped.get("context_text", ""), (listing_text or "").strip()) if p]
    listing_ctx = "\n\n".join(ctx_parts)

    try:
        res = vision.run_pipeline(photo, listing_context=listing_ctx) if run_vision else _store_only(photo)
    except Exception as e:  # unreadable image
        raise Invalid(f"could not read image: {e}") from e

    orig = _save_file(res["original_jpeg"], ".jpg")
    crop = _save_file(res["crop_jpeg"], "_crop.jpg") if res["crop_jpeg"] else ""
    attrs = res["attrs"]

    # Merge priority: scraped fallback < vision LLM < exact scraped listing facts < explicit user/agent args
    scraped_defaults = {}
    if scraped.get("name"):
        scraped_defaults["name"] = scraped["name"][:120]
    if scraped.get("color"):
        scraped_defaults["colors"] = [c.strip().lower() for c in scraped["color"].split(",") if c.strip()][:4]
    if scraped.get("material"):
        scraped_defaults["material"] = scraped["material"][:120]
    if scraped.get("size_fit"):
        scraped_defaults["size_fit"] = scraped["size_fit"][:80]

    scraped_exact = {}
    if scraped.get("retailer_name"):
        scraped_exact["retailer_name"] = scraped["retailer_name"][:80]
    if scraped.get("price") is not None:
        scraped_exact["price"] = scraped["price"]
    if scraped.get("material") and "%" in scraped["material"]:  # exact fabric % beats visual guess
        scraped_exact["material"] = scraped["material"][:120]
    if scraped.get("size_fit") and not attrs.get("size_fit"):
        scraped_exact["size_fit"] = scraped["size_fit"][:80]

    user = {k: v for k, v in fields.items() if v not in (None, "", [])}
    target_status = "active" if (auto_activate or user.get("status") == "active") else "draft"
    merged = {**scraped_defaults, **attrs, **scraped_exact, **user, "status": target_status}
    data = _clean(merged)
    err = "; ".join(x for x in (res["error"], scrape_warn) if x)
    cols = ["original_file", "crop_file", "vision_status", "vision_error", *data]
    vals = [orig, crop, res["status"], err, *data.values()]
    with db.connect() as c:
        cur = c.execute(f"INSERT INTO items({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)
        item_id = cur.lastrowid
    return get_item(item_id)


def _store_only(photo: bytes) -> dict:
    img = vision.load_image(photo)
    return {"original_jpeg": vision.to_jpeg(img, 90), "crop_jpeg": None, "attrs": {}, "status": "none", "error": ""}


def recrop_item(item_id: int, reanalyze: bool = True) -> dict:
    item = get_item(item_id)
    ctx = ""
    if reanalyze and item.get("retailer_url"):
        try:
            ctx = scraper.scrape_url(item["retailer_url"]).get("context_text", "")
        except Exception:  # noqa: BLE001
            pass
    with open(config.photos_dir() / item["original_file"], "rb") as f:
        res = vision.run_pipeline(f.read(), listing_context=ctx)
    sets = {"vision_status": res["status"], "vision_error": res["error"]}
    if res["crop_jpeg"]:
        sets["crop_file"] = _save_file(res["crop_jpeg"], "_crop.jpg")
    if reanalyze and res["attrs"]:
        sets.update(_clean(res["attrs"]))
    keys = ", ".join(f"{k}=?" for k in sets)
    with db.connect() as c:
        c.execute(f"UPDATE items SET {keys}, updated_at=datetime('now') WHERE id=?", (*sets.values(), item_id))
    return get_item(item_id)


def delete_item(item_id: int) -> dict:
    return archive_item(item_id)


def closet_summary() -> dict:
    items = [i for i in list_items(status="active", limit=1000)]
    by_type = Counter(i["type"] for i in items)
    by_color = Counter(c for i in items for c in i["colors"][:1])
    by_season = Counter(s for i in items for s in i["seasons"])
    tops = {"t-shirt", "shirt", "sweater", "hoodie"}
    outer = {"jacket", "coat", "blazer"}
    bottoms = {"pants", "jeans", "shorts", "skirt"}
    shoes = {"shoes", "sneakers", "boots"}
    gaps = []

    def n(types, pred=lambda i: True):
        return sum(1 for i in items if i["type"] in types and pred(i))

    if n(outer, lambda i: "winter" in i["seasons"]) == 0:
        gaps.append("no winter outerwear")
    if n(outer, lambda i: "spring" in i["seasons"] or "fall" in i["seasons"]) == 0:
        gaps.append("no light/transitional outerwear")
    if n(bottoms, lambda i: (i["formality"] or 0) >= 4) == 0:
        gaps.append("0 formal bottoms")
    if n(tops, lambda i: (i["formality"] or 0) >= 4) == 0:
        gaps.append("0 formal tops")
    if n(shoes, lambda i: (i["formality"] or 0) >= 4) == 0:
        gaps.append("0 formal shoes")
    if n({"belt"}) == 0:
        gaps.append("no belts")
    if n(tops) == 0:
        gaps.append("no tops")
    if n(bottoms) == 0:
        gaps.append("no bottoms")
    if n(shoes) == 0:
        gaps.append("no shoes")
    return {"total_active": len(items), "by_type": dict(by_type), "by_color": dict(by_color),
            "by_season": dict(by_season), "favorites": sum(i["favorite"] for i in items), "gaps": gaps}
