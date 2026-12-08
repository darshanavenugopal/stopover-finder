const $ = (id) => document.getElementById(id);
const store = window.localStorage;
const FIELDS = ["origin", "destination", "stayMin", "stayMax", "stayUnit", "travelClass", "via", "currency", "maxDetour", "maxHubs", "liveBudget", "shortlistSource", "tripType", "returnStayMin", "returnStayMax", "returnStayUnit", "returnVia", "airlineMode", "airlines", "baggageTop", "maxStops", "maxHours"];
const codes = (v) => v.split(/[,\s]+/).filter(Boolean);

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function money(v, cur) {
  if (v == null) return "—";
  try { return new Intl.NumberFormat(undefined, { style: "currency", currency: cur, maximumFractionDigits: 0 }).format(v); }
  catch { return `${Math.round(v)} ${cur}`; }
}

function fmtDate(iso) {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
}

function fmtTime(s) { return s.slice(11, 16); }

function setupAutocomplete(inputId, listId) {
  let timer;
  $(inputId).addEventListener("input", () => {
    clearTimeout(timer);
    const q = $(inputId).value.trim();
    if (q.length < 2 || /^[A-Za-z]{3} —/.test(q)) return;
    timer = setTimeout(async () => {
      const res = await fetch(`api/airports?q=${encodeURIComponent(q)}`);
      const list = await res.json();
      $(listId).innerHTML = list.map((a) => `<option value="${esc(a.code)}">${esc(a.city_name)} — ${esc(a.name)}</option>`).join("");
    }, 150);
  });
}

function loadPrefs() {
  for (const f of FIELDS) { const v = store.getItem("sf." + f); if (v !== null) $(f).value = v; }
  $("serpKey").value = store.getItem("sf.serpKey") || "";
  $("tpToken").value = store.getItem("sf.tpToken") || "";
  $("demo").checked = store.getItem("sf.demo") === "1";
  $("singleTicket").checked = store.getItem("sf.singleTicket") === "1";
  const today = new Date();
  const plus = (d) => new Date(today.getTime() + d * 864e5).toISOString().slice(0, 10);
  $("exitStart").min = plus(0);
  $("exitStart").value = store.getItem("sf.exitStart") >= plus(0) ? store.getItem("sf.exitStart") : plus(30);
  $("exitEnd").value = store.getItem("sf.exitEnd") >= $("exitStart").value ? store.getItem("sf.exitEnd") : plus(37);
  $("returnStart").value = store.getItem("sf.returnStart") >= $("exitStart").value ? store.getItem("sf.returnStart") : plus(44);
  $("returnEnd").value = store.getItem("sf.returnEnd") >= $("returnStart").value ? store.getItem("sf.returnEnd") : plus(51);
}

function updateTripType() {
  const t = $("tripType").value;
  $("returnBox").hidden = t === "one_way";
  $("returnStopover").hidden = t !== "round_trip_stopover";
  $("returnStart").required = $("returnEnd").required = t !== "one_way";
  $("outLegend").textContent = t === "one_way" ? "Stopover" : "Outbound stopover";
  $("singleTicketRow").hidden = t !== "one_way";
  $("searchBtn").textContent = t === "one_way" ? "Find cheapest stopover" : "Find cheapest round trip";
}

function savePrefs() {
  for (const f of FIELDS) store.setItem("sf." + f, $(f).value);
  store.setItem("sf.exitStart", $("exitStart").value);
  store.setItem("sf.exitEnd", $("exitEnd").value);
  store.setItem("sf.returnStart", $("returnStart").value);
  store.setItem("sf.returnEnd", $("returnEnd").value);
  store.setItem("sf.singleTicket", $("singleTicket").checked ? "1" : "0");
}

function notice(text, kind = "") {
  $("warnings").insertAdjacentHTML("beforeend", `<div class="notice ${kind}">${esc(text)}</div>`);
}

function bagText(b) {
  if (!b) return "";
  const title = esc((b.details || []).join(" · ") + (b.seller ? ` (sold by ${b.seller})` : ""));
  if (b.checked === "included") return ` · <span class="bag-included" title="${title}">checked bag included</span>`;
  if (b.checked === "fee") return ` · <span class="bag-fee" title="${title}">checked bag ${b.fee != null ? money(b.fee, CUR) : "extra"}</span>`;
  if (b.checked === "not_listed") return ` · <span title="${title}">checked bag not listed (likely extra)</span>`;
  return " · checked bag: unknown";
}

