"""Travel Packing List & Capsule Generator: destination forecast, smart capsule selection
(reusing versatile shoes/outerwear/bottoms across days), day-by-day outfit plan, and checkable list."""
import json
import re
from datetime import date as _date, timedelta

import httpx

from . import catalog, db, picks, vision

CAPSULE_SCHEMA = {
    "type": "object",
    "properties": {
        "capsule_ids": {"type": "array", "items": {"type": "integer"}},
        "daily_plan": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "day": {"type": "integer"},
                    "occasion": {"type": "string"},
                    "item_ids": {"type": "array", "items": {"type": "integer"}},
                    "note": {"type": "string"},
                },
                "required": ["day", "occasion", "item_ids", "note"],
                "additionalProperties": False,
            },
        },
        "tips": {"type": "string"},
    },
    "required": ["capsule_ids", "daily_plan", "tips"],
    "additionalProperties": False,
}


def get_trip_weather(destination: str, start_date: str, days: int) -> dict | None:
    """Geocode destination and fetch multi-day Open-Meteo forecast when within range."""
    dest = (destination or "").strip()
    if not dest:
        return None
    s = vision.get_settings()
    units = s.get("units", "C")
    try:
        geo = httpx.get("https://geocoding-api.open-meteo.com/v1/search",
                        params={"name": dest, "count": 1}, timeout=12)
        geo.raise_for_status()
        hit = (geo.json().get("results") or [None])[0]
        if not hit:
            return None
        lat, lon = hit["latitude"], hit["longitude"]
        place = ", ".join(x for x in (hit.get("name"), hit.get("admin1"), hit.get("country_code")) if x)
        d0 = _date.fromisoformat(start_date)
        d1 = d0 + timedelta(days=max(0, days - 1))
        # Open-Meteo free forecast covers ~16 days ahead; clamp if partially in range
        max_f = _date.today() + timedelta(days=15)
        if d0 > max_f or d1 < _date.today() - timedelta(days=1):
            return {"destination": place, "in_range": False, "lat": lat, "lon": lon,
                    "text": f"{place} (dates outside 16-day live forecast; using seasonal rules)"}
        end_q = min(d1, max_f)
        r = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=12, params={
            "latitude": lat, "longitude": lon, "timezone": "auto",
            "start_date": d0.isoformat(), "end_date": end_q.isoformat(),
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weathercode",
        })
        r.raise_for_status()
        daily = r.json()["daily"]
        highs = [x for x in daily["temperature_2m_max"] if x is not None]
        lows = [x for x in daily["temperature_2m_min"] if x is not None]
        precips = [x or 0 for x in daily["precipitation_probability_max"]]
        if not highs or not lows:
            return None
        hi, lo = max(highs), min(lows)
        avg_c = (sum(highs) / len(highs) + sum(lows) / len(lows)) / 2
        rainy_days = sum(1 for p in precips if p >= 40)
        fmt = (lambda c: f"{round(c * 9 / 5 + 32)}°F") if units == "F" else (lambda c: f"{round(c)}°C")
        rain_txt = f"{rainy_days} rainy day{'s' if rainy_days != 1 else ''}" if rainy_days else "mostly dry"
        return {
            "destination": place, "in_range": True, "lat": lat, "lon": lon,
            "high_c": round(hi, 1), "low_c": round(lo, 1), "avg_c": round(avg_c, 1),
            "rainy_days": rainy_days, "max_precip_pct": max(precips, default=0),
            "text": f"{place} · {fmt(lo)}–{fmt(hi)}, {rain_txt}",
        }
    except Exception:  # noqa: BLE001
        return None


def _season_from_month(iso_day: str, lat: float | None = None) -> set[str]:
    try:
        m = _date.fromisoformat(iso_day).month
    except ValueError:
        m = _date.today().month
    south = lat is not None and lat < 0
    if south:
        m = ((m + 5) % 12) + 1
    if m in (12, 1, 2):
        return {"winter"}
    if m in (3, 4, 5):
        return {"spring", "fall"}
    if m in (6, 7, 8):
        return {"summer"}
    return {"fall", "spring"}


