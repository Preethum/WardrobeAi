"""Vision pipeline: (a) background removal / crop, (b) attribute extraction via an
OpenAI-compatible endpoint (LM Studio, Ollama, hosted...). Configured from the settings page."""
import base64
import io
import json
import re
import threading

import httpx
from PIL import Image, ImageOps

from . import db
from .config import DEFAULT_SETTINGS

TYPES = ["t-shirt", "shirt", "sweater", "hoodie", "jacket", "blazer", "coat", "pants", "jeans", "shorts",
         "skirt", "dress", "suit", "shoes", "sneakers", "boots", "belt", "hat", "scarf", "socks",
         "bag", "tie", "watch", "accessory", "other"]
SEASONS = ["spring", "summer", "fall", "winter"]
NEUTRAL_BG = (244, 244, 242)

SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "type": {"type": "string", "enum": TYPES},
        "colors": {"type": "array", "items": {"type": "string"}},
        "pattern": {"type": "string"},
        "material": {"type": "string"},
        "formality": {"type": "integer", "minimum": 1, "maximum": 5},
        "seasons": {"type": "array", "items": {"type": "string", "enum": SEASONS}},
        "size_fit": {"type": "string"},
    },
    "required": ["name", "type", "colors", "pattern", "material", "formality", "seasons"],
    "additionalProperties": False,
}

PROMPT = (
    "You catalog clothing for a personal wardrobe app. Look at the single garment/accessory in the image "
    "and return ONLY JSON with: name (short, e.g. 'White long-sleeve cotton shirt'), type (one of "
    f"{', '.join(TYPES)}), colors (main colors first, plain color names), pattern (solid, striped, plaid, "
    "floral, graphic, ...), material (best estimate), formality (1=very casual/athletic ... 5=black-tie), "
    "seasons (any of spring, summer, fall, winter it suits)."
)


# ---------- settings ----------
def get_settings() -> dict:
    out = dict(DEFAULT_SETTINGS)
    with db.connect() as c:
        for r in c.execute("SELECT key, value FROM settings"):
            out[r["key"]] = r["value"]
    return out


def save_settings(values: dict) -> dict:
    with db.connect() as c:
        for k, v in values.items():
            if k in DEFAULT_SETTINGS and v is not None:
                if isinstance(v, bool):
                    v = "true" if v else "false"
                c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (k, str(v)))
    return get_settings()


def _truthy(v) -> bool:
    return str(v).lower() in ("1", "true", "yes", "on")


def conf(role: str = "vision", s: dict | None = None) -> dict:
    """Connection settings for a model role: 'vision' (item attributes) or 'stylist' (outfit picks)."""
    s = s or get_settings()
    if role == "stylist":
        base = dict(base_url=s["llm_base_url"], model=s["llm_model"], api_key=s["llm_api_key"])
        if not _truthy(s["stylist_same_as_vision"]):
            base = dict(base_url=s["stylist_base_url"], model=s["stylist_model"], api_key=s["stylist_api_key"])
        return {**base, "timeout": float(s["stylist_timeout"]), "no_think": _truthy(s["stylist_no_think"])}
    return dict(base_url=s["llm_base_url"], model=s["llm_model"], api_key=s["llm_api_key"],
                timeout=float(s["llm_timeout"]), no_think=_truthy(s["vision_no_think"]))


def _headers(c: dict) -> dict:
    return {"Authorization": f"Bearer {c['api_key']}"} if c.get("api_key") else {}


def with_no_think(text: str, c: dict) -> str:
    return text + "\n/no_think" if c.get("no_think") else text


def list_models(role: str = "vision") -> list[str]:
    c = conf(role)
    r = httpx.get(c["base_url"].rstrip("/") + "/models", headers=_headers(c), timeout=15)
    r.raise_for_status()
    return [m["id"] for m in r.json().get("data", [])]


# ---------- images ----------
def load_image(data: bytes, max_side=2048) -> Image.Image:
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    return img


_session = None
_lock = threading.Lock()


def _rembg_session():
    global _session
    with _lock:
        if _session is None:
            from rembg import new_session
            _session = new_session("u2net")
        return _session


