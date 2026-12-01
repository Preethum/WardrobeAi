import asyncio
import base64
import json
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, Response

from wardrobe import db, mcp_server, picks, scraper


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


@pytest.fixture(scope="module")
def fake_retailer(shirt_bytes_mod):
    """Local HTTP server simulating a retailer product page + product image + a 403 blocked page."""
    app = FastAPI()
    port = _free_port()
    base = f"http://127.0.0.1:{port}"

    @app.get("/img/oxford.jpg")
    def img():
        return Response(content=shirt_bytes_mod, media_type="image/jpeg")

    @app.get("/products/oxford-shirt")
    def product():
        ld = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Broken-in Stretch Oxford Shirt | J.Crew",
            "brand": {"@type": "Brand", "name": "J.Crew"},
            "color": "White",
            "image": [f"{base}/img/oxford.jpg"],
            "description": "Our signature slim fit oxford cloth button-down. 98% organic cotton, 2% elastane. Machine wash.",
            "offers": {"@type": "Offer", "price": "89.50", "priceCurrency": "USD"},
        }
        html = (
            f"<html><head><title>Broken-in Stretch Oxford Shirt | J.Crew</title>"
            f'<meta property="og:site_name" content="J.Crew">'
            f'<script type="application/ld+json">{json.dumps(ld)}</script></head>'
            f"<body><h1>Broken-in Stretch Oxford Shirt</h1><p>Slim fit. 98% organic cotton, 2% elastane.</p></body></html>"
        )
        return Response(content=html, media_type="text/html")

    @app.get("/blocked")
    def blocked():
        return Response(content="Forbidden", status_code=403)

    # Simulate a Shopify storefront that returns 429 on HTML pages, while /products/<handle>.json succeeds
    @app.get("/collections/belts/products/groove-belt")
    def shopify_html_429():
        return Response(content="Too Many Requests", status_code=429)

    @app.get("/products/groove-belt.json")
    def shopify_json():
        return {
            "product": {
                "id": 123,
                "title": "Groove Belt Black / Black",
                "vendor": "Groove Life",
                "product_type": "Belts",
                "body_html": "<p>96% would recommend! Stretch nylon webbing belt.</p>",
                "tags": "Belts, webbing:Black, solid",
                "variants": [{"id": 1, "price": "64.95"}],
                "images": [{"id": 10, "src": f"{base}/img/oxford.jpg"}],
            }
        }

    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    yield base
    server.should_exit = True


@pytest.fixture(scope="module")
def shirt_bytes_mod():
    import io
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (800, 1000), (90, 120, 90))
    d = ImageDraw.Draw(img)
    d.rectangle([250, 300, 550, 800], fill=(250, 250, 250))
    b = io.BytesIO(); img.save(b, "JPEG"); return b.getvalue()


def mcp_call(tool: str, **args):
    res = asyncio.run(mcp_server.mcp.call_tool(tool, args))
    if isinstance(res, tuple):
        res = res[1]
    elif isinstance(res, list):
        res = json.loads(res[0].text)
    return res["result"] if isinstance(res, dict) and list(res) == ["result"] else res


def test_scraper_and_api_scrape(client, fake_retailer):
    url = f"{fake_retailer}/products/oxford-shirt"
    r = client.post("/api/scrape", json={"url": url})
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["name"] == "Broken-in Stretch Oxford Shirt"
    assert info["retailer_name"] == "J.Crew"
    assert info["price"] == 89.50
    assert "98% organic cotton" in info["material"]
    assert info["size_fit"] == "slim fit"
    assert info["image_urls"] == [f"{fake_retailer}/img/oxford.jpg"]

    # MCP scrape tool
    m = mcp_call("wardrobe_scrape_url", url=url)
    assert m["retailer_name"] == "J.Crew" and m["price"] == 89.50

    # Shopify /collections/.../products/<handle> route succeeds via .json even when HTML returns 429,
    # and ignores false-positive percentages like "96% would recommend"
    scraper.clear_cache()
    shop_url = f"{fake_retailer}/collections/belts/products/groove-belt"
    sr = client.post("/api/scrape", json={"url": shop_url})
    assert sr.status_code == 200, sr.text
    sinfo = sr.json()
    assert sinfo["name"] == "Groove Belt Black / Black"
    assert sinfo["retailer_name"] == "Groove Life"
    assert sinfo["price"] == 64.95
    assert sinfo["color"] == "Black"
    assert "96%" not in sinfo["material"] and "nylon webbing" in sinfo["material"]


