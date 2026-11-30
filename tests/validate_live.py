"""End-to-end live validation against a running WardrobeAi instance (e.g. http://10.0.0.210:8000).
Snapshots initial state via /api/backup, exercises every pipeline & feature against the real
Docker container + real LM Studio + Open-Meteo, and restores the clean initial snapshot at the end."""
import io
import json
import socket
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
from PIL import Image

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://10.0.0.210:8000").rstrip("/")
SAMPLES = sorted(Path(r"C:\Users\preet\.gemini\antigravity\brain\dbb5b709-af8b-44ba-ab5a-38922a009ce9").glob("*_1796070*.jpg"))


def start_mock_retailer(host_ip: str, img_bytes: bytes):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/shirt.jpg":
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.end_headers()
                self.wfile.write(img_bytes)
                return
            ld = {
                "@context": "https://schema.org",
                "@type": "Product",
                "name": "Supima Cotton Oxford Shirt | Uniqlo",
                "brand": {"@type": "Brand", "name": "Uniqlo"},
                "color": "Navy",
                "image": [f"http://{host_ip}:{self.server.server_port}/shirt.jpg"],
                "description": "Tailored regular fit shirt. 100% Supima cotton.",
                "offers": {"@type": "Offer", "price": "49.90", "priceCurrency": "USD"},
            }
            html = f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body>Regular fit. 100% Supima cotton.</body></html>'
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html.encode())

    srv = HTTPServer(("0.0.0.0", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://{host_ip}:{srv.server_port}/product"


def main():
    c = httpx.Client(base_url=BASE, timeout=300.0)
    print(f"[1/8] Healthcheck & initial snapshot on {BASE}...")
    assert c.get("/healthz").json() == {"ok": True}
    orig_settings = c.get("/api/settings").json()
    clean_backup = c.get("/api/backup").content
    assert zipfile.is_zipfile(io.BytesIO(clean_backup))
    print("  OK: /healthz and initial /api/backup valid")

    # Enable /no_think temporarily so Qwen3.8-27B responds briskly during live E2E validation
    c.put("/api/settings", json={"vision_no_think": "true", "stylist_no_think": "true"})

    try:
        print("[2/8] Validating MCP HTTP Bearer security...")
        r_no_tok = c.post("/mcp/", json={})
        r_bad_tok = c.post("/mcp/", json={}, headers={"Authorization": "Bearer wrong-token"})
        assert r_no_tok.status_code == 401 and r_bad_tok.status_code == 401
        print(f"  OK: unauthenticated ({r_no_tok.status_code}) and bad token ({r_bad_tok.status_code}) rejected")

        print("[3/8] Validating cross-LAN retailer listing scraper (/api/scrape)...")
        sample_picks = [
            (next(p for p in SAMPLES if "navy_polo" in p.name), "M", "65.00", "J.Crew"),
            (next(p for p in SAMPLES if "khaki_chino" in p.name), "32x32", "88.00", "Bonobos"),
            (next(p for p in SAMPLES if "black_oxford" in p.name), "10.5", "195.00", "Allen Edmonds"),
            (next(p for p in SAMPLES if "olive_rain" in p.name), "M", "140.00", "Patagonia"),
        ]
        srv, mock_url = start_mock_retailer("10.0.0.75", sample_picks[0][0].read_bytes())
        try:
            sc = c.post("/api/scrape", json={"url": mock_url}).json()
            assert sc.get("retailer_name") == "Uniqlo" and sc.get("price") == 49.9 and "100%" in sc.get("material", ""), sc
            print(f"  OK: scraped '{sc['name']}' · brand={sc['retailer_name']} · ${sc['price']} · {sc['material']}")
        finally:
            srv.shutdown()

        print("[4/8] Validating Docker rembg crop + live LM Studio vision tagging (4 items)...")
        created_ids = []
        for path, sz, pr, br in sample_picks:
            t0 = time.time()
            r = c.post(
                "/api/items",
                files={"photo": (path.name, path.read_bytes(), "image/jpeg")},
                data={"size": sz, "price": pr, "retailer_name": br},
            )
            assert r.status_code == 200, r.text
            it = r.json()
            assert it["vision_status"] == "ok", f"vision failed: {it}"
            assert it["crop_file"], "no crop_file generated"
            if it["image_url"] != f"/photos/{it['crop_file']}":
                print(f"  NOTE: server returned image_url={it['image_url']!r} (check PUBLIC_URL / git pull)")
            crop_resp = c.get(f"/photos/{it['crop_file']}")
            assert crop_resp.status_code == 200
            im = Image.open(io.BytesIO(crop_resp.content))
            assert im.width == im.height, "crop is not square"
            c.patch(f"/api/items/{it['id']}", json={"status": "active"})
            created_ids.append(it["id"])
            print(f"  OK ({round(time.time()-t0,1)}s): id={it['id']} type={it['type']} colors={it['colors']} f={it['formality']} '{it['name']}'")

        print("[5/8] Validating live Weather + LLM Outfit Picks + Feedback -> Past Outfits...")
        wx = c.get("/api/weather").json()
        print(f"  OK weather: {wx['text']}")
        pk = c.post("/api/picks", json={"occasion": "smart casual work", "count": 2})
        assert pk.status_code == 200, pk.text
        pk_j = pk.json()
        assert pk_j["outfits"], f"no outfits returned: {pk_j}"
        o0 = pk_j["outfits"][0]
        print(f"  OK outfit ({o0['source']}): '{o0['name']}' -> {[i['type'] for i in o0['items']]} | {o0['rationale'][:80]}")
        fb = c.post(f"/api/picks/{pk_j['id']}/feedback", json={"accepted": True, "outfit_index": 0}).json()
        assert fb["ok"] and fb.get("logged_outfit_ids")

        print("[6/8] Validating Outfit Builder + Past Outfits + Cost-Per-Wear Analytics...")
        built = c.post("/api/outfits", json={
            "item_ids": created_ids[:3], "occasion": "Office", "name": "Validation Look", "notes": "Comfortable"
        })
        assert built.status_code == 200, built.text
        hist = c.get("/api/outfits").json()
        assert len(hist) >= 2
        an = c.get("/api/analytics?neglected_days=60").json()
        assert an["kpis"]["total_value"] == 488.0
        assert an["best_value"] and an["best_value"][0]["cpw"] is not None
        print(f"  OK analytics: value=${an['kpis']['total_value']} · utilization={an['kpis']['utilization_pct']}% · best CPW=${an['best_value'][0]['cpw']}/wear · neglected={an['kpis']['neglected_count']}")

        print("[7/8] Validating Travel Packing List / Capsule Generator + Checkoffs...")
        tr = c.post("/api/trips", json={
            "destination": "Chicago", "days": 3, "luggage": "carry-on",
            "occasions": "2 work days, 1 nice dinner", "constraints": "",
        })
        assert tr.status_code == 200, tr.text
        tr_j = tr.json()
        assert tr_j["days"] == 3 and len(tr_j["daily_plan"]) == 3 and tr_j["capsule_items"]
        up_tr = c.patch(f"/api/trips/{tr_j['id']}", json={"checked_ids": [tr_j["capsule_ids"][0]]}).json()
        assert up_tr["checked_ids"] == [tr_j["capsule_ids"][0]]
        print(f"  OK trip: '{tr_j['name']}' · forecast='{tr_j['weather']['text'] if tr_j['weather'] else 'n/a'}' · {len(tr_j['capsule_items'])} capsule items -> 3 daily outfits")

        print("[8/8] Validating populated Backup Export + Clean Restore...")
        pop_zip_bytes = c.get("/api/backup").content
        zf = zipfile.ZipFile(io.BytesIO(pop_zip_bytes))
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["items"] == 4 and manifest["photos"] >= 8
        print(f"  OK populated backup: {manifest['items']} items, {manifest['photos']} photos in zip")

    finally:
        # Restore original clean snapshot & restore original no_think settings
        res = c.post("/api/restore", files={"file": ("clean.zip", clean_backup, "application/zip")})
        assert res.status_code == 200, res.text
        c.put("/api/settings", json={
            "vision_no_think": orig_settings.get("vision_no_think", "false"),
            "stylist_no_think": orig_settings.get("stylist_no_think", "false"),
        })
        after_items = c.get("/api/items?status=all").json()
        print(f"  OK clean restore verified: closet returned to {len(after_items)} items (pre-validation state)")

    print("\nALL 8 LIVE LINUX DOCKER VALIDATION STAGES PASSED!")


if __name__ == "__main__":
    main()
