import asyncio
import math
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

DEFAULT_HUBS = [
    "LHR", "CDG", "AMS", "FRA", "MUC", "ZRH", "VIE", "CPH", "HEL", "DUB", "KEF", "LIS", "MAD", "BCN", "FCO",
    "ATH", "IST", "DXB", "DOH", "AUH", "CAI", "ADD", "NBO", "JNB", "CMN", "DEL", "BOM", "SIN", "KUL", "BKK",
    "HKG", "TPE", "ICN", "NRT", "HND", "PVG", "MNL", "SYD", "MEL", "AKL", "HNL", "YVR", "YYZ", "YUL", "SEA",
    "SFO", "LAX", "DEN", "DFW", "ORD", "ATL", "JFK", "EWR", "BOS", "MIA", "MEX", "PTY", "BOG", "LIM", "GRU",
    "SCL", "EZE",
]


def distance_km(a: dict, b: dict) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


@dataclass
class SearchRequest:
    origin: str
    destination: str
    exit_start: date
    exit_end: date
    stay_min: float
    stay_max: float
    stay_unit: str = "nights"  # "nights" or "hours"
    travel_class: str = "economy"
    currency: str = "USD"
    via: list[str] = field(default_factory=list)
    max_detour: float = 1.6
    max_hubs: int = 10
    live_budget: int = 40
    check_single_ticket: bool = False


@dataclass
class ReturnRequest:
    start: date
    end: date
    stopover: bool = False
    stay_min: float = 0
    stay_max: float = 0
    stay_unit: str = "nights"
    via: list[str] = field(default_factory=list)


MIN_TURNAROUND = timedelta(hours=6)


def candidate_hubs(req: SearchRequest, airports: dict) -> list[dict]:
    a, b = airports[req.origin], airports[req.destination]
    direct = max(distance_km(a, b), 1.0)
    codes = req.via or DEFAULT_HUBS
    out = []
    for code in dict.fromkeys(codes):
        c = airports.get(code)
        if not c or code in (req.origin, req.destination) or c["city"] in (a["city"], b["city"]):
            continue
        detour = (distance_km(a, c) + distance_km(c, b)) / direct
        if req.via or detour <= req.max_detour:
            out.append({"code": code, "detour": round(detour, 2)})
    out.sort(key=lambda h: h["detour"])
    return out if req.via else out[: req.max_hubs]


