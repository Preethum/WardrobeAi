import asyncio

import pytest

from wardrobe import catalog, db, mcp_server, picks

WEATHER_COLD = {"date": "2026-12-01", "high_c": 6, "low_c": 1, "precip_pct": 70, "summary": "rain",
                "location": "Test", "text": "rain, 1°C–6°C, 70% chance of rain"}
WEATHER_WARM = {**WEATHER_COLD, "high_c": 28, "low_c": 19, "precip_pct": 0, "summary": "clear", "text": "clear"}


@pytest.fixture()
def closet(client):
    """Fresh set of active items covering all slots."""
    with db.connect() as c:
        c.execute("DELETE FROM items"); c.execute("DELETE FROM picks"); c.execute("DELETE FROM outfit_feedback")
    def mk(**f):
        r = client.patch  # noqa: F841
        with db.connect() as c:
            import json
            c.execute("INSERT INTO items(name,type,colors,formality,seasons,status,favorite) VALUES(?,?,?,?,?,'active',?)",
                      (f["name"], f["type"], json.dumps(f["colors"]), f["formality"], json.dumps(f["seasons"]), int(f.get("fav", 0))))
    mk(name="White tee", type="t-shirt", colors=["white"], formality=2, seasons=["spring", "summer", "fall"])
    mk(name="Oxford shirt", type="shirt", colors=["blue"], formality=3, seasons=["spring", "fall", "winter"])
    mk(name="Wool sweater", type="sweater", colors=["gray"], formality=3, seasons=["fall", "winter"])
    mk(name="Black jeans", type="jeans", colors=["black"], formality=2, seasons=["spring", "fall", "winter"])
    mk(name="Chinos", type="pants", colors=["khaki"], formality=3, seasons=["spring", "summer", "fall", "winter"])
    mk(name="Shorts", type="shorts", colors=["tan"], formality=1, seasons=["summer"])
    mk(name="Boots", type="boots", colors=["brown"], formality=3, seasons=["fall", "winter"])
    mk(name="Sneakers", type="sneakers", colors=["white"], formality=1, seasons=["spring", "summer", "fall"])
    mk(name="Rain jacket", type="jacket", colors=["navy"], formality=2, seasons=["spring", "fall", "winter"])
    mk(name="Brown belt", type="belt", colors=["brown"], formality=3, seasons=[])
    yield client
    with db.connect() as c:  # don't leak items into other tests
        c.execute("DELETE FROM items")


def all_valid(res, must=()):
    for o in res["outfits"]:
        types = [i["type"] for i in o["items"]]
        assert len(set(o["item_ids"])) == len(o["item_ids"])
        assert any(t in picks.ONEPIECE for t in types) or (any(t in picks.TOPS for t in types) and any(t in picks.BOTTOMS for t in types))
        slots = [picks.slot_of(t) for t in types]
        assert len(slots) == len(set(slots))
        for m in must:
            assert m in o["item_ids"]


def test_picks_cold_rain_llm_validated(closet, monkeypatch):
    monkeypatch.setattr(picks, "get_weather", lambda d=None: WEATHER_COLD)
    r = closet.post("/api/picks", json={"occasion": "casual weekend", "count": 3}).json()
    assert r["outfits"], r
    all_valid(r)
    for o in r["outfits"]:                       # cold -> outerwear required; warm-only items filtered out
        assert any(i["type"] in picks.LAYERS for i in o["items"])
        assert all(i["type"] != "shorts" and i["name"] != "White tee" for i in o["items"])
    assert any(o["source"] == "llm" for o in r["outfits"])
    assert any("invalid" in n.lower() or "Dropped" in n for n in r["notes"])   # bogus LLM outfit rejected
    assert r["weather"]["summary"] == "rain"


def test_constraints_and_must_include(closet, monkeypatch):
    monkeypatch.setattr(picks, "get_weather", lambda d=None: WEATHER_WARM)
    belt = next(i for i in catalog.list_items() if i["type"] == "belt")["id"]
    r = closet.post("/api/picks", json={"occasion": "work", "constraints": "no jeans, no sneakers",
                                        "must_include": [belt]}).json()
    assert r["outfits"]
    all_valid(r, must=[belt])
    for o in r["outfits"]:
        assert not {"jeans", "sneakers"} & {i["type"] for i in o["items"]}


