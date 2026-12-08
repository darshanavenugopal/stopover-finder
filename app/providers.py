import asyncio
import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

TRAVEL_CLASS_CODES = {"economy": 1, "premium_economy": 2, "business": 3}


class ProviderError(Exception):
    pass


def _months_between(start: date, end: date) -> list[str]:
    months, cur = [], date(start.year, start.month, 1)
    while cur <= end:
        months.append(cur.strftime("%Y-%m"))
        cur = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
    return months


class DiskCache:
    def __init__(self, directory: str | None = None, ttl_seconds: int = 6 * 3600):
        self.dir = Path(directory or os.environ.get("STOPOVER_CACHE_DIR", Path.home() / ".stopover-finder-cache"))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl_seconds

    def _path(self, key: str) -> Path:
        return self.dir / (hashlib.sha256(key.encode()).hexdigest() + ".json")

    def get(self, key: str):
        p = self._path(key)
        if p.exists() and time.time() - p.stat().st_mtime < self.ttl:
            return json.loads(p.read_text())
        return None

    def set(self, key: str, value) -> None:
        self._path(key).write_text(json.dumps(value))


class TravelpayoutsCache:
    """Cached cheapest one-way prices per day (Aviasales Data API). Free, may be hours/days old."""

    URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"

    def __init__(self, token: str, client: httpx.AsyncClient, currency: str, concurrency: int = 6):
        self.token, self.client, self.currency = token, client, currency.lower()
        self.sem = asyncio.Semaphore(concurrency)
        self.calls = 0

    async def _month(self, origin: str, dest: str, month: str) -> dict[date, dict]:
        params = {
            "origin": origin, "destination": dest, "departure_at": month, "one_way": "true",
            "direct": "false", "sorting": "price", "limit": 1000, "currency": self.currency, "token": self.token,
        }
        async with self.sem:
            for attempt in range(3):
                self.calls += 1
                r = await self.client.get(self.URL, params=params, timeout=25)
                if r.status_code == 429:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                break
        if r.status_code in (401, 403):
            raise ProviderError("Travelpayouts rejected the API token.")
        if r.status_code >= 400:
            return {}
        out: dict[date, dict] = {}
        for t in r.json().get("data") or []:
            dep, price = t.get("departure_at"), t.get("price")
            if not dep or price is None:
                continue
            d = date.fromisoformat(dep[:10])
            if d not in out or price < out[d]["price"]:
                out[d] = {"price": float(price), "airline": t.get("airline"), "stops": t.get("transfers")}
        return out

    async def daily_prices(self, origin: str, dest: str, start: date, end: date) -> dict[date, dict]:
        parts = await asyncio.gather(*(self._month(origin, dest, m) for m in _months_between(start, end)))
        merged: dict[date, dict] = {}
        for part in parts:
            merged.update({d: v for d, v in part.items() if start <= d <= end})
        return merged


def parse_serpapi_option(o: dict) -> dict | None:
    flights = o.get("flights") or []
    if not flights or o.get("price") is None:
        return None
    return {
        "price": float(o["price"]),
        "depart": flights[0]["departure_airport"]["time"],
        "arrive": flights[-1]["arrival_airport"]["time"],
        "from": flights[0]["departure_airport"]["id"],
        "to": flights[-1]["arrival_airport"]["id"],
        "airlines": sorted({f.get("airline", "") for f in flights if f.get("airline")}),
        "flight_numbers": [f.get("flight_number") for f in flights if f.get("flight_number")],
        "stops": len(flights) - 1,
        "via": [l.get("id") for l in o.get("layovers") or []],
        "duration_min": o.get("total_duration"),
        "token": o.get("booking_token"),
    }


def within_limits(o: dict, max_stops: int | None, max_minutes: int | None) -> bool:
    return (max_stops is None or o["stops"] <= max_stops) and \
        (not max_minutes or o.get("duration_min") is None or o["duration_min"] <= max_minutes)


def parse_baggage(booking_options: list[dict]) -> dict:
    """Checked-bag allowance from Google Flights booking options; the first seller is usually the airline."""
    for bo in booking_options or []:
        part = bo.get("together") or bo.get("separate_tickets") or {}
        parts = part if isinstance(part, list) else [part]
        lines = [line for p in parts for line in (p.get("baggage_prices") or [])]
        if not lines:
            continue
        checked = [line for line in lines if "checked" in line.lower()]
        if not checked:
            status, fee = "not_listed", None
        elif any("free" in line.lower() or "included" in line.lower() for line in checked):
            status, fee = "included", None
        else:
            m = re.search(r"(\d+(?:\.\d+)?)", checked[0].split(":")[-1])
            status, fee = "fee", float(m.group(1)) if m else None
        return {"checked": status, "fee": fee, "details": lines, "seller": parts[0].get("book_with")}
    return {"checked": "unknown", "fee": None, "details": [], "seller": None}