def leg2_day_offsets(req: SearchRequest) -> range:
    """Days between leg-1 departure and leg-2 departure worth considering (leg 1 may land the next day)."""
    if req.stay_unit == "hours":
        return range(int(req.stay_min // 24), int(math.ceil(req.stay_max / 24)) + 2)
    return range(int(req.stay_min), int(req.stay_max) + 2)


def stay_ok(req: SearchRequest, arrive: datetime, depart: datetime) -> bool:
    """Both times are local at the stopover airport, so they compare directly."""
    if depart <= arrive:
        return False
    if req.stay_unit == "hours":
        hours = (depart - arrive).total_seconds() / 3600
        return req.stay_min <= hours <= req.stay_max
    nights = (depart.date() - arrive.date()).days
    return req.stay_min <= nights <= req.stay_max


def describe_stay(req: SearchRequest, arrive: datetime, depart: datetime) -> str:
    hours = (depart - arrive).total_seconds() / 3600
    nights = (depart.date() - arrive.date()).days
    return f"{hours:.0f} h" if nights == 0 or req.stay_unit == "hours" and hours < 48 else f"{nights} nights ({hours:.0f} h)"


def rank_cached(req: SearchRequest, leg1: dict, leg2: dict) -> list[dict]:
    combos = []
    offsets = leg2_day_offsets(req)
    for hub, p1 in leg1.items():
        p2 = leg2.get(hub) or {}
        for d1, info1 in p1.items():
            if not req.exit_start <= d1 <= req.exit_end:
                continue
            for off in offsets:
                d2 = d1 + timedelta(days=off)
                if d2 in p2:
                    combos.append({"hub": hub, "d1": d1, "d2": d2, "price1": info1["price"],
                                   "price2": p2[d2]["price"], "estimate": info1["price"] + p2[d2]["price"]})
    combos.sort(key=lambda c: c["estimate"])
    return combos


def select_for_live(req: SearchRequest, combos: list[dict], budget: int, per_hub: int = 2, max_combos: int = 12):
    selected, needed, hub_count = [], set(), Counter()
    for c in combos:
        if hub_count[c["hub"]] >= per_hub:
            continue
        keys = {(req.origin, c["hub"], c["d1"]), (c["hub"], req.destination, c["d2"])} - needed
        if len(needed) + len(keys) > budget:
            continue
        needed |= keys
        selected.append(c)
        hub_count[c["hub"]] += 1
        if len(selected) >= max_combos:
            break
    return selected, needed


def best_pair(req: SearchRequest, opts1: list[dict], opts2: list[dict]):
    best = None
    for o1 in opts1:
        arrive = datetime.fromisoformat(o1["arrive"])
        for o2 in opts2:
            depart = datetime.fromisoformat(o2["depart"])
            if not stay_ok(req, arrive, depart):
                continue
            total = o1["price"] + o2["price"]
            if best is None or total < best[0]:
                best = (total, o1, o2, describe_stay(req, arrive, depart))
    return best


async def run_search(req: SearchRequest, cache, live, airports: dict) -> dict:
    """`cache` gives a price per date for the shortlist; it may be `live` itself (Google Flights calendar)."""
    warnings: list[str] = []
    hubs = candidate_hubs(req, airports)
    if not hubs:
        return {"results": [], "estimates": [], "hubs": [], "warnings": ["No stopover cities fit. Try raising the detour limit or listing cities."], "stats": {}}
    shared_quota = cache is live
    if shared_quota:
        max_cities = max(1, (req.live_budget - min(10, req.live_budget // 2)) // 2)
        if len(hubs) > max_cities:
            dropped = [h["code"] for h in hubs[max_cities:]]
            hubs = hubs[:max_cities]
            warnings.append(f"Search budget covers {max_cities} stopover cities; skipped {', '.join(dropped)}. Raise the budget to include them.")

    offsets = leg2_day_offsets(req)
    leg2_start = req.exit_start + timedelta(days=offsets.start)
    leg2_end = req.exit_end + timedelta(days=offsets.stop - 1)
    codes = [h["code"] for h in hubs]
    p1 = await asyncio.gather(*(cache.daily_prices(req.origin, c, req.exit_start, req.exit_end) for c in codes))
    p2 = await asyncio.gather(*(cache.daily_prices(c, req.destination, leg2_start, leg2_end) for c in codes))
    leg1, leg2 = dict(zip(codes, p1)), dict(zip(codes, p2))
    for h in hubs:
        h["cached_leg1"], h["cached_leg2"] = bool(leg1[h["code"]]), bool(leg2[h["code"]])

    combos = rank_cached(req, leg1, leg2)
    no_data = [h["code"] for h in hubs if not (h["cached_leg1"] and h["cached_leg2"])]
    if no_data:
        warnings.append(f"No prices found for some legs via {', '.join(no_data)}; those cities were skipped.")

    reserve = 3 if req.check_single_ticket else 0
    remaining = req.live_budget - live.calls
    selected, needed = select_for_live(req, combos, max(remaining - reserve, 0))
    needed = sorted(needed, key=lambda k: (k[0], k[1], k[2]))
    fetched = await asyncio.gather(*(live.one_way(o, d, day) for o, d, day in needed), return_exceptions=True)
    live_legs = {}
    for key, res in zip(needed, fetched):
        if isinstance(res, Exception):
            warnings.append(str(res))
            continue
        live_legs[key] = res

    results = []
    for hub in codes:
        firsts = [(k, v) for k, v in live_legs.items() if k[0] == req.origin and k[1] == hub]
        seconds = [(k, v) for k, v in live_legs.items() if k[0] == hub and k[1] == req.destination]
        for k1, r1 in firsts:
            for k2, r2 in seconds:
                if (k2[2] - k1[2]).days not in offsets:
                    continue
                bp = best_pair(req, r1["options"], r2["options"])
                if not bp:
                    continue
                total, o1, o2, stay = bp
                est = next((c["estimate"] for c in combos if c["hub"] == hub and c["d1"] == k1[2] and c["d2"] == k2[2]), None)
                results.append({"hub": hub, "hub_name": airports[hub]["city_name"], "total": total, "leg1": o1,
                                "leg2": o2, "stay": stay, "leg1_url": r1["url"], "leg2_url": r2["url"],
                                "estimate": est, "d1": k1[2].isoformat(), "d2": k2[2].isoformat()})
    results.sort(key=lambda r: r["total"])
    best_per_day = {}
    for r in results:
        best_per_day.setdefault((r["hub"], r["d1"]), r)
    results = list(best_per_day.values())

    if req.check_single_ticket:
        top = results[:3]
        singles = await asyncio.gather(*(live.single_ticket(req.origin, r["hub"], req.destination,
                                                            date.fromisoformat(r["d1"]), date.fromisoformat(r["d2"]))
                                         for r in top), return_exceptions=True)
        for r, s in zip(top, singles):
            if isinstance(s, Exception):
                warnings.append(str(s))
            else:
                r["single_ticket"] = s

    if combos and not results:
        warnings.append("Live checks found no flights matching the stopover length. Try a wider stay range or a bigger live-search budget.")

    per_hub, shortlist = Counter(), []
    for c in combos:
        if per_hub[c["hub"]] < 3:
            per_hub[c["hub"]] += 1
            shortlist.append(c)
    estimates = [{**c, "d1": c["d1"].isoformat(), "d2": c["d2"].isoformat(),
                  "hub_name": airports[c["hub"]]["city_name"]} for c in shortlist[:25]]
    return {
        "results": results[:20],
        "estimates": estimates,
        "hubs": hubs,
        "warnings": list(dict.fromkeys(warnings)),
        "stats": {"cached_calls": 0 if shared_quota else cache.calls, "live_calls": live.calls,
                  "live_cache_hits": getattr(live, "cache_hits", 0), "combos_considered": len(combos)},
    }


async def run_plain_return(origin: str, dest: str, start: date, end: date, cache, live, detail_calls: int = 3) -> dict:
    prices = await cache.daily_prices(origin, dest, start, end)
    cheapest = sorted(prices, key=lambda d: prices[d]["price"])
    fetched = await asyncio.gather(*(live.one_way(origin, dest, d) for d in cheapest[:detail_calls]), return_exceptions=True)
    trips, warnings = [], []
    for d, res in zip(cheapest, fetched):
        if isinstance(res, Exception):
            warnings.append(str(res))
            continue
        trips += [{"kind": "plain", "total": o["price"], "d": d.isoformat(), "leg": o, "url": res["url"],
                   "depart": o["depart"]} for o in res["options"]]
    if not prices:
        warnings.append(f"No prices found for {origin}→{dest} in the return dates.")
    estimates = [{"d": d.isoformat(), "estimate": prices[d]["price"]} for d in cheapest[:10]]
    return {"trips": trips, "estimates": estimates, "warnings": warnings}


def earliest_arrival(req: SearchRequest) -> date:
    """Earliest local date at B: leg 2 leaves C no earlier than this, minus a day for eastbound date-line crossings."""
    return req.exit_start + timedelta(days=leg2_day_offsets(req).start - 1)


def combine_round_trips(outbound: list[dict], returns: list[dict]) -> list[dict]:
    rows = []
    for out in outbound:
        arrive = datetime.fromisoformat(out["leg2"]["arrive"])
        valid = [r for r in returns if datetime.fromisoformat(r["depart"]) - arrive >= MIN_TURNAROUND]
        if valid:
            back = min(valid, key=lambda r: r["total"])
            rows.append({**out, "outbound_total": out["total"], "return": back, "total": out["total"] + back["total"]})
    rows.sort(key=lambda r: r["total"])
    return rows


async def run_round_trip(req: SearchRequest, ret: ReturnRequest, out_providers: tuple, ret_providers: tuple,
                         airports: dict) -> dict:
    """Outbound A→C→B and return B→A (or B→D→A) are searched independently, then paired by arrival time at B."""
    req = replace(req, check_single_ticket=False)
    ret_cache, ret_live = ret_providers
    ret = replace(ret, start=max(ret.start, earliest_arrival(req)))
    if ret.stopover:
        back_req = replace(req, origin=req.destination, destination=req.origin, exit_start=ret.start, exit_end=ret.end,
                           stay_min=ret.stay_min, stay_max=ret.stay_max, stay_unit=ret.stay_unit, via=ret.via)
        out, back = await asyncio.gather(run_search(req, *out_providers, airports),
                                         run_search(back_req, ret_cache, ret_live, airports))
        returns = [{**r, "kind": "stopover", "depart": r["leg1"]["depart"]} for r in back["results"]]
        return_estimates, return_hubs = back["estimates"], back["hubs"]
    else:
        out, back = await asyncio.gather(run_search(req, *out_providers, airports),
                                         run_plain_return(req.destination, req.origin, ret.start, ret.end,
                                                          ret_cache, ret_live))
        returns, return_estimates, return_hubs = back["trips"], back["estimates"], []

    results = combine_round_trips(out["results"], returns)
    warnings = out["warnings"] + [f"Return: {w}" for w in back["warnings"]]
    if out["results"] and returns and not results:
        warnings.append("No return flight leaves at least 6 h after the outbound lands. Move the return dates later.")
    stats = {"cached_calls": 0, "live_calls": 0, "live_cache_hits": 0, **out["stats"]}
    stats["live_calls"] += ret_live.calls
    stats["live_cache_hits"] += getattr(ret_live, "cache_hits", 0)
    stats["cached_calls"] += 0 if ret_cache is ret_live else ret_cache.calls
    return {"results": results[:20], "estimates": out["estimates"], "return_estimates": return_estimates,
            "hubs": out["hubs"], "return_hubs": return_hubs, "warnings": list(dict.fromkeys(warnings)), "stats": stats}


def trip_legs(row: dict) -> list[dict]:
    legs = [row["leg1"], row["leg2"]]
    back = row.get("return")
    if back:
        legs += [back["leg"]] if back["kind"] == "plain" else [back["leg1"], back["leg2"]]
    return legs


async def add_baggage(rows: list[dict], live, top_n: int) -> list[str]:
    """Adds `bags` to each leg of the top rows: one booking-options search per distinct flight."""
    legs = {l["token"]: l for row in rows[:top_n] for l in trip_legs(row) if l.get("token")}
    found = await asyncio.gather(*(live.baggage(l) for l in legs.values()), return_exceptions=True)
    warnings = []
    by_token = {}
    for token, res in zip(legs, found):
        if isinstance(res, Exception):
            warnings.append(f"Baggage check failed: {res}")
            res = {"checked": "unknown", "fee": None, "details": [], "seller": None}
        by_token[token] = res
    for row in rows[:top_n]:
        for l in trip_legs(row):
            if l.get("token") in by_token:
                l["bags"] = by_token[l["token"]]
    return warnings