def _parse_day_occasions(occasions: str, days: int) -> list[str]:
    """Expand phrases like '2 work days, 1 nice dinner, 1 casual' into a list of length `days`."""
    out = []
    for part in re.split(r"[,;/]+", occasions or ""):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(\d+)\s*(?:x|days?|nights?)?\s+(.+)$", part, re.I)
        if m:
            cnt = min(days, max(1, int(m.group(1))))
            label = re.sub(r"\b(days?|nights?)\b", "", m.group(2), flags=re.I).strip() or part
            out.extend([label] * cnt)
        else:
            out.append(part)
    if not out:
        out = ["Casual / Travel"]
    while len(out) < days:
        out.append(out[-1])
    return out[:days]


def _default_extras(days: int, weather: dict | None, occasions_list: list[str]) -> list[dict]:
    ex = [
        {"label": f"{days + 1}× Underwear", "checked": False},
        {"label": f"{days + 1}× Pairs of socks", "checked": False},
        {"label": "Sleepwear / loungewear", "checked": False},
        {"label": "Toiletries & medications", "checked": False},
        {"label": "Phone / watch chargers", "checked": False},
    ]
    if weather and weather.get("rainy_days", 0) > 0:
        ex.insert(2, {"label": "Compact umbrella", "checked": False})
    if weather and weather.get("high_c", 20) >= 24:
        ex.append({"label": "Sunglasses & sunscreen", "checked": False})
    if any(k in " ".join(occasions_list).lower() for k in ("gym", "workout", "run", "hike", "swim")):
        ex.append({"label": "Workout / activewear extras", "checked": False})
    return ex


def _rules_capsule(pool: dict[int, dict], day_occs: list[str], weather: dict | None, luggage: str) -> tuple[list[int], list[dict], str]:
    """Deterministic capsule builder: picks versatile neutral anchors first, then outfits per day."""
    items = list(pool.values())
    max_shoes = 2 if luggage == "carry-on" else 3
    max_bottoms = max(2, min(len(day_occs), 3 if luggage == "carry-on" else 4))
    max_layers = 1 if luggage == "carry-on" else 2
    need_layer = bool(weather and (weather.get("avg_c", 18) <= 14 or weather.get("rainy_days", 0) > 0))

    def neutrality(i: dict) -> tuple:
        c0 = (i["colors"] or [""])[0]
        return (1 if c0 in picks.NEUTRALS else 0, 1 if i["favorite"] else 0, i.get("wear_count", 0))

    shoes_all = sorted([i for i in items if i["type"] in picks.SHOES], key=neutrality, reverse=True)
    layers_all = sorted([i for i in items if i["type"] in picks.LAYERS], key=neutrality, reverse=True)
    bottoms_all = sorted([i for i in items if i["type"] in picks.BOTTOMS], key=neutrality, reverse=True)
    tops_all = sorted([i for i in items if i["type"] in picks.TOPS], key=lambda i: (i["favorite"], i.get("wear_count", 0)), reverse=True)
    one_all = [i for i in items if i["type"] in picks.ONEPIECE]
    accs_all = [i for i in items if i["type"] in picks.ACCESSORIES]

    def fit_occ(lst, occ):
        lo, hi = picks.formality_range(occ)
        matched = [i for i in lst if i["formality"] is None or lo - 1 <= i["formality"] <= hi + 1]
        return matched or lst

    chosen_shoes = []
    chosen_bottoms = []
    chosen_layers = layers_all[:max_layers] if need_layer else layers_all[:1]
    daily_plan = []
    used_tops = set()

    for idx, occ in enumerate(day_occs):
        lo, hi = picks.formality_range(occ)
        day_ids = []
        # Formal occasion with suit/dress available
        formal_one = [i for i in one_all if (i["formality"] or 3) >= lo]
        if lo >= 4 and formal_one:
            day_ids.append(formal_one[0]["id"])
        else:
            t_cand = [i for i in fit_occ(tops_all, occ) if i["id"] not in used_tops] or fit_occ(tops_all, occ)
            b_cand = fit_occ(chosen_bottoms, occ) if len(chosen_bottoms) >= max_bottoms else fit_occ(bottoms_all, occ)
            if t_cand and b_cand:
                t_pick = t_cand[idx % len(t_cand)]
                used_tops.add(t_pick["id"])
                b_pick = b_cand[idx % len(b_cand)]
                if b_pick not in chosen_bottoms and len(chosen_bottoms) < max_bottoms:
                    chosen_bottoms.append(b_pick)
                elif b_pick not in chosen_bottoms and chosen_bottoms:
                    b_pick = fit_occ(chosen_bottoms, occ)[0]
                day_ids.extend([t_pick["id"], b_pick["id"]])
            elif formal_one:
                day_ids.append(formal_one[0]["id"])

        s_pool = fit_occ(chosen_shoes, occ) if len(chosen_shoes) >= max_shoes else fit_occ(shoes_all, occ)
        if s_pool:
            s_pick = s_pool[0]
            if s_pick not in chosen_shoes and len(chosen_shoes) < max_shoes:
                chosen_shoes.append(s_pick)
            elif s_pick not in chosen_shoes and chosen_shoes:
                s_pick = fit_occ(chosen_shoes, occ)[0]
            day_ids.append(s_pick["id"])

        if chosen_layers and (need_layer or idx == 0):
            day_ids.append(chosen_layers[0]["id"])
        if accs_all and lo >= 3:
            belt = next((a for a in accs_all if a["type"] == "belt"), None)
            if belt:
                day_ids.append(belt["id"])

        daily_plan.append({
            "day": idx + 1,
            "occasion": occ,
            "item_ids": list(dict.fromkeys(day_ids)),
            "note": f"Coordinated {occ.lower()} look reusing capsule anchors.",
        })

    capsule = list(dict.fromkeys(iid for d in daily_plan for iid in d["item_ids"]))
    tip = f"Packed {len(capsule)} versatile pieces across {len(day_occs)} days ({luggage}). Wear your bulkiest shoes/jacket on travel day."
    return capsule, daily_plan, tip