def test_formal_occasion_filters_casual(closet, monkeypatch):
    monkeypatch.setattr(picks, "get_weather", lambda d=None: None)
    r = closet.post("/api/picks", json={"occasion": "wedding"})
    # nothing in the closet is formality >=4 -> clear, actionable error
    assert r.status_code == 422 and "Not enough" in r.json()["detail"]


def test_rules_fallback_when_llm_down(closet, monkeypatch):
    monkeypatch.setattr(picks, "get_weather", lambda d=None: WEATHER_WARM)
    closet.put("/api/settings", json={"llm_base_url": "http://127.0.0.1:1/v1"})
    r = closet.post("/api/picks", json={"occasion": "everyday"}).json()
    assert r["outfits"] and all(o["source"] == "rules" for o in r["outfits"])
    assert any("LLM unavailable" in n for n in r["notes"])
    all_valid(r)


def test_feedback_loop_excludes_rejected(closet, monkeypatch):
    monkeypatch.setattr(picks, "get_weather", lambda d=None: WEATHER_WARM)
    closet.put("/api/settings", json={"llm_base_url": "http://127.0.0.1:1/v1"})
    r = closet.post("/api/picks", json={"occasion": "everyday"}).json()
    first = r["outfits"][0]
    fb = closet.post(f"/api/picks/{r['id']}/feedback", json={"accepted": False, "outfit_index": 0}).json()
    assert fb["recorded"] == 1
    for _ in range(3):
        again = closet.post("/api/picks", json={"occasion": "everyday"}).json()
        assert all(sorted(o["item_ids"]) != sorted(first["item_ids"]) for o in again["outfits"])
    assert closet.post("/api/picks/9999/feedback", json={"accepted": True}).status_code == 404
    assert closet.post(f"/api/picks/{r['id']}/feedback", json={}).status_code == 422


def test_prefs_and_weather_endpoint(closet, monkeypatch):
    p = closet.put("/api/prefs", json={"weather_location": "Seattle", "units": "F", "style_notes": "earth tones"}).json()
    assert p == {"weather_location": "Seattle", "units": "F", "style_notes": "earth tones"}
    assert closet.put("/api/prefs", json={"units": "K"}).status_code == 422
    monkeypatch.setattr(picks, "get_weather", lambda d=None: WEATHER_WARM)
    assert closet.get("/api/weather").json()["summary"] == "clear"
    monkeypatch.setattr(picks, "get_weather", lambda d=None: None)
    assert closet.get("/api/weather").status_code == 404
    closet.put("/api/prefs", json={"weather_location": ""})


def test_validator_layering_rules(closet):
    pool = {i["id"]: i for i in catalog.list_items(status="active")}
    by = {i["name"]: i["id"] for i in pool.values()}
    ok = [by["White tee"], by["Wool sweater"], by["Black jeans"], by["Boots"]]
    assert picks.validate(ok, pool, None, []) is None                     # tee under sweater is fine
    assert picks.validate([by["White tee"], by["Oxford shirt"], by["Black jeans"]], pool, None, [])  # two bases: not ok
    assert picks.validate([by["White tee"], by["Black jeans"], by["Chinos"]], pool, None, [])        # two bottoms: not ok


def test_weather_text_and_season_logic():
    assert "°F" in picks._weather_text(20, 10, 10, "clear", "F") and "°C" in picks._weather_text(20, 10, 10, "clear", "C")
    assert picks._season_for(0) == {"winter"} and "summer" in picks._season_for(30)
    assert picks.parse_constraints("No jeans, avoid red")["exclude"] >= {"jean", "jeans", "red"}


def test_mcp_picks_tools(closet, monkeypatch):
    monkeypatch.setattr(picks, "get_weather", lambda d=None: WEATHER_WARM)
    def call(tool, **a):
        res = asyncio.run(mcp_server.mcp.call_tool(tool, a))
        import json
        if isinstance(res, tuple):
            return res[1]
        return json.loads(res[0].text) if isinstance(res, list) else res
    out = call("wardrobe_get_picks", occasion="everyday", constraints="no shorts", count=2)
    out = out.get("result", out)
    assert out["outfits"] and out["outfits"][0]["items"][0]["image"].startswith("wardrobe://item/")
    assert not any(i["type"] == "shorts" for o in out["outfits"] for i in o["items"])
    fb = call("wardrobe_pick_feedback", pick_id=out["id"], accepted=True)
    assert fb["ok"]
    assert "error" in call("wardrobe_pick_feedback", pick_id=424242, accepted=True)
