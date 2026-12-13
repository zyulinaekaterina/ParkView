import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .account_api import account_router
from .accounts import Accounts
from .occupancy import CAMERA_ID, ROOT, OccupancyService, Snapshot, load_catalog
from .schema import AccountError, Health, Parking

DEMO_ID = "forest-lake"


def spot_sort_key(spot_id: str) -> tuple[str, int, str]:
    prefix, _, suffix = spot_id.rpartition("-")
    return prefix or spot_id, int(suffix) if suffix.isascii() and suffix.isdigit() else 0, spot_id


def create_app(
    service: OccupancyService | None = None, *, db_path: Path | None = None,
    demo_areas: list[tuple[dict, Snapshot]] | None = None,
) -> FastAPI:
    catalog = load_catalog()
    demo_readings = {}
    for area, reading in demo_areas or []:
        catalog.append(area)
        demo_readings[area["id"]] = reading
    dist = ROOT / "frontend" / "dist"
    accounts = Accounts(db_path or Path(os.environ.get("PARKVIEW_DB", ROOT / "data" / "parkview.sqlite3")))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await run_in_threadpool(accounts.initialize)
        app.state.occupancy = service or OccupancyService.from_env()
        try:
            await run_in_threadpool(app.state.occupancy.start)
            yield
        finally:
            await run_in_threadpool(app.state.occupancy.stop)

    app = FastAPI(title="ParkView API", version="1.0", lifespan=lifespan)
    app.include_router(account_router(accounts, {DEMO_ID, *(entry["id"] for entry in catalog)}))

    def parking_list() -> list[dict]:
        occupancy = app.state.occupancy
        snapshot = occupancy.current()
        rows = {}
        for zone in sorted(
            occupancy.zones.spots,
            key=lambda spot: spot_sort_key(spot.spot_id),
        ):
            rows.setdefault(zone.spot_id.rsplit("-", 1)[0], []).append(
                {"id": zone.spot_id, "label": zone.spot_id}
            )

        area = {
            "id": DEMO_ID,
            "name": "Forest Lake",
            "shortName": "Forest Lake",
            "address": "Forest Lake, Minnesota",
            "type": "bc",
            "lat": 0.0, "lng": 0.0,
            "level": "Открытая площадка",
            "hint": "Тестовый кадр из репозитория" if occupancy.mode == "demo" else "Камера Forest Lake",
            "cameras": [{"id": CAMERA_ID, "name": "Forest Lake / MnDOT"}],
            "rows": list(rows.values()),
            "entranceLabel": "ВЪЕЗД",
            "showOnMap": False,
        }
        result = []
        for entry in [*catalog, area]:
            reading = snapshot if entry["id"] == DEMO_ID else demo_readings.get(entry["id"])
            mode = "demo" if entry["id"] in demo_readings else occupancy.mode
            statuses = reading.statuses if reading is not None else {}
            spots = [
                [{**spot, "status": statuses.get(spot["id"], "uncovered")} for spot in row]
                for row in entry["rows"]
            ]
            result.append({
                **entry,
                "rows": spots,
                "occupancy": {
                    "free": sum(spot["status"] == "free" for row in spots for spot in row),
                    "total": sum(map(len, spots)),
                },
                "cameras": [
                    {**camera, "online": reading is not None and mode == "live"}
                    for camera in entry["cameras"]
                ],
                "availability": mode if reading is not None else "unavailable",
                "updatedAt": reading.timestamp if reading is not None else None,
            })
        return result

    @app.get("/api/v1/health", response_model=Health)
    def health(response: Response):
        response.headers["Cache-Control"] = "no-store"
        occupancy = app.state.occupancy
        return {"status": "ok", "mode": occupancy.mode, "dataAvailable": occupancy.current() is not None}

    @app.get("/api/v1/parkings", response_model=list[Parking])
    def parkings(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return parking_list()

    @app.get(
        "/api/v1/parkings/{parking_id}", response_model=Parking,
        responses={404: {"model": AccountError, "description": "Парковка не найдена."}},
    )
    def parking(parking_id: str, response: Response):
        response.headers["Cache-Control"] = "no-store"
        for item in parking_list():
            if item["id"] == parking_id:
                return item
        raise HTTPException(404, "Parking not found")

    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    @app.get("/login", include_in_schema=False)
    @app.get("/favorites", include_in_schema=False)
    @app.get("/scheme/{parking_id}", include_in_schema=False)
    def frontend(parking_id: str = ""):
        index = dist / "index.html"
        if not index.is_file():
            raise HTTPException(503, "Build frontend first or use the Vite dev server")
        return FileResponse(index)

    @app.get("/favicon.svg", include_in_schema=False)
    @app.get("/icons.svg", include_in_schema=False)
    @app.get("/parking-hero.jpg", include_in_schema=False)
    def public_file(request: Request):
        asset = dist / request.url.path.lstrip("/")
        if not asset.is_file():
            raise HTTPException(404)
        return FileResponse(asset)

    return app


app = create_app()
