"""MCP front for Wardrobe. Thin wrapper over the same service layer as the REST API."""
import sys

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from . import analytics, catalog, config, db, picks, scraper, trips

# Bearer token protects the HTTP transport, so DNS-rebinding host checks are disabled
# (the container is reached by LAN/Tailscale hostnames).
mcp = FastMCP(
    "wardrobe",
    instructions=(
        "Personal closet & outfit platform. You can register items from a photo (file path, image URL, or base64) "
        "AND/OR a retailer product URL (which is automatically scraped for brand, title, price, fabric %, fit, and "
        "product images), inspect retailer URLs with wardrobe_scrape_url, edit/archive metadata, get weather-aware "
        "outfit picks, and build or browse worn outfits in Past Outfits."
    ),
    streamable_http_path="/",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _err(e: Exception) -> dict:
    return {"error": str(e)}


@mcp.tool()
def wardrobe_list_items(type: str | None = None, color: str | None = None, season: str | None = None,
                        favorite: bool | None = None, q: str | None = None, status: str | None = None,
                        limit: int = 50) -> list[dict]:
    """List closet items (default: active + draft; pass status='archived'|'sold'|'all' for others) as compact cards."""
    return [catalog.card(i) for i in catalog.list_items(type, color, season, favorite, q, status, limit)]


@mcp.tool()
def wardrobe_get_item(id: int) -> dict:
    """Full metadata for one item, including image URLs, retailer details, and wear count."""
    try:
        return catalog.get_item(id)
    except catalog.NotFound as e:
        return _err(e)


@mcp.tool()
def wardrobe_scrape_url(url: str) -> dict:
    """Pull product details (name, retailer_name/brand, price, material/fabric %, color, size_fit, description,
    and image_urls) from a retailer listing URL. Useful to inspect a link or preview metadata."""
    try:
        return scraper.scrape_url(url)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@mcp.tool()
def wardrobe_add_item(
    photo_path: str | None = None,
    photo_url: str | None = None,
    photo_base64: str | None = None,
    retailer_url: str | None = None,
    listing_text: str | None = None,
    name: str | None = None,
    type: str | None = None,
    size: str | None = None,
    size_fit: str | None = None,
    retailer_name: str | None = None,
    price: float | None = None,
    purchased_on: str | None = None,
    colors: list[str] | None = None,
    material: str | None = None,
    pattern: str | None = None,
    formality: int | None = None,
    seasons: list[str] | None = None,
    favorite: bool | None = None,
    notes: str | None = None,
    auto_activate: bool = False,
) -> dict:
    """Register a clothing item from any combination of:
    - an image (`photo_path` on local disk, `photo_url`, or `photo_base64` / data URI for remote HTTP MCP agents),
    - `size` (e.g. 'M', '32x32', 'US 10'),
    - `retailer_url` (automatically scraped for product name, brand/retailer_name, price, fabric/material %, fit,
      and product photo if no photo was supplied; if the site blocks bots and you already read the page, pass
      the page details in `listing_text`).
    Runs background-removal crop + LLM attribute extraction enriched with the listing details.
    Returns a 'draft' item by default so the user can confirm, or set `auto_activate=True` when the user wants it
    added straight to their active closet."""
    try:
        return catalog.add_item(
            photo_path=photo_path, photo_url=photo_url, photo_base64=photo_base64,
            retailer_url=retailer_url, listing_text=listing_text, auto_activate=auto_activate,
            name=name, type=type, size=size, size_fit=size_fit, retailer_name=retailer_name,
            price=price, purchased_on=purchased_on, colors=colors, material=material,
            pattern=pattern, formality=formality, seasons=seasons, favorite=favorite, notes=notes,
        )
    except Exception as e:  # noqa: BLE001
        return _err(e)


@mcp.tool()
def wardrobe_update_item(
    id: int, name: str | None = None, type: str | None = None, favorite: bool | None = None,
    status: str | None = None, size: str | None = None, size_fit: str | None = None,
    retailer_name: str | None = None, retailer_url: str | None = None, purchased_on: str | None = None,
    notes: str | None = None, price: float | None = None, colors: list[str] | None = None,
    material: str | None = None, pattern: str | None = None,
    formality: int | None = None, seasons: list[str] | None = None,
    confirm: bool = False,
) -> dict:
    """Update item fields. status: draft | active | archived | sold. Setting status to 'archived' or 'sold' REQUIRES confirm=true."""
    if status in ("archived", "sold") and not confirm:
        return {"error": f"setting status='{status}' requires confirm=true; ask the user first"}
    try:
        return catalog.update_item(
            id, name=name, type=type, favorite=favorite, status=status, size=size, size_fit=size_fit,
            retailer_name=retailer_name, retailer_url=retailer_url, purchased_on=purchased_on,
            notes=notes, price=price, colors=colors, material=material, pattern=pattern,
            formality=formality, seasons=seasons,
        )
    except (catalog.NotFound, catalog.Invalid) as e:
        return _err(e)


@mcp.tool()
def wardrobe_closet_summary() -> dict:
    """Counts by type/color/season and coverage gaps (e.g. 'no winter outerwear')."""
    return catalog.closet_summary()


@mcp.tool()
def wardrobe_get_picks(occasion: str | None = None, date: str | None = None, constraints: str | None = None,
                       must_include_ids: list[int] | None = None, count: int = 3) -> dict:
    """Outfit suggestions from the closet for an occasion/date (YYYY-MM-DD, default today), using the weather
    for the configured location. constraints is free text, e.g. 'no jeans, no sneakers'; must_include_ids forces
    specific items (e.g. a belt). Returns outfits with rationale and item cards; call wardrobe_pick_feedback
    afterwards to record what the user liked (accepted=True also logs it to Past Outfits)."""
    try:
        return picks.compact(picks.get_picks(occasion, date, constraints, must_include_ids, None, count))
    except (catalog.NotFound, catalog.Invalid) as e:
        return _err(e)


@mcp.tool()
def wardrobe_pick_feedback(pick_id: int, accepted: bool, outfit_index: int | None = None) -> dict:
    """Record whether the user accepted (wore/liked) or rejected an outfit from wardrobe_get_picks.
    When accepted=True, the outfit is also saved into Past Outfits."""
    try:
        return picks.feedback(pick_id, accepted, outfit_index)
    except (catalog.NotFound, catalog.Invalid) as e:
        return _err(e)


@mcp.tool()
def wardrobe_log_outfit(item_ids: list[int], worn_date: str | None = None, occasion: str = "",
                        name: str = "", notes: str = "") -> dict:
    """Build / log a custom or worn outfit into Past Outfits (worn_date YYYY-MM-DD defaults to today)."""
    try:
        o = picks.log_outfit(item_ids, worn_date=worn_date, occasion=occasion, name=name, notes=notes, source="agent")
        out = picks.compact_outfit(o)
        if "structure_note" in o:
            out["structure_note"] = o["structure_note"]
        return out
    except (catalog.NotFound, catalog.Invalid) as e:
        return _err(e)


@mcp.tool()
def wardrobe_list_outfits(q: str | None = None, item_id: int | None = None, limit: int = 30) -> list[dict]:
    """List Past Outfits (worn/logged outfit history), newest first. Filter by search query `q` or `item_id`."""
    return [picks.compact_outfit(o) for o in picks.list_outfits(q=q, item_id=item_id, limit=limit)]


@mcp.tool()
def wardrobe_delete_outfit(id: int, confirm: bool = False) -> dict:
    """Delete a Past Outfits history entry. REQUIRES confirm=true."""
    if not confirm:
        return {"error": "deleting a logged outfit requires confirm=true; ask the user first"}
    try:
        return picks.delete_outfit(id)
    except catalog.NotFound as e:
        return _err(e)


@mcp.tool()
def wardrobe_analytics(neglected_days: int = 60) -> dict:
    """Closet analytics: Cost-Per-Wear (CPW), total wardrobe value, utilization %, best-value & most-worn MVPs,
    highest-CPW splurges, neglected items (unworn or not worn in >= neglected_days), and brand/type breakdowns."""
    return analytics.compact_analytics(analytics.compute_analytics(neglected_days=neglected_days))


@mcp.tool()
def wardrobe_create_packing_list(
    destination: str = "",
    start_date: str | None = None,
    days: int = 3,
    occasions: str = "",
    luggage: str = "carry-on",
    constraints: str = "",
    name: str = "",
) -> dict:
    """Generate and save a weather-aware Travel Capsule Packing List for a trip.
    - `destination`: city/location (geocoded via Open-Meteo for forecast).
    - `start_date`: YYYY-MM-DD (defaults to today); `days`: 1-14.
    - `occasions`: e.g. '2 work days, 1 nice dinner, 1 casual travel day'.
    - `luggage`: 'carry-on' (tight capsule reusing shoes/layers/bottoms) or 'checked'.
    - `constraints`: optional free text, e.g. 'no jeans'.
    Returns capsule garments to pack, essentials checklist, and a day-by-day outfit plan."""
    try:
        return trips.compact_trip(trips.create_packing_list(
            destination=destination, start_date=start_date, days=days,
            occasions=occasions, luggage=luggage, constraints=constraints, name=name,
        ))
    except (catalog.NotFound, catalog.Invalid) as e:
        return _err(e)


@mcp.tool()
def wardrobe_list_packing_lists(limit: int = 20) -> list[dict]:
    """List saved travel packing lists, newest first."""
    return [trips.compact_trip(t) for t in trips.list_packing_lists(limit=limit)]


@mcp.tool()
def wardrobe_get_packing_list(id: int) -> dict:
    """Get a saved travel packing list (capsule items, packed checkoffs, extras, and day-by-day outfit plan)."""
    try:
        return trips.compact_trip(trips.get_packing_list(id))
    except catalog.NotFound as e:
        return _err(e)


@mcp.tool()
def wardrobe_update_packing_list(
    id: int,
    checked_ids: list[int] | None = None,
    extras: list[dict] | None = None,
    name: str | None = None,
    notes: str | None = None,
) -> dict:
    """Update a saved packing list (e.g. mark item IDs as packed in `checked_ids` or update `extras` checkoffs)."""
    try:
        return trips.compact_trip(trips.update_packing_list(id, checked_ids=checked_ids, extras=extras, name=name, notes=notes))
    except (catalog.NotFound, catalog.Invalid) as e:
        return _err(e)


@mcp.tool()
def wardrobe_delete_packing_list(id: int, confirm: bool = False) -> dict:
    """Delete a saved packing list. REQUIRES confirm=true."""
    if not confirm:
        return {"error": "deleting a packing list requires confirm=true; ask the user first"}
    try:
        return trips.delete_packing_list(id)
    except catalog.NotFound as e:
        return _err(e)


@mcp.resource("wardrobe://item/{id}/crop", mime_type="image/jpeg")
def item_crop(id: int) -> bytes:
    """Cropped product-style image of an item."""
    item = catalog.get_item(id)
    return (config.photos_dir() / (item["crop_file"] or item["original_file"])).read_bytes()


def serve_stdio():
    db.init_db()
    mcp.run("stdio")


def main():
    args = sys.argv[1:]
    if args[:1] == ["serve"]:
        serve_stdio()
    else:
        print("usage: wardrobe-mcp serve", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
