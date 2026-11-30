"""M3: weather fetch, deterministic pre-filter, LLM outfit assembly + validator, feedback."""
import json
import random
import re
from datetime import date as _date

import httpx

from . import catalog, db, vision

# ---------- slots ----------
TOPS = {"t-shirt", "shirt", "sweater", "hoodie"}
LAYERS = {"jacket", "blazer", "coat"}
BOTTOMS = {"pants", "jeans", "shorts", "skirt"}
ONEPIECE = {"dress", "suit"}
SHOES = {"shoes", "sneakers", "boots"}
ACCESSORIES = {"belt", "hat", "scarf", "socks", "bag", "tie", "watch", "accessory"}
NEUTRALS = {"black", "white", "gray", "grey", "navy", "beige", "tan", "brown", "cream", "khaki", "charcoal", "denim", "silver"}


def slot_of(t: str) -> str:
    return ("top" if t in TOPS else "layer" if t in LAYERS else "bottom" if t in BOTTOMS else
            "onepiece" if t in ONEPIECE else "shoes" if t in SHOES else "acc:" + t if t in ACCESSORIES else "other:" + t)


# ---------- weather ----------
def _season_for(temp_c: float, th: tuple[float, float, float] | None = None) -> set[str]:
    """Seasons that suit an average temperature; thresholds (°C) are configurable in Settings."""
    if th is None:
        s = vision.get_settings()
        th = (float(s["temp_winter_max_c"]), float(s["temp_cool_max_c"]), float(s["temp_mild_max_c"]))
    if temp_c <= th[0]:
        return {"winter"}
    if temp_c <= th[1]:
        return {"fall", "winter", "spring"}
    if temp_c <= th[2]:
        return {"spring", "fall", "summer"}
    return {"summer"}


def _geocode(s: dict) -> tuple[float, float] | None:
    if s.get("weather_lat") and s.get("weather_lon"):
        return float(s["weather_lat"]), float(s["weather_lon"])
    loc = (s.get("weather_location") or "").strip()
    if not loc:
        return None
    r = httpx.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": loc, "count": 1}, timeout=15)
    r.raise_for_status()
    res = (r.json().get("results") or [None])[0]
    if not res:
        return None
    vision.save_settings({"weather_lat": res["latitude"], "weather_lon": res["longitude"]})
    return res["latitude"], res["longitude"]


WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "light drizzle", 53: "drizzle",
       55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 71: "light snow", 73: "snow", 75: "heavy snow",
       80: "rain showers", 81: "rain showers", 82: "heavy showers", 95: "thunderstorm", 96: "thunderstorm", 99: "thunderstorm"}


