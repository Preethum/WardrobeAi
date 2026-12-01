import asyncio
import io

from PIL import Image

from wardrobe import catalog, mcp_server


def upload(client, data, **form):
    return client.post("/api/items", files={"photo": ("p.jpg", data, "image/jpeg")}, data=form)


def test_health_and_ui(client):
    assert client.get("/healthz").json() == {"ok": True}
    assert "Wardrobe" in client.get("/").text
    assert client.get("/manifest.webmanifest").status_code == 200


def test_settings_roundtrip_and_connection(client, fake_llm):
    s = client.get("/api/settings").json()
    assert s["llm_base_url"] == fake_llm["url"]
    r = client.post("/api/settings/test", json={}).json()
    assert r["ok"] and "fake-vl" in r["models"]
    bad = client.post("/api/settings/test", json={"llm_base_url": "http://127.0.0.1:1/v1"}).json()
    assert not bad["ok"]
    client.put("/api/settings", json={"llm_base_url": fake_llm["url"], "llm_api_key": "secret"})
    assert client.get("/api/settings").json()["llm_api_key"] == "***"
    client.put("/api/settings", json={"llm_api_key": "***"})  # masked value must not overwrite
    from wardrobe import vision
    assert vision.get_settings()["llm_api_key"] == "secret"
    client.put("/api/settings", json={"llm_api_key": ""})


def test_full_pipeline_crop_and_attributes(client, shirt_bytes, fake_llm):
    r = upload(client, shirt_bytes, size="M", retailer_url="", notes="gift")
    assert r.status_code == 200, r.text
    it = r.json()
    assert it["status"] == "draft"
    assert it["vision_status"] == "ok", it["vision_error"]
    assert it["type"] == "shirt" and it["colors"] == ["white"] and it["formality"] == 3
    assert it["size"] == "M" and it["notes"] == "gift"        # user metadata kept
    assert it["crop_file"] and it["crop_file"] != it["original_file"]
    # images are served and crop is a neutral square, garment trimmed
    crop = client.get(f"/photos/{it['crop_file']}")
    img = Image.open(io.BytesIO(crop.content))
    assert img.width == img.height
    # the garment (white) should be centred and the corners neutral, not the green floor
    assert img.getpixel((2, 2))[1] > 200
    assert fake_llm["seen"][-1]["response_format"]["type"] == "json_schema"


def test_lifecycle_filters_archive(client, shirt_bytes):
    it = upload(client, shirt_bytes, run_vision="false", name="Plain tee").json()
    assert it["vision_status"] == "none" and it["crop_file"] == ""
    p = client.patch(f"/api/items/{it['id']}", json={"status": "active", "favorite": True, "type": "t-shirt",
                                                     "colors": "blue, navy", "seasons": ["summer"], "price": "19.5"}).json()
    assert p["favorite"] and p["colors"] == ["blue", "navy"] and p["price"] == 19.5
    assert [i["id"] for i in client.get("/api/items?type=t-shirt&color=navy&season=summer&favorite=true").json()] == [it["id"]]
    assert client.get("/api/items?q=Plain").json()
    assert client.patch(f"/api/items/{it['id']}", json={"formality": 9}).status_code == 422
    assert client.delete(f"/api/items/{it['id']}").json()["status"] == "archived"
    assert it["id"] not in [i["id"] for i in client.get("/api/items").json()]
    assert it["id"] in [i["id"] for i in client.get("/api/items?status=archived").json()]
    assert client.get("/api/items/99999").status_code == 404


def test_llm_down_degrades_gracefully(client, shirt_bytes):
    client.put("/api/settings", json={"llm_base_url": "http://127.0.0.1:1/v1"})
    it = upload(client, shirt_bytes, name="Manual").json()
    assert it["vision_status"] == "partial" and "attributes" in it["vision_error"]
    assert it["name"] == "Manual" and it["crop_file"]


def test_recrop_and_bad_image(client, shirt_bytes, fake_llm):
    client.put("/api/settings", json={"llm_base_url": fake_llm["url"]})
    it = upload(client, shirt_bytes, run_vision="false").json()
    r = client.post(f"/api/items/{it['id']}/recrop").json()
    assert r["crop_file"] and r["type"] == "shirt"
    assert upload(client, b"not an image").status_code == 422


def test_summary_gaps(client, shirt_bytes):
    s = client.get("/api/summary").json()
    assert "no winter outerwear" in s["gaps"] and s["total_active"] >= 0


# ---------- MCP ----------
def call(tool, **args):
    res = asyncio.run(mcp_server.mcp.call_tool(tool, args))
    if isinstance(res, tuple):
        res = res[1]
    elif isinstance(res, list):
        import json
        res = json.loads(res[0].text)
    return res["result"] if isinstance(res, dict) and list(res) == ["result"] else res


def test_mcp_tools(client, shirt_bytes, tmp_path, fake_llm):
    client.put("/api/settings", json={"llm_base_url": fake_llm["url"]})
    f = tmp_path / "shirt.jpg"; f.write_bytes(shirt_bytes)
    added = call("wardrobe_add_item", photo_path=str(f), size="L")
    assert added["status"] == "active" and added["type"] == "shirt" and added["size"] == "L"
    iid = added["id"]
    assert call("wardrobe_get_item", id=iid)["id"] == iid
    assert "error" in call("wardrobe_get_item", id=424242)
    assert "confirm" in call("wardrobe_update_item", id=iid, status="archived")["error"]
    assert call("wardrobe_update_item", id=iid, status="active", favorite=True)["favorite"]
    cards = call("wardrobe_list_items", type="shirt")
    assert cards
    assert call("wardrobe_update_item", id=iid, status="archived", confirm=True)["status"] == "archived"
    assert "gaps" in call("wardrobe_closet_summary")
    assert "error" in call("wardrobe_add_item")  # no photo
    res = asyncio.run(mcp_server.mcp.read_resource(f"wardrobe://item/{iid}/crop"))
    assert list(res)[0].content


def test_mcp_http_auth_and_protocol(client, shirt_bytes):
    assert client.post("/mcp/", json={}).status_code == 401
    assert client.post("/mcp/", json={}, headers={"Authorization": "Bearer wrong"}).status_code == 401
    h = {"Authorization": "Bearer test-token", "Accept": "application/json, text/event-stream",
         "Content-Type": "application/json"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    r = client.post("/mcp/", json=init, headers=h)
    assert r.status_code == 200 and "wardrobe" in r.text