def test_hermes_add_item_image_size_and_link(client, fake_retailer, shirt_bytes, fake_llm):
    with db.connect() as c:
        c.execute("DELETE FROM items")
    url = f"{fake_retailer}/products/oxford-shirt"
    data_uri = "data:image/jpeg;base64," + base64.b64encode(shirt_bytes).decode()

    # 1. Hermes passes image (base64) + size + retailer_url + auto_activate=True
    added = mcp_call(
        "wardrobe_add_item",
        photo_base64=data_uri,
        size="M",
        retailer_url=url,
        auto_activate=True,
    )
    assert added["status"] == "active"
    assert added["size"] == "M"
    assert added["retailer_name"] == "J.Crew"
    assert added["retailer_url"] == url
    assert added["price"] == 89.50
    assert "98% organic cotton" in added["material"]   # exact scraped fabric % beats generic visual guess
    assert added["size_fit"] == "slim fit"
    assert added["crop_file"]
    # Verify scraped context was fed into the vision LLM prompt
    prompt_txt = fake_llm["seen"][-1]["messages"][0]["content"][0]["text"]
    assert "Broken-in Stretch Oxford Shirt" in prompt_txt and "J.Crew" in prompt_txt

    # 2. Hermes passes ONLY retailer_url + size (no photo!) -> pulls image from listing automatically
    link_only = mcp_call("wardrobe_add_item", retailer_url=url, size="L", auto_activate=False)
    assert link_only["status"] == "draft"
    assert link_only["size"] == "L"
    assert link_only["retailer_name"] == "J.Crew"
    assert link_only["original_file"] and link_only["crop_file"]

    # 3. Blocked retailer URL (403) + Hermes supplies photo_base64 + listing_text fallback
    fallback = mcp_call(
        "wardrobe_add_item",
        photo_base64=data_uri,
        size="XL",
        retailer_url=f"{fake_retailer}/blocked",
        listing_text="Uniqlo Supima Cotton Crew Neck T-Shirt, $24.90, 100% Supima cotton, regular fit",
    )
    assert fallback["size"] == "XL"
    assert "Supima Cotton" in fake_llm["seen"][-1]["messages"][0]["content"][0]["text"]

    # Sold status requires confirm=True via MCP
    assert "confirm" in mcp_call("wardrobe_update_item", id=added["id"], status="sold")["error"]
    assert mcp_call("wardrobe_update_item", id=added["id"], status="sold", confirm=True)["status"] == "sold"

    with db.connect() as c:
        c.execute("DELETE FROM items")


def test_past_outfits_and_builder_end_to_end(client, monkeypatch):
    monkeypatch.setattr(picks, "get_weather", lambda d=None: {"date": "2026-11-30", "high_c": 14, "low_c": 8,
                                                              "precip_pct": 10, "summary": "clear", "location": "Test",
                                                              "text": "clear, 8°C–14°C, 10% chance of rain"})
    with db.connect() as c:
        c.execute("DELETE FROM items"); c.execute("DELETE FROM outfits_log")
        c.execute("DELETE FROM picks"); c.execute("DELETE FROM outfit_feedback")
        c.execute("INSERT INTO items(name,type,colors,formality,seasons,status) VALUES"
                  "('White Oxford','shirt','[\"white\"]',3,'[\"spring\",\"fall\"]','active'),"
                  "('Navy Chinos','pants','[\"navy\"]',3,'[\"spring\",\"fall\"]','active'),"
                  "('Brown Loafers','shoes','[\"brown\"]',3,'[\"spring\",\"fall\"]','active')")
    items = client.get("/api/items").json()
    ids = [i["id"] for i in items]

    # 1. Build & log an outfit via REST (Outfit Builder)
    built = client.post("/api/outfits", json={
        "item_ids": ids, "worn_date": "2026-11-29", "occasion": "Office", "notes": "Great fit"
    })
    assert built.status_code == 200, built.text
    ob = built.json()
    assert ob["occasion"] == "Office" and "Office" in ob["name"]
    assert len(ob["items"]) == 3 and ob["weather"]["summary"] == "clear"

    # Item metadata stays pure (no wear_count tracking)
    refreshed = client.get(f"/api/items/{ids[0]}").json()
    assert "wear_count" not in refreshed and "last_worn" not in refreshed

    # 2. Edit & query past outfits
    patched = client.patch(f"/api/outfits/{ob['id']}", json={"name": "Friday Office Look"}).json()
    assert patched["name"] == "Friday Office Look"
    assert len(client.get("/api/outfits?q=Friday").json()) == 1
    assert len(client.get(f"/api/outfits?item_id={ids[0]}").json()) == 1

    # 3. Accepting an AI/rules pick automatically logs to Past Outfits (and doesn't duplicate)
    pk = client.post("/api/picks", json={"occasion": "work", "date": "2026-11-30", "count": 1}).json()
    fb = client.post(f"/api/picks/{pk['id']}/feedback", json={"accepted": True, "outfit_index": 0}).json()
    assert fb["logged_outfit_ids"]
    client.post(f"/api/picks/{pk['id']}/feedback", json={"accepted": True, "outfit_index": 0})  # repeat click
    all_logged = client.get("/api/outfits").json()
    assert len(all_logged) == 2

    # 4. MCP outfit tools (log, list, delete with confirm guard)
    m_log = mcp_call("wardrobe_log_outfit", item_ids=ids[:2], worn_date="2026-11-28", occasion="Casual", name="WFH")
    assert m_log["name"] == "WFH" and m_log["source"] == "agent"
    assert len(mcp_call("wardrobe_list_outfits", q="WFH")) == 1
    assert "confirm" in mcp_call("wardrobe_delete_outfit", id=m_log["id"])["error"]
    assert mcp_call("wardrobe_delete_outfit", id=m_log["id"], confirm=True)["ok"]

    # Delete via REST
    assert client.delete(f"/api/outfits/{ob['id']}").json()["ok"]

    with db.connect() as c:
        c.execute("DELETE FROM items"); c.execute("DELETE FROM outfits_log")
        c.execute("DELETE FROM picks"); c.execute("DELETE FROM outfit_feedback")
