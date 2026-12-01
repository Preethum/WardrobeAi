# Wardrobe (M1 – M4)

Self-hosted, local-first personal closet platform:
1. **Closet ingestion** — photograph clothing → local `rembg` background-removed product crop → local/hosted vision LLM extracts structured attributes → review & catalog.
2. **Outfit picks, Builder & Travel Capsules** — Open-Meteo daily forecast + configurable temperature-to-season rules + occasion formality pre-filter → LLM stylist assembly + deterministic validator + rules fallback + 👍/👎 feedback learning, plus a visual **Outfit Builder**, **Past Outfits** log, and a **Travel Packing List / Capsule Generator** with destination weather and interactive checkoffs.
3. **Cost-Per-Wear & Closet Insights** — tracks closet value, Cost-Per-Wear ($\text{price} / \text{wears}$), utilization %, most-worn MVPs, underused splurges, and **Neglected Items** (unworn or stale $\ge N$ days) with one-click Style or Archive actions.
4. **Dual fronts, one service layer** — phone-first installable PWA + REST API and an MCP server (`stdio` + streamable HTTP) over a single SQLite (WAL) database and photo directory.

## Run on Windows (dev / local)
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
$env:MCP_TOKEN="change-me-to-a-long-random-string"
.\.venv\Scripts\python -m uvicorn wardrobe.app:app --host 0.0.0.0 --port 8000
```
Open `http://localhost:8000` → **Settings**:
- **Vision & Cropping**: set Base URL (e.g. `http://<lmstudio-host>:1234/v1`), fetch and pick a vision model, adjust image max resolution (512–1536px) or enable `/no_think` fast mode for Qwen3 reasoning models.
- **Stylist model (Outfit Picks)**: keep "Same as Vision" or point outfit picks at a fast text-only local model for sub-second picks.
- **Weather, Seasons & Style**: set your city/ZIP, °C/°F units, customize daily average °C season cutoffs (Winter / Cool / Mild / Summer), add style notes, and toggle feedback learning.
- **Backup & Restore**: download a portable `.zip` (`wardrobe.db` snapshot + all photos + `items.json`, without API keys) or restore from one. Automatic daily safety backups are kept in `data/backups/`.

Run tests:
```powershell
.\.venv\Scripts\python -m pytest -q
```

## Run on Linux (Docker)
```bash
cp .env.example .env   # set MCP_TOKEN, PUBLIC_URL (e.g. http://wardrobe.tailnet.ts.net:8000)
docker compose up -d --build
```
All state lives in `./data` (`wardrobe.db`, `photos/`, `backups/`).
For LM Studio on another machine on your LAN/Tailscale, enable **"Serve on Local Network"** in LM Studio and set Base URL to `http://<ip>:1234/v1` in Settings.

## Phone (PWA)
Open the server URL on iOS Safari or Android Chrome → **Add to Home Screen**. Includes standalone manifest, maskable + Apple touch icons, shortcuts (`Outfits`, `Add item`), and a service worker that caches the app shell and browsed item photos.

## MCP Integration (Agent Access)
- **stdio** (local agent): `wardrobe-mcp serve` (set `WARDROBE_DATA` to the data dir; in Docker: `docker exec -i wardrobe wardrobe-mcp serve`)
- **Streamable HTTP**: `http://<host>:8000/mcp/` with `Authorization: Bearer $MCP_TOKEN`
- **Tools**:
  - `wardrobe_list_items` (`full=True` for complete fields), `wardrobe_get_item`, `wardrobe_scrape_url`
  - `wardrobe_add_item` — accepts `photo_path`, `photo_url`, `photo_base64` (data URI), and/or `retailer_url` (auto-scrapes brand, title, price, exact fabric %, fit notes, and product photos; supports `listing_text` fallback and defaults `auto_activate=True`)
  - `wardrobe_update_item` — full unrestricted item editor: modify any metadata field, `clear_fields`, replace photos (`photo_base64` / `photo_url` / `photo_path` / `pull_photo_from_retailer`), toggle `use_original_photo`, or `scrape_retailer_url`
  - `wardrobe_bulk_update_items` (batch-edit multiple items), `wardrobe_reprocess_item` (re-crop / re-analyze), `wardrobe_delete_item` (archive or `permanent=True` hard delete), `wardrobe_closet_summary`
  - `wardrobe_get_picks`, `wardrobe_pick_feedback` (`accepted: true` auto-logs to Past Outfits)
  - `wardrobe_log_outfit`, `wardrobe_update_outfit`, `wardrobe_list_outfits`, `wardrobe_delete_outfit`
  - `wardrobe_analytics` (Cost-Per-Wear, neglected items, closet value & brand/type breakdowns)
  - `wardrobe_create_packing_list`, `wardrobe_list_packing_lists`, `wardrobe_get_packing_list`, `wardrobe_update_packing_list`, `wardrobe_delete_packing_list`
