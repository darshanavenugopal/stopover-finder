# Stopover Finder

Finds the cheapest way to fly **A → C → B** with a stopover of a chosen length at **C**, where C and the exit date are flexible.

You enter From, To, a date range to leave in, the stopover length (nights or hours), cabin class, and optionally a list of stopover cities. The app:

1. Picks stopover cities: your list, or major hubs that are not too far out of the way (detour limit vs the direct distance).
2. Gets a price for every A→C and C→B date: by default from the **Google Flights calendar** (one SerpApi search per leg per city, in your cabin class), or optionally from the free but sparse **Travelpayouts cache**. It then ranks every date/city combination that fits your stopover length.
3. Checks the best combinations **on Google Flights** for actual flights, pairs them so the real stopover (arrival to departure at C) fits, and shows a ranked table with Google Flights links.
4. Optionally prices the top 3 as a single multi-city ticket.

A stopover trip is two independent one-way legs, so adding more stopover lengths doesn't add API calls.

## Keys (free)

Each person uses their own keys. No keys are stored in this repo.

| Key | Where | Free allowance | Needed? |
|---|---|---|---|
| SerpApi API key | https://serpapi.com/manage-api-key | 250 searches/month | Yes |
| Travelpayouts API token | travelpayouts.com → Profile → API token | Free | Only for the Travelpayouts shortlist |

Add them either in the app (**Settings**, stored only in your browser) or as environment variables `SERPAPI_API_KEY` and `TRAVELPAYOUTS_TOKEN` on the server. Tick **Use demo data** in Settings to try the app with made-up prices and no keys.

One run uses at most "Max SerpApi searches per run" (default 40): 2 per stopover city for date prices, the rest for flight details. A typical run takes 20–40 s. Results are reused for 6 hours, so repeating the same search is free.

> If you host this publicly with server-side keys, every visitor spends your quota. Leave the env vars unset and let people enter their own keys.

## Run it

Requires Python 3.10+.

```bash
pip install -r requirements.txt
python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000.

Tests: `pip install pytest && python -m pytest`

## Limits

- Travelpayouts cached prices can be days old, are mostly Economy, and have few prices for many long-haul routes (especially from North America); the Google calendar is the default for this reason.
- Separate tickets: if leg 1 is delayed, leg 2 isn't protected. Longer stopovers lower the risk.
- Visas, baggage and hotel costs at the stopover aren't included.
- Cities or dates with no prices are skipped (listed under "Stopover cities tried").
- Airline stopover programmes (Icelandair, TAP, Turkish, etc.) sometimes only show on the airline's site; the single-ticket check partly covers them.

## Layout

- `app/search.py` – hub selection, date pairing, ranking, stopover rules
- `app/providers.py` – SerpApi (Google Flights calendar + flight search), Travelpayouts (cached), demo providers
- `app/main.py` – FastAPI server and validation
- `app/static/` – the web UI
- `data/airports.json` – airport codes and coordinates (from Travelpayouts data)
