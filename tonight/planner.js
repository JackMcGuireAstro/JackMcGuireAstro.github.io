// Tonight's sky: which CTAS transients, WorldsIndex planetary systems and planet transits
// are up tonight from a chosen observatory. Everything is computed in the visitor's browser
// from the site's own published catalogs; nothing is sent anywhere or stored.
import { nightGrid, visibility, localNoonUtc, altitudeDeg, airmass, utcMsToBjdTdb, bjdTdbToUtcMs, localSiderealDeg, moonPosition, separationDeg, julianDate, TT_MINUS_UTC_SECONDS } from "./astro.js?v=20261004";
import { transitsBetween } from "../worldsindex/assets/ephemeris.js?v=20261004";
// The CTAS follow-up rules (objective kind per record) and the CCD model behind the exposure
// calculator, so the CTAS list doubles as tonight's follow-up sheet. followup.js is a classic
// script that registers itself on globalThis.
import "../ctas/followup.js?v=20261029";
import * as ccd from "../tools/exposure/ccd.js?v=20261029";
import { savedSites, saveSite } from "./sites.js?v=20261029";
const Followup = globalThis.CTASFollowup;

export const SITES = [
  { id: "wiro", name: "WIRO (Wyoming Infrared Observatory)", lat: 41.0979, lon: -105.9767, tz: "America/Denver" },
  { id: "rbo", name: "Red Buttes Observatory (UW)", lat: 41.1764, lon: -105.5739, tz: "America/Denver" },
  { id: "kpno", name: "Kitt Peak, Arizona", lat: 31.9583, lon: -111.5967, tz: "America/Phoenix" },
  { id: "apo", name: "Apache Point, New Mexico", lat: 32.7803, lon: -105.8203, tz: "America/Denver" },
  { id: "mko", name: "Maunakea, Hawaiʻi", lat: 19.8207, lon: -155.4681, tz: "Pacific/Honolulu" },
  { id: "lco", name: "Las Campanas, Chile", lat: -29.0146, lon: -70.6926, tz: "America/Santiago" },
  { id: "rubin", name: "Cerro Pachón (Rubin), Chile", lat: -30.2446, lon: -70.7494, tz: "America/Santiago" },
  { id: "lapalma", name: "Roque de los Muchachos, La Palma", lat: 28.7606, lon: -17.8816, tz: "Atlantic/Canary" },
  { id: "saao", name: "Sutherland (SAAO), South Africa", lat: -32.3794, lon: 20.8106, tz: "Africa/Johannesburg" },
  { id: "sso", name: "Siding Spring, Australia", lat: -31.2733, lon: 149.0617, tz: "Australia/Sydney" },
];

const $ = (selector) => document.querySelector(selector);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const state = { ctas: null, worlds: null, transits: null, grid: null, rows: [], selected: null, prefill: null };

// ------------------------------------------------------------------ catalogs
export function ctasTargets(summary) {
  const cols = summary.candidate_columns || [], at = Object.fromEntries(cols.map((c, i) => [c, i]));
  const column = (r, name) => (name in at ? r[at[name]] : undefined);
  return (summary.candidate_rows || []).map((r) => ({
    kind: "ctas", id: r[at.event_id], name: r[at.name], ra: r[at.ra_deg], dec: r[at.dec_deg],
    detail: [r[at.classification], r[at.discovery_survey]].filter(Boolean).join(" · "),
    mag: r[at.discovery_magnitude], discovered: r[at.discovery_time], score: r[at.ctas_score], role: r[at.record_role],
    href: `../ctas.html?event=${encodeURIComponent(r[at.event_id])}#dossier`,
    followup: followupFor({
      event_id: r[at.event_id], name: r[at.name], ra_deg: r[at.ra_deg], dec_deg: r[at.dec_deg], status: column(r, "status"),
      record_role: r[at.record_role], ranking_channel: column(r, "ranking_channel") ?? "optical", classification: r[at.classification],
      discovery_time: r[at.discovery_time], discovery_magnitude: r[at.discovery_magnitude], discovery_survey: r[at.discovery_survey],
      n_spectra: column(r, "n_spectra") ?? 0, n_observations: column(r, "n_observations") ?? 0, photometry_outcomes: column(r, "photometry_outcomes") ?? {},
    }),
  })).filter((t) => t.role === "follow-up-target-candidate" && Number.isFinite(t.ra) && Number.isFinite(t.dec));
}

// The follow-up objective for one compact CTAS row: its kinds ("imaging + spectroscopy") and
// cadence, from the same rules the exporter publishes in each dossier.
export function followupFor(rowLike) {
  if (!Followup) return null;
  const block = Followup.derive(rowLike);
  return { block, kinds: block.objectives.map((o) => o.kind), text: block.objectives.map((o) => o.kind).join(" + ") || "none", cadence: block.cadence.code };
}

// Which of Jack's telescopes could take the suggested observation tonight, from the
// placeholder WIRO and Red Buttes profiles: S/N 20 in r within 3 x 600 s at the target's best
// airmass, and the spectroscopy threshold. `airmass` and `moonIllumination` come from tonight.
export function feasibleTelescopes(followup, { airmass, moonIllumination } = {}) {
  if (!Followup || !followup || !followup.block.objectives.length) return [];
  const sky = moonIllumination == null ? "grey" : moonIllumination < 0.25 ? "dark" : moonIllumination < 0.75 ? "grey" : "bright";
  const windows = ccd.TELESCOPES.map((t) => ({ site: { telescope: t.id }, best_airmass: Number.isFinite(airmass) ? Math.max(1, airmass) : 1.5, sky_preset: sky }));
  return Followup.feasibility(followup.block, ccd, { windows });
}