class SerpApiLive:
    """Live Google Flights prices via SerpApi. Each uncached call uses one search from the SerpApi quota."""

    uses_quota = True

    URL = "https://serpapi.com/search.json"

    def __init__(self, key: str, client: httpx.AsyncClient, currency: str, travel_class: str,
                 cache: DiskCache | None = None, concurrency: int = 4, airline_filter: dict | None = None,
                 max_stops: int | None = None, max_hours: float | None = None):
        self.key, self.client, self.currency = key, client, currency.upper()
        self.airline_filter = airline_filter or {}
        self.max_stops, self.max_minutes = max_stops, int(max_hours * 60) if max_hours else None
        self.travel_class = TRAVEL_CLASS_CODES[travel_class]
        self.cache = cache
        self.sem = asyncio.Semaphore(concurrency)
        self.calls = 0
        self.cache_hits = 0

    async def _raw(self, params: dict) -> dict:
        params = {"engine": "google_flights", "hl": "en", "currency": self.currency,
                  "travel_class": self.travel_class, **self.airline_filter, **params}
        if self.max_stops is not None:
            params["stops"] = self.max_stops + 1  # Google: 1 nonstop, 2 up to 1 stop, 3 up to 2 stops
        if self.max_minutes and params["engine"] == "google_flights":
            params["max_duration"] = self.max_minutes
        cache_key = json.dumps(params, sort_keys=True)
        if self.cache and (hit := self.cache.get(cache_key)) is not None:
            self.cache_hits += 1
            return hit
        async with self.sem:
            self.calls += 1
            r = await self.client.get(self.URL, params={**params, "api_key": self.key}, timeout=60)
        try:
            data = r.json()
        except ValueError:
            raise ProviderError(f"SerpApi HTTP {r.status_code}")
        err = data.get("error")
        if err and "hasn't returned any results" not in err:
            raise ProviderError(f"SerpApi: {err}")
        if r.status_code >= 400 and not err:
            raise ProviderError(f"SerpApi HTTP {r.status_code}")
        keep = {k: data[k] for k in ("best_flights", "other_flights", "prices", "booking_options") if k in data}
        keep["google_flights_url"] = (data.get("search_metadata") or {}).get("google_flights_url")
        if self.cache:
            self.cache.set(cache_key, keep)
        return keep

    async def _get(self, params: dict) -> dict:
        data = await self._raw(params)
        return {
            "options": [p for o in (data.get("best_flights") or []) + (data.get("other_flights") or [])
                        if (p := parse_serpapi_option(o)) and within_limits(p, self.max_stops, self.max_minutes)],
            "url": data.get("google_flights_url"),
        }

    async def daily_prices(self, origin: str, dest: str, start: date, end: date) -> dict[date, dict]:
        """One-way price per departure date from the Google Flights calendar, in the selected cabin."""
        params = {"engine": "google_flights_calendar", "type": 2, "departure_id": origin, "arrival_id": dest,
                  "date_range_start": start.isoformat(), "date_range_end": end.isoformat()}
        try:
            data = await self._raw(params)
        except ProviderError as e:
            if "hasn't returned any results" in str(e):
                return {}
            raise
        out = {}
        for p in data.get("prices") or []:
            if p.get("price") is not None and p.get("outbound_date"):
                d = date.fromisoformat(p["outbound_date"])
                if start <= d <= end:
                    out[d] = {"price": float(p["price"])}
        return out

    async def one_way(self, origin: str, dest: str, d: date) -> dict:
        return await self._get({"type": 2, "departure_id": origin, "arrival_id": dest, "outbound_date": d.isoformat()})

    async def baggage(self, leg: dict) -> dict:
        data = await self._raw({"type": 2, "departure_id": leg["from"], "arrival_id": leg["to"],
                                "outbound_date": leg["depart"][:10], "booking_token": leg["token"]})
        return parse_baggage(data.get("booking_options"))

    async def single_ticket(self, origin: str, hub: str, dest: str, d1: date, d2: date) -> dict:
        legs = [{"departure_id": origin, "arrival_id": hub, "date": d1.isoformat()},
                {"departure_id": hub, "arrival_id": dest, "date": d2.isoformat()}]
        res = await self._get({"type": 3, "multi_city_json": json.dumps(legs)})
        prices = [o["price"] for o in res["options"]]
        return {"price": min(prices) if prices else None, "url": res["url"]}