def get_weather(day: str | None = None) -> dict | None:
    """Daily forecast for the configured location; None when unconfigured or unavailable."""
    s = vision.get_settings()
    try:
        pos = _geocode(s)
        if not pos:
            return None
        day = day or _date.today().isoformat()
        r = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=15, params={
            "latitude": pos[0], "longitude": pos[1], "timezone": "auto", "start_date": day, "end_date": day,
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weathercode"})
        r.raise_for_status()
        d = r.json()["daily"]
        hi, lo = d["temperature_2m_max"][0], d["temperature_2m_min"][0]
        precip = d["precipitation_probability_max"][0] or 0
        desc = WMO.get(d["weathercode"][0], "mixed")
        return {"date": day, "high_c": hi, "low_c": lo, "precip_pct": precip, "summary": desc,
                "location": s.get("weather_location", ""), "text": _weather_text(hi, lo, precip, desc, s.get("units", "C"))}
    except Exception:  # noqa: BLE001 - weather is best-effort
        return None


def _weather_text(hi, lo, precip, desc, units):
    f = (lambda c: f"{round(c * 9 / 5 + 32)}°F") if units == "F" else (lambda c: f"{round(c)}°C")
    return f"{desc}, {f(lo)}–{f(hi)}, {precip}% chance of rain"


# ---------- occasion / constraints ----------
OCCASIONS = [  # (keywords, formality range)
    (("wedding", "black tie", "gala", "formal", "funeral", "cocktail"), (4, 5)),
    (("interview", "business", "presentation", "meeting"), (3, 5)),
    (("work", "office", "client"), (2, 4)),
    (("date", "dinner", "party", "church", "restaurant"), (2, 4)),
    (("gym", "workout", "run", "hike", "yoga", "sport"), (1, 1)),
    (("casual", "weekend", "everyday", "errands", "lounge", "relax", "walk"), (1, 3)),
]


def formality_range(occasion: str | None) -> tuple[int, int]:
    o = (occasion or "").lower()
    for kws, rng in OCCASIONS:
        if any(k in o for k in kws):
            return rng
    return (1, 4)


def parse_constraints(text: str | None) -> dict:
    """Deterministic hard rules from phrases like 'no jeans', 'without sneakers', 'avoid red'."""
    out = {"exclude": set(), "text": (text or "").strip()}
    for m in re.finditer(r"\b(?:no|without|avoid|not wearing|skip)\s+([a-z\-]+)", out["text"].lower()):
        w = m.group(1)
        out["exclude"].add(w)
        out["exclude"].add(w.rstrip("s"))
    return out


def _excluded(item: dict, exclude: set[str], exclude_types: list[str]) -> bool:
    words = {item["type"], item["type"].rstrip("s"), *[c for c in item["colors"]], *re.findall(r"[a-z\-]+", item["name"].lower())}
    words |= {w.rstrip("s") for w in words}
    return item["type"] in [t.lower() for t in exclude_types] or bool(words & exclude)


def prefilter(items: list[dict], occasion, weather, exclude, exclude_types, must_include) -> list[dict]:
    lo, hi = formality_range(occasion)
    seasons = _season_for((weather["high_c"] + weather["low_c"]) / 2) if weather else None
    out = []
    for i in items:
        if i["id"] in must_include:
            out.append(i); continue
        if _excluded(i, exclude, exclude_types):
            continue
        f = i["formality"]
        slack = 1 if slot_of(i["type"]).startswith("acc:") else 0
        if f is not None and not (lo - slack <= f <= hi + slack):
            continue
        if seasons and i["seasons"] and not (set(i["seasons"]) & seasons) and not slot_of(i["type"]).startswith("acc:"):
            continue
        out.append(i)
    return out


def tops_layerable(types: list[str]) -> bool:
    """Two tops are fine when one is a base (tee/shirt) and the other goes over it (sweater/hoodie)."""
    return any(t in ("t-shirt", "shirt") for t in types) and any(t in ("sweater", "hoodie") for t in types)


# ---------- validator ----------
def validate(outfit_ids: list[int], pool: dict[int, dict], weather, must_include: list[int]) -> str | None:
    """Return None if the outfit is valid, else a reason."""
    if len(set(outfit_ids)) != len(outfit_ids):
        return "duplicate items"
    if any(i not in pool for i in outfit_ids):
        return "unknown or filtered-out item"
    items = [pool[i] for i in outfit_ids]
    slots = [slot_of(i["type"]) for i in items]
    tops = [i["type"] for i in items if i["type"] in TOPS]
    if len(tops) > 1 and not (len(tops) == 2 and tops_layerable(tops)):
        return "two items in the same slot"
    rest = [s for s in slots if s != "top"]
    if len(rest) != len(set(rest)):
        return "two items in the same slot"
    has = set(slots)
    if "onepiece" in has:
        if "top" in has or "bottom" in has:
            return "one-piece mixed with top/bottom"
    elif not ("top" in has and "bottom" in has):
        return "needs a top and bottom (or a dress/suit)"
    if any(s.startswith("other:") for s in has):
        return "unsupported item type"
    if any(i not in outfit_ids for i in must_include):
        return "missing a required item"
    return None


def _need_shoes(pool) -> bool:
    return any(i["type"] in SHOES for i in pool.values())


def _cold(weather) -> bool:
    if not weather:
        return False
    w_max = float(vision.get_settings()["temp_winter_max_c"])
    return (weather["high_c"] + weather["low_c"]) / 2 <= w_max + 2


def _complete(ids, pool, weather) -> str | None:
    """Soft requirements checked on top of validate(): shoes and a layer when it's cold."""
    types = {pool[i]["type"] for i in ids}
    if _need_shoes(pool) and not (types & SHOES):
        return "no shoes"
    if _cold(weather) and any(i["type"] in LAYERS for i in pool.values()) and not (types & LAYERS):
        return "needs outerwear in the cold"
    return None


# ---------- deterministic builder ----------
def _color_score(items) -> float:
    colors = [c for i in items for c in i["colors"][:1]]
    loud = [c for c in colors if c not in NEUTRALS]
    return 2 - len(set(loud)) if len(set(loud)) <= 1 else -1


def rules_outfits(pool: dict[int, dict], weather, must_include, n, rejected: set, rng=random, learned=None) -> list[dict]:
    by = {}
    for i in pool.values():
        by.setdefault(slot_of(i["type"]), []).append(i)
    cand = []
    for _ in range(400):
        pick = []
        if by.get("onepiece") and (not by.get("top") or not by.get("bottom") or rng.random() < .3):
            pick.append(rng.choice(by["onepiece"]))
        else:
            if not by.get("top") or not by.get("bottom"):
                break
            pick += [rng.choice(by["top"]), rng.choice(by["bottom"])]
        if by.get("shoes"):
            pick.append(rng.choice(by["shoes"]))
        if by.get("layer") and (_cold(weather) or rng.random() < .35):
            pick.append(rng.choice(by["layer"]))
        for s, lst in by.items():
            if s.startswith("acc:") and rng.random() < .25:
                pick.append(rng.choice(lst))
        ids = [i["id"] for i in pick]
        for m in must_include:                      # force required items, replacing the same slot
            if m in pool and m not in ids:
                ms = slot_of(pool[m]["type"])
                ids = [x for x in ids if slot_of(pool[x]["type"]) != ms] + [m]
        if validate(ids, pool, weather, must_include) or _complete(ids, pool, weather):
            continue
        key = tuple(sorted(ids))
        if key in rejected or any(key == tuple(sorted(c[1])) for c in cand):
            continue
        items = [pool[i] for i in ids]
        score = (_color_score(items) + sum(1 for i in items if i["favorite"]) * .5 + rng.random() * .3
                 + _affinity_score(items, learned))
        cand.append((score, ids))
    cand.sort(key=lambda c: -c[0])
    return [{"name": f"Outfit {k + 1}", "item_ids": ids, "rationale": "Assembled by rules: matching season/formality, harmonious colors.",
             "source": "rules"} for k, (_, ids) in enumerate(cand[:n])]


# ---------- LLM assembly ----------
SCHEMA = {"type": "object", "properties": {"outfits": {"type": "array", "items": {"type": "object", "properties": {
    "name": {"type": "string"}, "item_ids": {"type": "array", "items": {"type": "integer"}}, "rationale": {"type": "string"}},
    "required": ["name", "item_ids", "rationale"], "additionalProperties": False}}},
    "required": ["outfits"], "additionalProperties": False}


def _llm_outfits(pool, occasion, day, weather, constraints_text, must_include, n, style_notes, rejected, liked,
                 learned_text: str = "") -> list[dict]:
    s = vision.get_settings()
    c = vision.conf("stylist", s)
    if not vision._truthy(s["llm_enabled"]) or not c["model"]:
        raise RuntimeError("stylist model not configured")
    cards = [{"id": i["id"], "type": i["type"], "name": i["name"], "colors": i["colors"], "pattern": i["pattern"],
              "material": i["material"], "formality": i["formality"], "seasons": i["seasons"], "favorite": i["favorite"]}
             for i in list(pool.values())[:60]]
    prompt = (
        f"You are a personal stylist. Build {n} different outfits ONLY from the candidate items below.\n"
        "Rules: each outfit needs a top + bottom (or a dress/suit), shoes if any shoes are available, at most one item per slot "
        "(top, layer, bottom, shoes, and one of each accessory type); the only allowed pair of tops is a t-shirt/shirt under a sweater/hoodie. Add a layer (jacket/blazer/coat) when it is cold or rainy. "
        "Check color and style harmony (at most one loud color; mix neutrals). Prefer favorites and items often liked. "
        "Reference items ONLY by their numeric id. Rationale: 1-2 sentences mentioning weather/occasion. Think briefly, then answer.\n"
        f"Date: {day}\nOccasion: {occasion or 'everyday'}\nWeather: {weather['text'] if weather else 'unknown'}\n"
        f"User constraints: {constraints_text or 'none'}\nMust include item ids: {must_include or 'none'}\n"
        f"Style preferences: {style_notes or 'none'}\n"
        + (f"Learned from this user's past feedback: {learned_text}\n" if learned_text else "")
        + f"Previously rejected combinations (avoid): {[list(r) for r in list(rejected)[:10]]}\n"
        f"Combinations the user liked (similar taste is good): {[list(r) for r in list(liked)[:10]]}\n"
        f"CANDIDATES_JSON={json.dumps(cards)}")
    body = {"model": c["model"], "temperature": 0.7, "max_tokens": 8000,
            "messages": [{"role": "user", "content": vision.with_no_think(prompt, c)}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "outfits", "strict": True, "schema": SCHEMA}}}
    url = c["base_url"].rstrip("/") + "/chat/completions"
    timeout = c["timeout"]
    r = httpx.post(url, json=body, headers=vision._headers(c), timeout=timeout)
    if r.status_code == 400:
        body.pop("response_format")
        r = httpx.post(url, json=body, headers=vision._headers(c), timeout=timeout)
    r.raise_for_status()
    content = r.json()["choices"][0]["message"].get("content") or ""
    if not content.strip():  # reasoning model spent the whole budget thinking: retry with a much bigger one
        body["max_tokens"] = 24000
        r = httpx.post(url, json=body, headers=vision._headers(c), timeout=timeout * 2)
        r.raise_for_status()
        content = r.json()["choices"][0]["message"].get("content") or ""
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S)
    if not content.strip():
        raise RuntimeError("model returned no answer")
    data = vision._extract_json(content)
    return [{"name": o.get("name", ""), "item_ids": [int(x) for x in o.get("item_ids", [])],
             "rationale": o.get("rationale", ""), "source": "llm"} for o in data.get("outfits", [])]