// A target carried in the address (a dossier's "Open in the Tonight planner" link):
// ?site=wiro&list=ctas&event=<uuid>&name=AT2026abc&ra=66.13&dec=-0.73&mag=19.8. Only values
// the page can use are kept; a target needs both coordinates.
export function prefillFromQuery(params) {
  const get = (key) => (params.get(key) ?? "").trim();
  const out = {};
  if (SITES.some((s) => s.id === get("site"))) out.site = get("site");
  if (["ctas", "worlds", "transits", "both", "next30"].includes(get("list"))) out.list = get("list");
  if (/^\d{4}-\d{2}-\d{2}$/.test(get("date"))) out.date = get("date");
  const ra = Number(get("ra")), dec = Number(get("dec")), mag = Number(get("mag"));
  if (get("ra") !== "" && get("dec") !== "" && ra >= 0 && ra < 360 && Math.abs(dec) <= 90) {
    out.target = { kind: "ctas", id: get("event") || `query:${ra},${dec}`, name: get("name").slice(0, 80) || "Linked target", ra, dec,
      mag: get("mag") !== "" && Number.isFinite(mag) && mag > -5 && mag < 35 ? mag : null, fromLink: true,
      detail: "From the dossier link", score: null, role: "follow-up-target-candidate",
      href: get("event") ? `../ctas.html?event=${encodeURIComponent(get("event"))}#dossier` : "../ctas.html" };
    out.target.followup = followupFor({ event_id: out.target.id, name: out.target.name, ra_deg: ra, dec_deg: dec, status: "candidate",
      record_role: "follow-up-target-candidate", ranking_channel: "optical", classification: "Unclassified", discovery_magnitude: out.target.mag });
  } else if (get("event")) out.event = get("event");
  return out;
}

export function worldsSystems(index, { includeCandidates = false } = {}) {
  const systems = new Map();
  for (const o of index.objects || []) {
    if (!Number.isFinite(o.raDeg) || !Number.isFinite(o.decDeg)) continue;
    if (!(o.normalizedStatus === "CONFIRMED" || (includeCandidates && o.normalizedStatus === "CANDIDATE"))) continue;
    const key = o.systemId || o.hostName || o.objectId;
    const system = systems.get(key) || { kind: "worlds", id: key, name: o.hostName || o.name, ra: o.raDeg, dec: o.decDeg,
      planets: [], href: `../worldsindex/?object=${encodeURIComponent(o.objectId)}&section=object` };
    system.planets.push(o.name);
    systems.set(key, system);
  }
  return [...systems.values()].map((s) => ({ ...s, detail: `${s.planets.length} ${s.planets.length === 1 ? "planet" : "planets"}: ${s.planets.slice(0, 3).join(", ")}${s.planets.length > 3 ? "…" : ""}` }));
}

// ------------------------------------------------------------------ transits
// Rows of worldsindex/data/transit-ephemerides.json.gz as objects; candidates only when asked.
export function transitTargets(artifact, { includeCandidates = false } = {}) {
  const cols = artifact.columns || [];
  return (artifact.rows || []).map((r) => Object.fromEntries(cols.map((c, i) => [c, r[i]])))
    .filter((e) => Number.isFinite(e.raDeg) && Number.isFinite(e.decDeg) && e.periodDays > 0 && Number.isFinite(e.t0Bjd))
    .filter((e) => e.status === "CONFIRMED" || e.status === "CONTROVERSIAL" || (includeCandidates && e.status === "CANDIDATE"));
}

// The dark part of a night grid (Sun below the twilight limit) as UTC milliseconds.
export function darkWindow(grid) {
  const dark = grid.samples.filter((s) => s.sunAlt < grid.twilightDeg);
  if (!dark.length) return null;
  return { from: grid.darkStart ?? dark[0].ms, to: grid.darkEnd ?? dark[dark.length - 1].ms };
}

// Transits whose ingress-egress overlaps the dark window while the target is above
// `altLimit`. Each ephemeris (BJD_TDB) is propagated to tonight and converted to UTC with the
// barycentric correction for the target's direction. `fraction` is the share of the transit
// (sampled every ~2 minutes, ends included) that is dark with the target above the limit;
// `full` means all of it is.
export function transitsTonight(ephemerides, { grid, latDeg, lonDeg, altLimit }) {
  const night = darkWindow(grid);
  if (!night) return [];
  const out = [];
  for (const eph of ephemerides) {
    if (!(eph.durationHours > 0)) continue;
    const { raDeg: ra, decDeg: dec } = eph;
    const startBjd = utcMsToBjdTdb(night.from, ra, dec), endBjd = utcMsToBjdTdb(night.to, ra, dec);
    for (const t of transitsBetween(eph, startBjd, endBjd)) {
      const ingressMs = bjdTdbToUtcMs(t.ingressBjd, ra, dec), midMs = bjdTdbToUtcMs(t.midBjd, ra, dec), egressMs = bjdTdbToUtcMs(t.egressBjd, ra, dec);
      if (Math.min(egressMs, night.to) <= Math.max(ingressMs, night.from)) continue;
      const alt = (ms) => altitudeDeg(ra, dec, latDeg, localSiderealDeg(ms, lonDeg));
      const n = Math.max(2, Math.round(eph.durationHours * 30) + 1);
      let good = 0;
      for (let i = 0; i < n; i++) {
        const ms = ingressMs + ((egressMs - ingressMs) * i) / (n - 1);
        if (ms >= night.from && ms <= night.to && alt(ms) >= altLimit) good += 1;
      }
      if (!good) continue;
      const moon = moonPosition(julianDate(midMs));
      out.push({
        ...eph, epoch: t.epoch, midBjd: t.midBjd, ingressMs, midMs, egressMs,
        altIngress: alt(ingressMs), altMid: alt(midMs), altEgress: alt(egressMs),
        fraction: good / n, full: good === n, sigmaMinutes: t.sigmaDays === null ? null : t.sigmaDays * 1440,
        moonSep: separationDeg(ra, dec, moon.ra, moon.dec),
        barycentricSeconds: (t.midBjd - (julianDate(midMs) + TT_MINUS_UTC_SECONDS / 86400)) * 86400,
        href: `../worldsindex/?object=${encodeURIComponent(eph.objectId)}&section=object`,
      });
    }
  }
  // Fully observable transits first, in time order; then partial ones, most-seen first.
  return out.sort((a, b) => (b.full ? 1 : 0) - (a.full ? 1 : 0) || (a.full ? a.midMs - b.midMs : b.fraction - a.fraction) || a.midMs - b.midMs || a.name.localeCompare(b.name));
}

