import base64
import json
import os
import re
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
from .search import (DEFAULT_HUBS, ReturnRequest, SearchRequest, add_baggage, earliest_arrival, run_round_trip,
                     run_search)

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
    trip_type: Literal["one_way", "round_trip", "round_trip_stopover"] = "one_way"
    return_start: date | None = None
    return_end: date | None = None
    return_stay_min: float = Field(0, ge=0)
    return_stay_max: float = Field(0, ge=0)
    return_stay_unit: Literal["nights", "hours"] = "nights"
    return_via: list[str] = []
    airline_mode: Literal["any", "only", "exclude"] = "any"
    airlines: list[str] = []
    max_stops: int | None = Field(None, ge=0, le=2)
    max_hours: float | None = Field(None, gt=0, le=72)
    baggage_top: int = Field(0, ge=0, le=10)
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


class QuotaBody(BaseModel):
    serpapi_key: str | None = None


@app.post("/api/quota")
async def quota(body: QuotaBody):
    """SerpApi's account endpoint is free: it does not count as a search."""
    key = body.serpapi_key or os.environ.get("SERPAPI_API_KEY")
    if not key:
        return None
    async with httpx.AsyncClient() as client:
        try:
            r = await client.get("https://serpapi.com/account.json", params={"api_key": key}, timeout=20)
            d = r.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "Could not read the SerpApi quota.")
    if "error" in d:
        raise HTTPException(400, f"SerpApi: {d['error']}")
    return {
        "plan": d.get("plan_name"),
        "per_month": d.get("searches_per_month"),
        "left": d.get("total_searches_left"),
        "used_this_month": d.get("this_month_usage"),
        "renews": d.get("plan_renewal_date"),
        "hour_used": d.get("this_hour_searches"),
        "hour_limit": d.get("account_rate_limit_per_hour"),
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


ALLIANCES = {"STAR ALLIANCE": "STAR_ALLIANCE", "STAR_ALLIANCE": "STAR_ALLIANCE", "STAR": "STAR_ALLIANCE",
             "ONEWORLD": "ONEWORLD", "ONE WORLD": "ONEWORLD", "SKYTEAM": "SKYTEAM", "SKY TEAM": "SKYTEAM"}


def airline_filter(mode: str, items: list[str]) -> dict:
    codes = []
    for raw in items:
        code = re.sub(r"\s+", " ", raw.strip().upper().replace("-", " "))
        if not code:
            continue
        code = ALLIANCES.get(code, code)
        if not re.fullmatch(r"[A-Z0-9]{2}|STAR_ALLIANCE|ONEWORLD|SKYTEAM", code):
            raise HTTPException(400, f"Unknown airline \"{raw.strip()}\". Use 2-letter codes (AC, BA) or Star Alliance, oneworld, SkyTeam.")
        codes.append(code)
    if mode == "any" or not codes:
        return {}
    return {"include_airlines" if mode == "only" else "exclude_airlines": ",".join(dict.fromkeys(codes))}


def check_stay(stay_min: float, stay_max: float, unit: str, label: str = ""):
    if stay_max < stay_min:
        raise HTTPException(400, f"Maximum {label}stay is shorter than minimum {label}stay.")
    limit = 30 if unit == "nights" else 96
    if stay_max > limit:
        raise HTTPException(400, f"Maximum {label}stay is limited to {limit} {unit}.")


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
    check_stay(body.stay_min, body.stay_max, body.stay_unit)
    filt = airline_filter(body.airline_mode, body.airlines)
    ret = None
    if body.trip_type != "one_way":
        if not body.return_start or not body.return_end:
            raise HTTPException(400, "Pick the return date range.")
        if body.return_end < body.return_start:
            raise HTTPException(400, "The return date range ends before it starts.")
        if body.return_start < body.exit_start:
            raise HTTPException(400, "The return dates start before the exit dates.")
        if (body.return_end - body.return_start).days > 30:
            raise HTTPException(400, "Keep the return date range to 31 days or less.")
        return_via = [v.strip().upper() for v in body.return_via if v.strip()]
        for code in return_via:
            if code not in AIRPORTS:
                raise HTTPException(400, f"Unknown airport code: {code}")
        stopover = body.trip_type == "round_trip_stopover"
        if stopover:
            check_stay(body.return_stay_min, body.return_stay_max, body.return_stay_unit, "return ")
        ret = ReturnRequest(start=body.return_start, end=body.return_end, stopover=stopover,
                            stay_min=body.return_stay_min, stay_max=body.return_stay_max,
                            stay_unit=body.return_stay_unit, via=return_via)

    req = SearchRequest(origin=origin, destination=dest, exit_start=body.exit_start, exit_end=body.exit_end,
                        stay_min=body.stay_min, stay_max=body.stay_max, stay_unit=body.stay_unit,
                        travel_class=body.travel_class, currency=body.currency.upper(), via=via,
                        max_detour=body.max_detour, max_hubs=body.max_hubs, live_budget=body.live_budget,
                        check_single_ticket=body.check_single_ticket)
    if ret and ret.end < earliest_arrival(req):
        raise HTTPException(400, f"The return dates end before you can reach {dest} (earliest {earliest_arrival(req):%b %d}). Move them later.")

    async with httpx.AsyncClient() as client:
        use_tp = body.shortlist_source == "travelpayouts"
        serp = body.serpapi_key or os.environ.get("SERPAPI_API_KEY")
        tp = body.travelpayouts_token or os.environ.get("TRAVELPAYOUTS_TOKEN")
        if not body.demo and not serp:
            raise HTTPException(400, "Add your SerpApi key in Settings, or turn on demo data.")
        if not body.demo and use_tp and not tp:
            raise HTTPException(400, "Add your Travelpayouts token in Settings, or shortlist with the Google Flights calendar.")

        def providers():
            if body.demo:
                live = DemoLive(AIRPORTS, req.currency, req.travel_class, body.max_stops, body.max_hours)
                return (DemoCache(AIRPORTS, req.currency) if use_tp else live), live
            live = SerpApiLive(serp, client, req.currency, req.travel_class, disk_cache, airline_filter=filt,
                               max_stops=body.max_stops, max_hours=body.max_hours)
            return (TravelpayoutsCache(tp, client, req.currency) if use_tp else live), live

        try:
            if ret:
                result = await run_round_trip(req, ret, providers(), providers(), AIRPORTS)
            else:
                result = await run_search(req, *providers(), AIRPORTS)
            if body.baggage_top and result["results"]:
                bag_live = providers()[1]
                result["warnings"] += await add_baggage(result["results"], bag_live, body.baggage_top)
                result["stats"]["live_calls"] = result["stats"].get("live_calls", 0) + bag_live.calls
                result["stats"]["live_cache_hits"] = result["stats"].get("live_cache_hits", 0) + getattr(bag_live, "cache_hits", 0)
        except ProviderError as e:
            raise HTTPException(502, str(e))
    if filt and body.demo:
        result["warnings"].append("Demo data ignores the airline filter.")
    elif filt and use_tp:
        result["warnings"].append("The Travelpayouts shortlist ignores the airline filter; the live flight checks apply it.")
    result["demo"] = body.demo
    result["trip_type"] = body.trip_type
    return result


app.mount("/", StaticFiles(directory=ROOT / "app" / "static", html=True), name="static")