def crop_item(img: Image.Image) -> Image.Image:
    """Remove background, trim to the garment, place on a neutral square canvas."""
    from rembg import remove
    work = img.copy()
    work.thumbnail((1024, 1024))
    cut = remove(work, session=_rembg_session()).convert("RGBA")
    bbox = cut.getchannel("A").point(lambda a: 255 if a > 16 else 0).getbbox()
    if not bbox:
        raise RuntimeError("no garment detected")
    cut = cut.crop(bbox)
    side = int(max(cut.size) * 1.12)
    canvas = Image.new("RGB", (side, side), NEUTRAL_BG)
    canvas.paste(cut, ((side - cut.width) // 2, (side - cut.height) // 2), cut)
    canvas.thumbnail((1024, 1024))
    return canvas


def to_jpeg(img: Image.Image, q=88) -> bytes:
    b = io.BytesIO()
    img.save(b, "JPEG", quality=q)
    return b.getvalue()


# ---------- LLM attributes ----------
def _extract_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


def normalize(raw: dict) -> dict:
    t = str(raw.get("type", "other")).lower().strip()
    if t not in TYPES:
        t = next((x for x in TYPES if x in t), "other")
    colors = raw.get("colors") or []
    if isinstance(colors, str):
        colors = [colors]
    seasons = raw.get("seasons") or []
    if isinstance(seasons, str):
        seasons = [seasons]
    try:
        f = max(1, min(5, int(raw.get("formality"))))
    except (TypeError, ValueError):
        f = None
    return {
        "name": str(raw.get("name", "")).strip()[:120],
        "type": t,
        "colors": [str(c).lower().strip() for c in colors if str(c).strip()][:4],
        "pattern": str(raw.get("pattern", "")).lower().strip(),
        "material": str(raw.get("material", "")).lower().strip(),
        "formality": f,
        "seasons": [s.lower() for s in seasons if str(s).lower() in SEASONS],
        **({"size_fit": str(raw["size_fit"]).strip()[:80]} if raw.get("size_fit") else {}),
    }


def extract_attributes(jpeg: bytes, listing_context: str = "") -> dict:
    c = conf("vision")
    if not c["model"]:
        raise RuntimeError("no LLM model configured (Settings page)")
    url = c["base_url"].rstrip("/") + "/chat/completions"
    b64 = base64.b64encode(jpeg).decode()
    prompt_text = PROMPT
    if listing_context.strip():
        prompt_text += (
            "\n\nRetailer listing details (use for accurate product name, fabric/material composition, "
            "size_fit notes, and seasons, while verifying color/type/pattern with the image):\n"
            + listing_context.strip()[:2000]
        )
    body = {
        "model": c["model"],
        "temperature": 0.1,
        "max_tokens": 3000,  # reasoning models spend tokens thinking before the JSON
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": with_no_think(prompt_text, c)},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "garment", "strict": True, "schema": SCHEMA}},
    }
    timeout = c["timeout"]
    r = httpx.post(url, json=body, headers=_headers(c), timeout=timeout)
    if r.status_code == 400:  # backend rejects json_schema -> retry as plain prompt
        body.pop("response_format")
        r = httpx.post(url, json=body, headers=_headers(c), timeout=timeout)
    r.raise_for_status()
    content = r.json()["choices"][0]["message"].get("content") or ""
    if not content.strip():  # reasoning model ran out of tokens while thinking: retry with a bigger budget
        body["max_tokens"] = 8000
        r = httpx.post(url, json=body, headers=_headers(c), timeout=timeout)
        r.raise_for_status()
        content = r.json()["choices"][0]["message"].get("content") or ""
        if not content.strip():
            raise RuntimeError("model returned no answer (reasoning model out of tokens? try a non-thinking model or disable thinking in LM Studio)")
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S)
    return normalize(_extract_json(content))


def run_pipeline(original: bytes, listing_context: str = "") -> dict:
    """Returns {crop_jpeg, attrs, status, error, original_jpeg}."""
    s = get_settings()
    img = load_image(original)
    res = {"original_jpeg": to_jpeg(img, 90), "crop_jpeg": None, "attrs": {}, "status": "none", "error": ""}
    errors = []
    crop_img = None
    if _truthy(s["crop_enabled"]):
        try:
            crop_img = crop_item(img)
            res["crop_jpeg"] = to_jpeg(crop_img)
        except Exception as e:  # noqa: BLE001
            errors.append(f"crop: {e}")
    if _truthy(s["llm_enabled"]):
        try:
            small = (crop_img or img).copy()
            side = int(s["vision_max_side"] or 1024)
            small.thumbnail((side, side))
            res["attrs"] = extract_attributes(to_jpeg(small), listing_context=listing_context)
        except Exception as e:  # noqa: BLE001
            errors.append(f"attributes: {e}")
    ok_crop, ok_attrs = bool(res["crop_jpeg"]), bool(res["attrs"])
    res["status"] = "ok" if (ok_crop and ok_attrs) else "partial" if (ok_crop or ok_attrs) else ("failed" if errors else "none")
    res["error"] = "; ".join(errors)
    return res