// The cross-product list (Track 4): the CTAS follow-up targets up longest tonight and the fully
// observable transits, with the same dark window, altitude limit and Moon. `ephemerides` may be
// null when the transit list is not published.
export const TOP_COUNT = 10;
export function topTonight({ ctas, ephemerides, grid, site, altLimit, sigmaMax = Infinity, count = TOP_COUNT }) {
  const transients = (ctas || []).map((t) => ({ ...t, vis: visibility(grid, t.ra, t.dec, site.lat, altLimit) }))
    .filter((t) => t.vis.hours > 0)
    .sort((a, b) => b.vis.hours - a.vis.hours || (b.score ?? 0) - (a.score ?? 0) || b.vis.maxAlt - a.vis.maxAlt)
    .slice(0, count);
  const transits = ephemerides ? transitsTonight(ephemerides, { grid, latDeg: site.lat, lonDeg: site.lon, altLimit })
    .filter((t) => t.full && t.sigmaMinutes !== null && t.sigmaMinutes <= sigmaMax).slice(0, count) : null;
  return { transients, transits };
}

export function runSheetHref(site, date, ids) {
  const params = new URLSearchParams({ site: site.id, date });
  if (ids && ids.length) params.set("events", ids.slice(0, 20).join(","));
  return `runsheet.html?${params.toString()}`;
}

// The shared run list (tools/lib/run-cart.js, loaded after the page): a row's item, its toggle
// button and an "add these" button. A transit carries tonight's window so the run sheet can show it.
export function runListItem(t) {
  if (t.kind === "transit") {
    const win = { site: t.site ?? null, ingressMs: t.ingressMs, midMs: t.midMs, egressMs: t.egressMs, sigmaMinutes: t.sigmaMinutes, altMid: t.altMid, state: t.full ? "full" : "partial" };
    return { kind: "planet", id: t.objectId, name: t.name, ra: t.raDeg ?? t.ra, dec: t.decDeg ?? t.dec, transitWindow: win };
  }
  return { kind: "ctas", id: t.id, name: t.name, ra: t.ra, dec: t.dec };
}
export function runListButton(t, siteId) {
  const item = runListItem(t);
  if (!item.id || !Number.isFinite(item.ra) || !Number.isFinite(item.dec)) return "";
  if (item.transitWindow) item.transitWindow.site = siteId;
  const win = item.transitWindow ? ` data-window="${esc(JSON.stringify(item.transitWindow))}"` : "";
  return ` <button type="button" class="runlist-toggle" data-runcart-toggle data-runcart-compact data-kind="${item.kind}" data-id="${esc(item.id)}" data-name="${esc(item.name)}" data-ra="${item.ra}" data-dec="${item.dec}"${win} aria-pressed="false">+ Run list</button>`;
}
export function runListAddMany(rows, siteId, label) {
  const items = rows.map((t) => { const item = runListItem(t); if (item.transitWindow) item.transitWindow.site = siteId; return item; })
    .filter((item) => item.id && Number.isFinite(item.ra) && Number.isFinite(item.dec));
  if (!items.length) return "";
  return `<span class="runlist-actions"><button type="button" class="button button-quiet" data-runcart-add-many="${esc(JSON.stringify(items))}">${esc(label)}</button> <a data-runcart-badge href="runsheet.html">Run list</a> <span class="runlist-status" data-runcart-status role="status" aria-live="polite"></span></span>`;
}

// The release's precomputed 30-night transit list for WIRO and Red Buttes (Track 4): rows of
// one site from `fromDate` on, grouped by night.
export function next30Rows(doc, siteId, fromDate) {
  const cols = doc?.columns || [], at = Object.fromEntries(cols.map((c, i) => [c, i]));
  const nights = new Map();
  for (const r of doc?.rows || []) {
    if (r[at.site] !== siteId || r[at.night] < fromDate) continue;
    if (!nights.has(r[at.night])) nights.set(r[at.night], []);
    nights.get(r[at.night]).push(Object.fromEntries(cols.map((c, i) => [c, r[i]])));
  }
  return [...nights.entries()].sort((a, b) => a[0].localeCompare(b[0]));
}
let observingPromise = null;
async function loadObservingWindows() {
  observingPromise ??= fetch("../worldsindex/data/observing-windows.json", { cache: "no-cache" }).then((r) => {
    if (r.status === 404) throw Error("the 30-night list is not published yet; it arrives with the next WorldsIndex release");
    if (!r.ok) throw Error(`WorldsIndex 30-night list unavailable (${r.status})`);
    return r.json();
  });
  return observingPromise;
}

async function loadCtas() {
  if (state.ctas) return state.ctas;
  // The complete catalog index: the first-screen summary carries full rows for at most 200 of
  // the day's reports, and the planner must see every follow-up target. Same columns.
  const r = await fetch("../ctas/data/catalog-index.json", { cache: "no-cache" });
  if (!r.ok) throw Error(`CTAS catalog index unavailable (${r.status})`);
  state.ctas = ctasTargets(await r.json());
  return state.ctas;
}
async function loadWorlds() {
  if (state.worlds) return state.worlds;
  const r = await fetch("../worldsindex/data/catalog-index.json.gz", { cache: "no-cache" });
  if (!r.ok) throw Error(`WorldsIndex catalog unavailable (${r.status})`);
  let text;
  if (r.headers.get("content-encoding") === "gzip") text = await r.text();
  else text = await new Response(r.body.pipeThrough(new DecompressionStream("gzip"))).text();
  state.worlds = JSON.parse(text);
  return state.worlds;
}

