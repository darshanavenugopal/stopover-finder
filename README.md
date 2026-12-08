# Stopover Finder

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/darshanavenugopal/stopover-finder)

Finds the cheapest way to fly **A → C → B** with a stopover of a chosen length at **C**, where C and the exit date are flexible.

You enter From, To, a date range to leave in, the stopover length (nights or hours), cabin class, and optionally a list of stopover cities. The app:

1. Picks stopover cities: your list, or major hubs that are not too far out of the way (detour limit vs the direct distance).
2. Gets a price for every A→C and C→B date: by default from the **Google Flights calendar** (one SerpApi search per leg per city, in your cabin class), or optionally from the free but sparse **Travelpayouts cache**. It then ranks every date/city combination that fits your stopover length.
3. Checks the best combinations **on Google Flights** for actual flights, pairs them so the real stopover (arrival to departure at C) fits, and shows a ranked table with Google Flights links.
4. Optionally prices the top 3 as a single multi-city ticket.

**Round trips:** pick a trip type of *plain return* (B → A in a return date range; about 4 extra SerpApi searches) or *stopover both ways* (B → D → A with its own stopover length and cities; uses the search budget once per direction). Outbound and return are searched separately and paired so the return leaves at least 6 h after you land at B; results rank the cheapest whole-trip total. The single-ticket check is one-way only.

**Airlines:** choose *Only these* or *Exclude these* and list 2-letter airline codes (AC, BA) or alliances (Star Alliance, oneworld, SkyTeam). Google Flights applies the filter to every search, so it costs nothing extra. The Travelpayouts shortlist ignores it.

**Stops and flight time:** set a maximum number of stops (nonstop, 1 or 2) and/or maximum hours for each flight (each leg, not the whole trip). Google Flights applies both, so they cost nothing extra. The calendar shortlist only applies the stop limit; flights over the hour limit are dropped in the live check.

**Baggage:** under More options, check the checked-bag allowance for the top 3 or 5 results. Each distinct flight costs one extra SerpApi search (shown in the quota line). It reads the first seller's baggage note on Google Flights, usually the airline: *included*, a fee (e.g. $60), *not listed* (usually means extra), or *unknown*. Hover the note for the full text. It depends on the fare and seller, so confirm before booking.

A stopover trip is two independent one-way legs, so adding more stopover lengths doesn't add API calls.

## Keys (free)

Each person uses their own keys. No keys are stored in this repo.

| Key | Where | Free allowance | Needed? |
|---|---|---|---|
| SerpApi API key | https://serpapi.com/manage-api-key | 250 searches/month | Yes |
| Travelpayouts API token | travelpayouts.com → Profile → API token | Free | Only for the Travelpayouts shortlist |

Add them either in the app (**Settings**, stored only in your browser) or as environment variables `SERPAPI_API_KEY` and `TRAVELPAYOUTS_TOKEN` on the server. Tick **Use demo data** in Settings to try the app with made-up prices and no keys.

One run uses at most "Max SerpApi searches per run" (default 40): 2 per stopover city for date prices, the rest for flight details. A typical run takes 20–40 s. Results are reused for 6 hours, so repeating the same search is free.

> If your copy is on a public URL and has server-side keys, anyone who finds the URL can spend your quota. Set `APP_PASSWORD`, or leave the keys unset and enter them in Settings.

## Get your own copy (free, no coding)

1. Get a free SerpApi key (see the table above).
2. Click **Deploy to Render** at the top of this page and sign in to Render (free; GitHub sign-in works).
3. Render asks for three values:
   - `APP_PASSWORD`: any password. Your browser asks for it when you open the app (leave the username blank or type anything).
   - `SERPAPI_API_KEY`: your SerpApi key.
   - `TRAVELPAYOUTS_TOKEN`: optional, leave blank.
4. Click **Apply** and wait about 3 minutes. Your app's link is on the Render dashboard (`https://stopover-finder-xxxx.onrender.com`).

The free plan sleeps after 15 minutes without visits, so the first page load afterwards takes about a minute. It costs nothing.

### Other hosts

The repo includes a `Dockerfile` that listens on `$PORT` (default 8000). Set the same environment variables.

**Azure App Service** (Free F1 plan works):

1. In the Azure portal: **Create a resource → Web App**. Publish: **Code**, Runtime stack: **Python 3.12**, Linux, Pricing plan: **Free F1**.
2. **Deployment Center** → Source: **GitHub** → pick your fork or this repo, branch `main`.
3. **Configuration → General settings → Startup command:** `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`
4. **Environment variables:** add `APP_PASSWORD`, `SERPAPI_API_KEY` (and optionally `TRAVELPAYOUTS_TOKEN`), then save.
5. Open `https://<your-app>.azurewebsites.net`.

Or with the Azure CLI from a clone of the repo: `az webapp up --runtime PYTHON:3.12 --sku F1 --name <your-app>`, then set the startup command and variables as above.

## Run it on your computer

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
- Visas, baggage fees and hotel costs at the stopover aren't added to the totals.
- Cities or dates with no prices are skipped (listed under "Stopover cities tried").
- Airline stopover programmes (Icelandair, TAP, Turkish, etc.) sometimes only show on the airline's site; the single-ticket check partly covers them.

## Layout

- `app/search.py` – hub selection, date pairing, ranking, stopover rules
- `app/providers.py` – SerpApi (Google Flights calendar + flight search), Travelpayouts (cached), demo providers
- `app/main.py` – FastAPI server, validation and the optional `APP_PASSWORD` gate
- `render.yaml`, `Dockerfile` – hosting config
- `app/static/` – the web UI
- `data/airports.json` – airport codes and coordinates (from Travelpayouts data)
