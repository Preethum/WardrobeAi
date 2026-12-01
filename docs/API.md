# REST API & Configuration Reference

All Web UI actions communicate over JSON/multipart REST endpoints served by FastAPI (`wardrobe/app.py`). Interactive OpenAPI / Swagger docs are also available on any running instance at **`/docs`**.

---

## Environment Variables (`.env`)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WARDROBE_DATA` | `./data` *(Docker: `/data`)* | Directory storing `wardrobe.db`, `photos/`, and `backups/`. |
| `MCP_TOKEN` | *(empty)* | Bearer token protecting the `/mcp/` HTTP endpoint. When set, locks the token field in the Settings UI. |
| `PUBLIC_URL` | *(empty — root-relative)* | Optional external base URL prepended to `image_url` fields for external consumers. Leave empty so `/photos/...` works across LAN IPs, Tailscale IPs, and MagicDNS simultaneously. |
| `LLM_BASE_URL` | `http://localhost:1234/v1` | Initial default OpenAI-compatible Vision/Stylist server URL (editable live in Settings). |
| `LLM_MODEL` | *(empty)* | Initial default Vision model ID (editable live in Settings). |
| `LLM_API_KEY` | *(empty)* | Initial default API key for hosted providers (stored masked, excluded from backups). |

---

## Runtime Settings (`GET / PUT /api/settings`)

All runtime settings persist in SQLite (`settings` table) and take effect immediately without restarting the container:

| Key | Default | Description |
| :--- | :--- | :--- |
| `llm_enabled` | `"true"` | Enable LLM attribute extraction and AI outfit styling. |
| `llm_base_url` | `"http://localhost:1234/v1"` | OpenAI-compatible `/v1` base URL for Vision tagging. |
| `llm_model` | `""` | Vision-capable model ID (e.g. `qwen/qwen2.5-vl-7b`, `qwen/qwen3.8-27b`, `gpt-4o`). |
| `llm_api_key` | `""` | Optional Bearer key (masked as `"***"` on `GET`). |
| `llm_timeout` | `"120"` | Vision request timeout in seconds. |
| `vision_max_side` | `"1024"` | Max image dimension (`256`–`2048` px) sent to the vision LLM. |
| `vision_no_think` | `"false"` | Append `/no_think` to vision prompts for fast Qwen3 inference. |
| `crop_enabled` | `"true"` | Run `rembg` (`u2net`) background removal on uploaded item photos. |
| `stylist_same_as_vision` | `"true"` | Use the Vision server/model for outfit assembly (`"false"` enables separate Stylist model settings). |
| `stylist_base_url` / `stylist_model` / `stylist_api_key` | `""` | Separate OpenAI-compatible text LLM for outfit picks & travel capsules. |
| `stylist_timeout` | `"240"` | Stylist request timeout in seconds. |
| `stylist_no_think` | `"false"` | Append `/no_think` to stylist prompts. |
| `weather_location` | `""` | City name or postal/ZIP code geocoded via Open-Meteo. |
| `units` | `"C"` | Display temperature units: `"C"` or `"F"`. |
| `temp_winter_max_c` / `temp_cool_max_c` / `temp_mild_max_c` | `"8"` / `"16"` / `"24"` | Daily average °C cutoffs mapping forecast temperatures to seasonal tags (`winter < cool < mild`). |
| `style_notes` | `""` | Personal style rules injected into stylist prompts. |
| `learn_from_feedback` | `"true"` | Bias outfit picks using color/category affinities learned from 👍/👎 ratings. |
| `mcp_token` | `""` | UI-managed `/mcp/` Bearer token when `MCP_TOKEN` env var is unset (masked as `"***"`). |
| `mcp_require_confirm` | `"false"` | Require `confirm=true` on MCP archive/delete tool calls (`"false"` grants full agent control). |

---

## REST Endpoints Summary

### Health & Catalog
- `GET /healthz` — Container healthcheck (`{"ok": true}`).
- `POST /api/scrape` — Body `{"url": "https://..."}` → scrape JSON-LD / OpenGraph / fabric / price / image URLs from a product page.
- `POST /api/items` — Multipart upload (`photo` file or `photo_url`, plus optional `retailer_url`, `size`, `size_fit`, `retailer_name`, `price`, `purchased_on`, `notes`, `favorite`, `run_vision`).
- `GET /api/items` — Query params: `type`, `color`, `season`, `favorite`, `q`, `status` (`active`, `draft`, `archived`, `sold`, `all`), `limit`.
- `GET /api/items/{id}` — Single item record.
- `PATCH /api/items/{id}` — Update any fields, `clear_fields`, `use_original_photo`, `scrape_retailer_url`, `pull_photo_from_retailer`, `photo_base64`, `photo_url`.
- `POST /api/items/bulk` — Body `{"ids": [1, 2], ...}` → batch-update multiple items.
- `POST /api/items/{id}/photo` — Multipart `photo` replacement on an existing item (`run_crop`, `reanalyze`).
- `POST /api/items/{id}/recrop` — Query params `reanalyze=true`, `recrop=true`, `overwrite_fields=true`.
- `DELETE /api/items/{id}` — Archives item (`?permanent=true` permanently deletes DB row and unreferenced photo files).
- `GET /api/summary` — Closet counts + foundation coverage gaps.
- `GET /api/analytics` — Full Closet Insights payload (`kpis`, `by_season`, `by_formality`, `by_type`, `by_brand`, `by_color`, `top_priced`, `favorites_list`, `gaps`).

### Outfits, Weather & Travel Capsules
- `GET /api/weather?date=YYYY-MM-DD` — Open-Meteo daily forecast for configured location.
- `POST /api/picks` — Body `{"occasion", "date", "constraints", "must_include", "exclude_types", "count"}` → AI + rules outfit suggestions.
- `POST /api/picks/{pick_id}/feedback` — Body `{"accepted": true|false, "outfit_index": 0}` → record taste feedback (and save accepted look to Past Outfits).
- `GET /api/outfits` — Query params `q`, `item_id`, `limit` → list saved outfits.
- `POST /api/outfits` — Body `{"item_ids": [...], "worn_date", "occasion", "name", "notes"}` → save custom outfit from Builder.
- `PATCH /api/outfits/{id}` / `DELETE /api/outfits/{id}` — Edit or delete a saved outfit.
- `GET /api/trips` / `POST /api/trips` — List or generate Travel Capsule Packing Lists (`destination`, `start_date`, `days`, `luggage`, `occasions`, `constraints`).
- `GET /api/trips/{id}` / `PATCH /api/trips/{id}` / `DELETE /api/trips/{id}` — Read, check off packed items/essentials, or delete a trip.

### Settings, Preferences & Backup
- `GET /api/settings` / `PUT /api/settings` — Read (secrets masked) or update runtime settings.
- `POST /api/settings/test` — Test Vision (`{"role": "vision"}`) or Stylist (`{"role": "stylist"}`) LLM connection and list model IDs.
- `GET /api/prefs` / `PUT /api/prefs` — Weather location, temperature units, and style notes.
- `GET /api/prefs/learned` — Color and category taste affinities computed from outfit feedback.
- `GET /api/backup` — Download portable `.zip` backup (`wardrobe.db`, `photos/*`, `items.json`, `manifest.json`).
- `POST /api/restore` — Multipart `file` (`.zip`) → validate & restore backup (writes `pre-restore-*.zip` safety snapshot first).