async function loadTransits() {
  if (state.transits) return state.transits;
  const r = await fetch("../worldsindex/data/transit-ephemerides.json.gz", { cache: "no-cache" });
  if (r.status === 404) throw Error("the transit list is not published yet; it arrives with the next WorldsIndex release");
  if (!r.ok) throw Error(`WorldsIndex transit ephemerides unavailable (${r.status})`);
  let text;
  if (r.headers.get("content-encoding") === "gzip") text = await r.text();
  else text = await new Response(r.body.pipeThrough(new DecompressionStream("gzip"))).text();
  state.transits = JSON.parse(text);
  return state.transits;
}

// ------------------------------------------------------------------ settings
function settings() {
  const siteId = $("#site").value;
  const site = siteId === "custom"
    ? { id: "custom", name: "Custom site", lat: Number($("#lat").value), lon: Number($("#lon").value), tz: $("#tz").value || "UTC",
        elevation: $("#elev").value === "" ? null : Number($("#elev").value) }
    : [...SITES, ...savedSites()].find((s) => s.id === siteId);
  return { site, date: $("#date").value, twilight: Number($("#twilight").value), altLimit: Number($("#altlimit").value),
           list: $("#list").value, magLimit: $("#maglimit").value === "" ? NaN : Number($("#maglimit").value), candidates: $("#withcandidates").checked,
           sigmaMax: $("#sigmamax").value === "" ? Infinity : Number($("#sigmamax").value), fullOnly: $("#fullonly").checked };
}
const timeFmt = (ms, tz) => ms == null ? "—" : new Intl.DateTimeFormat(undefined, { timeZone: tz, hour: "2-digit", minute: "2-digit" }).format(new Date(ms));

// ------------------------------------------------------------------ compute + render
async function run() {
  const s = settings(), status = $("#status");
  if (!s.site || !Number.isFinite(s.site.lat) || !Number.isFinite(s.site.lon)) { status.textContent = "Enter a latitude and longitude."; return; }
  status.textContent = "Computing…";
  try {
    const noon = localNoonUtc(s.date, s.site.tz);
    state.grid = nightGrid({ noonUtcMs: noon, latDeg: s.site.lat, lonDeg: s.site.lon, twilightDeg: s.twilight });
    const g = state.grid;
    $("#night").innerHTML = g.usableCount
      ? `<dl class="facts"><div><dt>Sunset</dt><dd>${timeFmt(g.sunset, s.site.tz)}</dd></div><div><dt>Dark from</dt><dd>${timeFmt(g.darkStart, s.site.tz)}</dd></div>` +
        `<div><dt>Dark until</dt><dd>${timeFmt(g.darkEnd, s.site.tz)}</dd></div><div><dt>Sunrise</dt><dd>${timeFmt(g.sunrise, s.site.tz)}</dd></div>` +
        `<div><dt>Moon</dt><dd>${Math.round(g.moonIllumination * 100)}% lit</dd></div></dl><p class="muted">Times in ${esc(s.site.tz)}. "Dark" means the Sun is more than ${-s.twilight}° below the horizon.</p>`
      : `<p>The Sun never gets ${-s.twilight}° below the horizon at this site on this night.</p>`;
    if (s.list === "next30") {
      const doc = await loadObservingWindows();
      renderNext30(s, doc);
      state.rows = [];
      status.textContent = "";
      return;
    }
    if (s.list === "both") {
      const [ctasAll, ephemerides] = await Promise.all([loadCtas(), loadTransits().then((a) => transitTargets(a, { includeCandidates: false })).catch(() => null)]);
      const top = topTonight({ ctas: ctasAll, ephemerides, grid: g, site: s.site, altLimit: s.altLimit, sigmaMax: s.sigmaMax });
      state.rows = [];
      renderTop(s, top);
      status.textContent = "";
      return;
    }
    if (s.list === "transits") {
      const ephemerides = transitTargets(await loadTransits(), { includeCandidates: s.candidates });
      const all = transitsTonight(ephemerides, { grid: g, latDeg: s.site.lat, lonDeg: s.site.lon, altLimit: s.altLimit });
      const kept = all.filter((t) => (!s.fullOnly || t.full) && (t.sigmaMinutes === null ? !Number.isFinite(s.sigmaMax) : t.sigmaMinutes <= s.sigmaMax));
      state.rows = kept.map((t) => ({ ...t, kind: "transit", name: t.name, ra: t.raDeg, dec: t.decDeg }));
      renderTransitTable(s, { considered: ephemerides.length, overlapping: all.length, noDuration: ephemerides.filter((e) => !(e.durationHours > 0)).length });
      status.textContent = "";
      return;
    }
    let targets;
    if (s.list === "ctas") {
      targets = (await loadCtas()).filter((t) => !Number.isFinite(s.magLimit) || t.mag == null || t.mag <= s.magLimit);
      const linked = state.prefill?.target;
      if (linked && !targets.some((t) => t.id === linked.id)) targets = [linked, ...targets];
    } else {
      targets = worldsSystems(await loadWorlds(), { includeCandidates: s.candidates });
    }
    state.rows = targets.map((t) => ({ ...t, vis: visibility(g, t.ra, t.dec, s.site.lat, s.altLimit) }))
      .filter((t) => t.vis.hours > 0)
      .sort((a, b) => b.vis.hours - a.vis.hours || (b.score ?? 0) - (a.score ?? 0) || b.vis.maxAlt - a.vis.maxAlt);
    renderTable(s, targets.length);
    status.textContent = "";
    const wanted = state.prefill?.target?.id ?? state.prefill?.event;
    if (wanted) {
      const index = state.rows.findIndex((t) => t.id === wanted);
      if (index >= 0) select(index);
      else if (state.prefill?.target) status.textContent = `${state.prefill.target.name} is not above ${s.altLimit}° while it is dark at this site tonight.`;
      state.prefill = null;
    }
  } catch (error) {
    status.textContent = `Could not compute: ${error.message}`;
  }
}

