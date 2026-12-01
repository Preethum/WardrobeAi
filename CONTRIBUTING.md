# Contributing to WardrobeAi

Thank you for your interest in contributing to **WardrobeAi**! The project is intentionally designed to stay fast, single-container, local-first, and zero-ops.

## Design Principles

1. **Single Service Layer, Two Thin Fronts**: Every operation lives in the Python service modules (`catalog.py`, `vision.py`, `scraper.py`, `picks.py`, `trips.py`, `analytics.py`, `backup.py`). Both the FastAPI REST endpoints (`app.py`) and the FastMCP tools (`mcp_server.py`) call the exact same functions — never duplicate validation or SQLite queries across REST and MCP.
2. **Zero-Build Vanilla PWA**: The frontend (`wardrobe/static/index.html`) is a single self-contained ES-module/vanilla HTML+CSS+JS PWA with light/dark theme support and zero Node/bundler build step required at runtime.
3. **Graceful Degradation**: Every external dependency (Vision LLM, Stylist LLM, Retailer URL scraping, Open-Meteo weather) must degrade cleanly when offline or unreachable:
   - If the LLM is offline during capture, `rembg` still crops the garment and saves a draft for manual editing.
   - If the Stylist LLM is offline during outfit picks or travel capsule planning, deterministic color-harmony & formality rules assemble valid outfits automatically.
4. **Non-Destructive Upgrades**: Schema changes in `wardrobe/db.py` must use `CREATE TABLE IF NOT EXISTS` and idempotent `ALTER TABLE ... ADD COLUMN` checks so existing `./data/wardrobe.db` files upgrade in place without data loss.

## Local Development Setup

```bash
git clone https://github.com/Preethum/WardrobeAi.git
cd WardrobeAi
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt pytest
```

Start the dev server:

```bash
export MCP_TOKEN="dev-secret-token"
uvicorn wardrobe.app:app --reload --port 8000
```

## Running Tests

The test suite spins up an in-process mock OpenAI-compatible vision/stylist server and exercises `rembg` cutouts, retailer scraping, outfit generation, slot validation, travel capsules, closet insights, `.zip` backup/restore, and both MCP transports:

```bash
pytest -q
```

Please ensure all existing tests pass and include unit/integration tests in `tests/` for any new endpoints or MCP tools before opening a pull request.
