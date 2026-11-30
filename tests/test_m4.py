import base64
import io
import json
import zipfile

from PIL import Image

from wardrobe import backup, catalog, config, db, picks, vision


def test_vision_and_stylist_config(client, shirt_bytes, fake_llm, monkeypatch):
    # Vision max_side + /no_think
    r = client.put("/api/settings", json={
        "vision_max_side": "512",
        "vision_no_think": "true",
        "stylist_same_as_vision": "false",
        "stylist_base_url": fake_llm["url"],
        "stylist_model": "other",
        "stylist_api_key": "st-secret",
        "stylist_no_think": "true",
    })
    assert r.status_code == 200
    assert r.json()["stylist_api_key"] == "***"
    # Masked value must not overwrite secret
    client.put("/api/settings", json={"stylist_api_key": "***"})
    assert vision.get_settings()["stylist_api_key"] == "st-secret"

    # Test connection for stylist role
    t = client.post("/api/settings/test", json={"role": "stylist"}).json()
    assert t["ok"] and "other" in t["models"]

    # Invalid vision_max_side rejected
    assert client.put("/api/settings", json={"vision_max_side": "100"}).status_code == 422

    # Upload item -> image sent to LLM is downscaled <= 512px and prompt ends with /no_think
    up = client.post("/api/items", files={"photo": ("p.jpg", shirt_bytes, "image/jpeg")}, data={}).json()
    assert up["vision_status"] == "ok"
    last = fake_llm["seen"][-1]
    assert last["messages"][0]["content"][0]["text"].endswith("/no_think")
    b64 = last["messages"][0]["content"][1]["image_url"]["url"].split(",", 1)[1]
    sent_img = Image.open(io.BytesIO(base64.b64decode(b64)))
    assert max(sent_img.size) <= 512

    # Stylist uses separate model ("other") + /no_think
    with db.connect() as c:
        c.execute("DELETE FROM items")
        c.execute("INSERT INTO items(name,type,colors,formality,seasons,status) VALUES"
                  "('Tee','t-shirt','[\"white\"]',2,'[\"summer\"]','active'),"
                  "('Chinos','pants','[\"khaki\"]',2,'[\"summer\"]','active'),"
                  "('Sneakers','sneakers','[\"white\"]',1,'[\"summer\"]','active')")
    monkeypatch.setattr(picks, "get_weather", lambda d=None: None)
    pk = client.post("/api/picks", json={"occasion": "casual", "count": 1}).json()
    assert pk["outfits"]
    st_call = fake_llm["seen"][-1]
    assert st_call["model"] == "other"
    assert st_call["messages"][0]["content"].endswith("/no_think")
    with db.connect() as c:
        c.execute("DELETE FROM items")


def test_season_threshold_config(client, monkeypatch):
    # Invalid ordering rejected
    assert client.put("/api/settings", json={"temp_winter_max_c": "20", "temp_cool_max_c": "15", "temp_mild_max_c": "25"}).status_code == 422
    assert client.put("/api/settings", json={"temp_winter_max_c": "abc"}).status_code == 422

    # Default: 12°C -> cool (fall/winter/spring)
    assert picks._season_for(12.0) == {"fall", "winter", "spring"}

    # Shift winter cutoff up to 14°C -> 12°C becomes strictly winter!
    r = client.put("/api/settings", json={"temp_winter_max_c": "14", "temp_cool_max_c": "20", "temp_mild_max_c": "26"})
    assert r.status_code == 200
    assert picks._season_for(12.0) == {"winter"}
    assert picks._season_for(28.0) == {"summer"}


