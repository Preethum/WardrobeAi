import hmac
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import analytics, backup, catalog, config, db, picks, scraper, trips, vision
from .mcp_server import mcp

STATIC = Path(__file__).parent / "static"


def effective_mcp_token() -> str:
    return config.MCP_TOKEN or vision.get_settings().get("mcp_token", "")


class BearerMCP:
    """ASGI wrapper: Bearer-token auth in front of the streamable-HTTP MCP app."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            token = effective_mcp_token()
            hdr = dict(scope["headers"]).get(b"authorization", b"").decode()
            if not token:
                resp = JSONResponse({"error": "MCP_TOKEN not configured; HTTP MCP disabled"}, 503)
            elif not hmac.compare_digest(hdr, f"Bearer {token}"):
                resp = JSONResponse({"error": "unauthorized"}, 401, headers={"WWW-Authenticate": "Bearer"})
            else:
                return await self.app(scope, receive, send)
            return await resp(scope, receive, send)
        return await self.app(scope, receive, send)


def create_app() -> FastAPI:
    mcp_asgi = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app):
        db.init_db()
        config.photos_dir()
        try:
            backup.auto_backup()
        except Exception:  # noqa: BLE001 - never block startup on a backup problem
            pass
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Wardrobe", lifespan=lifespan)

    @app.exception_handler(catalog.NotFound)
    async def _nf(_, e):
        return JSONResponse({"detail": str(e)}, 404)

    @app.exception_handler(backup.BadBackup)
    async def _bad(_, e):
        return JSONResponse({"detail": str(e)}, 422)

    @app.exception_handler(catalog.Invalid)
    async def _inv(_, e):
        return JSONResponse({"detail": str(e)}, 422)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    # ---- items & listing scraper ----
    @app.post("/api/scrape")
    def scrape_listing(body: dict = Body(...)):
        url = (body.get("url") or "").strip()
        if not url:
            raise catalog.Invalid("url is required")
        try:
            return scraper.scrape_url(url)
        except Exception as e:  # noqa: BLE001
            raise catalog.Invalid(f"could not fetch listing: {e}") from e

    @app.post("/api/items")
    def create_item(
        photo: UploadFile = File(None), photo_url: str = Form(""), name: str = Form(""),
        size: str = Form(""), size_fit: str = Form(""), retailer_name: str = Form(""),
        retailer_url: str = Form(""), purchased_on: str = Form(""), notes: str = Form(""),
        price: str = Form(""), favorite: bool = Form(False), listing_text: str = Form(""),
        run_vision: bool = Form(True),
    ):
        data = photo.file.read() if (photo and photo.filename) else None
        return catalog.add_item(
            photo=data, photo_url=photo_url or None, name=name, size=size, size_fit=size_fit,
            retailer_name=retailer_name, retailer_url=retailer_url, purchased_on=purchased_on,
            notes=notes, price=price, favorite=favorite or None, listing_text=listing_text or None,
            run_vision=run_vision,
        )

    @app.get("/api/items")
    def items(type: str = None, color: str = None, season: str = None, favorite: bool = None,
              q: str = None, status: str = None, limit: int = 200):
        return catalog.list_items(type, color, season, favorite, q, status, limit)

    @app.get("/api/items/{item_id}")
    def item(item_id: int):
        return catalog.get_item(item_id)

    @app.patch("/api/items/{item_id}")
    def patch_item(item_id: int, body: dict = Body(...)):
        return catalog.update_item(item_id, **body)

    @app.post("/api/items/bulk")
    def bulk_items(body: dict = Body(...)):
        ids = body.pop("ids", None) or []
        return catalog.bulk_update_items(ids, **body)

    @app.post("/api/items/{item_id}/photo")
    def replace_item_photo(
        item_id: int,
        photo: UploadFile = File(...),
        run_crop: bool = Form(True),
        reanalyze: bool = Form(False),
    ):
        return catalog.update_item(item_id, photo=photo.file.read(), run_crop=run_crop, reanalyze=reanalyze)

    @app.delete("/api/items/{item_id}")
    def delete_item(item_id: int, permanent: bool = False):
        return catalog.delete_item(item_id, permanent=permanent)

    @app.post("/api/items/{item_id}/recrop")
    def recrop(item_id: int, reanalyze: bool = True, recrop: bool = True, overwrite_fields: bool = True):
        return catalog.recrop_item(item_id, reanalyze=reanalyze, recrop=recrop, overwrite_fields=overwrite_fields)

    @app.get("/api/summary")
    def summary():
        return catalog.closet_summary()

    # ---- settings ----
    def _mask(s: dict) -> dict:
        for k in config.SECRET_KEYS:
            s[k] = "***" if s[k] else ""
        return s

    def _drop_masked(body: dict) -> dict:
        for k in config.SECRET_KEYS:
            if body.get(k) == "***":
                body.pop(k)
        return body

    @app.get("/api/settings")
    def get_settings():
        out = _mask(vision.get_settings())
        out["mcp_http_enabled"] = bool(effective_mcp_token())
        out["mcp_from_env"] = bool(config.MCP_TOKEN)
        return out

    @app.put("/api/settings")
    def put_settings(body: dict = Body(...)):
        cur = vision.get_settings()
        merged = {**cur, **body}
        if any(k in body for k in ("temp_winter_max_c", "temp_cool_max_c", "temp_mild_max_c")):
            try:
                tw, tc, tm = float(merged["temp_winter_max_c"]), float(merged["temp_cool_max_c"]), float(merged["temp_mild_max_c"])
            except (TypeError, ValueError) as e:
                raise catalog.Invalid("season thresholds must be numbers") from e
            if not (tw < tc < tm):
                raise catalog.Invalid("season thresholds must satisfy winter < cool < mild")
        if "vision_max_side" in body:
            try:
                ms = int(body["vision_max_side"])
            except (TypeError, ValueError) as e:
                raise catalog.Invalid("vision_max_side must be an integer") from e
            if not (256 <= ms <= 2048):
                raise catalog.Invalid("vision_max_side must be between 256 and 2048")
        if "weather_location" in body and body["weather_location"] != cur["weather_location"]:
            body = {**body, "weather_lat": "", "weather_lon": ""}
        return _mask(vision.save_settings(_drop_masked(body)))

    @app.post("/api/settings/test")
    def test_settings(body: dict = Body(default={})):
        """Test connection using (optionally unsaved) values; body.role = 'vision' | 'stylist'."""
        role = body.pop("role", "vision")
        if body:
            vision.save_settings(_drop_masked(body))
        try:
            return {"ok": True, "models": vision.list_models(role)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e), "models": []}

    # ---- backup / restore (M4) ----
    @app.get("/api/backup")
    def download_backup():
        import os, tempfile, time
        from starlette.background import BackgroundTask
        fd, name = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        tmp = Path(name)
        backup.export_zip(tmp)
        return FileResponse(tmp, media_type="application/zip", filename=f"wardrobe-backup-{time.strftime('%Y%m%d-%H%M')}.zip",
                            background=BackgroundTask(lambda: tmp.unlink(missing_ok=True)))

    @app.post("/api/restore")
    def restore(file: UploadFile = File(...)):
        return backup.restore_zip(file.file.read())

    @app.get("/api/prefs/learned")
    def learned():
        return picks.learned_preferences()

    # ---- picks / weather / prefs (M3) ----
    @app.post("/api/picks")
    def make_picks(body: dict = Body(default={})):
        return picks.get_picks(body.get("occasion"), body.get("date"), body.get("constraints"),
                               body.get("must_include"), body.get("exclude_types"), body.get("count", 3))

    @app.post("/api/picks/{pick_id}/feedback")
    def pick_feedback(pick_id: int, body: dict = Body(...)):
        if "accepted" not in body:
            raise catalog.Invalid("accepted (bool) is required")
        return picks.feedback(pick_id, bool(body["accepted"]), body.get("outfit_index"),
                              log_worn=body.get("log_worn", True))

    # ---- past outfits & outfit builder ----
    @app.get("/api/outfits")
    def get_outfits(q: str = None, item_id: int = None, limit: int = 100):
        return picks.list_outfits(q=q, item_id=item_id, limit=limit)

    @app.post("/api/outfits")
    def create_outfit(body: dict = Body(...)):
        return picks.log_outfit(
            body.get("item_ids") or [], worn_date=body.get("worn_date"),
            occasion=body.get("occasion", ""), name=body.get("name", ""),
            notes=body.get("notes", ""), source=body.get("source", "manual"),
        )

    @app.patch("/api/outfits/{outfit_id}")
    def patch_outfit(outfit_id: int, body: dict = Body(...)):
        return picks.update_outfit(outfit_id, **body)

    @app.delete("/api/outfits/{outfit_id}")
    def remove_outfit(outfit_id: int):
        return picks.delete_outfit(outfit_id)

    # ---- analytics (cost-per-wear & neglected items) ----
    @app.get("/api/analytics")
    def get_analytics(neglected_days: int = 60):
        return analytics.compute_analytics(neglected_days=neglected_days)

    # ---- travel packing lists & capsule generator ----
    @app.get("/api/trips")
    def get_trips(limit: int = 30):
        return trips.list_packing_lists(limit=limit)

    @app.post("/api/trips")
    def post_trip(body: dict = Body(...)):
        return trips.create_packing_list(
            destination=body.get("destination", ""),
            start_date=body.get("start_date"),
            days=body.get("days", 3),
            occasions=body.get("occasions", ""),
            luggage=body.get("luggage", "carry-on"),
            constraints=body.get("constraints", ""),
            name=body.get("name", ""),
        )

    @app.get("/api/trips/{trip_id}")
    def get_trip(trip_id: int):
        return trips.get_packing_list(trip_id)

    @app.patch("/api/trips/{trip_id}")
    def patch_trip(trip_id: int, body: dict = Body(...)):
        return trips.update_packing_list(trip_id, **body)

    @app.delete("/api/trips/{trip_id}")
    def remove_trip(trip_id: int):
        return trips.delete_packing_list(trip_id)

    @app.get("/api/weather")
    def weather(date: str = None):
        w = picks.get_weather(date)
        if not w:
            raise HTTPException(404, "weather unavailable (set a location in Settings, or date out of forecast range)")
        return w

    PREF_KEYS = ("weather_location", "units", "style_notes")

    @app.get("/api/prefs")
    def get_prefs():
        s = vision.get_settings()
        return {k: s[k] for k in PREF_KEYS}

    @app.put("/api/prefs")
    def put_prefs(body: dict = Body(...)):
        new = {k: body[k] for k in PREF_KEYS if k in body}
        if "units" in new and new["units"] not in ("C", "F"):
            raise catalog.Invalid("units must be C or F")
        if "weather_location" in new and new["weather_location"] != vision.get_settings()["weather_location"]:
            new.update(weather_lat="", weather_lon="")  # force re-geocoding
        s = vision.save_settings(new)
        return {k: s[k] for k in PREF_KEYS}

    # ---- static + photos + mcp ----
    app.mount("/mcp", BearerMCP(mcp_asgi))
    app.mount("/photos", StaticFiles(directory=str(config.photos_dir()), check_dir=False), name="photos")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/", StaticFiles(directory=str(STATIC)), name="static")
    return app


app = create_app()