def _rand(*parts) -> float:
    h = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


class DemoCache:
    """Fake cached prices for trying the UI without API keys."""

    def __init__(self, airports: dict, currency: str):
        self.airports, self.currency, self.calls = airports, currency, 0

    def base_price(self, a: str, b: str) -> float:
        from .search import distance_km
        return 60 + 0.085 * distance_km(self.airports[a], self.airports[b])

    async def daily_prices(self, origin: str, dest: str, start: date, end: date) -> dict[date, dict]:
        self.calls += 1
        if _rand(origin, dest, "exists") < 0.1:
            return {}
        base, out, d = self.base_price(origin, dest), {}, start
        while d <= end:
            if _rand(origin, dest, d, "gap") > 0.15:
                out[d] = {"price": round(base * (0.75 + 0.6 * _rand(origin, dest, d)), 0), "airline": "XX", "stops": 1}
            d += timedelta(days=1)
        return out


class DemoLive:
    uses_quota = True
    AIRLINES = ["Demo Air", "Sample Airways", "Fictional Lines", "Placeholder Jet"]

    def __init__(self, airports: dict, currency: str, travel_class: str,
                 max_stops: int | None = None, max_hours: float | None = None):
        self.max_stops, self.max_minutes = max_stops, int(max_hours * 60) if max_hours else None
        self.cache = DemoCache(airports, currency)
        self.mult = {"economy": 1.0, "premium_economy": 1.7, "business": 3.4}[travel_class]
        self.calls, self.cache_hits = 0, 0

    async def one_way(self, origin: str, dest: str, d: date) -> dict:
        self.calls += 1
        await asyncio.sleep(0.2)
        from .search import distance_km
        km = distance_km(self.cache.airports[origin], self.cache.airports[dest])
        base = self.cache.base_price(origin, dest) * self.mult
        options = []
        for i in range(5):
            r = _rand(origin, dest, d, i)
            dep = datetime.combine(d, datetime.min.time()) + timedelta(hours=6 + int(r * 16), minutes=5 * int(r * 11))
            dur = int(km / 800 * 60 + 40 + 120 * (i % 3))
            options.append({
                "price": round(base * (0.85 + 0.5 * r), 0), "depart": dep.strftime("%Y-%m-%d %H:%M"),
                "arrive": (dep + timedelta(minutes=dur)).strftime("%Y-%m-%d %H:%M"), "from": origin, "to": dest,
                "airlines": [self.AIRLINES[i % 4]], "flight_numbers": [f"DM {100 + i}"], "stops": i % 3, "via": [],
                "duration_min": dur, "token": f"demo-{origin}-{dest}-{d}-{i}",
            })
        return {"options": [o for o in options if within_limits(o, self.max_stops, self.max_minutes)], "url": None}

    async def daily_prices(self, origin: str, dest: str, start: date, end: date) -> dict[date, dict]:
        res = await self.cache.daily_prices(origin, dest, start, end)
        self.calls += 1
        return {d: {"price": round(v["price"] * self.mult, 0)} for d, v in res.items()}

    async def baggage(self, leg: dict) -> dict:
        self.calls += 1
        r = _rand(leg["token"], "bag")
        if r < 0.4:
            return {"checked": "included", "fee": None, "details": ["1 free carry-on", "1 free checked bag"], "seller": leg["airlines"][0]}
        if r < 0.8:
            return {"checked": "fee", "fee": 35.0, "details": ["1 free carry-on", "1st checked bag: 35"], "seller": leg["airlines"][0]}
        return {"checked": "not_listed", "fee": None, "details": ["1 free carry-on"], "seller": leg["airlines"][0]}

    async def single_ticket(self, origin, hub, dest, d1, d2) -> dict:
        self.calls += 1
        a, b = await asyncio.gather(self.one_way(origin, hub, d1), self.one_way(hub, dest, d2))
        self.calls -= 2
        return {"price": round(0.92 * (min(o["price"] for o in a["options"]) + min(o["price"] for o in b["options"])), 0), "url": None}
