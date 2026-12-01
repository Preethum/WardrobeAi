"""MCP front for Wardrobe. Thin wrapper over the same service layer as the REST API."""
import sys

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from . import analytics, catalog, config, db, picks, scraper, trips, vision

# Bearer token protects the HTTP transport, so DNS-rebinding host checks are disabled
# (the container is reached by LAN/Tailscale hostnames).
mcp = FastMCP(
    "wardrobe",
    instructions=(
        "Personal closet & outfit platform. You have FULL control over adding, editing, replacing photos, "
        "re-cropping/re-analyzing, enriching from retailer URLs, clearing fields, bulk-updating, archiving, "
        "marking sold, and permanently deleting items, as well as building/editing outfits, analytics, and travel capsules."
    ),
    streamable_http_path="/",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _err(e: Exception) -> dict:
    return {"error": str(e)}


def _needs_confirm(confirm: bool) -> bool:
    return vision._truthy(vision.get_settings().get("mcp_require_confirm", "false")) and not confirm


@mcp.tool()
def wardrobe_list_items(type: str | None = None, color: str | None = None, season: str | None = None,
                        favorite: bool | None = None, q: str | None = None, status: str | None = None,
                        full: bool = False, limit: int = 50) -> list[dict]:
    """List closet items (default: active + draft; pass status='archived'|'sold'|'all' for others).
    Set `full=True` to return every item field instead of compact cards."""
    rows = catalog.list_items(type, color, season, favorite, q, status, limit)
    return rows if full else [catalog.card(i) for i in rows]


@mcp.tool()
def wardrobe_get_item(id: int) -> dict:
    """Full metadata for one item, including image URLs, original/crop filenames, retailer details, and wear count."""
    try:
        return catalog.get_item(id)
    except catalog.NotFound as e:
        return _err(e)


@mcp.tool()
def wardrobe_scrape_url(url: str) -> dict:
    """Pull product details (name, retailer_name/brand, price, material/fabric %, color, size_fit, description,
    and image_urls) from a retailer listing URL."""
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
    auto_activate: bool = True,
) -> dict:
    """Register a clothing item from any combination of:
    - an image (`photo_path`, `photo_url`, or `photo_base64` / data URI),
    - `size` (e.g. 'M', '32x32', 'US 10'),
    - `retailer_url` (auto-scraped for title, brand, price, fabric %, fit, and product photo; pass `listing_text` if you read the page yourself).
    Defaults `auto_activate=True` (set `auto_activate=False` if you want to stage as a 'draft' first)."""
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
    id: int,
    name: str | None = None,
    type: str | None = None,
    favorite: bool | None = None,
    status: str | None = None,
    size: str | None = None,
    size_fit: str | None = None,
    retailer_name: str | None = None,
    retailer_url: str | None = None,
    purchased_on: str | None = None,
    notes: str | None = None,
    price: float | None = None,
    colors: list[str] | None = None,
    material: str | None = None,
    pattern: str | None = None,
    formality: int | None = None,
    seasons: list[str] | None = None,
    clear_fields: list[str] | None = None,
    photo_path: str | None = None,
    photo_url: str | None = None,
    photo_base64: str | None = None,
    pull_photo_from_retailer: bool = False,
    run_crop: bool = True,
    reanalyze: bool = False,
    use_original_photo: bool = False,
    scrape_retailer_url: bool = False,
    listing_text: str | None = None,
    confirm: bool = False,
) -> dict:
    """Full item editor — modify any field, clear fields, replace the photo, fix crops, or enrich from a retailer link:
    - Metadata: `name`, `type`, `colors`, `pattern`, `material`, `formality` (1-5), `seasons` (spring/summer/fall/winter),
      `size`, `size_fit`, `retailer_name`, `retailer_url`, `price`, `purchased_on` (YYYY-MM-DD), `notes`, `favorite`,
      `status` ('draft' | 'active' | 'archived' | 'sold').
    - `clear_fields`: list of field names to wipe/reset (e.g. ['price', 'formality', 'notes', 'size_fit', 'crop_file']).
    - Replace photo: pass `photo_path`, `photo_url`, `photo_base64`, or `pull_photo_from_retailer=True` (set `run_crop=False`
      to skip background removal, or `reanalyze=True` to re-run vision LLM attribute extraction).
    - `use_original_photo=True`: discard a bad background crop and display the uncropped original photo.
    - `scrape_retailer_url=True`: scrape `retailer_url` and populate brand, price, fabric %, fit, and title."""
    if status in ("archived", "sold") and _needs_confirm(confirm):
        return {"error": f"setting status='{status}' requires confirm=true; ask the user first"}
    try:
        return catalog.update_item(
            id, clear_fields=clear_fields,
            photo_path=photo_path, photo_url=photo_url, photo_base64=photo_base64,
            pull_photo_from_retailer=pull_photo_from_retailer, run_crop=run_crop,
            reanalyze=reanalyze, use_original_photo=use_original_photo,
            scrape_retailer_url=scrape_retailer_url, listing_text=listing_text,
            name=name, type=type, favorite=favorite, status=status, size=size, size_fit=size_fit,
            retailer_name=retailer_name, retailer_url=retailer_url, purchased_on=purchased_on,
            notes=notes, price=price, colors=colors, material=material, pattern=pattern,
            formality=formality, seasons=seasons,
        )
    except Exception as e:  # noqa: BLE001
        return _err(e)


