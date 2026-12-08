import asyncio
from datetime import date, datetime, timedelta

from app.main import AIRPORTS
from app.providers import DemoCache, DemoLive, parse_serpapi_option
from app.search import SearchRequest, best_pair, candidate_hubs, leg2_day_offsets, rank_cached, run_search, stay_ok


def req(**kw):
    base = dict(origin="YVR", destination="LIS", exit_start=date.today() + timedelta(days=30),
                exit_end=date.today() + timedelta(days=36), stay_min=2, stay_max=4)
    return SearchRequest(**{**base, **kw})


def test_candidate_hubs_respect_detour_and_exclude_endpoints():
    hubs = candidate_hubs(req(max_detour=1.3), AIRPORTS)
    codes = [h["code"] for h in hubs]
    assert "YVR" not in codes and "LIS" not in codes
    assert all(h["detour"] <= 1.3 for h in hubs)
    assert "SYD" not in codes


def test_explicit_via_list_ignores_detour_limit():
    hubs = candidate_hubs(req(via=["SYD", "KEF"], max_detour=1.1), AIRPORTS)
    assert {h["code"] for h in hubs} == {"SYD", "KEF"}


def test_stay_rules():
    r = req(stay_min=2, stay_max=3)
    arrive = datetime(2027, 1, 10, 22, 0)
    assert stay_ok(r, arrive, datetime(2027, 1, 12, 8, 0))
    assert not stay_ok(r, arrive, datetime(2027, 1, 11, 8, 0))
    assert not stay_ok(r, arrive, datetime(2027, 1, 14, 8, 0))
    h = req(stay_unit="hours", stay_min=8, stay_max=20)
    assert stay_ok(h, arrive, datetime(2027, 1, 11, 9, 0))
    assert not stay_ok(h, arrive, datetime(2027, 1, 11, 4, 0))
    assert list(leg2_day_offsets(h)) == [0, 1, 2]


def test_rank_cached_pairs_dates_within_stay_window():
    r = req()
    d = r.exit_start
    leg1 = {"KEF": {d: {"price": 300}}}
    leg2 = {"KEF": {d + timedelta(days=1): {"price": 10}, d + timedelta(days=3): {"price": 150},
                    d + timedelta(days=9): {"price": 5}}}
    combos = rank_cached(r, leg1, leg2)
    assert [c["estimate"] for c in combos] == [450]


def test_best_pair_picks_cheapest_valid():
    r = req(stay_min=1, stay_max=2)
    o1 = [{"price": 100, "arrive": "2027-01-10 10:00"}, {"price": 50, "arrive": "2027-01-10 23:00"}]
    o2 = [{"price": 80, "depart": "2027-01-11 07:00"}, {"price": 200, "depart": "2027-01-15 07:00"}]
    total, a, b, _ = best_pair(r, o1, o2)
    assert total == 130 and a["price"] == 50


def test_parse_serpapi_option():
    o = {"price": 520, "total_duration": 820, "layovers": [{"id": "LHR"}], "flights": [
        {"departure_airport": {"id": "CDG", "time": "2026-03-03 10:10"}, "arrival_airport": {"id": "LHR", "time": "2026-03-03 10:40"}, "airline": "British Airways", "flight_number": "BA 301"},
        {"departure_airport": {"id": "LHR", "time": "2026-03-03 12:10"}, "arrival_airport": {"id": "AUS", "time": "2026-03-03 16:50"}, "airline": "British Airways", "flight_number": "BA 191"}]}
    p = parse_serpapi_option(o)
    assert p["stops"] == 1 and p["via"] == ["LHR"] and p["arrive"] == "2026-03-03 16:50"


def test_end_to_end_demo_respects_budget():
    r = req(live_budget=10, check_single_ticket=True)
    out = asyncio.run(run_search(r, DemoCache(AIRPORTS, "USD"), DemoLive(AIRPORTS, "USD", "business"), AIRPORTS))
    assert out["results"]
    assert out["stats"]["live_calls"] <= 10


def test_google_calendar_shortlist_shares_budget():
    r = req(live_budget=30, max_hubs=20)
    live = DemoLive(AIRPORTS, "USD", "economy")
    out = asyncio.run(run_search(r, live, live, AIRPORTS))
    assert len(out["hubs"]) == 10
    assert out["results"]
    assert out["stats"]["live_calls"] <= 30
    totals = [x["total"] for x in out["results"]]
    assert totals == sorted(totals)
    for x in out["results"]:
        assert r.exit_start.isoformat() <= x["d1"] <= r.exit_end.isoformat()


def test_password_gate(monkeypatch):
    import base64
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    assert client.get("/api/airports?q=lis").status_code == 200
    monkeypatch.setenv("APP_PASSWORD", "s3cret")
    assert client.get("/api/airports?q=lis").status_code == 401
    assert client.get("/api/health").status_code == 200
    bad = base64.b64encode(b"me:nope").decode()
    assert client.get("/api/airports?q=lis", headers={"Authorization": f"Basic {bad}"}).status_code == 401
    good = base64.b64encode(b"me:s3cret").decode()
    assert client.get("/api/airports?q=lis", headers={"Authorization": f"Basic {good}"}).status_code == 200