function renderNext30(s, doc) {
  if (!(doc.sites || []).some((site) => site.id === s.site.id)) {
    $("#results").innerHTML = `<p>The precomputed list covers ${(doc.sites || []).map((site) => esc(site.name)).join(" and ")} only. Choose one of them, or use “Transits tonight” for another site.</p>`;
    $("#chart").innerHTML = "";
    return;
  }
  const tz = s.site.tz, nights = next30Rows(doc, s.site.id, s.date).slice(0, 30);
  const day = (iso) => new Intl.DateTimeFormat("en-GB", { timeZone: tz, weekday: "short", month: "short", day: "numeric" }).format(new Date(`${iso}T18:00:00Z`));
  $("#results").innerHTML = `<p class="muted">From the WorldsIndex release of ${esc(String(doc.windowStart || "").slice(0, 10))}: ${esc(doc.selection)} Times in ${esc(tz)}.</p>` +
    (nights.length ? nights.map(([night, rows]) => `<h3>${esc(day(night))}</h3><div class="table-wrap" role="region" aria-label="Transits on ${esc(night)}" tabindex="0"><table><caption class="visually-hidden">Full transit windows on the night of ${esc(night)}</caption><thead><tr><th scope="col">Planet</th><th scope="col">Window</th><th scope="col">Mid ±1σ</th><th scope="col">Depth</th><th scope="col">Alt (mid)</th><th scope="col">Moon</th></tr></thead><tbody>` +
      rows.slice(0, 12).map((r) => `<tr><th scope="row"><a href="../worldsindex/?object=${encodeURIComponent(r.objectId)}&amp;section=object">${esc(r.name)}</a></th><td>${timeFmt(Date.parse(r.windowStartUtc), tz)}–${timeFmt(Date.parse(r.windowEndUtc), tz)}</td>` +
        `<td>${timeFmt(Date.parse(r.midUtc), tz)} <small>±${Math.max(1, Math.round(r.sigmaMinutes))} min</small></td><td>${r.depthPpt == null ? "—" : `${Number(r.depthPpt).toPrecision(r.depthPpt < 1 ? 2 : 3)} ppt`}</td><td>${Math.round(r.altMidDeg)}°</td><td>${Math.round(r.moonSepDeg)}°, ${Math.round(r.moonIllumination * 100)}%</td></tr>`).join("") +
      `</tbody></table></div>`).join("") : "<p>No night of the list is on or after this date.</p>");
  $("#chart").innerHTML = "";
}

function renderTop(s, top) {
  const tz = s.site.tz, moon = state.grid ? state.grid.moonIllumination : null;
  const telescopes = (t) => feasibleTelescopes(t.followup, { airmass: t.vis.bestAirmass, moonIllumination: moon }).filter((f) => f.feasible).map((f) => `${f.label}: ${f.text}`).join("; ") || "—";
  const ids = top.transients.map((t) => t.id);
  const sheet = s.site.id !== "custom" && ids.length ? ` <a href="${esc(runSheetHref(s.site, s.date, ids))}" data-runsheet-link>Print a run sheet of just these transients</a>.` : "";
  const addTransients = runListAddMany(top.transients, s.site.id, "Add these transients to my run list");
  const addTransits = top.transits ? runListAddMany(top.transits.map((t) => ({ ...t, kind: "transit" })), s.site.id, "Add these transits to my run list") : "";
  $("#results").innerHTML = `<h3>Transients</h3><p class="muted">The ${top.transients.length} CTAS follow-up targets up longest above ${s.altLimit}° while it is dark.${sheet}</p>${addTransients ? `<p>${addTransients}</p>` : ""}` +
    (top.transients.length ? `<div class="table-wrap" role="region" aria-label="Top transients tonight" tabindex="0"><table><caption class="visually-hidden">Top CTAS transients tonight</caption><thead><tr><th scope="col">Transient</th><th scope="col">Class · survey</th><th scope="col">Mag</th><th scope="col">Objective</th><th scope="col">Feasible at</th><th scope="col">Hours up</th><th scope="col">Best time</th><th scope="col">Moon sep.</th><th scope="col"><span class="visually-hidden">Run list</span></th></tr></thead><tbody>` +
      top.transients.map((t) => `<tr><th scope="row"><a href="${esc(t.href)}">${esc(t.name)}</a></th><td>${esc(t.detail)}</td><td>${t.mag == null ? "—" : Number(t.mag).toFixed(1)}</td><td>${esc(t.followup ? t.followup.text : "—")}</td><td>${esc(telescopes(t))}</td><td>${t.vis.hours.toFixed(1)}</td><td>${timeFmt(t.vis.bestMs, tz)}</td><td>${t.vis.moonSep == null ? "—" : Math.round(t.vis.moonSep) + "°"}</td><td>${runListButton(t, s.site.id)}</td></tr>`).join("") +
      `</tbody></table></div>` : "<p>No CTAS follow-up target is up tonight with these settings.</p>") +
    `<h3>Transits</h3>` + (top.transits === null ? "<p>The transit list is not published yet.</p>" :
      `<p class="muted">The first ${top.transits.length} transits seen from start to end with the star above ${s.altLimit}° in the dark${Number.isFinite(s.sigmaMax) ? ` and a mid-time uncertainty of at most ${s.sigmaMax} minutes` : ""}, in time order.</p>${addTransits ? `<p>${addTransits}</p>` : ""}` +
      (top.transits.length ? `<div class="table-wrap" role="region" aria-label="Top transits tonight" tabindex="0"><table><caption class="visually-hidden">Top transits tonight</caption><thead><tr><th scope="col">Planet</th><th scope="col">Star</th><th scope="col">Ingress</th><th scope="col">Mid</th><th scope="col">Egress</th><th scope="col">Depth</th><th scope="col">Mid ±1σ</th><th scope="col">Moon sep.</th><th scope="col"><span class="visually-hidden">Run list</span></th></tr></thead><tbody>` +
        top.transits.map((t) => `<tr><th scope="row"><a href="${esc(t.href)}">${esc(t.name)}</a></th><td>${esc(t.host)}</td><td>${timeFmt(t.ingressMs, tz)}</td><td>${timeFmt(t.midMs, tz)}</td><td>${timeFmt(t.egressMs, tz)}</td><td>${t.depthPpt == null ? "—" : `${Number(t.depthPpt).toPrecision(t.depthPpt < 1 ? 2 : 3)} ppt`}</td><td>±${Math.max(1, Math.round(t.sigmaMinutes))} min</td><td>${Math.round(t.moonSep)}°</td><td>${runListButton({ ...t, kind: "transit" }, s.site.id)}</td></tr>`).join("") +
        `</tbody></table></div>` : "<p>No transit fits tonight with these settings.</p>"));
  $("#chart").innerHTML = "";
}