@mcp.tool()
def wardrobe_bulk_update_items(
    ids: list[int],
    type: str | None = None,
    favorite: bool | None = None,
    status: str | None = None,
    size: str | None = None,
    size_fit: str | None = None,
    retailer_name: str | None = None,
    colors: list[str] | None = None,
    material: str | None = None,
    pattern: str | None = None,
    formality: int | None = None,
    seasons: list[str] | None = None,
    notes: str | None = None,
    clear_fields: list[str] | None = None,
    confirm: bool = False,
) -> dict:
    """Batch-edit multiple closet items at once (e.g. activate drafts, tag seasons, normalize brand names, or archive items)."""
    if status in ("archived", "sold") and _needs_confirm(confirm):
        return {"error": f"bulk setting status='{status}' requires confirm=true; ask the user first"}
    try:
        updated = catalog.bulk_update_items(
            ids, clear_fields=clear_fields, type=type, favorite=favorite, status=status,
            size=size, size_fit=size_fit, retailer_name=retailer_name, colors=colors,
            material=material, pattern=pattern, formality=formality, seasons=seasons, notes=notes,
        )
        return {"updated_count": len(updated), "items": [catalog.card(i) for i in updated]}
    except (catalog.NotFound, catalog.Invalid) as e:
        return _err(e)


@mcp.tool()
def wardrobe_reprocess_item(
    id: int,
    recrop: bool = True,
    reanalyze: bool = True,
    listing_text: str | None = None,
    overwrite_fields: bool = True,
) -> dict:
    """Re-run background-removal cropping (`recrop=True`) and/or vision LLM attribute extraction (`reanalyze=True`)
    on an existing item's stored original photo. Set `overwrite_fields=False` to only fill blank/missing attributes
    without overwriting user-edited fields."""
    try:
        return catalog.recrop_item(id, reanalyze=reanalyze, recrop=recrop,
                                   listing_text=listing_text, overwrite_fields=overwrite_fields)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@mcp.tool()
def wardrobe_delete_item(id: int, permanent: bool = False, confirm: bool = False) -> dict:
    """Archive an item (`permanent=False`) or permanently delete it from SQLite and remove its photo files (`permanent=True`)."""
    if _needs_confirm(confirm):
        return {"error": "deleting an item requires confirm=true; ask the user first"}
    try:
        return catalog.delete_item(id, permanent=permanent)
    except catalog.NotFound as e:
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
def wardrobe_update_outfit(
    id: int,
    name: str | None = None,
    worn_date: str | None = None,
    occasion: str | None = None,
    notes: str | None = None,
    item_ids: list[int] | None = None,
) -> dict:
    """Edit an existing Past Outfits entry (rename, change date/occasion/notes, or swap items)."""
    try:
        return picks.compact_outfit(picks.update_outfit(
            id, name=name, worn_date=worn_date, occasion=occasion, notes=notes, item_ids=item_ids,
        ))
    except (catalog.NotFound, catalog.Invalid) as e:
        return _err(e)


@mcp.tool()
def wardrobe_list_outfits(q: str | None = None, item_id: int | None = None, limit: int = 30) -> list[dict]:
    """List Past Outfits (worn/logged outfit history), newest first. Filter by search query `q` or `item_id`."""
    return [picks.compact_outfit(o) for o in picks.list_outfits(q=q, item_id=item_id, limit=limit)]


@mcp.tool()
def wardrobe_delete_outfit(id: int, confirm: bool = False) -> dict:
    """Delete a Past Outfits history entry."""
    if _needs_confirm(confirm):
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
    """Generate and save a weather-aware Travel Capsule Packing List for a trip."""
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
    """Delete a saved packing list."""
    if _needs_confirm(confirm):
        return {"error": "deleting a packing list requires confirm=true; ask the user first"}
    try:
        return trips.delete_packing_list(id)
    except catalog.NotFound as e:
        return _err(e)


@mcp.resource("wardrobe://item/{id}/crop", mime_type="image/jpeg")
def item_crop(id: int) -> bytes:
    """Cropped product-style image of an item (falls back to original if uncropped)."""
    item = catalog.get_item(id)
    return (config.photos_dir() / (item["crop_file"] or item["original_file"])).read_bytes()


@mcp.resource("wardrobe://item/{id}/original", mime_type="image/jpeg")
def item_original(id: int) -> bytes:
    """Uncropped raw original photo of an item."""
    item = catalog.get_item(id)
    return (config.photos_dir() / item["original_file"]).read_bytes()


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