def test_round_trip_plain_and_stopover():
    from app.search import ReturnRequest, run_round_trip

    r = req(live_budget=20)
    for stopover in (False, True):
        ret = ReturnRequest(start=r.exit_end + timedelta(days=8), end=r.exit_end + timedelta(days=12), stopover=stopover,
                            stay_min=1, stay_max=3)
        out_live, ret_live = DemoLive(AIRPORTS, "USD", "economy"), DemoLive(AIRPORTS, "USD", "economy")
        out = asyncio.run(run_round_trip(r, ret, (out_live, out_live), (ret_live, ret_live), AIRPORTS))
        assert out["results"] and out["return_estimates"]
        assert out["stats"]["live_calls"] <= 20 + (20 if stopover else 4)
        for x in out["results"]:
            assert x["total"] == x["outbound_total"] + x["return"]["total"]
            assert x["return"]["kind"] == ("stopover" if stopover else "plain")
            assert x["return"]["depart"] > x["leg2"]["arrive"]
        assert [x["total"] for x in out["results"]] == sorted(x["total"] for x in out["results"])


def test_quota_without_key(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    r = TestClient(app).post("/api/quota", json={})
    assert r.status_code == 200 and r.json() is None


def test_airline_filter():
    import pytest
    from fastapi import HTTPException
    from app.main import airline_filter

    assert airline_filter("any", ["AC"]) == {}
    assert airline_filter("only", ["star alliance", "ek", "AC"]) == {"include_airlines": "STAR_ALLIANCE,EK,AC"}
    assert airline_filter("exclude", ["oneworld"]) == {"exclude_airlines": "ONEWORLD"}
    with pytest.raises(HTTPException):
        airline_filter("only", ["Air Canada"])


def test_parse_baggage():
    from app.providers import parse_baggage

    fee = parse_baggage([{"together": {"book_with": "American", "baggage_prices": ["1 free carry-on", "1st checked bag: 60"]}}])
    assert fee["checked"] == "fee" and fee["fee"] == 60
    assert parse_baggage([{"together": {"baggage_prices": ["1 free carry-on", "1 free checked bag"]}}])["checked"] == "included"
    assert parse_baggage([{"together": {"baggage_prices": ["1 free carry-on"]}}])["checked"] == "not_listed"
    assert parse_baggage([{"together": {"book_with": "X"}}])["checked"] == "unknown"


def test_add_baggage_round_trip():
    from app.search import ReturnRequest, add_baggage, run_round_trip

    r = req(live_budget=20)
    ret = ReturnRequest(start=r.exit_end + timedelta(days=8), end=r.exit_end + timedelta(days=12))
    a, b, bags = (DemoLive(AIRPORTS, "USD", "economy") for _ in range(3))
    out = asyncio.run(run_round_trip(r, ret, (a, a), (b, b), AIRPORTS))
    asyncio.run(add_baggage(out["results"], bags, 3))
    assert bags.calls <= 9
    for row in out["results"][:3]:
        assert all("bags" in leg for leg in (row["leg1"], row["leg2"], row["return"]["leg"]))


def test_stop_and_duration_limits():
    import httpx
    from app.providers import SerpApiLive

    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        flights = [{"departure_airport": {"id": "YVR", "time": "2027-01-10 08:00"},
                    "arrival_airport": {"id": "YUL", "time": "2027-01-10 16:00"}, "airline": "AC"}]
        return httpx.Response(200, json={"best_flights": [
            {"flights": flights, "price": 100, "total_duration": 300},
            {"flights": flights * 2, "price": 90, "total_duration": 300},
            {"flights": flights, "price": 80, "total_duration": 900}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            live = SerpApiLive("k", client, "USD", "economy", max_stops=0, max_hours=10)
            res = await live.one_way("YVR", "YUL", date(2027, 1, 10))
            await live._raw({"engine": "google_flights_calendar", "type": 2})
            return res

    res = asyncio.run(go())
    assert [o["price"] for o in res["options"]] == [100]
    assert seen[0]["stops"] == "1" and seen[0]["max_duration"] == "600"
    assert seen[1]["stops"] == "1" and "max_duration" not in seen[1]

    live = DemoLive(AIRPORTS, "USD", "economy", max_stops=0)
    opts = asyncio.run(live.one_way("YVR", "LIS", date(2027, 1, 10)))["options"]
    assert opts and all(o["stops"] == 0 for o in opts)


def test_round_trip_skips_return_dates_before_arrival():
    from app.search import ReturnRequest, earliest_arrival, run_round_trip

    r = req(live_budget=20)  # stay of 2+ nights: nothing can reach B before exit_start + 2 days
    ret = ReturnRequest(start=r.exit_start, end=r.exit_end + timedelta(days=10))
    a, b = DemoLive(AIRPORTS, "USD", "economy"), DemoLive(AIRPORTS, "USD", "economy")
    out = asyncio.run(run_round_trip(r, ret, (a, a), (b, b), AIRPORTS))
    assert out["return_estimates"]
    assert all(date.fromisoformat(e["d"]) >= earliest_arrival(r) for e in out["return_estimates"])