function legCell(leg, date, url) {
  const stops = leg.stops === 0 ? "nonstop" : `${leg.stops} stop${leg.stops > 1 ? "s" : ""}${leg.via.length ? " via " + leg.via.join(", ") : ""}`;
  const link = url ? ` · <a href="${esc(url)}" target="_blank" rel="noopener">Google Flights</a>` : "";
  return `${esc(fmtDate(date))} <span class="mono">${esc(fmtTime(leg.depart))}→${esc(fmtTime(leg.arrive))}</span>${leg.arrive.slice(0, 10) !== leg.depart.slice(0, 10) ? " <small style='display:inline'>+1</small>" : ""}
    <small>${esc(leg.from)}→${esc(leg.to)} · ${esc(leg.airlines.join(", "))} · ${esc(stops)} · ${money(leg.price, CUR)}${bagText(leg.bags)}${link}</small>`;
}

let CUR = "USD";

function returnCell(r) {
  if (r.kind === "plain") return legCell(r.leg, r.d, r.url);
  return `<strong>${esc(r.hub_name)}</strong> <span class="mono">${esc(r.hub)}</span> · ${esc(r.stay)}
    <div>${legCell(r.leg1, r.d1, r.leg1_url)}</div><div>${legCell(r.leg2, r.d2, r.leg2_url)}</div>`;
}

function estimatesTable(rows) {
  return `<thead><tr><th>Estimate</th><th>Stopover</th><th>Leg 1 date</th><th>Leg 2 date</th><th>Leg 1</th><th>Leg 2</th></tr></thead><tbody>` +
    rows.map((e) => `<tr><td class="num">${money(e.estimate, CUR)}</td><td>${esc(e.hub_name)} <span class="mono">${esc(e.hub)}</span></td>
      <td>${esc(fmtDate(e.d1))}</td><td>${esc(fmtDate(e.d2))}</td><td class="num">${money(e.price1, CUR)}</td><td class="num">${money(e.price2, CUR)}</td></tr>`).join("") + "</tbody>";
}

function render(data) {
  CUR = $("currency").value;
  for (const w of data.warnings) notice(w);
  if (data.demo) notice("Demo data: these prices and flights are made up.");

  const s = data.stats;
  $("stats").textContent = `${data.results.length} live options · ${s.live_calls ?? 0} SerpApi searches used${s.live_cache_hits ? ` (+${s.live_cache_hits} reused from the last 6 h)` : ""} · ${s.combos_considered ?? 0} date/city combinations compared`;

  if (data.results.length) {
    const single = data.results.some((r) => r.single_ticket);
    const round = data.trip_type !== "one_way";
    $("results").innerHTML = `<thead><tr><th>#</th><th>Total</th><th>Stopover</th><th>Leg 1</th><th>Stay</th><th>Leg 2</th>${round ? "<th>Return</th>" : ""}${single ? "<th>One ticket</th>" : ""}<th>${round ? "Outbound shortlist est." : "Shortlist est."}${$("shortlistSource").value === "travelpayouts" && $("travelClass").value !== "economy" ? " (economy)" : ""}</th></tr></thead><tbody>` +
      data.results.map((r, i) => `<tr>
        <td>${i + 1}</td>
        <td class="num"><strong>${money(r.total, CUR)}</strong>${round ? `<small>out ${money(r.outbound_total, CUR)}<br>back ${money(r.return.total, CUR)}</small>` : ""}</td>
        <td><strong>${esc(r.hub_name)}</strong> <span class="mono">${esc(r.hub)}</span></td>
        <td>${legCell(r.leg1, r.d1, r.leg1_url)}</td>
        <td>${esc(r.stay)}</td>
        <td>${legCell(r.leg2, r.d2, r.leg2_url)}</td>
        ${round ? `<td>${returnCell(r.return)}</td>` : ""}
        ${single ? `<td class="num">${r.single_ticket ? (r.single_ticket.url ? `<a href="${esc(r.single_ticket.url)}" target="_blank" rel="noopener">${money(r.single_ticket.price, CUR)}</a>` : money(r.single_ticket.price, CUR)) : ""}</td>` : ""}
        <td class="num muted">${money(r.estimate, CUR)}</td>
      </tr>`).join("") + "</tbody>";
  } else {
    $("results").innerHTML = `<tbody><tr><td class="muted">No live results. See the notes above and the shortlist below.</td></tr></tbody>`;
  }
  $("resultsCard").hidden = false;

  if (data.estimates.length) {
    $("estimates").innerHTML = estimatesTable(data.estimates);
    $("estimatesCard").hidden = false;
  }
  const back = data.return_estimates || [];
  if (back.length) {
    $("returnEstimates").innerHTML = back[0].hub ? estimatesTable(back) :
      `<thead><tr><th>Estimate</th><th>Date</th></tr></thead><tbody>` +
      back.map((e) => `<tr><td class="num">${money(e.estimate, CUR)}</td><td>${esc(fmtDate(e.d))}</td></tr>`).join("") + "</tbody>";
    $("returnEstimatesCard").hidden = false;
  }

  const hubList = (hs) => hs.map((h) => `${h.code} (${h.detour}×${h.cached_leg1 && h.cached_leg2 ? "" : ", no prices"})`).join(" · ");
  const rh = data.return_hubs || [];
  $("hubs").textContent = (rh.length ? "Outbound: " : "") + hubList(data.hubs) + (rh.length ? "  —  Return: " + hubList(rh) : "");
  $("hubsCard").hidden = !data.hubs.length;
}

