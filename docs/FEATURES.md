# Feature Guide

WardrobeAi combines automated garment computer vision, retailer metadata extraction, weather-aware AI styling, capsule travel planning, and closet analytics in a single self-hosted container.

---

## 1. Vision Ingestion & Local Background Removal

When an item is added via phone camera, file upload, image URL, base64 payload, or a retailer listing URL (`wardrobe/vision.py`):

1. **EXIF Orientation & Normalization**: Photos taken on iOS/Android are transposed according to EXIF orientation tags and normalized to RGB.
2. **Local U²-Net Cutout (`rembg`)**: Background removal runs **100% locally** inside the container (the `u2net` ONNX model is pre-baked into the Docker image at `/opt/models` so first boot works offline). The garment alpha channel is trimmed to its tight bounding box and centered onto a clean neutral studio square (`#f4f4f2`) while keeping the untouched raw capture in `photos/`.
3. **Structured Vision LLM Tagging**: The cropped image (downscaled to a configurable `vision_max_side`, default `1024px`) is sent to any OpenAI-compatible multimodal endpoint (LM Studio, Ollama `/v1`, vLLM, OpenAI, Gemini OpenAI-compat) using grammar-constrained `json_schema` output to extract:
   - `name` (concise descriptive title, e.g. *"Navy wool blazer"*)
   - `type` (`t-shirt`, `shirt`, `sweater`, `hoodie`, `jacket`, `blazer`, `coat`, `pants`, `jeans`, `shorts`, `skirt`, `dress`, `suit`, `shoes`, `sneakers`, `boots`, `belt`, `hat`, `scarf`, `socks`, `bag`, `tie`, `watch`, `accessory`, `other`)
   - `colors` (normalized primary/secondary colors)
   - `pattern` (`solid`, `striped`, `plaid`, `graphic`, …)
   - `material` (fabric estimate or exact composition when paired with a retailer URL)
   - `formality` (`1` = athletic/loungewear → `5` = black-tie/formal)
   - `seasons` (`spring`, `summer`, `fall`, `winter`)
   - `size_fit` (optional fit note such as `slim fit` or `relaxed fit`)
4. **Fast Mode (`/no_think`) & Dual-Model Routing**:
   - Local reasoning models (such as Qwen3-VL / Qwen3.8) can toggle **Fast Mode (`/no_think`)** in Settings to skip long chain-of-thought traces — cutting per-photo tagging time from ~60s down to ~5s.
   - You can also configure a **separate Stylist text model** in Settings so photo tagging uses a vision model while outfit assembly uses a lightweight text model.
5. **Crop Recovery**: If a complex background ever clips a sleeve, one click (**Use uncropped** in the UI or `use_original_photo=True` via MCP) switches the item card back to the original photo, or **Re-crop & analyze** re-runs the pipeline.

---

## 2. Retailer Listing Scraper

When you paste a product link on the **Add item** page (**Fetch listing**) or pass `retailer_url` to `wardrobe_add_item` / `wardrobe_scrape_url` (`wardrobe/scraper.py`):

- Parses embedded **Schema.org JSON-LD** (`Product` / `ProductGroup` / `@graph`) and **OpenGraph / product meta tags**.
- Extracts **Product Title**, **Brand / Store (`retailer_name`)**, **Price**, **Color**, **Product Images**, **Multi-word Fabric Composition** (e.g. `98% organic cotton, 2% elastane`, `100% Supima cotton`), and **Fit Hints** (`slim fit`, `relaxed fit`, `runs large`).
- Injects the scraped product specs directly into the vision LLM prompt so attribute extraction reflects real fabric composition rather than visual guesswork.
- If a retailer blocks automated HTTP requests (`403` / bot wall), agents like Hermes can read the page with their own browser tool and pass the text via `listing_text`.

---

## 3. Weather-Aware Outfit Picks & Taste Learning

Outfit generation (`wardrobe/picks.py`) uses a **hybrid deterministic + LLM + validator pipeline** so the LLM never hallucinates item IDs or invalid combinations:

1. **Live Forecast (`Open-Meteo`)**: Geocodes your city or ZIP code (no API key required) and fetches daily high/low temperatures, precipitation probability, and WMO weather condition codes for the target date.
2. **Configurable Temperature-to-Season Cutoffs**: Maps average daily temperature (°C) to allowed garment seasons using thresholds you can tune in **Settings → Weather, Seasons & Style** (defaults: Winter $\le 8^\circ\text{C}$, Cool $\le 16^\circ\text{C}$, Mild $\le 24^\circ\text{C}$, Summer $> 24^\circ\text{C}$).
3. **Deterministic Pre-Filter**: Filters active closet items by occasion formality band (e.g. `wedding` → `4–5`, `work` → `2–4`, `gym` → `1`), temperature-appropriate seasons, and hard negative constraints (`"no jeans, avoid red"`), while forcing any `must_include` items.
4. **LLM Stylist Assembly**: Sends compact structured JSON item cards (never raw photos, keeping token usage tiny) + weather + user style notes + feedback history to the Stylist LLM.
5. **Deterministic Slot Validator & Rules Fallback**:
   - Verifies every returned outfit contains a `top + bottom` (or `dress`/`suit`), at most one item per slot (allowing valid layering of a `t-shirt`/`shirt` under a `sweater`/`hoodie`), shoes when available, and outerwear in cold weather.
   - If the LLM is offline or returns fewer outfits than requested, a deterministic color-harmony & formality scorer fills the remaining slots automatically.
6. **Feedback & Taste Learning**:
   - Clicking **👎 Not for me** permanently blacklists that exact item combination from future suggestions.
   - Clicking **👍 Save outfit** saves the look to **Past Outfits** and trains color/category affinity scores (`GET /api/prefs/learned`) injected into future prompts.

---

## 4. Visual Outfit Builder & Saved Outfits Lookbook

Under **Outfits** (`#picks`):
- **🧩 Builder**: Interactive mix-and-match canvas. Filter your closet by slot (`Tops`, `Layers`, `Bottoms`, `One-piece`, `Shoes`, `Accessories`) or search query, tap pieces to add/remove them, get live completeness checks, and save custom looks.
- **📅 Past Outfits**: Searchable lookbook of saved AI picks and custom-built outfits. Any saved outfit can be **remixed in the Builder** with one click.

---

## 5. Travel Capsule & Packing List Generator

Under **Outfits → 🧳 Packing** (`#packing`, `wardrobe/trips.py`):
- Enter **Destination**, **Start date**, **Trip length (1–14 days)**, **Luggage mode** (`Carry-on` max-reuse capsule vs `Checked bag`), **Activities / Occasions** (e.g. `"2 work days, 1 nice dinner, 1 casual"`), and **Constraints**.
- Fetches the multi-day forecast for the destination via Open-Meteo (flagging rainy days automatically).
- Selects a **compact capsule** of coordinated anchor shoes, outerwear, and bottoms shared across days, builds a **Day-by-Day Outfit Plan**, and generates smart **Travel Essentials** (`(days + 1)×` socks/underwear, umbrella when rain is forecast, toiletries, chargers, plus custom items).
- Persists live packing checkboxes (`Packed X / Y`) in SQLite so you can check items off on your phone while packing your bag.

---

## 6. Closet Insights

Under **Insights** (`#insights`, `wardrobe/analytics.py`):
- **KPI Summary**: Active items & favorites count, total closet value, average item price, and saved outfits count.
- **Coverage Gaps**: Automatically flags missing wardrobe foundations (e.g., `no winter outerwear`, `0 formal bottoms`, `0 formal shoes`, `no belts`).
- **Seasonal & Formality Balance**: Visual distribution across `Spring / Summer / Fall / Winter` and formality tiers `1 (Casual)` through `5 (Formal)`.
- **Category, Brand & Color Breakdowns**: Item counts and total spend per garment category and brand/retailer, color palette distribution, **Highest-Value Pieces**, and **Favorites**.

---

## 7. Live Backups & Zero-Data-Loss Upgrades

- **Portable `.zip` Export (`GET /api/backup`)**: Uses SQLite's online `backup()` API for a consistent live database snapshot without stopping the server, bundles all referenced original + cropped photos and a human-readable `items.json`, and strips secret API/MCP tokens.
- **Safe Restore (`POST /api/restore`)**: Runs `PRAGMA integrity_check` on uploaded backups, automatically writes a `pre-restore-*.zip` safety copy to `data/backups/`, restores items and photos in place, and preserves your active API keys.
- **Automatic Daily Rolling Backups**: Keeps the latest 7 daily snapshots in `data/backups/`.