function renderTable(s, considered) {
  const shown = state.rows.slice(0, 200);
  const ctas = s.list === "ctas";
  const moon = state.grid ? state.grid.moonIllumination : null;
  const telescopes = (t) => feasibleTelescopes(t.followup, { airmass: t.vis.bestAirmass, moonIllumination: moon }).filter((f) => f.feasible).map((f) => `${f.label}: ${f.text}`).join("; ") || "—";
  $("#results").innerHTML = `<p class="muted">${state.rows.length.toLocaleString()} of ${considered.toLocaleString()} ${ctas ? "CTAS transients" : "planetary systems"} are above ${s.altLimit}° while it is dark${state.rows.length > 200 ? "; showing the 200 up longest" : ""}. Select a row for its altitude curve.</p>` +
    (ctas && s.site.id !== "custom" && state.rows.length ? `<p class="muted"><a href="${esc(runSheetHref(s.site, s.date, state.rows.slice(0, 10).map((t) => t.id)))}" data-runsheet-link>Print a run sheet of just the first ten</a> (finder charts, airmass curves, exposure at WIRO and Red Buttes), or build your own list with “+ Run list”.</p><p>${runListAddMany(state.rows.slice(0, 10), s.site.id, "Add the first ten to my run list")}</p>` : "") +
    (ctas ? `<p class="muted">“Objective” is the CTAS suggested follow-up for each record (imaging, spectroscopy, counterpart or monitoring) and “Feasible at” names which of WIRO and Red Buttes could reach S/N 20 in r within 3 × 600 s at the target’s best airmass tonight, or take a classification spectrum, using the <a href="../tools/exposure/#placeholder-note">placeholder instrument values</a> of the exposure calculator and the discovery magnitude. It is a heuristic draft, not an observing request.</p>` : "") +
    `<div class="table-wrap" role="region" aria-label="Observable targets" tabindex="0"><table><caption class="visually-hidden">Targets observable tonight</caption><thead><tr>` +
    `<th scope="col">${ctas ? "Transient" : "Host star"}</th><th scope="col">${ctas ? "Class · survey" : "Planets"}</th>${ctas ? '<th scope="col">Disc. mag</th><th scope="col">CTAS score</th><th scope="col">Objective</th><th scope="col">Feasible at</th>' : ""}` +
    `<th scope="col">Hours up</th><th scope="col">Highest</th><th scope="col">Best time</th><th scope="col">Moon sep.</th><th scope="col"><span class="visually-hidden">Open</span></th></tr></thead><tbody>` +
    shown.map((t, i) => `<tr data-row="${i}" tabindex="0" aria-label="Show the altitude curve for ${esc(t.name)}"><th scope="row">${esc(t.name)}${t.fromLink ? " <small>linked</small>" : ""}</th><td>${esc(t.detail)}</td>` +
      (ctas ? `<td>${t.mag == null ? "—" : Number(t.mag).toFixed(1)}</td><td>${t.score == null ? "—" : Number(t.score).toFixed(0)}</td><td>${esc(t.followup ? t.followup.text : "—")}${t.followup && t.followup.cadence !== "none" ? ` <small>${esc(t.followup.cadence)}</small>` : ""}</td><td>${esc(telescopes(t))}</td>` : "") +
      `<td>${t.vis.hours.toFixed(1)}</td><td>${Math.round(t.vis.maxAlt)}° <small>(X=${t.vis.bestAirmass ? t.vis.bestAirmass.toFixed(2) : "—"})</small></td>` +
      `<td>${timeFmt(t.vis.bestMs, s.site.tz)}</td><td>${t.vis.moonSep == null ? "—" : Math.round(t.vis.moonSep) + "°"}</td>` +
      `<td><a href="${esc(t.href)}">${ctas ? "Dossier" : "WorldsIndex"}<span class="visually-hidden"> for ${esc(t.name)}</span></a>${ctas ? runListButton(t, s.site.id) : ""}</td></tr>`).join("") +
    `</tbody></table></div>`;
  $("#chart").innerHTML = "";
}

