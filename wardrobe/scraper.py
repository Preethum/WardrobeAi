"""Retailer product page scraper: extracts structured metadata (JSON-LD Product, OpenGraph,
product meta tags, fabric/fit snippets, and image URLs) to enrich item ingestion."""
import html as _html
import json
import re
from urllib.parse import urljoin, urlparse

import httpx

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _clean_text(s: str) -> str:
    s = _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", s).strip()


def _meta(doc: str, *keys: str) -> str:
    for k in keys:
        ke = re.escape(k)
        for pat in (
            rf'<meta[^>]+(?:property|name|itemprop)=["\']{ke}["\'][^>]+content=["\']([^"\']+)["\']',
            rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name|itemprop)=["\']{ke}["\']',
        ):
            m = re.search(pat, doc, re.I)
            if m and m.group(1).strip():
                return _html.unescape(m.group(1).strip())
    return ""


def _iter_jsonld(doc: str):
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', doc, re.I | re.S):
        raw = m.group(1).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        stack = [data]
        while stack:
            cur = stack.pop()
            if isinstance(cur, list):
                stack.extend(cur)
            elif isinstance(cur, dict):
                yield cur
                if "@graph" in cur and isinstance(cur["@graph"], list):
                    stack.extend(cur["@graph"])


def _is_product(node: dict) -> bool:
    t = node.get("@type")
    types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
    return any("product" in str(x).lower() for x in types)


def _extract_images(val, base_url: str) -> list[str]:
    out = []
    if isinstance(val, str):
        out.append(urljoin(base_url, val))
    elif isinstance(val, dict):
        u = val.get("url") or val.get("contentUrl")
        if u:
            out.append(urljoin(base_url, u))
    elif isinstance(val, list):
        for x in val:
            out.extend(_extract_images(x, base_url))
    return out


def _parse_price(val) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"(\d+(?:[.,]\d{1,2})?)", str(val).replace(",", ""))
    return float(m.group(1)) if m else None


def _domain_brand(url: str) -> str:
    host = urlparse(url).hostname or ""
    host = re.sub(r"^www\.", "", host)
    parts = host.split(".")
    return parts[0].replace("-", " ").title() if parts and parts[0] else ""


def parse_listing_html(doc: str, url: str = "") -> dict:
    """Parse HTML from a retailer page into structured fields + LLM context."""
    info = {
        "name": "",
        "retailer_name": "",
        "price": None,
        "material": "",
        "color": "",
        "size_fit": "",
        "description": "",
        "image_urls": [],
    }

    # 1. JSON-LD Product schema
    for node in _iter_jsonld(doc):
        if not _is_product(node):
            continue
        info["name"] = info["name"] or _clean_text(str(node.get("name") or ""))
        brand = node.get("brand")
        if isinstance(brand, dict):
            brand = brand.get("name")
        elif isinstance(brand, list) and brand:
            brand = brand[0].get("name") if isinstance(brand[0], dict) else brand[0]
        if brand and not info["retailer_name"]:
            info["retailer_name"] = _clean_text(str(brand))
        if not info["material"] and node.get("material"):
            mat = node["material"]
            info["material"] = _clean_text(", ".join(mat) if isinstance(mat, list) else str(mat))
        if not info["color"] and node.get("color"):
            col = node["color"]
            info["color"] = _clean_text(", ".join(col) if isinstance(col, list) else str(col))
        if not info["description"] and node.get("description"):
            info["description"] = _clean_text(str(node["description"]))
        offers = node.get("offers")
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        if isinstance(offers, dict) and info["price"] is None:
            info["price"] = _parse_price(offers.get("price") or offers.get("lowPrice"))
        info["image_urls"].extend(_extract_images(node.get("image"), url))

    # 2. OpenGraph / Meta tags
    if not info["name"]:
        t_m = re.search(r"<title[^>]*>(.*?)</title>", doc, re.I | re.S)
        info["name"] = _meta(doc, "og:title", "twitter:title") or (_clean_text(t_m.group(1)) if t_m else "")
    if not info["retailer_name"]:
        info["retailer_name"] = _meta(doc, "og:site_name", "application-name") or _domain_brand(url)
    if info["price"] is None:
        info["price"] = _parse_price(_meta(doc, "product:price:amount", "og:price:amount", "price"))
    if not info["description"]:
        info["description"] = _meta(doc, "og:description", "description", "twitter:description")
    for img_meta in ("og:image", "og:image:secure_url", "twitter:image"):
        u = _meta(doc, img_meta)
        if u:
            info["image_urls"].append(urljoin(url, u))

    # Dedupe image URLs preserving order
    seen = set()
    info["image_urls"] = [u for u in info["image_urls"] if u and not (u in seen or seen.add(u))]

    # 3. Extract fabric composition & fit hints from visible body text
    body_clean = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", doc, flags=re.I | re.S)
    body_text = _clean_text(body_clean)
    if not info["material"]:
        fab = re.findall(
            r"\b\d{1,3}%\s*[a-zA-Z]+(?:\s+(?:cotton|wool|linen|silk|cashmere|polyester|nylon|elastane|spandex|viscose|rayon|leather|hemp|modal|lyocell|acrylic|denim|fleece|down))?\b",
            body_text,
            re.I,
        )
        if fab:
            info["material"] = ", ".join(dict.fromkeys(f.lower() for f in fab[:4]))
    fit_m = re.search(r"\b((?:relaxed|slim|regular|tailored|oversized|athletic|classic|straight|skinny|loose|true to size|runs small|runs large)\s*(?:fit)?)\b",
                      (info["description"] + " " + body_text[:4000]), re.I)
    if fit_m:
        info["size_fit"] = fit_m.group(1).strip().lower()

    # Clean product title suffix (e.g. "Oxford Shirt | Uniqlo US" -> "Oxford Shirt")
    if info["retailer_name"] and info["name"]:
        info["name"] = re.split(r"\s+[\|\-–—]\s+", info["name"])[0].strip()

    info["context_text"] = build_context_text(info, extra_text=body_text[:900])
    return info


def build_context_text(info: dict, extra_text: str = "") -> str:
    lines = []
    if info.get("name"):
        lines.append(f"Product title: {info['name']}")
    if info.get("retailer_name"):
        lines.append(f"Brand / Retailer: {info['retailer_name']}")
    if info.get("price") is not None:
        lines.append(f"Price: {info['price']}")
    if info.get("color"):
        lines.append(f"Listed color: {info['color']}")
    if info.get("material"):
        lines.append(f"Material / fabric: {info['material']}")
    if info.get("size_fit"):
        lines.append(f"Fit note: {info['size_fit']}")
    if info.get("description"):
        lines.append(f"Description: {info['description'][:600]}")
    if extra_text:
        lines.append(f"Page snippet: {extra_text[:600]}")
    return "\n".join(lines)[:2000]


def scrape_url(url: str, timeout: float = 20.0) -> dict:
    """Fetch a retailer product URL and extract metadata + image URLs."""
    r = httpx.get(url, follow_redirects=True, timeout=timeout, headers=HEADERS)
    r.raise_for_status()
    out = parse_listing_html(r.text, str(r.url))
    out["url"] = str(r.url)
    return out
