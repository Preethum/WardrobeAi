"""Closet analytics: Cost-Per-Wear (CPW), neglected items, utilization, and brand/category/color breakdowns."""
from collections import defaultdict
from datetime import date as _date

from . import catalog, db


def _days_since(iso_day: str, today: _date) -> int | None:
    if not iso_day:
        return None
    try:
        return max(0, (today - _date.fromisoformat(iso_day[:10])).days)
    except ValueError:
        return None


def enrich_cpw(item: dict, today: _date | None = None) -> dict:
    today = today or _date.today()
    price = item.get("price")
    wears = item.get("wear_count") or 0
    cpw = round(float(price) / wears, 2) if (price is not None and price > 0 and wears > 0) else None
    d_since = _days_since(item.get("last_worn") or "", today)
    d_owned = _days_since((item.get("purchased_on") or item.get("created_at") or "")[:10], today)
    return {
        **item,
        "cpw": cpw,
        "days_since_worn": d_since,
        "days_owned": d_owned,
    }


def compute_analytics(neglected_days: int = 60) -> dict:
    neglected_days = max(1, min(int(neglected_days), 3650))
    today = _date.today()
    raw_items = catalog.list_items(status="active", limit=1000)
    items = [enrich_cpw(i, today) for i in raw_items]

    with db.connect() as c:
        outfits_logged = c.execute("SELECT COUNT(*) FROM outfits_log").fetchone()[0]

    priced = [i for i in items if i["price"] is not None and i["price"] > 0]
    worn = [i for i in items if i["wear_count"] > 0]
    priced_worn = [i for i in priced if i["cpw"] is not None]

    total_value = round(sum(float(i["price"]) for i in priced), 2)
    total_wears = sum(i["wear_count"] for i in items)
    priced_wears = sum(i["wear_count"] for i in priced_worn)
    priced_worn_spend = sum(float(i["price"]) for i in priced_worn)
    avg_cpw = round(priced_worn_spend / priced_wears, 2) if priced_wears > 0 else None
    utilization_pct = round(len(worn) / len(items) * 100, 1) if items else 0.0

    # Leaderboards
    best_value = sorted(priced_worn, key=lambda i: (i["cpw"], -i["wear_count"]))[:8]
    most_worn = sorted(worn, key=lambda i: (-i["wear_count"], i["cpw"] if i["cpw"] is not None else 999999))[:8]
    # Underused splurges: priced items sorted by effective cost per wear (unworn uses full price as effective CPW)
    highest_cpw = sorted(
        priced,
        key=lambda i: (-(i["cpw"] if i["cpw"] is not None else float(i["price"]) * 1.5), i["wear_count"]),
    )[:8]

    # Neglected items: never worn OR last worn >= neglected_days ago
    neglected = [
        i for i in items
        if i["wear_count"] == 0 or (i["days_since_worn"] is not None and i["days_since_worn"] >= neglected_days)
    ]
    # Sort neglected: unworn expensive/oldest first, then longest since worn
    neglected.sort(key=lambda i: (
        0 if i["wear_count"] == 0 else 1,
        -(i["days_since_worn"] or 99999),
        -(float(i["price"]) if i["price"] else 0),
    ))

    # Category breakdown
    by_type_map = defaultdict(lambda: {"type": "", "count": 0, "wears": 0, "value": 0.0})
    for i in items:
        b = by_type_map[i["type"]]
        b["type"] = i["type"]
        b["count"] += 1
        b["wears"] += i["wear_count"]
        if i["price"]:
            b["value"] = round(b["value"] + float(i["price"]), 2)
    by_type = sorted(by_type_map.values(), key=lambda x: (-x["count"], -x["wears"]))

    # Brand breakdown
    by_brand_map = defaultdict(lambda: {"brand": "", "count": 0, "wears": 0, "value": 0.0})
    for i in items:
        br = (i.get("retailer_name") or "").strip() or "Unbranded"
        b = by_brand_map[br]
        b["brand"] = br
        b["count"] += 1
        b["wears"] += i["wear_count"]
        if i["price"]:
            b["value"] = round(b["value"] + float(i["price"]), 2)
    by_brand = sorted(by_brand_map.values(), key=lambda x: (-x["count"], -x["value"]))[:12]

    # Color breakdown
    by_color_map = defaultdict(int)
    for i in items:
        for col in (i["colors"] or [])[:2]:
            by_color_map[col] += 1
    by_color = [{"color": k, "count": v} for k, v in sorted(by_color_map.items(), key=lambda kv: -kv[1])[:12]]

    return {
        "kpis": {
            "total_active": len(items),
            "priced_items": len(priced),
            "total_value": total_value,
            "outfits_logged": outfits_logged,
            "total_item_wears": total_wears,
            "worn_items": len(worn),
            "unworn_items": len(items) - len(worn),
            "utilization_pct": utilization_pct,
            "avg_cpw": avg_cpw,
            "neglected_days": neglected_days,
            "neglected_count": len(neglected),
        },
        "best_value": best_value,
        "most_worn": most_worn,
        "highest_cpw": highest_cpw,
        "neglected": neglected,
        "by_type": by_type,
        "by_brand": by_brand,
        "by_color": by_color,
        "gaps": catalog.closet_summary()["gaps"],
    }


def compact_item_stat(i: dict) -> dict:
    return {
        "id": i["id"], "name": i["name"], "type": i["type"], "colors": i["colors"],
        "retailer_name": i.get("retailer_name", ""), "price": i["price"],
        "wear_count": i["wear_count"], "cpw": i["cpw"],
        "last_worn": i["last_worn"], "days_since_worn": i["days_since_worn"],
    }


def compact_analytics(a: dict) -> dict:
    """Compact JSON shape for MCP agents."""
    return {
        "kpis": a["kpis"],
        "best_value": [compact_item_stat(i) for i in a["best_value"][:5]],
        "most_worn": [compact_item_stat(i) for i in a["most_worn"][:5]],
        "highest_cpw": [compact_item_stat(i) for i in a["highest_cpw"][:5]],
        "neglected": [compact_item_stat(i) for i in a["neglected"][:15]],
        "by_type": a["by_type"],
        "by_brand": a["by_brand"][:8],
        "gaps": a["gaps"],
    }