const clock = (ms, tz) => timeFmt(ms, tz);
const minutes = (m) => (m === null || m === undefined ? "unknown" : m < 1 ? "<1 min" : m < 90 ? `${Math.round(m)} min` : `${(m / 60).toFixed(1)} h`);
function renderTransitTable(s, { considered, overlapping, noDuration }) {
  const shown = state.rows.slice(0, 300), tz = s.site.tz;
  const filtered = overlapping - state.rows.length;
  $("#results").innerHTML = `<p class="muted">${state.rows.length.toLocaleString()} transit${state.rows.length === 1 ? "" : "s"} overlap the dark hours with the planet’s star above ${s.altLimit}°` +
    `${filtered ? `; ${filtered.toLocaleString()} more are hidden by the ${s.fullOnly ? "full-transit and " : ""}timing-uncertainty filter${s.fullOnly ? "s" : ""}` : ""}` +
    ` (from ${considered.toLocaleString()} ${s.candidates ? "confirmed and candidate" : "confirmed"} planets with an ephemeris${noDuration ? `; ${noDuration.toLocaleString()} have no catalog duration and cannot be placed` : ""})` +
    `${state.rows.length > 300 ? ". Showing the first 300" : ""}. Fully observable transits come first, in time order, then partial ones by how much is seen. Times in ${esc(tz)}; altitudes in brackets. Select a row for its altitude curve with the transit shaded.</p>` +
    `<p class="muted bjd-note">Catalog ephemerides count time at the solar-system barycentre (BJD<sub>TDB</sub>). Seen from Earth a transit happens up to about 8 minutes earlier or later, depending on where Earth is in its orbit relative to the star, plus 69 seconds of TT−UTC. This page applies that correction for each star, accurate to a few seconds.</p>` +
    (shown.length ? `<div class="table-wrap" role="region" aria-label="Transits tonight" tabindex="0"><table><caption class="visually-hidden">Planet transits observable tonight</caption><thead><tr>` +
    `<th scope="col">Planet</th><th scope="col">Star</th><th scope="col">Ingress</th><th scope="col">Mid-transit</th><th scope="col">Egress</th><th scope="col">Seen</th>` +
    `<th scope="col">Depth</th><th scope="col">Mid ±1<span class="keep-case">σ</span></th><th scope="col">Moon sep.</th><th scope="col"><span class="visually-hidden">Open</span></th></tr></thead><tbody>` +
    shown.map((t, i) => `<tr data-row="${i}" tabindex="0" aria-label="Show the altitude curve for ${esc(t.name)}"><th scope="row">${esc(t.name)}${t.status === "CANDIDATE" ? " <small>candidate</small>" : ""}</th>` +
      `<td>${esc(t.host)}${t.hostMag != null ? ` <small class="nowrap">${t.hostMagBand === "V" ? "V" : "T"}&nbsp;${Number(t.hostMag).toFixed(1)}</small>` : ""}</td>` +
      `<td>${clock(t.ingressMs, tz)} <small>(${Math.round(t.altIngress)}°)</small></td><td>${clock(t.midMs, tz)} <small>(${Math.round(t.altMid)}°)</small></td>` +
      `<td>${clock(t.egressMs, tz)} <small>(${Math.round(t.altEgress)}°)</small></td><td>${t.full ? "Full" : `Partial <small>(${Math.round(t.fraction * 100)}%)</small>`}</td>` +
      `<td>${t.depthPpt == null ? "—" : `${Number(t.depthPpt).toPrecision(t.depthPpt < 1 ? 2 : 3)} ppt`}</td><td>${t.sigmaMinutes === null ? "unknown" : `±${minutes(t.sigmaMinutes)}`}</td>` +
      `<td>${Math.round(t.moonSep)}°</td><td><a href="${esc(t.href)}">WorldsIndex<span class="visually-hidden"> page for ${esc(t.name)}</span></a>${runListButton(t, s.site.id)}</td></tr>`).join("") +
    `</tbody></table></div>` : `<p>No transit fits tonight with these settings. Try a lower altitude limit, a looser timing filter, or include candidates.</p>`);
  $("#chart").innerHTML = "";
}