def _llm_capsule(pool: dict[int, dict], destination: str, start_date: str, day_occs: list[str],
                 weather: dict | None, luggage: str, constraints: str) -> tuple[list[int], list[dict], str]:
    s = vision.get_settings()
    c = vision.conf("stylist", s)
    if not vision._truthy(s["llm_enabled"]) or not c["model"]:
        raise RuntimeError("stylist LLM not configured")
    days = len(day_occs)
    cards = [{"id": i["id"], "type": i["type"], "name": i["name"], "colors": i["colors"],
              "formality": i["formality"], "seasons": i["seasons"], "favorite": i["favorite"]}
             for i in list(pool.values())[:65]]
    luggage_rule = ("CARRY-ON capsule: maximize reuse — aim for 1-2 pairs of shoes, 1-2 outerwear layers, "
                    "and 2-3 bottoms shared across days!" if luggage == "carry-on"
                    else "Checked bag: comfortable variety while keeping colors coordinated.")
    prompt = (
        f"You are a travel capsule stylist. Build a {days}-day packing list and day-by-day outfit plan ONLY from CANDIDATES_JSON.\n"
        f"{luggage_rule}\n"
        "Every day in daily_plan (day 1..N) must have a complete outfit (top + bottom, or dress/suit; plus shoes if available, "
        "and outerwear if cold/rainy), referencing ONLY numeric item ids from CANDIDATES_JSON. "
        "capsule_ids must contain every item_id used across daily_plan (plus at most 1 spare layer/top). Think briefly, then return JSON.\n"
        f"Destination: {destination or 'Trip'}\nStart date: {start_date}\n"
        f"Forecast: {weather['text'] if weather else 'seasonal'}\n"
        f"Day-by-day occasions: {json.dumps([{'day': k + 1, 'occasion': o} for k, o in enumerate(day_occs)])}\n"
        f"Constraints: {constraints or 'none'}\n"
        f"CANDIDATES_JSON={json.dumps(cards)}"
    )
    body = {
        "model": c["model"], "temperature": 0.5, "max_tokens": 8000,
        "messages": [{"role": "user", "content": vision.with_no_think(prompt, c)}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "capsule", "strict": True, "schema": CAPSULE_SCHEMA}},
    }
    url = c["base_url"].rstrip("/") + "/chat/completions"
    r = httpx.post(url, json=body, headers=vision._headers(c), timeout=c["timeout"])
    if r.status_code == 400:
        body.pop("response_format")
        r = httpx.post(url, json=body, headers=vision._headers(c), timeout=c["timeout"])
    r.raise_for_status()
    content = r.json()["choices"][0]["message"].get("content") or ""
    if not content.strip():
        body["max_tokens"] = 24000
        r = httpx.post(url, json=body, headers=vision._headers(c), timeout=c["timeout"] * 2)
        r.raise_for_status()
        content = r.json()["choices"][0]["message"].get("content") or ""
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S)
    if not content.strip():
        raise RuntimeError("model returned no answer")
    data = vision._extract_json(content)
    valid_days = []
    for d in data.get("daily_plan", []):
        ids = [int(x) for x in d.get("item_ids", []) if int(x) in pool]
        if not picks.validate(ids, pool, None, []):
            valid_days.append({"day": int(d.get("day", len(valid_days) + 1)), "occasion": str(d.get("occasion", "")),
                               "item_ids": ids, "note": str(d.get("note", ""))})
    if not valid_days:
        raise RuntimeError("LLM capsule plan did not pass outfit validation")
    cap = [int(x) for x in data.get("capsule_ids", []) if int(x) in pool]
    for d in valid_days:
        for iid in d["item_ids"]:
            if iid not in cap:
                cap.append(iid)
    return list(dict.fromkeys(cap)), valid_days, str(data.get("tips", ""))


