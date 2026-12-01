import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("WARDROBE_DATA", "./data")).resolve()
MCP_TOKEN = os.environ.get("MCP_TOKEN", "")
_raw_pub = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
PUBLIC_URL = "" if ("<" in _raw_pub or ">" in _raw_pub) else _raw_pub


def db_path() -> Path:
    return DATA_DIR / "wardrobe.db"


def photos_dir() -> Path:
    p = DATA_DIR / "photos"
    p.mkdir(parents=True, exist_ok=True)
    return p


# Defaults for the settings page (stored in the DB, editable at runtime).
DEFAULT_SETTINGS = {
    "llm_enabled": "true",
    "llm_base_url": os.environ.get("LLM_BASE_URL", "http://localhost:1234/v1"),
    "llm_model": os.environ.get("LLM_MODEL", ""),
    "llm_api_key": os.environ.get("LLM_API_KEY", ""),
    "llm_timeout": "120",
    "crop_enabled": "true",
    "weather_location": "",   # e.g. "Seattle" or "94110"; geocoded via Open-Meteo
    "weather_lat": "",
    "weather_lon": "",
    "units": "C",             # display units: C or F
    "style_notes": "",        # free-text style preferences given to the stylist
    # --- vision tuning ---
    "vision_max_side": "1024",   # px; smaller = faster on local models
    "vision_no_think": "false",  # append /no_think (Qwen3-style) to vision prompts
    # --- stylist (outfit picks) model; defaults to the vision model ---
    "stylist_same_as_vision": "true",
    "stylist_base_url": "",
    "stylist_model": "",
    "stylist_api_key": "",
    "stylist_timeout": "240",
    "stylist_no_think": "false",
    # --- season mapping: average daily temp (°C) upper bounds ---
    "temp_winter_max_c": "8",    # <= this -> winter only
    "temp_cool_max_c": "16",     # <= this -> fall/winter/spring
    "temp_mild_max_c": "24",     # <= this -> spring/fall/summer; above -> summer
    "learn_from_feedback": "true",
    "mcp_token": "",             # optional UI-managed MCP bearer token when MCP_TOKEN env var is unset
    "mcp_require_confirm": "false",  # false = MCP has full unrestricted edit/archive/delete control
}
SECRET_KEYS = ("llm_api_key", "stylist_api_key", "mcp_token")