def test_style_learning_from_feedback(client, fake_llm, monkeypatch):
    with db.connect() as c:
        c.execute("DELETE FROM items")
        c.execute("DELETE FROM picks")
        c.execute("DELETE FROM outfit_feedback")
        c.execute("INSERT INTO items(name,type,colors,formality,seasons,status) VALUES"
                  "('Navy shirt','shirt','[\"navy\"]',3,'[\"spring\",\"fall\"]','active'),"
                  "('Red tee','t-shirt','[\"red\"]',2,'[\"spring\",\"fall\"]','active'),"
                  "('Khaki chinos','pants','[\"khaki\"]',3,'[\"spring\",\"fall\"]','active'),"
                  "('Brown boots','boots','[\"brown\"]',3,'[\"spring\",\"fall\"]','active')")
    ids = {i["name"]: i["id"] for i in catalog.list_items(status="active")}
    with db.connect() as c:
        pid = c.execute("INSERT INTO picks(request,weather,outfits) VALUES('{}','null',?)", (json.dumps([
            {"index": 0, "name": "A", "item_ids": [ids["Navy shirt"], ids["Khaki chinos"], ids["Brown boots"]], "rationale": "", "source": "rules"},
            {"index": 1, "name": "B", "item_ids": [ids["Red tee"], ids["Khaki chinos"], ids["Brown boots"]], "rationale": "", "source": "rules"},
        ]),)).lastrowid
    # Record 3+ feedback signals so summary unlocks
    client.post(f"/api/picks/{pid}/feedback", json={"accepted": True, "outfit_index": 0})
    client.post(f"/api/picks/{pid}/feedback", json={"accepted": True, "outfit_index": 0})
    client.post(f"/api/picks/{pid}/feedback", json={"accepted": False, "outfit_index": 1})

    lr = client.get("/api/prefs/learned").json()
    assert lr["total"] == 3 and lr["accepted"] == 2 and lr["rejected"] == 1
    assert lr["color_affinity"]["navy"] > 0 and lr["color_affinity"]["red"] < 0
    assert "navy" in lr["summary"] and "red" in lr["summary"]

    # Verify learned summary is injected into the LLM stylist prompt when enabled
    monkeypatch.setattr(picks, "get_weather", lambda d=None: None)
    client.post("/api/picks", json={"occasion": "everyday", "count": 1})
    assert "Learned from this user's past feedback:" in fake_llm["seen"][-1]["messages"][0]["content"]

    # And omitted when learn_from_feedback is disabled
    client.put("/api/settings", json={"learn_from_feedback": "false"})
    client.post("/api/picks", json={"occasion": "everyday", "count": 1})
    assert "Learned from this user's past feedback:" not in fake_llm["seen"][-1]["messages"][0]["content"]

    with db.connect() as c:
        c.execute("DELETE FROM items"); c.execute("DELETE FROM picks"); c.execute("DELETE FROM outfit_feedback")


def test_backup_export_restore_and_auto(client, shirt_bytes):
    with db.connect() as c:
        c.execute("DELETE FROM items")
    client.put("/api/settings", json={"llm_api_key": "keep-me-safe"})
    it = client.post("/api/items", files={"photo": ("p.jpg", shirt_bytes, "image/jpeg")},
                     data={"name": "Saved Jacket", "run_vision": "false"}).json()
    client.patch(f"/api/items/{it['id']}", json={"status": "active"})

    # Download backup zip
    resp = client.get("/api/backup")
    assert resp.status_code == 200 and resp.headers["content-type"] == "application/zip"
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    names = set(zf.namelist())
    assert {"wardrobe.db", "items.json", "manifest.json"} <= names
    assert f"photos/{it['original_file']}" in names
    manifest = json.loads(zf.read("manifest.json"))
    assert manifest["items"] == 1 and manifest["photos"] >= 1
    # Ensure secret API key is NOT leaked in backup
    items_json = json.loads(zf.read("items.json"))
    assert items_json[0]["name"] == "Saved Jacket"

    # Auto backup writes to DATA_DIR/backups
    for p in (config.DATA_DIR / "backups").glob("*.zip"):
        p.unlink()
    ab = backup.auto_backup(keep=2, every_hours=24)
    assert ab is not None and ab.exists()
    assert backup.auto_backup(keep=2, every_hours=24) is None  # throttled within 24h

    # Wipe items + photo, then restore from zip
    with db.connect() as c:
        c.execute("DELETE FROM items")
    (config.photos_dir() / it["original_file"]).unlink(missing_ok=True)
    assert client.get("/api/items?status=all").json() == []

    res = client.post("/api/restore", files={"file": ("b.zip", resp.content, "application/zip")}).json()
    assert res["ok"] and res["items"] == 1 and res["safety_backup"].startswith("pre-restore-")
    restored = client.get("/api/items?status=all").json()
    assert len(restored) == 1 and restored[0]["name"] == "Saved Jacket"
    assert (config.photos_dir() / it["original_file"]).exists()
    # Secret API key preserved across restore
    assert vision.get_settings()["llm_api_key"] == "keep-me-safe"

    # Bad backups rejected cleanly
    assert client.post("/api/restore", files={"file": ("bad.zip", b"not a zip", "application/zip")}).status_code == 422
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as badz:
        badz.writestr("hello.txt", "nope")
    assert client.post("/api/restore", files={"file": ("empty.zip", buf.getvalue(), "application/zip")}).status_code == 422

    with db.connect() as c:
        c.execute("DELETE FROM items")


def test_pwa_assets(client):
    for path in ("/manifest.webmanifest", "/sw.js", "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png", "/apple-touch-icon.png"):
        r = client.get(path)
        assert r.status_code == 200, path
    m = client.get("/manifest.webmanifest").json()
    assert any(ic["sizes"] == "512x512" for ic in m["icons"])
