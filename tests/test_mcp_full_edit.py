import asyncio
import base64
import io
import json

from PIL import Image, ImageDraw

from wardrobe import config, db, mcp_server


def mcp_call(tool: str, **args):
    res = asyncio.run(mcp_server.mcp.call_tool(tool, args))
    if isinstance(res, tuple):
        res = res[1]
    elif isinstance(res, list):
        res = json.loads(res[0].text)
    return res["result"] if isinstance(res, dict) and list(res) == ["result"] else res


def _alt_photo_bytes() -> bytes:
    img = Image.new("RGB", (600, 600), (220, 220, 220))
    d = ImageDraw.Draw(img)
    d.rectangle([150, 120, 450, 500], fill=(25, 50, 110))
    b = io.BytesIO(); img.save(b, "JPEG"); return b.getvalue()


def test_mcp_full_unrestricted_item_editing(client, shirt_bytes):
    # Default production mode: mcp_require_confirm = false (full unrestricted MCP control)
    assert config.DEFAULT_SETTINGS["mcp_require_confirm"] == "false"
    client.put("/api/settings", json={"mcp_require_confirm": "false"})

    with db.connect() as c:
        c.execute("DELETE FROM items")

    b64_1 = "data:image/jpeg;base64," + base64.b64encode(shirt_bytes).decode()
    b64_2 = "data:image/jpeg;base64," + base64.b64encode(_alt_photo_bytes()).decode()

    # 1. wardrobe_add_item defaults auto_activate=True so Hermes adds straight to active closet
    it = mcp_call("wardrobe_add_item", photo_base64=b64_1, size="M", price=75.0, notes="initial note")
    assert it["status"] == "active" and it["price"] == 75.0 and it["crop_file"]
    iid = it["id"]
    first_orig = it["original_file"]

    # 2. Full metadata editing + clear_fields (clearing nullable price/formality & text notes)
    edited = mcp_call(
        "wardrobe_update_item",
        id=iid,
        name="Edited Navy Shirt",
        type="shirt",
        colors=["navy", "white"],
        pattern="striped",
        material="100% linen",
        seasons=["summer"],
        size="L",
        size_fit="relaxed fit",
        retailer_name="Alex Mill",
        purchased_on="2026-06-01",
        favorite=True,
        clear_fields=["price", "formality", "notes"],
    )
    assert edited["name"] == "Edited Navy Shirt"
    assert edited["colors"] == ["navy", "white"]
    assert edited["material"] == "100% linen"
    assert edited["size"] == "L" and edited["size_fit"] == "relaxed fit"
    assert edited["retailer_name"] == "Alex Mill" and edited["purchased_on"] == "2026-06-01"
    assert edited["price"] is None and edited["formality"] is None and edited["notes"] == ""

    # 3. Switch to uncropped original photo via use_original_photo=True
    uncropped = mcp_call("wardrobe_update_item", id=iid, use_original_photo=True)
    assert uncropped["crop_file"] == ""
    assert uncropped["image_url"].endswith(first_orig)

    # 4. Replace photo via photo_base64 right inside wardrobe_update_item
    replaced = mcp_call("wardrobe_update_item", id=iid, photo_base64=b64_2, run_crop=True, reanalyze=False)
    assert replaced["original_file"] != first_orig
    assert replaced["crop_file"] != ""
    assert replaced["name"] == "Edited Navy Shirt"  # preserved because reanalyze=False!

    # 5. Reprocess item with overwrite_fields=False (fills missing formality without overwriting curated name!)
    reproc = mcp_call("wardrobe_reprocess_item", id=iid, recrop=False, reanalyze=True, overwrite_fields=False)
    assert reproc["name"] == "Edited Navy Shirt"
    assert reproc["formality"] == 3  # filled because formality was cleared to None earlier!

    # 6. Both crop and original MCP resources readable
    crop_res = asyncio.run(mcp_server.mcp.read_resource(f"wardrobe://item/{iid}/crop"))
    orig_res = asyncio.run(mcp_server.mcp.read_resource(f"wardrobe://item/{iid}/original"))
    assert list(crop_res)[0].content and list(orig_res)[0].content

    # 7. Bulk update multiple items & full=True listing
    it2 = mcp_call("wardrobe_add_item", photo_base64=b64_1, size="S")
    bulk = mcp_call("wardrobe_bulk_update_items", ids=[iid, it2["id"]], seasons=["spring", "summer"], retailer_name="Uniqlo")
    assert bulk["updated_count"] == 2
    full_list = mcp_call("wardrobe_list_items", full=True)
    assert all(x["retailer_name"] == "Uniqlo" and x["seasons"] == ["spring", "summer"] for x in full_list)

    # 8. Unrestricted status change ('archived' / 'sold') and permanent deletion without confirm prompts
    archived = mcp_call("wardrobe_update_item", id=iid, status="archived")
    assert archived["status"] == "archived"

    photo_files = [replaced["original_file"], replaced["crop_file"]]
    deleted = mcp_call("wardrobe_delete_item", id=iid, permanent=True)
    assert deleted == {"ok": True, "deleted": iid, "permanent": True}
    assert "error" in mcp_call("wardrobe_get_item", id=iid)
    for pf in photo_files:
        if pf:
            assert not (config.photos_dir() / pf).exists()

    with db.connect() as c:
        c.execute("DELETE FROM items")