# ---------- history ----------
def history() -> tuple[set, set]:
    rejected, liked = set(), set()
    with db.connect() as c:
        for r in c.execute("SELECT item_ids, accepted FROM outfit_feedback ORDER BY id DESC LIMIT 100"):
            (liked if r["accepted"] else rejected).add(tuple(sorted(json.loads(r["item_ids"]))))
    return rejected, liked


def learned_preferences() -> dict:
    """Summarise feedback history: which colors/types the user accepts vs rejects."""
    from collections import Counter
    pos_c, neg_c, pos_t, neg_t = Counter(), Counter(), Counter(), Counter()
    total = accepted = 0
    with db.connect() as c:
        rows = c.execute("SELECT item_ids, accepted FROM outfit_feedback ORDER BY id DESC LIMIT 300").fetchall()
        items = {r["id"]: r for r in c.execute("SELECT id, type, colors FROM items")}
    for r in rows:
        total += 1
        accepted += 1 if r["accepted"] else 0
        for iid in json.loads(r["item_ids"]):
            it = items.get(iid)
            if not it:
                continue
            col = (json.loads(it["colors"]) or [None])[0]
            (pos_t if r["accepted"] else neg_t)[it["type"]] += 1
            if col:
                (pos_c if r["accepted"] else neg_c)[col] += 1
    color_aff = {k: pos_c[k] - neg_c[k] for k in set(pos_c) | set(neg_c)}
    type_aff = {k: pos_t[k] - neg_t[k] for k in set(pos_t) | set(neg_t)}
    top = lambda d, sign: [k for k, v in sorted(d.items(), key=lambda kv: -sign * kv[1]) if v * sign > 0][:4]  # noqa: E731
    parts = []
    if top(color_aff, 1):
        parts.append("likes colors " + ", ".join(top(color_aff, 1)))
    if top(color_aff, -1):
        parts.append("dislikes colors " + ", ".join(top(color_aff, -1)))
    if top(type_aff, 1):
        parts.append("likes " + ", ".join(top(type_aff, 1)))
    if top(type_aff, -1):
        parts.append("tends to reject " + ", ".join(top(type_aff, -1)))
    return {"total": total, "accepted": accepted, "rejected": total - accepted,
            "color_affinity": color_aff, "type_affinity": type_aff,
            "summary": ("; ".join(parts) if total >= 3 else "")}


