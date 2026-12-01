# MCP & AI Agent Integration Guide

WardrobeAi has a built-in **Model Context Protocol (MCP)** server (`wardrobe/mcp_server.py`) that wraps the exact same Python service layer and SQLite database as the Web UI — giving AI agents like **Hermes**, **Claude Desktop**, **Cursor**, and **OpenCode** full conversational control over your closet.

---

## Transports & Authentication

| Transport | Endpoint / Command | Auth | Best For |
| :--- | :--- | :--- | :--- |
| **Streamable HTTP** | `http://<host>:8000/mcp/` | `Authorization: Bearer <MCP_TOKEN>` | Remote agents over Tailscale / LAN, or containerized agents on the same server |
| **stdio** | `wardrobe-mcp serve` *(Docker: `docker exec -i wardrobe wardrobe-mcp serve`)* | Local OS / container trust | Local CLI/desktop agents running on the same machine |

### Configuring Token & Edit Permissions
- Set `MCP_TOKEN` in `.env` (Docker) **or** generate and save a token directly in the Web UI under **Settings → 🤖 Connect Hermes / MCP Agent**.
- **MCP Edit Permissions** (`mcp_require_confirm`):
  - **Full control (default, `false`)**: The agent can add, edit, replace photos, re-crop, archive, mark sold, bulk-update, and delete items directly without extra `confirm=true` round-trips.
  - **Safety guard (`true`)**: Setting status to `archived`/`sold` or deleting items/outfits/trips requires an explicit `confirm: true` argument after asking the user.

---

## Connecting Hermes Agent (`~/.hermes/config.yaml`)

```yaml
mcp_servers:
  wardrobe:
    url: "http://<wardrobe-ip-or-tailscale-host>:8000/mcp/"
    headers:
      Authorization: "Bearer ${env:WARDROBE_MCP_TOKEN}"
    timeout: 300
    connect_timeout: 60
```

> **Tip**: Open **Settings → 🤖 Connect Hermes / MCP Agent** in the WardrobeAi Web UI and click **📋 Copy Prompt for Hermes** to copy a pre-filled setup prompt with your live server URL.

### Connecting Claude Desktop (`claude_desktop_config.json`)

For a local Docker container via `stdio`:
```json
{
  "mcpServers": {
    "wardrobe": {
      "command": "docker",
      "args": ["exec", "-i", "wardrobe", "wardrobe-mcp", "serve"]
    }
  }
}
```

---

## Available MCP Tools (21 Tools)

### Closet & Item Management

| Tool | Key Arguments | Description |
| :--- | :--- | :--- |
| `wardrobe_list_items` | `type?`, `color?`, `season?`, `favorite?`, `q?`, `status?`, `full=False`, `limit=50` | Browse/search closet items (`active` + `draft` by default; pass `status='archived'\|'sold'\|'all'`). Set `full=True` for complete item records. |
| `wardrobe_get_item` | `id` | Full item record including metadata, retailer details, and image URLs. |
| `wardrobe_scrape_url` | `url` | Scrape a retailer product URL (JSON-LD + OpenGraph + fabric/fit text) and preview extracted metadata and image URLs. |
| `wardrobe_add_item` | `photo_path?`, `photo_url?`, `photo_base64?`, `retailer_url?`, `listing_text?`, `size?`, `size_fit?`, `retailer_name?`, `price?`, `auto_activate=True`, … | Add an item from any photo input and/or retailer URL. Runs `rembg` crop + vision LLM extraction enriched with listing specs. |
| `wardrobe_update_item` | `id`, any metadata fields, `clear_fields?`, `photo_base64?`, `photo_url?`, `photo_path?`, `pull_photo_from_retailer=False`, `use_original_photo=False`, `scrape_retailer_url=False`, `reanalyze=False` | Complete item editor: modify any attribute, clear fields, replace photos, revert to uncropped original photo, or enrich from a listing link. |
| `wardrobe_bulk_update_items` | `ids`, metadata fields, `clear_fields?` | Batch-update multiple items in a single tool call (e.g. tag seasons, normalize brands, or activate drafts). |
| `wardrobe_reprocess_item` | `id`, `recrop=True`, `reanalyze=True`, `listing_text?`, `overwrite_fields=True` | Re-run `rembg` background crop and/or vision LLM tagging on an existing item's stored original photo. |
| `wardrobe_delete_item` | `id`, `permanent=False`, `confirm=False` | Archive (`permanent=False`) or permanently delete the item and its unreferenced photo files (`permanent=True`). |
| `wardrobe_closet_summary` | *(none)* | Counts by category/color/season plus missing foundation alerts (`gaps`). |
| `wardrobe_analytics` | *(none)* | Closet Insights: active/favorite counts, total closet value, average item price, seasonal & formality distributions, brand/category breakdowns, and top-priced pieces. |

### Outfits & Travel Capsules

| Tool | Key Arguments | Description |
| :--- | :--- | :--- |
| `wardrobe_get_picks` | `occasion?`, `date?`, `constraints?`, `must_include_ids?`, `count=3` | Weather-aware AI + rules outfit recommendations with natural-language rationale and validated slots. |
| `wardrobe_pick_feedback` | `pick_id`, `accepted`, `outfit_index?` | Record 👍 (`accepted=True`, also saves to Past Outfits) or 👎 (`accepted=False`, blacklists combination) for taste learning. |
| `wardrobe_log_outfit` | `item_ids`, `worn_date?`, `occasion?`, `name?`, `notes?` | Save a custom outfit to the Past Outfits lookbook. |
| `wardrobe_update_outfit` | `id`, `name?`, `worn_date?`, `occasion?`, `notes?`, `item_ids?` | Edit an existing saved outfit entry. |
| `wardrobe_list_outfits` | `q?`, `item_id?`, `limit=30` | Search or browse saved outfits in Past Outfits. |
| `wardrobe_delete_outfit` | `id`, `confirm=False` | Delete a saved outfit entry. |
| `wardrobe_create_packing_list` | `destination?`, `start_date?`, `days=3`, `occasions?`, `luggage='carry-on'`, `constraints?`, `name?` | Build & save a weather-aware travel capsule packing checklist and day-by-day outfit plan. |
| `wardrobe_list_packing_lists` | `limit=20` | List saved travel packing lists. |
| `wardrobe_get_packing_list` | `id` | Retrieve a saved packing list with item checkoff state and daily outfits. |
| `wardrobe_update_packing_list` | `id`, `checked_ids?`, `extras?`, `name?`, `notes?` | Update packed item checkoffs, travel essentials, or notes. |
| `wardrobe_delete_packing_list` | `id`, `confirm=False` | Delete a saved packing list. |

---

## MCP Image Resources

Vision-capable agents can inspect actual garment images directly via MCP resource URIs:
- `wardrobe://item/{id}/crop` — JPEG of the background-removed product cutout (falls back to original if uncropped).
- `wardrobe://item/{id}/original` — JPEG of the untouched raw capture.
