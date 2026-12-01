<div align="center">

<img src="wardrobe/static/icon.svg" alt="WardrobeAi Logo" width="84" height="84" />

# WardrobeAi

**Self-hosted, local-first AI personal closet, outfit stylist, capsule travel planner, and MCP server.**

[![CI](https://github.com/Preethum/WardrobeAi/actions/workflows/ci.yml/badge.svg)](https://github.com/Preethum/WardrobeAi/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)](wardrobe/app.py)
[![Docker Ready](https://img.shields.io/badge/docker-single--container-2496ED?logo=docker&logoColor=white)](docker-compose.yml)
[![MCP Server](https://img.shields.io/badge/MCP-stdio%20%2B%20HTTP-2f5d50)](docs/MCP.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[Features](#-key-features) •
[Screenshots](#-screenshots) •
[Architecture](#-architecture) •
[Quick Start](#-quick-start) •
[Hermes & MCP](#-ai-agent-integration-mcp) •
[Documentation](#-documentation)

</div>

---

**WardrobeAi** turns clothing photos and retailer links into a structured, private digital closet that lives entirely on your own hardware. Snap a garment on your phone (or send a photo + link to your AI agent), and WardrobeAi removes the background locally with `rembg`, extracts rich garment attributes via any OpenAI-compatible Vision LLM (**LM Studio**, **Ollama**, **vLLM**, or hosted APIs), and builds weather-aware outfits and carry-on travel capsules.

No cloud accounts, no item limits, no subscriptions — one `docker compose up -d` deploys the Web PWA, REST API, background vision pipeline, and Model Context Protocol (MCP) server over a single bind-mounted `./data` folder.

---

## ✨ Key Features

- **📸 Automated Garment Cutouts & Vision Tagging** — Local U²-Net (`rembg`) strips messy backgrounds into studio-clean product cards while your Vision LLM extracts category, colors, pattern, fabric, formality (`1–5`), fit notes, and seasonal suitability. Includes `/no_think` fast mode (~5s/item on Qwen3-VL) and one-click uncropped fallback.
- **🔗 Retailer Listing Scraper** — Paste any product URL (or send it to your MCP agent) to automatically pull Schema.org JSON-LD & OpenGraph title, brand/store, price, multi-word fabric composition (`98% organic cotton, 2% elastane`), fit notes, and product imagery.
- **🌦️ Weather-Aware AI Stylist + Deterministic Validator** — Fetches keyless daily forecasts via **Open-Meteo**, pre-filters your closet by configurable °C season cutoffs, occasion formality, and negative constraints (`"no jeans"`), assembles outfits with an LLM (or optional separate fast text model), validates every slot deterministically, and learns from your 👍 / 👎 ratings.
- **🧩 Visual Outfit Builder & Saved Lookbook** — Mix and match pieces interactively across slots (`Tops`, `Layers`, `Bottoms`, `One-piece`, `Shoes`, `Accessories`) with live completeness checks, save favorite combinations, and remix past looks in one tap.
- **🧳 Travel Capsule & Packing List Generator** — Enter a destination, dates, luggage style (`Carry-on` max-reuse vs `Checked`), and trip activities to generate a weather-informed capsule checklist (reusing versatile shoes, layers, and bottoms across days) plus a day-by-day outfit plan with persistent packing checkboxes.
- **📊 Closet Insights** — Track active inventory, total closet value, average item price, seasonal & formality balance, brand/category/palette breakdowns, and missing foundation alerts (*"no winter outerwear"*, *"0 formal shoes"*).
- **🤖 First-Class MCP Server (`stdio` + Streamable HTTP)** — Exposes **21 tools** and **2 garment image resources** (`wardrobe://item/{id}/crop` & `original`) so agents like **Hermes** and **Claude Desktop** have full control to ingest items, edit/bulk-update metadata, replace photos, plan trips, and style outfits in chat.
- **💾 Portable Live Backups & Safe Upgrades** — Online SQLite `.backup()` exports your database, original + cropped photos, and `items.json` into a single `.zip` (stripping secret keys), alongside automatic 7-day rolling backups in `data/backups/`.

---

## 🖼️ Screenshots

| Closet Catalog & Search | Interactive Outfit Builder |
| :---: | :---: |
| ![Closet Overview](docs/assets/closet.png) | ![Outfit Builder](docs/assets/outfit-builder.png) |
| **Travel Capsule & Packing Checklist** | **Closet Insights & Coverage** |
| ![Travel Capsule Packing](docs/assets/travel-packing.png) | ![Closet Insights](docs/assets/insights.png) |

---

## 🏗️ Architecture

REST (human PWA) and MCP (AI agents) are two thin fronts over the **exact same Python service layer and SQLite WAL database** — zero duplicated business logic, one writer.

```mermaid
flowchart TD
    Phone["📱 Phone / Desktop PWA"] -->|HTTP + JSON / Multipart| REST["FastAPI REST + Static PWA"]
    Agent["🤖 AI Agent (Hermes, Claude, Cursor)"] -->|Streamable HTTP /mcp/ or stdio| MCP["FastMCP Server (21 Tools + Image Resources)"]

    REST --> SVC["Unified Service Layer\ncatalog · vision · scraper · picks · trips · analytics · backup"]
    MCP --> SVC

    SVC -->|Local ONNX| REMBG["rembg (U²-Net Cutout)"]
    SVC -->|OpenAI-Compatible /v1| LLM["Vision & Stylist LLMs\n(LM Studio / Ollama / Hosted)"]
    SVC -->|Keyless Forecast & Geocoding| WX["Open-Meteo API"]
    SVC --> DATA[("Bind-Mounted ./data\nwardrobe.db (SQLite WAL)\nphotos/ · backups/")]
```

---

## 🚀 Quick Start

### Option 1: Docker Compose (Recommended — Linux / Home Server)

```bash
git clone https://github.com/Preethum/WardrobeAi.git
cd WardrobeAi

cat > .env <<EOF
MCP_TOKEN=$(openssl rand -hex 24)
LLM_BASE_URL=http://host.docker.internal:1234/v1
LLM_MODEL=qwen/qwen2.5-vl-7b
EOF

docker compose up -d --build
```

1. Open `http://<server-ip>:8000` on your desktop or phone (**Share → Add to Home Screen** to install as a standalone PWA).
2. Go to **Settings** (`#settings`):
   - Point **Base URL** at your **LM Studio** (`http://<ip>:1234/v1`, with *"Serve on Local Network"* enabled) or **Ollama** (`http://<ip>:11434/v1`) server, click **Fetch**, choose a vision-capable model, and click **Save & test connection**.
   - Enter your city or ZIP code under **Weather, Seasons & Style** and save.

### Option 2: Local Python (Windows / macOS / Linux Dev)

```bash
git clone https://github.com/Preethum/WardrobeAi.git
cd WardrobeAi
python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

export MCP_TOKEN="change-me-to-a-long-random-string"
uvicorn wardrobe.app:app --host 0.0.0.0 --port 8000
```

> **Note**: In local Python mode, the first garment upload downloads the `u2net` background-removal model (~170 MB) to `~/.u2net`. In Docker, `u2net` is pre-baked into the image during build.

---

## 🔄 Updating Without Losing Data

All persistent state (`wardrobe.db`, `photos/`, `backups/`) lives in `./data` on your host disk and is ignored by Git. Upgrading takes two commands and preserves all data:

```bash
cd WardrobeAi
git pull
docker compose up -d --build
```

---

## 🤖 AI Agent Integration (MCP)

WardrobeAi exposes both **Streamable HTTP** (`http://<host>:8000/mcp/` with `Authorization: Bearer <MCP_TOKEN>`) and **local `stdio`** (`wardrobe-mcp serve`).

### Quick Connect for Hermes Agent
Open **Settings → 🤖 Connect Hermes / MCP Agent** in the Web UI and click **📋 Copy Prompt for Hermes**, or paste this directly into Hermes:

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

Once connected, you can talk to your closet naturally through your agent:
- *"Add this shirt to my closet: size `M`, link `https://...` [attach photo]."*
- *"Update all my linen shirts to include `spring` and `summer` seasons."*
- *"What should I wear today for smart-casual office work — no jeans?"*
- *"Build a 4-day carry-on packing list for Chicago starting Friday: 2 work days, 1 nice dinner, 1 travel day."*

See **[docs/MCP.md](docs/MCP.md)** for all 21 MCP tools, Claude Desktop `stdio` config, permissions modes, and image resource URIs.

---

## 📚 Documentation

| Document | Contents |
| :--- | :--- |
| **[Feature Guide (`docs/FEATURES.md`)](docs/FEATURES.md)** | Deep dive into the `rembg` + Vision LLM pipeline, `/no_think` tuning, retailer scraper, outfit validator, taste learning, travel capsules, and backups |
| **[MCP & Agent Guide (`docs/MCP.md`)](docs/MCP.md)** | Hermes & Claude Desktop setup, Streamable HTTP vs `stdio`, full 21-tool reference table, edit permission modes, and `wardrobe://` image resources |
| **[REST API & Config (`docs/API.md`)](docs/API.md)** | Environment variables, live SQLite runtime settings table, and complete REST endpoint reference |
| **[Contributing (`CONTRIBUTING.md`)](CONTRIBUTING.md)** | Architecture conventions, local dev workflow, and running the automated test suite |

---

## 🧪 Testing

```bash
pytest -q
```

Runs 29 unit and end-to-end integration tests covering `rembg` garment cutouts, JSON-schema vision extraction, retailer HTML/JSON-LD scraping, weather-aware outfit assembly & slot validation, feedback learning, travel capsule generation, closet insights, live `.zip` backup/restore, and MCP `stdio` + HTTP auth/tools.

---

## 📄 License

Released under the [MIT License](LICENSE).