def _affinity_score(items: list[dict], learned: dict | None) -> float:
    if not learned:
        return 0.0
    ca, ta = learned["color_affinity"], learned["type_affinity"]
    return sum(0.15 * ca.get((i["colors"] or [None])[0], 0) + 0.1 * ta.get(i["type"], 0) for i in items)


# ---------- main entry ----------
def get_picks(occasion: str | None = None, day: str | None = None, constraints: str | None = None,
              must_include: list[int] | None = None, exclude_types: list[str] | None = None, count: int = 3) -> dict:
    count = max(1, min(int(count), 5))
    day = day or _date.today().isoformat()
    must_include, exclude_types = must_include or [], exclude_types or []
    notes = []
    weather = get_weather(day)
    if weather is None:
        notes.append("No weather used (set a location in Settings → Preferences).")
    parsed = parse_constraints(constraints)
    items = catalog.list_items(status="active", limit=1000)
    for m in must_include:
        if m not in {i["id"] for i in items}:
            raise catalog.Invalid(f"must_include item {m} is not an active item")
    pool_items = prefilter(items, occasion, weather, parsed["exclude"], exclude_types, must_include)
    pool = {i["id"]: i for i in pool_items}
    if len(pool) < 2:
        raise catalog.Invalid("Not enough items match this occasion/weather. Add more items or relax the constraints.")
    s = vision.get_settings()
    rejected, liked = history()
    learned = learned_preferences() if vision._truthy(s["learn_from_feedback"]) else None
    outfits, seen = [], set()

    def accept(o):
        key = tuple(sorted(o["item_ids"]))
        why = validate(o["item_ids"], pool, weather, must_include) or _complete(o["item_ids"], pool, weather)
        if why:
            notes.append(f"Dropped an invalid outfit ({why}).")
        elif key in seen or key in rejected:
            pass
        else:
            seen.add(key); outfits.append(o)

    try:
        for o in _llm_outfits(pool, occasion, day, weather, parsed["text"], must_include, count,
                              s.get("style_notes", ""), rejected, liked, learned["summary"] if learned else ""):
            accept(o)
    except Exception as e:  # noqa: BLE001
        notes.append(f"LLM unavailable, used rules instead ({e}).")
    if len(outfits) < count:
        for o in rules_outfits(pool, weather, must_include, count - len(outfits) + 2, rejected | seen, learned=learned):
            if len(outfits) < count:
                accept(o)
    outfits = outfits[:count]
    for k, o in enumerate(outfits):
        o["index"] = k
        o["items"] = [pool[i] for i in o["item_ids"]]
    req = {"occasion": occasion, "date": day, "constraints": constraints, "must_include": must_include}
    with db.connect() as c:
        pid = c.execute("INSERT INTO picks(request, weather, outfits) VALUES(?,?,?)",
                        (json.dumps(req), json.dumps(weather), json.dumps([{k: v for k, v in o.items() if k != "items"} for o in outfits]))).lastrowid
    if not outfits:
        notes.append("Could not build a valid outfit from the available items.")
    return {"id": pid, "request": req, "weather": weather, "outfits": outfits, "notes": notes}


