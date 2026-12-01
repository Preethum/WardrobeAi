import io
import os
import socket
import tempfile
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, Request
from PIL import Image, ImageDraw

os.environ["WARDROBE_DATA"] = tempfile.mkdtemp(prefix="wardrobe-test-")
os.environ["MCP_TOKEN"] = "test-token"

from wardrobe import vision  # noqa: E402


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


@pytest.fixture(scope="session")
def fake_llm():
    """Tiny OpenAI-compatible server standing in for LM Studio."""
    app = FastAPI()
    seen = []

    @app.get("/v1/models")
    def models():
        return {"data": [{"id": "fake-vl"}, {"id": "other"}]}

    @app.post("/v1/chat/completions")
    async def chat(req: Request):
        body = await req.json()
        seen.append(body)
        schema_name = body.get("response_format", {}).get("json_schema", {}).get("name")
        if schema_name == "outfits":
            import json as _j
            prompt = body["messages"][0]["content"]
            cards = _j.loads(prompt.split("CANDIDATES_JSON=")[1].splitlines()[0])
            by = lambda *t: [c["id"] for c in cards if c["type"] in t]  # noqa: E731
            good = by("t-shirt", "shirt", "sweater", "hoodie")[:1] + by("pants", "jeans", "shorts", "skirt")[:1] + by("shoes", "sneakers", "boots")[:1] + by("jacket", "blazer", "coat")[:1]
            outfits = [{"name": "LLM look", "item_ids": good, "rationale": "Fake stylist says so."},
                       {"name": "Bogus", "item_ids": [999999, good[0]], "rationale": "invalid on purpose"}]
            return {"choices": [{"message": {"content": _j.dumps({"outfits": outfits})}}]}
        if schema_name == "capsule":
            import json as _j
            prompt = body["messages"][0]["content"]
            cards = _j.loads(prompt.split("CANDIDATES_JSON=")[1].splitlines()[0])
            tops = [c["id"] for c in cards if c["type"] in ("t-shirt", "shirt", "sweater", "hoodie")]
            bots = [c["id"] for c in cards if c["type"] in ("pants", "jeans", "shorts", "skirt")]
            shoes = [c["id"] for c in cards if c["type"] in ("shoes", "sneakers", "boots")]
            layers = [c["id"] for c in cards if c["type"] in ("jacket", "blazer", "coat")]
            d1 = tops[:1] + bots[:1] + shoes[:1] + layers[:1]
            d2 = (tops[1:2] or tops[:1]) + bots[:1] + shoes[:1] + layers[:1]
            cap = list(dict.fromkeys(d1 + d2))
            plan = [{"day": 1, "occasion": "Work", "item_ids": d1, "note": "Day 1 capsule look."},
                    {"day": 2, "occasion": "Dinner", "item_ids": d2, "note": "Day 2 capsule look."}]
            return {"choices": [{"message": {"content": _j.dumps({"capsule_ids": cap, "daily_plan": plan, "tips": "Pack light!"})}}]}
        url = body["messages"][0]["content"][1]["image_url"]["url"]
        assert url.startswith("data:image/jpeg;base64,")
        content = ('{"name":"White long-sleeve cotton shirt","type":"shirt","colors":["white"],"pattern":"solid",'
                   '"material":"cotton","formality":3,"seasons":["spring","fall"]}')
        return {"choices": [{"message": {"content": content}}]}

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}/v1", "seen": seen}
    server.should_exit = True


@pytest.fixture()
def shirt_bytes():
    img = Image.new("RGB", (800, 1000), (90, 120, 90))  # green "floor"
    d = ImageDraw.Draw(img)
    d.rectangle([250, 300, 550, 800], fill=(250, 250, 250))   # body
    d.rectangle([120, 300, 250, 420], fill=(250, 250, 250))   # sleeves
    d.rectangle([550, 300, 680, 420], fill=(250, 250, 250))
    b = io.BytesIO(); img.save(b, "JPEG"); return b.getvalue()


@pytest.fixture(scope="session")
def _client():
    from fastapi.testclient import TestClient
    from wardrobe.app import app
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def client(_client, fake_llm):
    _client.put("/api/settings", json={
        "llm_base_url": fake_llm["url"], "llm_model": "fake-vl",
        "llm_enabled": "true", "crop_enabled": "true", "llm_api_key": "",
        "vision_max_side": "1024", "vision_no_think": "false",
        "stylist_same_as_vision": "true", "stylist_base_url": "", "stylist_model": "",
        "stylist_api_key": "", "stylist_no_think": "false",
        "temp_winter_max_c": "8", "temp_cool_max_c": "16", "temp_mild_max_c": "24",
        "learn_from_feedback": "true", "mcp_require_confirm": "true",
    })
    return _client