// `windows`: [{from, to, cls}] UTC-millisecond intervals shaded behind the curves (e.g. a transit).
export function altitudeChartSvg(grid, target, latDeg, altLimit, tz, { windows = [] } = {}) {
  const usable = grid.samples.filter((s) => s.sunAlt < 0);
  if (!usable.length) return "";
  const w = 720, h = 260, L = 44, R = 12, T = 12, B = 34;
  const t0 = usable[0].ms, t1 = usable[usable.length - 1].ms;
  const X = (ms) => L + ((ms - t0) / Math.max(1, t1 - t0)) * (w - L - R), Y = (alt) => h - B - (Math.max(0, alt) / 90) * (h - T - B);
  const shade = usable.filter((s) => s.sunAlt >= grid.twilightDeg).map((s) => `<rect x="${X(s.ms).toFixed(1)}" y="${T}" width="${(X(s.ms + grid.stepMinutes * 60000) - X(s.ms)).toFixed(1)}" height="${h - T - B}" class="twilight"/>`).join("");
  const line = (fn) => usable.map((s, i) => `${i ? "L" : "M"}${X(s.ms).toFixed(1)},${Y(fn(s)).toFixed(1)}`).join("");
  const ticks = [];
  for (let ms = Math.ceil(t0 / 3600000) * 3600000; ms <= t1; ms += 7200000) {
    ticks.push(`<line x1="${X(ms).toFixed(1)}" x2="${X(ms).toFixed(1)}" y1="${h - B}" y2="${h - B + 4}" class="axis"/><text x="${X(ms).toFixed(1)}" y="${h - 12}" text-anchor="middle">${timeFmt(ms, tz)}</text>`);
  }
  const bands = windows.map((win) => {
    const a = Math.max(t0, win.from), b = Math.min(t1, win.to);
    return b > a ? `<rect x="${X(a).toFixed(1)}" y="${T}" width="${Math.max(1, X(b) - X(a)).toFixed(1)}" height="${h - T - B}" class="${esc(win.cls || "window")}"/>` : "";
  }).join("");
  const yt = [0, 30, 60, 90].map((a) => `<text x="${L - 6}" y="${(Y(a) + 4).toFixed(1)}" text-anchor="end">${a}°</text><line x1="${L}" x2="${w - R}" y1="${Y(a).toFixed(1)}" y2="${Y(a).toFixed(1)}" class="grid"/>`).join("");
  const label = target.kind === "transit" ? `Altitude of ${esc(target.name)} through the night, with the transit from ${timeFmt(target.ingressMs, tz)} to ${timeFmt(target.egressMs, tz)} shaded` : `Altitude of ${esc(target.name)} through the night`;
  return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="${label}">${shade}${bands}${yt}` +
    `<line x1="${L}" x2="${w - R}" y1="${Y(altLimit).toFixed(1)}" y2="${Y(altLimit).toFixed(1)}" class="limit"/>` +
    `<path d="${line((s) => s.moonAlt)}" class="moon"/><path d="${line((s) => altitudeDeg(target.ra, target.dec, latDeg, s.lst))}" class="target"/>${ticks.join("")}</svg>` +
    `<p class="legend"><span class="key target"></span>${esc(target.name)} <span class="key moon"></span>Moon <span class="key limit"></span>${altLimit}° limit <span class="key twilight"></span>twilight` +
    `${windows.some((w) => w.cls === "transit") ? ' <span class="key transit"></span>transit' : ""}${windows.some((w) => w.cls === "transit-sigma") ? ' <span class="key transit-sigma"></span>±1σ timing' : ""}</p>`;
}

function select(index) {
  const s = settings(), t = state.rows[index];
  if (!t) return;
  document.querySelectorAll("#results tr[data-row]").forEach((tr) => tr.classList.toggle("is-selected", Number(tr.dataset.row) === index));
  if (!t.vis) t.vis = visibility(state.grid, t.ra, t.dec, s.site.lat, s.altLimit);
  const minAirmass = t.vis.bestAirmass ? t.vis.bestAirmass.toFixed(2) : "—";
  let windows = [], extra = "";
  if (t.kind === "transit") {
    const sigmaMs = (t.sigmaMinutes ?? 0) * 60000;
    windows = [...(sigmaMs ? [{ from: t.ingressMs - sigmaMs, to: t.egressMs + sigmaMs, cls: "transit-sigma" }] : []), { from: t.ingressMs, to: t.egressMs, cls: "transit" }];
    const ref = t.reference ? ` (${esc(t.reference)})` : "";
    extra = `<p class="muted">Transit ${timeFmt(t.ingressMs, s.site.tz)}–${timeFmt(t.egressMs, s.site.tz)}, mid-transit ${timeFmt(t.midMs, s.site.tz)} ${t.sigmaMinutes === null ? "(timing uncertainty not reported)" : `±${minutes(t.sigmaMinutes)} (1σ)`}; ` +
      `seen from Earth ${Math.abs(t.barycentricSeconds / 60).toFixed(1)} min ${t.barycentricSeconds >= 0 ? "earlier" : "later"} than its barycentric time (BJD<sub>TDB</sub> ${t.midBjd.toFixed(5)}). ` +
      `Period ${t.periodDays} d, ${t.durationHours.toFixed(2)} h long${t.depthPpt == null ? "" : `, ${t.depthPpt} ppt deep`}. Ephemeris: one row of the NASA ${esc(t.sourceTable)} table${ref}, orbit ${t.epoch.toLocaleString()} after its epoch. ` +
      `Allow time before ingress and after egress for a baseline.</p>`;
  }
  $("#chart").innerHTML = `<h3>${esc(t.name)}</h3><p class="muted">RA ${t.ra.toFixed(4)}°, Dec ${t.dec.toFixed(4)}° · up ${t.vis.hours.toFixed(1)} h above ${s.altLimit}° · best airmass ${minAirmass}</p>${extra}` +
    altitudeChartSvg(state.grid, t, s.site.lat, s.altLimit, s.site.tz, { windows });
  $("#chart").scrollIntoView({ block: "nearest", behavior: "smooth" });
}

export function init() {
  const siteSelect = $("#site");
  const fillSites = () => {
    siteSelect.innerHTML = [...SITES, ...savedSites()].map((s) => `<option value="${esc(s.id)}">${esc(s.name)}${s.custom ? " (yours)" : ""}</option>`).join("") + '<option value="custom">Custom latitude/longitude…</option>';
  };
  fillSites();
  const today = new Date();
  $("#date").value = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
  state.prefill = prefillFromQuery(new URL(window.location.href).searchParams);
  if (state.prefill.site) siteSelect.value = state.prefill.site;
  $("#savesite")?.addEventListener("click", () => {
    const saved = saveSite({ name: $("#sitename").value, lat: $("#lat").value, lon: $("#lon").value, elevation: $("#elev").value, tz: $("#tz").value });
    if (!saved) { $("#status").textContent = "Give the site a name and a valid latitude, longitude, elevation and time zone (and allow this browser to keep it)."; return; }
    fillSites(); siteSelect.value = saved.id; toggleCustom();
    $("#status").textContent = `${saved.name} is kept in this browser only.`;
  });
  if (state.prefill.date) $("#date").value = state.prefill.date;
  if (state.prefill.list) $("#list").value = state.prefill.list;
  $("#tz").value = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const toggleCustom = () => { $("#custom").hidden = siteSelect.value !== "custom"; };
  siteSelect.addEventListener("change", toggleCustom);
  const toggleList = () => {
    const list = $("#list").value;
    $("#ctas-only").hidden = list !== "ctas";
    $("#worlds-only").hidden = list !== "worlds" && list !== "transits";
    document.querySelectorAll(".transits-only").forEach((el) => { el.hidden = list !== "transits" && !(list === "both" && el.querySelector("#sigmamax")); });
  };
  $("#list").addEventListener("change", toggleList);
  toggleList();
  $("#locate").addEventListener("click", () => {
    if (!navigator.geolocation) return;
    navigator.geolocation.getCurrentPosition((p) => {
      siteSelect.value = "custom"; toggleCustom();
      $("#lat").value = p.coords.latitude.toFixed(4); $("#lon").value = p.coords.longitude.toFixed(4); run();
    }, () => { $("#status").textContent = "Location not available; choose a site instead."; });
  });
  $("#form").addEventListener("submit", (event) => { event.preventDefault(); run(); });
  $("#results").addEventListener("click", (event) => {
    if (event.target.closest("a, button")) return;
    const row = event.target.closest("tr[data-row]"); if (row) select(Number(row.dataset.row));
  });
  $("#results").addEventListener("keydown", (event) => {
    const row = event.target.closest("tr[data-row]");
    if (row && event.target === row && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); select(Number(row.dataset.row)); }
  });
  toggleCustom();
  run();
}

if (typeof document !== "undefined" && document.getElementById("form")) init();