def feedback(pick_id: int, accepted: bool, outfit_index: int | None = None, log_worn: bool = True) -> dict:
    logged_ids = []
    with db.connect() as c:
        row = c.execute("SELECT request, weather, outfits FROM picks WHERE id=?", (pick_id,)).fetchone()
        if not row:
            raise catalog.NotFound(f"pick {pick_id} not found")
        req = json.loads(row["request"] or "{}")
        weather = json.loads(row["weather"]) if row["weather"] else None
        outfits = json.loads(row["outfits"])
        targets = outfits if outfit_index is None else [o for o in outfits if o["index"] == outfit_index]
        if not targets:
            raise catalog.Invalid("no such outfit in this pick")
        for o in targets:
            c.execute("INSERT INTO outfit_feedback(pick_id, outfit_index, item_ids, accepted) VALUES(?,?,?,?)",
                      (pick_id, o["index"], json.dumps(sorted(o["item_ids"])), 1 if accepted else 0))
            if accepted and log_worn and o.get("item_ids"):
                dup = c.execute("SELECT id FROM outfits_log WHERE pick_id=? AND item_ids=?",
                                (pick_id, json.dumps(o["item_ids"]))).fetchone()
                if not dup:
                    w_date = req.get("date") or _date.today().isoformat()
                    occ = req.get("occasion") or "Everyday"
                    nm = o.get("name") or f"{occ.title()} outfit"
                    cur = c.execute(
                        "INSERT INTO outfits_log(name, worn_date, occasion, item_ids, notes, weather, source, pick_id) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (nm[:120], w_date, occ[:80], json.dumps(o["item_ids"]),
                         (o.get("rationale") or "")[:500], json.dumps(weather) if weather else None, "pick", pick_id),
                    )
                    logged_ids.append(cur.lastrowid)
    out = {"ok": True, "recorded": len(targets), "accepted": accepted}
    if logged_ids:
        out["logged_outfit_ids"] = logged_ids
    return out


