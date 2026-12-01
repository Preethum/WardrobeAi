"""Closet insights: inventory composition, spend/value, seasonal & formality balance,
brand/category/color breakdowns, and wardrobe coverage gaps (no wear tracking)."""
from collections import defaultdict

from . import catalog, db

FORMALITY_LABELS = {
    1: "1 · Casual / Athletic",
    2: "2 · Relaxed",
    3: "3 · Smart Casual",
    4: "4 · Business / Dressy",
    5: "5 · Formal",
}
SEASONS_ORDER = ("spring", "summer", "fall", "winter")


def compute_analytics() -> dict:
    items = catalog.list_items(status="active", limit=1000)

    with db.connect() as c:
        saved_outfits = c.execute("SELECT COUNT(*) FROM outfits_log").fetchone()[0]

    priced = [i for i in items if i["price"] is not None and i["price"] > 0]
    favorites_list = [i for i in items if i["favorite"]]

    total_value = round(sum(float(i["price"]) for i in priced), 2)
    avg_price = round(total_value / len(priced), 2) if priced else None
    top_priced = sorted(priced, key=lambda i: -float(i["price"]))[:8]

    # Category breakdown
    by_type_map = defaultdict(lambda: {"type": "", "count": 0, "value": 0.0})
    for i in items:
        b = by_type_map[i["type"]]
        b["type"] = i["type"]
        b["count"] += 1
        if i["price"]:
            b["value"] = round(b["value"] + float(i["price"]), 2)
    by_type = sorted(by_type_map.values(), key=lambda x: (-x["count"], -x["value"]))

    # Brand breakdown
    by_brand_map = defaultdict(lambda: {"brand": "", "count": 0, "value": 0.0})
    for i in items:
        br = (i.get("retailer_name") or "").strip() or "Unbranded"
        b = by_brand_map[br]
        b["brand"] = br
        b["count"] += 1
        if i["price"]:
            b["value"] = round(b["value"] + float(i["price"]), 2)
    by_brand = sorted(by_brand_map.values(), key=lambda x: (-x["count"], -x["value"]))[:12]

    # Color breakdown
    by_color_map = defaultdict(int)
    for i in items:
        for col in (i["colors"] or [])[:2]:
            by_color_map[col] += 1
    by_color = [{"color": k, "count": v} for k, v in sorted(by_color_map.items(), key=lambda kv: -kv[1])[:12]]

    # Season coverage
    season_counts = {s: 0 for s in SEASONS_ORDER}
    for i in items:
        for s in (i["seasons"] or []):
            if s in season_counts:
                season_counts[s] += 1
    by_season = [{"season": s, "count": season_counts[s]} for s in SEASONS_ORDER]

    # Formality spectrum (1..5)
    form_counts = {f: 0 for f in range(1, 6)}
    for i in items:
        if i["formality"] in form_counts:
            form_counts[i["formality"]] += 1
    by_formality = [{"formality": f, "label": FORMALITY_LABELS[f], "count": form_counts[f]} for f in range(1, 6)]

    return {
        "kpis": {
            "total_active": len(items),
            "favorites": len(favorites_list),
            "priced_items": len(priced),
            "total_value": total_value,
            "avg_price": avg_price,
            "saved_outfits": saved_outfits,
        },
        "top_priced": top_priced,
        "favorites_list": favorites_list[:8],
        "by_type": by_type,
        "by_brand": by_brand,
        "by_color": by_color,
        "by_season": by_season,
        "by_formality": by_formality,
        "gaps": catalog.closet_summary()["gaps"],
    }


def compact_item_stat(i: dict) -> dict:
    return {
        "id": i["id"], "name": i["name"], "type": i["type"], "colors": i["colors"],
        "retailer_name": i.get("retailer_name", ""), "price": i["price"],
        "formality": i["formality"], "seasons": i["seasons"], "favorite": i["favorite"],
    }


def compact_analytics(a: dict) -> dict:
    """Compact JSON shape for MCP agents."""
    return {
        "kpis": a["kpis"],
        "gaps": a["gaps"],
        "by_season": a["by_season"],
        "by_formality": a["by_formality"],
        "by_type": a["by_type"],
        "by_brand": a["by_brand"][:8],
        "by_color": a["by_color"],
        "top_priced": [compact_item_stat(i) for i in a["top_priced"][:5]],
    }
