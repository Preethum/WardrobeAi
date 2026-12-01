"""Retailer product page scraper: extracts structured metadata via Shopify Product JSON
endpoints, Schema.org JSON-LD Product, OpenGraph/meta tags, and fabric/fit text, with
in-memory TTL caching and polite 429 Retry-After handling."""
import html as _html
import json
import re
import time
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-US,en;q=0.9",
}

CACHE_TTL = 900.0  # 15 minutes
_SCRAPE_CACHE: dict[str, tuple[float, dict]] = {}
_BYTES_CACHE: dict[str, tuple[float, bytes]] = {}

FIBER_NOUNS = (
    "cotton|wool|merino|linen|silk|cashmere|polyester|nylon|elastane|spandex|lycra|"
    "viscose|rayon|leather|suede|canvas|hemp|modal|lyocell|tencel|acrylic|denim|"
    "fleece|down|polyamide|polyurethane|neoprene|silicone|webbing|cordura"
)
FIBER_PCT_RE = re.compile(
    rf"\b\d{{1,3}}%\s*(?:(?:organic|recycled|supima|pima|merino|mulberry|genuine|full-grain|stretch|woven|knit)\s+)?(?:{FIBER_NOUNS})\b",
    re.I,
)
MATERIAL_PHRASE_RE = re.compile(
    r"\b(full-grain leather|genuine leather|top-grain leather|italian leather|suede|"
    r"merino wool|cashmere|supima cotton|organic cotton|linen|selvedge denim|corduroy|"
    r"nylon webbing|stretch webbing|gore-tex|ripstop nylon)\b",
    re.I,
)
FIT_RE = re.compile(
    r"\b((?:relaxed|slim|regular|tailored|oversized|athletic|classic|straight|skinny|loose)\s+fit|"
    r"true to size|runs small|runs large)\b",
    re.I,
)


def clear_cache():
    _SCRAPE_CACHE.clear()
    _BYTES_CACHE.clear()


def _backoff(resp, attempt: int) -> float:
    try:
        return min(3.0, max(0.5, float(resp.headers.get("Retry-After", ""))))
    except (ValueError, TypeError):
        return 0.8 * (attempt + 1)


def _get_curl_cffi(url: str, timeout: float, hdrs: dict):
    """Chrome TLS/HTTP2 fingerprint impersonation; defeats bot walls that 429 plain Python clients."""
    from curl_cffi import requests as creq  # optional dependency
    last = None
    for attempt in range(2):
        r = creq.get(url, impersonate="chrome", timeout=timeout, headers=hdrs, allow_redirects=True)
        last = r
        if r.status_code not in (429, 502, 503, 504):
            break
        if attempt == 0:
            time.sleep(_backoff(r, attempt))
    return last


def _get_httpx(url: str, timeout: float, hdrs: dict):
    use_h2 = urlparse(url).scheme == "https"
    with httpx.Client(http2=use_h2, follow_redirects=True, timeout=timeout, headers=hdrs) as client:
        last = None
        for attempt in range(2):
            r = client.get(url)
            last = r
            if r.status_code not in (429, 502, 503, 504):
                break
            if attempt == 0:
                time.sleep(_backoff(r, attempt))
        return last


def _http_get(url: str, timeout: float = 20.0, accept: str | None = None):
    """GET via Chrome-impersonating transport first (curl_cffi), then plain httpx.
    Returns the first non-error response, otherwise raises for the last error status."""
    hdrs = dict(HEADERS)
    if accept:
        hdrs["Accept"] = accept
    transports = []
    try:
        import curl_cffi  # noqa: F401
        transports.append(_get_curl_cffi)
    except ImportError:
        pass
    transports.append(_get_httpx)

    last_resp, last_exc = None, None
    for fn in transports:
        try:
            r = fn(url, timeout, hdrs)
        except Exception as e:  # noqa: BLE001 - network/TLS error; try next transport
            last_exc = e
            continue
        if r.status_code < 400:
            return r
        last_resp = r
    if last_resp is not None:
        last_resp.raise_for_status()
    raise last_exc or RuntimeError("request failed")


def fetch_bytes(url: str, timeout: float = 25.0) -> bytes:
    """Download image/binary bytes with TTL cache and 429 Retry-After handling."""
    now = time.time()
    cached = _BYTES_CACHE.get(url)
    if cached and now - cached[0] < CACHE_TTL:
        return cached[1]
    r = _http_get(url, timeout=timeout, accept="image/avif,image/webp,image/apng,image/*,*/*;q=0.8")
    _BYTES_CACHE[url] = (now, r.content)
    return r.content


def _clean_text(s: str) -> str:
    s = _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", s).strip()