# ---------- past outfits & outfit builder ----------
def _hydrate_outfit(r, items_by_id: dict[int, dict]) -> dict:
    ids = json.loads(r["item_ids"] or "[]")
    items = [items_by_id[i] for i in ids if i in items_by_id]
    weather = json.loads(r["weather"]) if r["weather"] else None
    return {
        "id": r["id"],
        "name": r["name"],
        "worn_date": r["worn_date"],
        "occasion": r["occasion"],
        "item_ids": ids,
        "items": items,
        "notes": r["notes"],
        "weather": weather,
        "source": r["source"],
        "pick_id": r["pick_id"],
        "created_at": r["created_at"],
    }


def get_outfit(outfit_id: int) -> dict:
    with db.connect() as c:
        r = c.execute("SELECT * FROM outfits_log WHERE id=?", (outfit_id,)).fetchone()
    if not r:
        raise catalog.NotFound(f"outfit {outfit_id} not found")
    items_map = {i["id"]: i for i in catalog.list_items(status="all", limit=1000)}
    return _hydrate_outfit(r, items_map)


def list_outfits(q: str | None = None, item_id: int | None = None, limit: int = 100) -> list[dict]:
    with db.connect() as c:
        rows = c.execute("SELECT * FROM outfits_log ORDER BY worn_date DESC, id DESC LIMIT ?",
                         (max(1, min(int(limit), 500)),)).fetchall()
    items_map = {i["id"]: i for i in catalog.list_items(status="all", limit=1000)}
    out = [_hydrate_outfit(r, items_map) for r in rows]
    if item_id is not None:
        out = [o for o in out if int(item_id) in o["item_ids"]]
    if q:
        ql = q.lower().strip()
        out = [o for o in out if ql in o["name"].lower() or ql in o["occasion"].lower()
               or ql in o["notes"].lower() or ql in o["worn_date"]
               or any(ql in (it["name"] + " " + it["type"] + " " + " ".join(it["colors"])).lower() for it in o["items"])]
    return out