def _hydrate_trip(r, items_map: dict[int, dict]) -> dict:
    cap_ids = json.loads(r["capsule_ids"] or "[]")
    chk_ids = json.loads(r["checked_ids"] or "[]")
    plan = json.loads(r["daily_plan"] or "[]")
    for d in plan:
        d["items"] = [items_map[i] for i in d.get("item_ids", []) if i in items_map]
    return {
        "id": r["id"],
        "name": r["name"],
        "destination": r["destination"],
        "start_date": r["start_date"],
        "end_date": r["end_date"],
        "days": r["days"],
        "luggage": r["luggage"],
        "occasions": r["occasions"],
        "weather": json.loads(r["weather"]) if r["weather"] else None,
        "capsule_ids": cap_ids,
        "capsule_items": [items_map[i] for i in cap_ids if i in items_map],
        "checked_ids": chk_ids,
        "extras": json.loads(r["extras"] or "[]"),
        "daily_plan": plan,
        "notes": r["notes"],
        "created_at": r["created_at"],
    }


def create_packing_list(destination: str = "", start_date: str | None = None, days: int = 3,
                        occasions: str = "", luggage: str = "carry-on", constraints: str = "",
                        name: str = "") -> dict:
    days = max(1, min(int(days or 3), 14))
    luggage = luggage if luggage in ("carry-on", "checked") else "carry-on"
    start = (start_date or "").strip() or _date.today().isoformat()
    try:
        end = (_date.fromisoformat(start) + timedelta(days=days - 1)).isoformat()
    except ValueError as e:
        raise catalog.Invalid("start_date must be YYYY-MM-DD") from e

    weather = get_trip_weather(destination, start, days)
    parsed_con = picks.parse_constraints(constraints)
    all_active = catalog.list_items(status="active", limit=1000)

    # Filter by season + constraints
    if weather and weather.get("in_range") and weather.get("avg_c") is not None:
        seasons = picks._season_for(weather["avg_c"])
    else:
        seasons = _season_from_month(start, weather.get("lat") if weather else None)

    pool_list = [
        i for i in all_active
        if not picks._excluded(i, parsed_con["exclude"], [])
        and (not i["seasons"] or bool(set(i["seasons"]) & seasons) or picks.slot_of(i["type"]).startswith("acc:"))
    ]
    if len(pool_list) < 2:
        pool_list = [i for i in all_active if not picks._excluded(i, parsed_con["exclude"], [])]
    pool = {i["id"]: i for i in pool_list}
    if len(pool) < 2:
        raise catalog.Invalid("Not enough active closet items to build a packing list.")

    day_occs = _parse_day_occasions(occasions, days)
    source_note = ""
    try:
        capsule_ids, daily_plan, tips = _llm_capsule(pool, destination, start, day_occs, weather, luggage, parsed_con["text"])
        if len(daily_plan) < days:  # top up missing days deterministically
            r_cap, r_plan, _ = _rules_capsule(pool, day_occs, weather, luggage)
            have_days = {d["day"] for d in daily_plan}
            for rd in r_plan:
                if rd["day"] not in have_days:
                    daily_plan.append(rd)
                    for iid in rd["item_ids"]:
                        if iid not in capsule_ids:
                            capsule_ids.append(iid)
            daily_plan.sort(key=lambda d: d["day"])
    except Exception as e:  # noqa: BLE001
        capsule_ids, daily_plan, tips = _rules_capsule(pool, day_occs, weather, luggage)
        source_note = f" (Built with capsule rules: {e})" if str(e) != "stylist LLM not configured" else ""

    if not capsule_ids:
        raise catalog.Invalid("Could not assemble valid outfits from active closet items; add tops and bottoms first.")

    extras = _default_extras(days, weather, day_occs)
    trip_name = (name or "").strip() or (f"{destination.strip()} ({days}d)" if destination.strip() else f"{days}-Day Trip · {start}")
    notes_txt = (tips + source_note).strip()[:600]

    with db.connect() as c:
        cur = c.execute(
            "INSERT INTO packing_lists(name, destination, start_date, end_date, days, luggage, occasions, "
            "weather, capsule_ids, checked_ids, extras, daily_plan, notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (trip_name[:120], destination.strip()[:120], start, end, days, luggage, occasions.strip()[:200],
             json.dumps(weather) if weather else None, json.dumps(capsule_ids), "[]",
             json.dumps(extras), json.dumps(daily_plan), notes_txt),
        )
        tid = cur.lastrowid
    return get_packing_list(tid)


