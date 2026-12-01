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


NULLABLE_FIELDS = {"formality", "price"}


def _clear_val(k: str):
    if k in NULLABLE_FIELDS:
        return None
    if k in JSON_FIELDS:
        return "[]"
    if k == "favorite":
        return 0
    return ""


def _resolve_photo_input(photo: bytes | None, photo_path: str | None, photo_url: str | None,
                         photo_base64: str | None, scraped: dict, pull_from_retailer: bool) -> bytes | None:
    if photo is not None:
        return photo
    if photo_base64:
        try:
            return _decode_b64(photo_base64)
        except Exception as e:
            raise Invalid(f"invalid photo_base64: {e}") from e
    if photo_path:
        with open(photo_path, "rb") as f:
            return f.read()
    if photo_url:
        return _fetch(photo_url)
    if pull_from_retailer and scraped.get("image_urls"):
        for img_u in scraped["image_urls"][:3]:
            try:
                return _fetch(img_u)
            except Exception:  # noqa: BLE001
                continue
    return None


def update_item(
    item_id: int,
    clear_fields: list[str] | None = None,
    photo: bytes | None = None,
    photo_path: str | None = None,
    photo_url: str | None = None,
    photo_base64: str | None = None,
    pull_photo_from_retailer: bool = False,
    run_crop: bool = True,
    reanalyze: bool = False,
    use_original_photo: bool = False,
    scrape_retailer_url: bool = False,
    listing_text: str | None = None,
    **fields,
) -> dict:
    """Full item editor: updates any metadata fields, clears fields, scrapes retailer URLs,
    replaces photos, toggles uncropped original photo, or re-runs vision analysis."""
    cur_item = get_item(item_id)
    data = {}

    # 1. Optional retailer URL scraping / enrichment on existing item
    scraped = {}
    target_url = (fields.get("retailer_url") if fields.get("retailer_url") is not None else cur_item.get("retailer_url") or "").strip()
    if (scrape_retailer_url or pull_photo_from_retailer) and target_url:
        try:
            scraped = scraper.scrape_url(target_url)
        except Exception as e:  # noqa: BLE001
            if scrape_retailer_url and not listing_text:
                raise Invalid(f"could not scrape retailer_url: {e}") from e

    if scrape_retailer_url and scraped:
        enrich = {}
        if scraped.get("name"):
            enrich["name"] = scraped["name"][:120]
        if scraped.get("retailer_name"):
            enrich["retailer_name"] = scraped["retailer_name"][:80]
        if scraped.get("price") is not None:
            enrich["price"] = scraped["price"]
        if scraped.get("material"):
            enrich["material"] = scraped["material"][:120]
        if scraped.get("size_fit"):
            enrich["size_fit"] = scraped["size_fit"][:80]
        if scraped.get("color"):
            enrich["colors"] = [c.strip().lower() for c in scraped["color"].split(",") if c.strip()][:4]
        data.update(_clean(enrich))

    # 2. Optional photo replacement (bytes, local path, URL, base64, or scraped product image)
    new_photo = _resolve_photo_input(photo, photo_path, photo_url, photo_base64, scraped, pull_photo_from_retailer)
    if new_photo is not None:
        ctx_parts = [p for p in (scraped.get("context_text", ""), (listing_text or "").strip()) if p]
        ctx = "\n\n".join(ctx_parts)
        try:
            img = vision.load_image(new_photo)
        except Exception as e:
            raise Invalid(f"could not read replacement image: {e}") from e
        data["original_file"] = _save_file(vision.to_jpeg(img, 90), ".jpg")
        crop_img = None
        errs = []
        if run_crop and not use_original_photo:
            try:
                crop_img = vision.crop_item(img)
                data["crop_file"] = _save_file(vision.to_jpeg(crop_img), "_crop.jpg")
            except Exception as e:  # noqa: BLE001
                data["crop_file"] = ""
                errs.append(f"crop: {e}")
        else:
            data["crop_file"] = ""
        if reanalyze:
            try:
                small = (crop_img or img).copy()
                side = int(vision.get_settings().get("vision_max_side") or 1024)
                small.thumbnail((side, side))
                attrs = vision.extract_attributes(vision.to_jpeg(small), listing_context=ctx)
                data.update(_clean(attrs))
            except Exception as e:  # noqa: BLE001
                errs.append(f"attributes: {e}")
        data["vision_status"] = "ok" if not errs else "partial"
        data["vision_error"] = "; ".join(errs)
    elif reanalyze:
        # Re-analyze existing original photo without replacing it
        ctx_parts = [p for p in (scraped.get("context_text", ""), (listing_text or "").strip()) if p]
        recrop_item(item_id, recrop=False, reanalyze=True, listing_text="\n\n".join(ctx_parts))

    # 3. Explicit field edits (always override scraped/reanalyzed values)
    data.update(_clean(fields))

    # 4. Uncropped photo toggle & explicit field clearing
    if use_original_photo:
        data["crop_file"] = ""
    for cf in (clear_fields or []):
        cf = str(cf).strip()
        if cf == "crop_file":
            data["crop_file"] = ""
        elif cf in EDITABLE and cf != "status":
            data[cf] = _clear_val(cf)

    if data:
        sets = ", ".join(f"{k}=?" for k in data)
        with db.connect() as c:
            c.execute(f"UPDATE items SET {sets}, updated_at=datetime('now') WHERE id=?", (*data.values(), item_id))
    return get_item(item_id)


