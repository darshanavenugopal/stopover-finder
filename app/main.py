import base64
import json
import os
import secrets
from datetime import date
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .providers import DemoCache, DemoLive, DiskCache, ProviderError, SerpApiLive, TravelpayoutsCache
from .search import DEFAULT_HUBS, SearchRequest, run_search

ROOT = Path(__file__).resolve().parent.parent
AIRPORTS = {a["code"]: a for a in json.loads((ROOT / "data" / "airports.json").read_text())}

app = FastAPI(title="Stopover Finder")
disk_cache = DiskCache()


@app.middleware("http")
async def password_gate(request: Request, call_next):
    password = os.environ.get("APP_PASSWORD")
    if not password or request.url.path == "/api/health":
        return await call_next(request)
    scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
    try:
        supplied = base64.b64decode(encoded).decode().partition(":")[2]
    except ValueError:
        supplied = ""
    if scheme.lower() == "basic" and secrets.compare_digest(supplied.encode(), password.encode()):
        return await call_next(request)
    return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Stopover Finder"'})


class SearchBody(BaseModel):
    origin: str
    destination: str
    exit_start: date
    exit_end: date
    stay_min: float = Field(ge=0)
    stay_max: float = Field(ge=0)
    stay_unit: Literal["nights", "hours"] = "nights"
    travel_class: Literal["economy", "premium_economy", "business"] = "economy"
    currency: str = "USD"
    via: list[str] = []
    max_detour: float = Field(1.6, ge=1.0, le=3.0)
    max_hubs: int = Field(10, ge=1, le=40)
    live_budget: int = Field(40, ge=2, le=250)
    shortlist_source: Literal["google", "travelpayouts"] = "google"
    check_single_ticket: bool = False
    demo: bool = False
    serpapi_key: str | None = None
    travelpayouts_token: str | None = None


@app.get("/api/config")
def config():
    return {
        "server_keys": {"serpapi": bool(os.environ.get("SERPAPI_API_KEY")),
                        "travelpayouts": bool(os.environ.get("TRAVELPAYOUTS_TOKEN"))},
        "default_hubs": DEFAULT_HUBS,
    }


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/airports")
def airports(q: str = ""):
    q = q.strip().lower()
    if not q:
        return []
    exact = [a for a in AIRPORTS.values() if a["code"].lower() == q]
    rest = [a for a in AIRPORTS.values() if a not in exact and (
        a["code"].lower().startswith(q) or a["city_name"].lower().startswith(q) or q in a["name"].lower())]
    rest.sort(key=lambda a: (not a["city_name"].lower().startswith(q), a["code"] not in DEFAULT_HUBS, a["code"]))
    return (exact + rest)[:12]


@app.post("/api/search")
async def search(body: SearchBody):
    origin, dest = body.origin.strip().upper(), body.destination.strip().upper()
    via = [v.strip().upper() for v in body.via if v.strip()]
    for code in [origin, dest, *via]:
        if code not in AIRPORTS:
            raise HTTPException(400, f"Unknown airport code: {code}")
    if origin == dest:
        raise HTTPException(400, "From and To must be different.")
    if body.exit_end < body.exit_start:
        raise HTTPException(400, "The exit date range ends before it starts.")
    if body.exit_start < date.today():
        raise HTTPException(400, "The exit date range is in the past.")
    if (body.exit_end - body.exit_start).days > 30:
        raise HTTPException(400, "Keep the exit date range to 31 days or less.")
    if body.stay_max < body.stay_min:
        raise HTTPException(400, "Maximum stay is shorter than minimum stay.")
    limit = 30 if body.stay_unit == "nights" else 96
    if body.stay_max > limit:
        raise HTTPException(400, f"Maximum stay is limited to {limit} {body.stay_unit}.")

    req = SearchRequest(origin=origin, destination=dest, exit_start=body.exit_start, exit_end=body.exit_end,
                        stay_min=body.stay_min, stay_max=body.stay_max, stay_unit=body.stay_unit,
                        travel_class=body.travel_class, currency=body.currency.upper(), via=via,
                        max_detour=body.max_detour, max_hubs=body.max_hubs, live_budget=body.live_budget,
                        check_single_ticket=body.check_single_ticket)

    async with httpx.AsyncClient() as client:
        use_tp = body.shortlist_source == "travelpayouts"
        if body.demo:
            live = DemoLive(AIRPORTS, req.currency, req.travel_class)
            cache = DemoCache(AIRPORTS, req.currency) if use_tp else live
        else:
            serp = body.serpapi_key or os.environ.get("SERPAPI_API_KEY")
            tp = body.travelpayouts_token or os.environ.get("TRAVELPAYOUTS_TOKEN")
            if not serp:
                raise HTTPException(400, "Add your SerpApi key in Settings, or turn on demo data.")
            if use_tp and not tp:
                raise HTTPException(400, "Add your Travelpayouts token in Settings, or shortlist with the Google Flights calendar.")
            live = SerpApiLive(serp, client, req.currency, req.travel_class, disk_cache)
            cache = TravelpayoutsCache(tp, client, req.currency) if use_tp else live
        try:
            result = await run_search(req, cache, live, AIRPORTS)
        except ProviderError as e:
            raise HTTPException(502, str(e))
    result["demo"] = body.demo
    return result


app.mount("/", StaticFiles(directory=ROOT / "app" / "static", html=True), name="static")