def log_outfit(item_ids: list[int], worn_date: str | None = None, occasion: str = "",
               name: str = "", notes: str = "", weather: dict | None = None,
               source: str = "manual") -> dict:
    """Create a Past Outfits entry (from the UI Outfit Builder or MCP agent) and feed positive taste learning."""
    try:
        ids = list(dict.fromkeys(int(x) for x in (item_ids or [])))
    except (TypeError, ValueError) as e:
        raise catalog.Invalid("item_ids must be integers") from e
    if not ids:
        raise catalog.Invalid("select at least one item to build an outfit")
    items_map = {i["id"]: i for i in catalog.list_items(status="all", limit=1000)}
    missing = [i for i in ids if i not in items_map]
    if missing:
        raise catalog.NotFound(f"items not found: {missing}")

    day = (worn_date or "").strip() or _date.today().isoformat()
    occ = (occasion or "").strip()
    nm = (name or "").strip()
    if not nm:
        pieces = " + ".join((items_map[i]["name"] or items_map[i]["type"]) for i in ids[:2])
        nm = (f"{occ.title()} · {pieces}" if occ else pieces)[:120]

    if weather is None:
        weather = get_weather(day)

    warn = validate(ids, items_map, weather, [])
    with db.connect() as c:
        cur = c.execute(
            "INSERT INTO outfits_log(name, worn_date, occasion, item_ids, notes, weather, source) VALUES(?,?,?,?,?,?,?)",
            (nm[:120], day, occ[:80], json.dumps(ids), (notes or "").strip()[:500],
             json.dumps(weather) if weather else None, source),
        )
        oid = cur.lastrowid
        # Also record positive affinity so outfits the user builds & wears train future suggestions
        c.execute("INSERT INTO outfit_feedback(pick_id, outfit_index, item_ids, accepted) VALUES(0, 0, ?, 1)",
                  (json.dumps(sorted(ids)),))
    res = get_outfit(oid)
    if warn:
        res["structure_note"] = warn
    return res


def update_outfit(outfit_id: int, **fields) -> dict:
    cur_o = get_outfit(outfit_id)
    updates = {}
    if "name" in fields and fields["name"] is not None:
        updates["name"] = str(fields["name"]).strip()[:120]
    if "worn_date" in fields and fields["worn_date"]:
        updates["worn_date"] = str(fields["worn_date"]).strip()[:20]
    if "occasion" in fields and fields["occasion"] is not None:
        updates["occasion"] = str(fields["occasion"]).strip()[:80]
    if "notes" in fields and fields["notes"] is not None:
        updates["notes"] = str(fields["notes"]).strip()[:500]
    if "item_ids" in fields and fields["item_ids"] is not None:
        ids = list(dict.fromkeys(int(x) for x in fields["item_ids"]))
        if not ids:
            raise catalog.Invalid("item_ids cannot be empty")
        items_map = {i["id"]: i for i in catalog.list_items(status="all", limit=1000)}
        if any(i not in items_map for i in ids):
            raise catalog.NotFound("one or more item_ids not found")
        updates["item_ids"] = json.dumps(ids)
    if updates:
        sets = ", ".join(f"{k}=?" for k in updates)
        with db.connect() as c:
            c.execute(f"UPDATE outfits_log SET {sets} WHERE id=?", (*updates.values(), cur_o["id"]))
    return get_outfit(outfit_id)


def delete_outfit(outfit_id: int) -> dict:
    get_outfit(outfit_id)
    with db.connect() as c:
        c.execute("DELETE FROM outfits_log WHERE id=?", (outfit_id,))
    return {"ok": True, "deleted": outfit_id}


def compact_outfit(o: dict) -> dict:
    return {
        "id": o["id"], "name": o["name"], "worn_date": o["worn_date"], "occasion": o["occasion"],
        "notes": o["notes"], "source": o["source"], "weather": o["weather"],
        "items": [{**catalog.card(i), "image": f"wardrobe://item/{i['id']}/crop"} for i in o["items"]],
    }


def compact(result: dict) -> dict:
    """Agent-friendly shape: item cards + image resource URIs."""
    return {"id": result["id"], "weather": result["weather"], "notes": result["notes"], "outfits": [
        {"index": o["index"], "name": o["name"], "rationale": o["rationale"], "source": o["source"],
         "items": [{**catalog.card(i), "image": f"wardrobe://item/{i['id']}/crop"} for i in o["items"]]}
        for o in result["outfits"]]}