- **Resources**: `wardrobe://item/{id}/crop` and `wardrobe://item/{id}/original` (garment JPEGs for vision-capable agents)

## Connecting to Hermes Agent

You can also generate a token and copy a pre-filled Hermes prompt directly inside the Web UI under **Settings → 🤖 Connect Hermes / MCP Agent**.

### A. Prompt for Hermes When WardrobeAi Is *Already Running*
Paste this directly to Hermes (replace `<wardrobe-ip-or-tailscale-host>` and `<your-mcp-token>`):

```text
Connect to my already-running WardrobeAi MCP server by adding this entry under `mcp_servers` in `~/.hermes/config.yaml`:

mcp_servers:
  wardrobe:
    url: "http://<wardrobe-ip-or-tailscale-host>:8000/mcp/"
    headers:
      Authorization: "Bearer <your-mcp-token>"
    timeout: 300
    connect_timeout: 60

After updating `~/.hermes/config.yaml`, reload your MCP servers, verify all `wardrobe_*` tools are available, and run `wardrobe_closet_summary` and `wardrobe_analytics` to confirm the connection works.
```
*(If Hermes and WardrobeAi run on the exact same machine, use `http://127.0.0.1:8000/mcp/`. You can also use local `stdio` via `command: "docker"` and `args: ["exec", "-i", "wardrobe", "wardrobe-mcp", "serve"]`.)*

### B. Prompt for Hermes to Deploy From Scratch *and* Connect
If WardrobeAi isn't deployed on your Linux box yet, send this to Hermes:

```text
Clone https://github.com/Preethum/WardrobeAi.git into ~/WardrobeAi on this server and bring it up with Docker Compose:
1. Copy .env.example to .env, generate a strong random MCP_TOKEN, and set PUBLIC_URL to http://<this-server-tailscale-or-lan-ip>:8000.
2. Run `docker compose up -d --build` and verify `curl http://127.0.0.1:8000/healthz` returns `{"ok":true}`.
3. Register WardrobeAi in `~/.hermes/config.yaml` under `mcp_servers.wardrobe` pointing to `http://127.0.0.1:8000/mcp/` with `Authorization: "Bearer <MCP_TOKEN>"` and `timeout: 300`.
4. Reload MCP servers, call `wardrobe_closet_summary`, and share the Web UI URL with me.
```

### C. Everyday Prompts for Hermes
- **Add an item with photo + size + retailer link**:
  > *"Add this item to my active closet (`auto_activate=true`): size `M`, link `https://...` [attach photo]. Pull brand, price, and fabric % from the listing (or pass page details in `listing_text` if scraping is blocked)."*
- **Daily outfit picks**:
  > *"What should I wear today for smart-casual office work (no jeans)? Log whichever outfit I choose."*
- **Cost-Per-Wear & neglected items**:
  > *"Check `wardrobe_analytics`: show my best cost-per-wear items and build an outfit using a neglected piece I haven't worn in 60+ days."*
- **Travel capsule packing list**:
  > *"Build a 4-day carry-on packing list (`wardrobe_create_packing_list`) for Chicago starting Friday: 2 work days, 1 nice dinner, 1 casual travel day."*