async function search(ev) {
  ev.preventDefault();
  savePrefs();
  $("warnings").innerHTML = "";
  for (const id of ["resultsCard", "estimatesCard", "returnEstimatesCard", "hubsCard"]) $(id).hidden = true;
  const body = {
    origin: $("origin").value, destination: $("destination").value,
    exit_start: $("exitStart").value, exit_end: $("exitEnd").value,
    stay_min: Number($("stayMin").value), stay_max: Number($("stayMax").value), stay_unit: $("stayUnit").value,
    travel_class: $("travelClass").value, currency: $("currency").value,
    via: codes($("via").value),
    trip_type: $("tripType").value,
    return_start: $("tripType").value === "one_way" ? null : $("returnStart").value,
    return_end: $("tripType").value === "one_way" ? null : $("returnEnd").value,
    return_stay_min: Number($("returnStayMin").value), return_stay_max: Number($("returnStayMax").value),
    return_stay_unit: $("returnStayUnit").value, return_via: codes($("returnVia").value),
    airline_mode: $("airlineMode").value, airlines: $("airlines").value.split(",").map((x) => x.trim()).filter(Boolean),
    baggage_top: Number($("baggageTop").value),
    max_stops: $("maxStops").value === "" ? null : Number($("maxStops").value),
    max_hours: Number($("maxHours").value) || null,
    max_detour: Number($("maxDetour").value), max_hubs: Number($("maxHubs").value), live_budget: Number($("liveBudget").value),
    shortlist_source: $("shortlistSource").value,
    check_single_ticket: $("singleTicket").checked, demo: $("demo").checked,
    serpapi_key: $("serpKey").value || null, travelpayouts_token: $("tpToken").value || null,
  };
  $("searchBtn").disabled = true;
  $("status").textContent = "Searching… pricing every date and city, then checking flight details for the best options (about 10–60 s).";
  const t0 = performance.now();
  try {
    const res = await fetch("api/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) {
      const msg = typeof data.detail === "string" ? data.detail : (data.detail || []).map((d) => d.msg).join("; ");
      notice(msg || `Search failed (HTTP ${res.status}).`, "error");
      $("status").textContent = "";
      return;
    }
    $("status").textContent = `Done in ${((performance.now() - t0) / 1000).toFixed(0)} s.`;
    render(data);
  } catch (e) {
    notice("Search failed: " + e.message, "error");
    $("status").textContent = "";
  } finally {
    $("searchBtn").disabled = false;
    loadQuota();
  }
}

let QUOTA = null;

function runBudget() {
  const budget = Number($("liveBudget").value) || 0;
  const google = $("shortlistSource").value === "google";
  const trip = $("tripType").value;
  return (trip === "one_way" ? budget : trip === "round_trip" ? budget + (google ? 4 : 3) : budget * 2) + baggageCalls();
}