def _extract_material(text: str) -> str:
    pcts = [m.group(0).lower() for m in FIBER_PCT_RE.finditer(text)]
    if pcts:
        return ", ".join(dict.fromkeys(pcts[:4]))
    phrases = [m.group(1).lower() for m in MATERIAL_PHRASE_RE.finditer(text)]
    if phrases:
        return ", ".join(dict.fromkeys(phrases[:3]))
    return ""


def _extract_fit(text: str) -> str:
    m = FIT_RE.search(text)
    return m.group(1).strip().lower() if m else ""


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


def _try_shopify_json(url: str, timeout: float = 15.0) -> dict | None:
    """If URL follows `/products/<handle>` (Shopify storefront pattern), query Shopify's
    public `/products/<handle>.json` endpoint first to avoid heavy HTML rate limits."""
    parsed = urlparse(url)
    m = re.search(r"/products/([a-zA-Z0-9_-]+)", parsed.path)
    if not m or not parsed.scheme.startswith("http"):
        return None
    handle = m.group(1)
    json_url = f"{parsed.scheme}://{parsed.netloc}/products/{handle}.json"
    try:
        r = _http_get(json_url, timeout=timeout, accept="application/json")
        prod = r.json().get("product")
        if not isinstance(prod, dict):
            return None
    except Exception:  # noqa: BLE001 - not a Shopify store or .json disabled; fall back to HTML
        return None

    variants = prod.get("variants") or []
    q_var = (parse_qs(parsed.query).get("variant") or [None])[0]
    chosen_var = next((v for v in variants if str(v.get("id")) == str(q_var)), variants[0] if variants else {})

    price = _parse_price(chosen_var.get("price"))
    body_text = _clean_text(prod.get("body_html") or "")
    tags_raw = prod.get("tags") or ""
    tags_str = ", ".join(tags_raw) if isinstance(tags_raw, list) else str(tags_raw)

    # Extract color from Color option, tags (e.g. color:Navy / webbing:Black), or title suffix
    color = ""
    options = prod.get("options") or []
    for idx, opt in enumerate(options, start=1):
        if str(opt.get("name", "")).lower() in ("color", "colour", "colorway"):
            color = str(chosen_var.get(f"option{idx}") or (opt.get("values") or [""])[0])
            break
    if not color:
        tag_col = re.search(r"\b(?:color|colour|webbing|buckle):([a-zA-Z /]+)", tags_str, re.I)
        if tag_col:
            color = tag_col.group(1).strip()

    images = []
    # Prefer variant-specific image first if present
    var_img_id = chosen_var.get("image_id")
    for img in prod.get("images") or []:
        src = img.get("src") if isinstance(img, dict) else img
        if src:
            full_u = urljoin(url, str(src))
            if var_img_id and isinstance(img, dict) and img.get("id") == var_img_id:
                images.insert(0, full_u)
            else:
                images.append(full_u)
    seen = set()
    images = [u for u in images if not (u in seen or seen.add(u))]

    combined_txt = f"{body_text} {tags_str}"
    vendor = _clean_text(str(prod.get("vendor") or "")) or _domain_brand(url)
    info = {
        "name": _clean_text(str(prod.get("title") or "")),
        "retailer_name": vendor,
        "price": price,
        "material": _extract_material(combined_txt),
        "color": color,
        "size_fit": _extract_fit(combined_txt),
        "description": body_text,
        "image_urls": images,
        "url": url,
    }
    extra = f"Product type: {prod.get('product_type', '')}. Tags: {tags_str[:300]}"
    info["context_text"] = build_context_text(info, extra_text=extra)
    return info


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

    seen = set()
    info["image_urls"] = [u for u in info["image_urls"] if u and not (u in seen or seen.add(u))]

    # 3. Extract fabric composition & fit hints from visible body text
    body_clean = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", doc, flags=re.I | re.S)
    body_text = _clean_text(body_clean)
    if not info["material"]:
        info["material"] = _extract_material(info["description"] + " " + body_text[:6000])
    info["size_fit"] = _extract_fit(info["description"] + " " + body_text[:4000])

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
    """Fetch a retailer product URL (using Shopify JSON API when available, with TTL cache
    and 429 Retry-After backoff) and extract metadata + image URLs."""
    key = url.strip()
    now = time.time()
    cached = _SCRAPE_CACHE.get(key)
    if cached and now - cached[0] < CACHE_TTL:
        return dict(cached[1])

    shop = _try_shopify_json(key, timeout=timeout)
    if shop and (shop.get("name") or shop.get("image_urls")):
        _SCRAPE_CACHE[key] = (now, shop)
        return dict(shop)

    r = _http_get(key, timeout=timeout)
    out = parse_listing_html(r.text, str(r.url))
    out["url"] = str(r.url)
    _SCRAPE_CACHE[key] = (now, out)
    return dict(out)