def bulk_update_items(item_ids: list[int], clear_fields: list[str] | None = None, **fields) -> list[dict]:
    if not item_ids:
        raise Invalid("ids must not be empty")
    return [update_item(int(iid), clear_fields=clear_fields, **fields) for iid in dict.fromkeys(item_ids)]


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


def recrop_item(item_id: int, reanalyze: bool = True, recrop: bool = True,
                listing_text: str | None = None, overwrite_fields: bool = True) -> dict:
    item = get_item(item_id)
    ctx_parts = []
    if reanalyze and item.get("retailer_url"):
        try:
            ctx_parts.append(scraper.scrape_url(item["retailer_url"]).get("context_text", ""))
        except Exception:  # noqa: BLE001
            pass
    if listing_text:
        ctx_parts.append(listing_text.strip())
    ctx = "\n\n".join(p for p in ctx_parts if p)

    raw_bytes = (config.photos_dir() / item["original_file"]).read_bytes()
    img = vision.load_image(raw_bytes)
    errs = []
    sets = {}
    crop_img = None
    if recrop:
        try:
            crop_img = vision.crop_item(img)
            sets["crop_file"] = _save_file(vision.to_jpeg(crop_img), "_crop.jpg")
        except Exception as e:  # noqa: BLE001
            errs.append(f"crop: {e}")
    if reanalyze:
        try:
            base_img = crop_img
            if base_img is None and item.get("crop_file") and (config.photos_dir() / item["crop_file"]).exists():
                base_img = vision.load_image((config.photos_dir() / item["crop_file"]).read_bytes())
            small = (base_img or img).copy()
            side = int(vision.get_settings().get("vision_max_side") or 1024)
            small.thumbnail((side, side))
            attrs = vision.extract_attributes(vision.to_jpeg(small), listing_context=ctx)
            if not overwrite_fields:
                attrs = {
                    k: v for k, v in attrs.items()
                    if item.get(k) in (None, "", []) or (k == "type" and item.get("type") == "other")
                }
            sets.update(_clean(attrs))
        except Exception as e:  # noqa: BLE001
            errs.append(f"attributes: {e}")
    sets["vision_status"] = "ok" if not errs else "partial"
    sets["vision_error"] = "; ".join(errs)
    keys = ", ".join(f"{k}=?" for k in sets)
    with db.connect() as c:
        c.execute(f"UPDATE items SET {keys}, updated_at=datetime('now') WHERE id=?", (*sets.values(), item_id))
    return get_item(item_id)


def delete_item(item_id: int, permanent: bool = False) -> dict:
    if not permanent:
        return archive_item(item_id)
    item = get_item(item_id)
    files_to_check = [f for f in (item.get("original_file"), item.get("crop_file")) if f]
    with db.connect() as c:
        c.execute("DELETE FROM items WHERE id=?", (item_id,))
        # Clean deleted item ID from outfits_log & packing_lists
        for r in c.execute("SELECT id, item_ids FROM outfits_log").fetchall():
            ids = json.loads(r["item_ids"] or "[]")
            if item_id in ids:
                new_ids = [x for x in ids if x != item_id]
                if new_ids:
                    c.execute("UPDATE outfits_log SET item_ids=? WHERE id=?", (json.dumps(new_ids), r["id"]))
                else:
                    c.execute("DELETE FROM outfits_log WHERE id=?", (r["id"],))
        for r in c.execute("SELECT id, capsule_ids, checked_ids, daily_plan FROM packing_lists").fetchall():
            cap = [x for x in json.loads(r["capsule_ids"] or "[]") if x != item_id]
            chk = [x for x in json.loads(r["checked_ids"] or "[]") if x != item_id]
            plan = json.loads(r["daily_plan"] or "[]")
            for d in plan:
                d["item_ids"] = [x for x in d.get("item_ids", []) if x != item_id]
            c.execute("UPDATE packing_lists SET capsule_ids=?, checked_ids=?, daily_plan=? WHERE id=?",
                      (json.dumps(cap), json.dumps(chk), json.dumps(plan), r["id"]))
        still_used = {
            f for row in c.execute("SELECT original_file, crop_file FROM items")
            for f in (row["original_file"], row["crop_file"]) if f
        }
    for fname in files_to_check:
        if fname not in still_used:
            (config.photos_dir() / fname).unlink(missing_ok=True)
    return {"ok": True, "deleted": item_id, "permanent": True}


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
