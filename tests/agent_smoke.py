"""Acts as an agent: connects to the HTTP MCP endpoint, lists tools, adds items, updates, summarizes."""
import asyncio, json, sys
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL = "http://localhost:8001/mcp/"
H = {"Authorization": "Bearer test-token-123"}


def j(res):
    return json.loads(res.content[0].text) if res.content else res.structuredContent


async def main(photos):
    # bad token must fail
    try:
        async with streamablehttp_client(URL, headers={"Authorization": "Bearer nope"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
        print("AUTH: FAIL (bad token accepted)")
    except BaseException as e:  # noqa: BLE001
        print("AUTH: bad token rejected ->", type(e).__name__)

    async with streamablehttp_client(URL, headers=H) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print("TOOLS:", [t.name for t in (await s.list_tools()).tools])
            print("EMPTY SUMMARY gaps:", j(await s.call_tool("wardrobe_closet_summary", {}))["gaps"][:3])
            ids = []
            for p in photos:
                it = j(await s.call_tool("wardrobe_add_item", {"photo_path": p}))
                if "error" in it:
                    print("ADD", p.split("\\")[-1], "ERROR", it["error"]); continue
                ids.append(it["id"])
                print(f"ADD {p.split(chr(92))[-1][:28]:28} -> id={it['id']} {it['vision_status']:7} type={it['type']:9} colors={it['colors']} f={it['formality']} seasons={it['seasons']} name={it['name']!r} {it['vision_error']}")
            if ids:
                i = ids[0]
                print("UPDATE:", j(await s.call_tool("wardrobe_update_item", {"id": i, "status": "active", "favorite": True, "size": "32x32"}))["status"])
                print("ARCHIVE w/o confirm:", j(await s.call_tool("wardrobe_update_item", {"id": i, "status": "archived"})))
                print("ARCHIVE confirm:", j(await s.call_tool("wardrobe_update_item", {"id": i, "status": "archived", "confirm": True}))["status"])
                for x in ids[1:]:
                    await s.call_tool("wardrobe_update_item", {"id": x, "status": "active"})
                print("LIST:", [(c["id"], c["type"]) for c in j(await s.call_tool("wardrobe_list_items", {"limit": 20}))] if False else (await s.call_tool("wardrobe_list_items", {})).structuredContent)
                print("SUMMARY:", j(await s.call_tool("wardrobe_closet_summary", {})))
                res = await s.read_resource(f"wardrobe://item/{ids[-1]}/crop")
                print("RESOURCE bytes(b64 len):", len(res.contents[0].blob))

asyncio.run(main(sys.argv[1:]))
