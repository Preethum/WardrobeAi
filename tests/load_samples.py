import sys, httpx
B = "http://localhost:8000"
print(httpx.get(B + "/healthz").json())
for p in sys.argv[1:]:
    r = httpx.post(B + "/api/items", files={"photo": open(p, "rb")}, data={"notes": "sample (generated photo)"}, timeout=300).json()
    httpx.patch(f"{B}/api/items/{r['id']}", json={"status": "active"})
    print(r["id"], r["vision_status"], r["type"], r["name"], r["vision_error"])