function baggageCalls() {
  const legs = { one_way: 2, round_trip: 3, round_trip_stopover: 4 }[$("tripType").value];
  return (Number($("baggageTop").value) || 0) * legs;
}

function updateEstimate() {
  const budget = Number($("liveBudget").value) || 0;
  const google = $("shortlistSource").value === "google";
  const trip = $("tripType").value;
  const maxCities = (n) => google ? Math.min(n, Math.max(1, Math.floor((budget - Math.min(10, Math.floor(budget / 2))) / 2))) : n;
  const out = maxCities(codes($("via").value).length || Number($("maxHubs").value) || 0);
  const back = maxCities(codes($("returnVia").value).length || Number($("maxHubs").value) || 0);
  const detail = google ? ` (${out * 2} for date prices across ${out} cities, the rest for flight details)` : "";
  if (trip === "one_way") $("estimate").textContent = `Uses up to ${budget} SerpApi searches${detail}.`;
  else if (trip === "round_trip") $("estimate").textContent = `Uses up to ${budget + (google ? 4 : 3)} SerpApi searches: ${budget} outbound${detail}, ${google ? 4 : 3} for the return.`;
  else $("estimate").textContent = `Uses up to ${budget * 2} SerpApi searches: ${budget} each way (${out} outbound and ${back} return stopover cities).`;
  const bags = baggageCalls();
  if (bags) $("estimate").textContent += ` Plus up to ${bags} for baggage.`;
  renderQuota();
}

function renderQuota() {
  const el = $("quota");
  if ($("demo").checked) { el.textContent = "Demo data: no searches used."; el.classList.remove("over"); return; }
  if (!QUOTA) { el.textContent = ""; return; }
  const q = QUOTA, need = runBudget();
  const hourLeft = q.hour_limit != null && q.hour_used != null ? q.hour_limit - q.hour_used : null;
  const renews = q.renews ? `, renews ${fmtDate(q.renews)}` : "";
  let text = `This search: up to ${need} of your ${q.left} SerpApi searches left this month (${q.used_this_month} of ${q.per_month} used${renews}).`;
  if (hourLeft != null) text += ` Hourly limit: ${hourLeft} of ${q.hour_limit} left this hour.`;
  text += " Repeats within 6 h are free.";
  const over = need > q.left || (hourLeft != null && need > hourLeft);
  if (over) text += " Not enough left for the full budget: lower \"Max SerpApi searches per run\" or results may be partial.";
  el.textContent = text;
  el.classList.toggle("over", over);
}

async function loadQuota() {
  QUOTA = null;
  if ($("demo").checked) return renderQuota();
  try {
    const res = await fetch("api/quota", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serpapi_key: $("serpKey").value || null }) });
    QUOTA = res.ok ? await res.json() : null;
  } catch { QUOTA = null; }
  renderQuota();
}

async function init() {
  loadPrefs();
  for (const id of ["liveBudget", "shortlistSource", "via", "maxHubs", "tripType", "returnVia", "demo", "baggageTop"]) $(id).addEventListener("input", updateEstimate);
  $("tripType").addEventListener("change", () => { updateTripType(); updateEstimate(); });
  updateTripType();
  updateEstimate();
  setupAutocomplete("origin", "originList");
  setupAutocomplete("destination", "destList");
  $("form").addEventListener("submit", search);
  $("settingsBtn").addEventListener("click", () => { $("settings").hidden = !$("settings").hidden; });
  $("saveSettings").addEventListener("click", () => {
    store.setItem("sf.serpKey", $("serpKey").value.trim());
    store.setItem("sf.tpToken", $("tpToken").value.trim());
    store.setItem("sf.demo", $("demo").checked ? "1" : "0");
    $("settings").hidden = true;
    loadQuota();
  });
  $("demo").addEventListener("change", () => { store.setItem("sf.demo", $("demo").checked ? "1" : "0"); loadQuota(); });
  loadQuota();
  try {
    const cfg = await (await fetch("api/config")).json();
    const k = cfg.server_keys;
    if (k.serpapi && k.travelpayouts) $("serverKeys").textContent = "This server already has keys set, so these fields are optional.";
    else if (!$("serpKey").value && !$("tpToken").value && !$("demo").checked) $("settings").hidden = false;
  } catch {}
}

init();
