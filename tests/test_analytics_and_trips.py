import asyncio
import json
from datetime import date, timedelta

from wardrobe import db, mcp_server, trips


def mcp_call(tool: str, **args):
    res = asyncio.run(mcp_server.mcp.call_tool(tool, args))
    if isinstance(res, tuple):
        res = res[1]
    elif isinstance(res, list):
        res = json.loads(res[0].text)
    return res["result"] if isinstance(res, dict) and list(res) == ["result"] else res


def _seed_closet():
    with db.connect() as c:
        c.execute("DELETE FROM items")
        c.execute("DELETE FROM outfits_log")
        c.execute("DELETE FROM packing_lists")
        c.execute(
            "INSERT INTO items(name,type,colors,formality,seasons,price,retailer_name,status) VALUES"
            "('White Tee','t-shirt','[\"white\"]',2,'[\"spring\",\"summer\",\"fall\"]',25.0,'Uniqlo','active'),"
            "('Navy Oxford','shirt','[\"navy\"]',3,'[\"spring\",\"fall\",\"winter\"]',90.0,'J.Crew','active'),"
            "('Cashmere Coat','coat','[\"camel\"]',4,'[\"fall\",\"winter\"]',450.0,'J.Crew','active'),"
            "('Dark Chinos','pants','[\"charcoal\"]',3,'[\"spring\",\"fall\",\"winter\"]',80.0,'Bonobos','active'),"
            "('Leather Boots','boots','[\"brown\"]',3,'[\"fall\",\"winter\"]',220.0,'Thursday','active')"
        )


def test_cost_per_wear_and_neglected_analytics(client):
    _seed_closet()
    items = {i["name"]: i["id"] for i in client.get("/api/items").json()}
    today = date.today()
    recent = (today - timedelta(days=3)).isoformat()
    stale = (today - timedelta(days=95)).isoformat()

    # Log White Tee + Dark Chinos + Leather Boots 5 times recently, Navy Oxford once 95 days ago, Cashmere Coat 0 times
    for k in range(5):
        client.post("/api/outfits", json={
            "item_ids": [items["White Tee"], items["Dark Chinos"], items["Leather Boots"]],
            "worn_date": recent, "occasion": f"Casual {k}",
        })
    client.post("/api/outfits", json={
        "item_ids": [items["Navy Oxford"], items["Dark Chinos"], items["Leather Boots"]],
        "worn_date": stale, "occasion": "Old Office",
    })

    a = client.get("/api/analytics?neglected_days=60").json()
    k = a["kpis"]
    assert k["total_active"] == 5
    assert k["total_value"] == 865.0
    assert k["worn_items"] == 4 and k["unworn_items"] == 1
    assert k["utilization_pct"] == 80.0

    # White Tee ($25 / 5 wears = $5.00/wear) should top best_value!
    assert a["best_value"][0]["name"] == "White Tee" and a["best_value"][0]["cpw"] == 5.0
    # Dark Chinos & Leather Boots worn 6x top most_worn
    assert a["most_worn"][0]["wear_count"] == 6
    # Cashmere Coat ($450, 0 wears) should top highest_cpw AND neglected
    assert a["highest_cpw"][0]["name"] == "Cashmere Coat"
    neg_names = [i["name"] for i in a["neglected"]]
    assert neg_names == ["Cashmere Coat", "Navy Oxford"]  # 0 wears + 95d stale >= 60d!

    # Raising neglected_days to 120 drops Navy Oxford (95d) leaving only unworn Cashmere Coat
    a120 = client.get("/api/analytics?neglected_days=120").json()
    assert [i["name"] for i in a120["neglected"]] == ["Cashmere Coat"]

    # Brand breakdown tracks J.Crew = 2 items ($540)
    jcrew = next(b for b in a["by_brand"] if b["brand"] == "J.Crew")
    assert jcrew["count"] == 2 and jcrew["value"] == 540.0

    # MCP analytics tool
    m = mcp_call("wardrobe_analytics", neglected_days=60)
    assert m["kpis"]["total_value"] == 865.0
    assert m["best_value"][0]["cpw"] == 5.0

    with db.connect() as c:
        c.execute("DELETE FROM items"); c.execute("DELETE FROM outfits_log")


def test_travel_packing_list_llm_rules_and_mcp(client, monkeypatch):
    _seed_closet()
    fake_wx = {
        "destination": "Chicago, Illinois, US", "in_range": True, "lat": 41.8, "lon": -87.6,
        "high_c": 9.0, "low_c": 2.0, "avg_c": 5.5, "rainy_days": 2, "max_precip_pct": 80,
        "text": "Chicago, Illinois, US · 2°C–9°C, 2 rainy days",
    }
    monkeypatch.setattr(trips, "get_trip_weather", lambda dest, s, d: fake_wx)

    # 1. Generate 3-day trip via REST (LLM returns 2 days -> topped up to 3 days automatically)
    r = client.post("/api/trips", json={
        "destination": "Chicago",
        "start_date": "2026-12-05",
        "days": 3,
        "luggage": "carry-on",
        "occasions": "2 work days, 1 casual dinner",
        "constraints": "",
    })
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["days"] == 3 and len(t["daily_plan"]) == 3
    assert t["capsule_items"]
    # Rainy forecast automatically adds Compact umbrella to essentials
    assert any("umbrella" in e["label"].lower() for e in t["extras"])

    # 2. Check off a garment and an essential via PATCH
    first_item = t["capsule_ids"][0]
    new_extras = [{**e, "checked": True} if idx == 0 else e for idx, e in enumerate(t["extras"])]
    updated = client.patch(f"/api/trips/{t['id']}", json={"checked_ids": [first_item], "extras": new_extras}).json()
    assert updated["checked_ids"] == [first_item]
    assert updated["extras"][0]["checked"] is True

    # 3. Deterministic rules capsule fallback when LLM is down
    client.put("/api/settings", json={"llm_base_url": "http://127.0.0.1:1/v1"})
    r_rules = client.post("/api/trips", json={
        "destination": "Chicago", "start_date": "2026-12-10", "days": 4,
        "luggage": "carry-on", "occasions": "2 work days, 2 casual days",
    }).json()
    assert len(r_rules["daily_plan"]) == 4 and len(r_rules["capsule_items"]) >= 3

    # 4. MCP packing tools for Hermes (create, list, get, update, delete with confirm guard)
    m_created = mcp_call("wardrobe_create_packing_list", destination="Chicago", days=2, occasions="work, dinner")
    assert m_created["days"] == 2 and m_created["capsule_count"] >= 2
    assert len(mcp_call("wardrobe_list_packing_lists")) >= 3
    m_up = mcp_call("wardrobe_update_packing_list", id=m_created["id"], checked_ids=[m_created["capsule_items"][0]["id"]])
    assert m_up["packed_count"] == 1
    assert "confirm" in mcp_call("wardrobe_delete_packing_list", id=m_created["id"])["error"]
    assert mcp_call("wardrobe_delete_packing_list", id=m_created["id"], confirm=True)["ok"]

    with db.connect() as c:
        c.execute("DELETE FROM items"); c.execute("DELETE FROM packing_lists")