def get_packing_list(trip_id: int) -> dict:
    with db.connect() as c:
        r = c.execute("SELECT * FROM packing_lists WHERE id=?", (trip_id,)).fetchone()
    if not r:
        raise catalog.NotFound(f"packing list {trip_id} not found")
    items_map = {i["id"]: i for i in catalog.list_items(status="all", limit=1000)}
    return _hydrate_trip(r, items_map)


def list_packing_lists(limit: int = 30) -> list[dict]:
    with db.connect() as c:
        rows = c.execute("SELECT * FROM packing_lists ORDER BY id DESC LIMIT ?",
                         (max(1, min(int(limit), 200)),)).fetchall()
    items_map = {i["id"]: i for i in catalog.list_items(status="all", limit=1000)}
    return [_hydrate_trip(r, items_map) for r in rows]


def update_packing_list(trip_id: int, **fields) -> dict:
    get_packing_list(trip_id)
    updates = {}
    if "name" in fields and fields["name"] is not None:
        updates["name"] = str(fields["name"]).strip()[:120]
    if "notes" in fields and fields["notes"] is not None:
        updates["notes"] = str(fields["notes"]).strip()[:600]
    if "checked_ids" in fields and fields["checked_ids"] is not None:
        updates["checked_ids"] = json.dumps([int(x) for x in fields["checked_ids"]])
    if "capsule_ids" in fields and fields["capsule_ids"] is not None:
        updates["capsule_ids"] = json.dumps(list(dict.fromkeys(int(x) for x in fields["capsule_ids"])))
    if "extras" in fields and fields["extras"] is not None:
        updates["extras"] = json.dumps([
            {"label": str(x.get("label", ""))[:120], "checked": bool(x.get("checked"))}
            for x in fields["extras"] if str(x.get("label", "")).strip()
        ])
    if updates:
        sets = ", ".join(f"{k}=?" for k in updates)
        with db.connect() as c:
            c.execute(f"UPDATE packing_lists SET {sets} WHERE id=?", (*updates.values(), trip_id))
    return get_packing_list(trip_id)


def delete_packing_list(trip_id: int) -> dict:
    get_packing_list(trip_id)
    with db.connect() as c:
        c.execute("DELETE FROM packing_lists WHERE id=?", (trip_id,))
    return {"ok": True, "deleted": trip_id}


def compact_trip(t: dict) -> dict:
    return {
        "id": t["id"], "name": t["name"], "destination": t["destination"],
        "start_date": t["start_date"], "end_date": t["end_date"], "days": t["days"],
        "luggage": t["luggage"], "occasions": t["occasions"], "weather": t["weather"],
        "capsule_count": len(t["capsule_items"]),
        "packed_count": len([i for i in t["checked_ids"] if i in t["capsule_ids"]]),
        "capsule_items": [{**catalog.card(i), "packed": i["id"] in t["checked_ids"],
                           "image": f"wardrobe://item/{i['id']}/crop"} for i in t["capsule_items"]],
        "extras": t["extras"],
        "daily_plan": [{"day": d["day"], "occasion": d["occasion"], "note": d["note"],
                        "items": [i["name"] or i["type"] for i in d.get("items", [])]} for d in t["daily_plan"]],
        "notes": t["notes"],
    }
