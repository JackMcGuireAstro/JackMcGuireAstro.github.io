/*
 * Live-data relay for jackmcguireastro.github.io (CTAS and WorldsIndex).
 *
 * Some astronomy archives serve public data but do not let a web page on another
 * site read it (no CORS header). This Cloudflare Worker fetches one allow-listed
 * public URL at a visitor's request and passes the response straight back with a
 * CORS header for the site. It stores nothing (Cloudflare's edge may keep a
 * response for up to an hour to spare the providers repeated identical requests).
 *
 * Request:  GET https://<worker>/?url=<encoded https URL>
 * Only GET, only the hosts and paths below, only from the site's own pages, no
 * visitor cookies or credentials in either direction, responses capped at 40 MB.
 * Files (ASCII or FITS spectra, light-curve FITS) pass through byte for byte.
 *
 * Two sources need a free access key (ADS papers, Lasair for Rubin alerts). Those
 * keys are stored as Worker secrets (`npx wrangler secret put ADS_TOKEN`,
 * `... LASAIR_TOKEN`), added only to requests for their own host, and never sent to
 * the page. Their routes are narrow read-only queries; without the key the relay
 * answers 503 for them.
 */
// The two local addresses serve previews of the site (python -m http.server 8000). CORS is not a
// security boundary for this read-only relay: it stores nothing and holds no visitor data.
export const SITE_ORIGINS = [
  "https://jackmcguireastro.github.io",
  "http://localhost:8000",
  "http://127.0.0.1:8000",
];
export const MAX_BYTES = 40 * 1024 * 1024;
export const CACHE_SECONDS = 3600;
// Alert stamps are small images; a larger or non-image answer is refused (Track 3c part 2).
export const STAMP_MAX_BYTES = 1024 * 1024;

// Each rule: exact host, a path pattern, and an optional check on the query string.
export const ROUTES = [
  { // TNS public uploads: spectra (ASCII or FITS) and reports attached to public object pages
    host: "www.wis-tns.org",
    path: /^\/system\/files\/uploaded\/[A-Za-z0-9_\-./%+]+$/,
    query: (q) => q.toString() === "",
  },
  { // WISeREP public-spectra listing for one object (the address CTAS records carry):
    // only the public=yes, machine-readable form, so nothing proprietary is listed
    host: "www.wiserep.org",
    path: /^\/search\/spectra$/,
    query: (q) => q.get("public") === "yes" && ["json", "tsv", "csv"].includes(q.get("format") || "")
      && /^[A-Za-z0-9 _.+\-]{1,80}$/.test(q.get("name") || "")
      && [...q.keys()].every((k) => ["name", "public", "format", "files_type", "num_page", "page", "inserted_period_value", "inserted_period_units"].includes(k)),
  },
  { // WISeREP uploaded files, at the address its public listing gives (same layout as TNS)
    host: "www.wiserep.org",
    path: /^\/system\/files\/uploaded\/[A-Za-z0-9_\-./%+]+$/,
    query: (q) => q.toString() === "",
  },
  { // Gaia Science Alerts light curves
    host: "gsaweb.ast.cam.ac.uk",
    path: /^\/alerts\/alert\/Gaia\d{2}[a-z]{1,4}\/lightcurve\.csv$/,
    query: (q) => q.toString() === "",
  },
  { // Gaia Science Alerts index (every published alert with its position), so a page can
    // find an alert at a candidate's position; one public CSV, a few megabytes, edge-cached
    host: "gsaweb.ast.cam.ac.uk",
    path: /^\/alerts\/alerts\.csv$/,
    query: (q) => q.toString() === "",
  },
  { // Pan-STARRS DR2 detections (cone search) from MAST catalogs
    host: "catalogs.mast.stsci.edu",
    path: /^\/api\/v0\.1\/panstarrs\/dr2\/(detection|mean)\.(json|csv)$/,
    query: (q) => q.has("ra") && q.has("dec") && Number(q.get("radius")) > 0 && Number(q.get("radius")) <= 0.01,
  },
  { // TESS / Kepler / K2 light-curve files from MAST: mission light curves, and the
    // TESS-SPOC full-frame-image light curves (a MAST high-level science product)
    host: "mast.stsci.edu",
    path: /^\/api\/v0\.1\/Download\/file$/,
    query: (q) => [...q.keys()].join(",") === "uri" && MAST_LIGHTCURVE.test(q.get("uri") || "") && !(q.get("uri") || "").includes(".."),
  },
  { // MAST portal searches that find those light-curve files. MAST stopped letting other sites'
    // pages read this API (no Access-Control-Allow-Origin for them), so the search comes here.
    host: "mast.stsci.edu",
    path: /^\/api\/v0\/invoke$/,
    query: (q) => [...q.keys()].join(",") === "request" && mastSearch(q.get("request") || ""),
  },
  { // ZTF data-release light curves from IRSA (cone search)
    host: "irsa.ipac.caltech.edu",
    path: /^\/cgi-bin\/ZTF\/nph_light_curves$/,
    query: (q) => /^CIRCLE [-\d.]+ [-\d.]+ 0?\.\d+$/.test(q.get("POS") || ""),
  },
  { // ExoFOP-TESS target overviews, by TIC number or TOI
    host: "exofop.ipac.caltech.edu",
    path: /^\/tess\/target\.php$/,
    query: (q) => (/^\d{1,12}$/.test(q.get("id") || "") || /^\d{1,6}(\.\d{2})?$/.test(q.get("toi") || "")) && q.has("json"),
  },
  { // NASA Exoplanet Archive TAP: read-only SELECTs on public tables
    host: "exoplanetarchive.ipac.caltech.edu",
    path: /^\/TAP\/sync$/,
    query: (q) => /^select\s[\w\s,*().]{1,400}\sfrom\s(spectra|ml|stellarhosts|ps|pscomppars|toi|k2pandc|cumulative)\s+where\s[^;]{1,600}$/i.test(q.get("query") || "")
      && ["json", "csv"].includes(q.get("format") || "") && [...q.keys()].every((k) => k === "query" || k === "format"),
  },
  { // NED TAP: a small cone around a position in the object directory (names, types, redshifts)
    host: "ned.ipac.caltech.edu",
    path: /^\/tap\/sync$/,
    query: (q) => tapQuery(q, /^SELECT\s+TOP\s+\d{1,3}\s+[\w\s,.]{1,200}\s+FROM\s+NEDTAP\.objdir\s+WHERE\s+CONTAINS\(POINT\('J2000',\s*ra,\s*dec\),\s*CIRCLE\('J2000',\s*[-\d.]+,\s*[-\d.]+,\s*(0?\.\d+)\)\)\s*=\s*1(\s+ORDER\s+BY\s+[\w.]+(\s+(ASC|DESC))?)?$/i, 0.05),
  },
  { // VizieR TAP: Gaia DR3 (by source id or a small cone) and SWEET-Cat (by host name; the 2024 table J/A+A/691/A53/catalog — J/A+A/656/A53 is not served by CDS — and the old name kept for pages already open)
    host: "tapvizier.cds.unistra.fr",
    path: /^\/TAPVizieR\/tap\/sync$/,
    query: (q) => tapQuery(q, /^SELECT\s+TOP\s+\d{1,3}\s+[\w\s,."*+/\[\]]{1,300}\s+FROM\s+"(I\/355\/gaiadr3|J\/A\+A\/656\/A53\/sweetcat|J\/A\+A\/691\/A53\/catalog)"\s+WHERE\s+(1\s*=\s*CONTAINS\(POINT\('ICRS',\s*RA_ICRS,\s*DE_ICRS\),\s*CIRCLE\('ICRS',\s*[-\d.]+,\s*[-\d.]+,\s*(0?\.\d+)\)\)|Source\s*=\s*\d{1,20}|Name\s*=\s*'[\w .+\-]{1,60}')(\s+ORDER\s+BY\s+\w+(\s+(ASC|DESC))?)?$/i, 0.05),
  },
  { // HEASARC TAP: pointed-observation master tables within a small cone
    host: "heasarc.gsfc.nasa.gov",
    path: /^\/xamin\/vo\/tap\/sync$/,
    query: (q) => tapQuery(q, /^SELECT\s+TOP\s+\d{1,3}\s+[\w\s,.]{1,200}\s+FROM\s+(swiftmastr|xmmmaster|chanmaster|numaster|nicermastr)\s+WHERE\s+CONTAINS\(POINT\('ICRS',\s*ra,\s*dec\),\s*CIRCLE\('ICRS',\s*[-\d.]+,\s*[-\d.]+,\s*(0?\.\d+)\)\)\s*=\s*1(\s+ORDER\s+BY\s+\w+(\s+(ASC|DESC))?)?$/i, 0.25),
  },
  { // AAVSO VSX: known variable stars near a position (public API, no key)
    host: "www.aavso.org",
    path: /^\/vsx\/index\.php$/,
    query: (q) => q.get("view") === "api.list" && /^-?\d{1,3}(\.\d+)?$/.test(q.get("ra") || "") && /^-?\d{1,2}(\.\d+)?$/.test(q.get("dec") || "")
      && Number(q.get("radius")) > 0 && Number(q.get("radius")) <= 0.1 && (q.get("format") || "json") === "json"
      && [...q.keys()].every((k) => ["view", "ra", "dec", "radius", "format", "tomag", "frommag"].includes(k)),
  },
  { // NASA Exoplanet Archive atmospheric-spectrum data files, by the spectra table's spec_path.
    // The archive serves these files only from inside a short-lived workspace that its
    // atmospheres page creates, so the relay opens that page and reads the file from the
    // workspace it names (see resolveSpectrum).
    host: "exoplanetarchive.ipac.caltech.edu",
    path: /^\/cgi-bin\/atmospheres\/nph-firefly$/,
    query: (q) => [...q.keys()].join(",") === "atmospheres,spec_path" && q.get("atmospheres") === ""
      && SPEC_PATH.test(q.get("spec_path") || ""),
    resolve: (url, init) => resolveSpectrum(url, init),
  },
  { // NASA ADS search: papers about an object (key: ADS_TOKEN)
    host: "api.adsabs.harvard.edu",
    path: /^\/v1\/search\/query$/,
    query: (q) => (q.get("q") || "").length > 0 && (q.get("q") || "").length <= 400
      && (q.get("fl") || "").split(",").every((f) => ["bibcode", "title", "author", "pubdate", "doctype", "citation_count", "doi"].includes(f))
      && Number(q.get("rows") || 10) <= 50 && [...q.keys()].every((k) => ["q", "fl", "rows", "sort"].includes(k)),
    auth: { secret: "ADS_TOKEN", scheme: "Bearer" },
  },
  { // Lasair (Rubin/LSST alerts): cone search, object with light curve, Sherlock context (key: LASAIR_TOKEN)
    host: "api.lasair.lsst.ac.uk",
    path: /^\/api\/(object|cone|sherlock\/position)\/$/,
    query: (q) => [...q.keys()].length > 0 && [...q.keys()].every((k) => ["objectId", "ra", "dec", "radius", "requestType", "lite", "lasair_added"].includes(k))
      && (!q.has("radius") || Number(q.get("radius")) <= 60) && (!q.has("objectId") || /^\d{1,25}$/.test(q.get("objectId"))),
    auth: { secret: "LASAIR_TOKEN", scheme: "Token" },
    postForm: true,
  },
  { // ALeRCE alert stamps (science, template, difference) of one ZTF alert, as PNG (Track 3c part 2)
    host: "avro.alerce.online",
    path: /^\/get_stamp$/,
    query: (q) => /^ZTF\d{2}[a-z]{7}$/.test(q.get("oid") || "") && /^\d{6,20}$/.test(q.get("candid") || "")
      && ["science", "template", "difference"].includes(q.get("type") || "") && q.get("format") === "png"
      && [...q.keys()].every((k) => ["oid", "candid", "type", "format"].includes(k)),
    maxBytes: STAMP_MAX_BYTES,
    contentTypes: ["image/png"],
  },
  { // Fink ZTF cutouts of an object's latest alert (science, template, difference), as PNG (Track 3c part 2)
    host: "api.ztf.fink-portal.org",
    path: /^\/api\/v1\/cutouts$/,
    query: (q) => /^ZTF\d{2}[a-z]{7}$/.test(q.get("objectId") || "") && ["Science", "Template", "Difference"].includes(q.get("kind") || "")
      && q.get("output-format") === "PNG" && [...q.keys()].every((k) => ["objectId", "kind", "output-format"].includes(k)),
    maxBytes: STAMP_MAX_BYTES,
    contentTypes: ["image/png"],
  },
];

// IVOA TAP sync requests (NED, VizieR, HEASARC): only REQUEST=doQuery, LANG=ADQL, a CSV or
// JSON answer, and one SELECT that matches the route's own pattern; a cone in the query may
// not be wider than `maxRadius` degrees. Parameter names are matched case-insensitively,
// as the TAP standard requires, but each may appear once.
export function tapQuery(q, pattern, maxRadius) {
  const seen = new Map();
  for (const [key, value] of q.entries()) {
    const name = key.toUpperCase();
    if (seen.has(name) || !["REQUEST", "LANG", "FORMAT", "QUERY", "MAXREC"].includes(name)) return false;
    seen.set(name, value);
  }
  if ((seen.get("REQUEST") || "doQuery") !== "doQuery" || !/^ADQL$/i.test(seen.get("LANG") || "ADQL")) return false;
  if (!["csv", "json"].includes((seen.get("FORMAT") || "").toLowerCase())) return false;
  if (seen.has("MAXREC") && !/^\d{1,3}$/.test(seen.get("MAXREC"))) return false;
  const query = (seen.get("QUERY") || "").trim();
  if (query.length > 700 || query.includes(";")) return false;
  const found = pattern.exec(query);
  if (!found) return false;
  const radius = found.slice(1).map(Number).find((n) => Number.isFinite(n) && n > 0 && n < 1);
  return radius === undefined || radius <= maxRadius;
}

// Only the three searches worldsindex/assets/live-mast.js makes: observations of named targets,
// observations in a cone of at most 0.01 degrees, and the products of at most 50 observations.
export function mastSearch(text) {
  let body;
  try { body = JSON.parse(text); } catch { return false; }
  const only = (object, keys) => object !== null && typeof object === "object" && !Array.isArray(object)
    && Object.keys(object).every((k) => keys.includes(k));
  if (text.length > 4000 || !only(body, ["service", "format", "pagesize", "params"])) return false;
  if (body.format !== "json" || !(Number.isInteger(body.pagesize) && body.pagesize > 0 && body.pagesize <= 2000)) return false;
  const params = body.params;
  if (body.service === "Mast.Caom.Products") return only(params, ["obsid"]) && /^\d{1,12}(,\d{1,12}){0,49}$/.test(params.obsid);
  const cone = body.service === "Mast.Caom.Filtered.Position";
  if (!cone && body.service !== "Mast.Caom.Filtered") return false;
  if (!only(params, cone ? ["columns", "filters", "position"] : ["columns", "filters"])) return false;
  if (!/^[a-z_]{1,30}(,[a-z_]{1,30}){0,19}$/i.test(params.columns || "") || !Array.isArray(params.filters) || params.filters.length > 4) return false;
  const filtersOk = params.filters.every((f) => only(f, ["paramName", "values"])
    && ["target_name", "dataproduct_type", "obs_collection"].includes(f.paramName)
    && Array.isArray(f.values) && f.values.length > 0 && f.values.length <= 20
    && f.values.every((v) => typeof v === "string" && /^[\w .+\-]{1,40}$/.test(v)));
  if (!filtersOk) return false;
  if (!cone) return params.filters.some((f) => f.paramName === "target_name");
  const at = String(params.position || "").split(",").map((x) => x.trim()).map((x) => (x === "" ? NaN : Number(x)));
  return at.length === 3 && at.every(Number.isFinite) && at[2] > 0 && at[2] <= 0.01;
}

export const MAST_LIGHTCURVE = new RegExp("^mast:(?:(?:TESS|Kepler|K2)/[A-Za-z0-9_\\-./]+_(?:lc|llc|slc)"
  + "|HLSP/tess-spoc/[A-Za-z0-9_\\-./]+/hlsp_tess-spoc_tess_phot_\\d{16}-s\\d{4}_tess_v\\d+_lc)\\.fits$");
export const SPEC_PATH = /^\d{2}\/\d{2}\/\d{2}\/\d{2}\/[A-Za-z0-9_.+\-]+\.tbl$/;
const WORKSPACE = /FF_InitPage \('[^']*', '(\/workspace\/TMP_[A-Za-z0-9_]+)'/;

// spec_path → the file's address inside a fresh archive workspace.
export async function resolveSpectrum(url, init, fetcher = fetch) {
  const page = await fetcher(url.origin + "/cgi-bin/atmospheres/nph-firefly?atmospheres", { method: "GET", headers: init.headers, redirect: "follow" });
  const found = page.ok ? WORKSPACE.exec(await page.text()) : null;
  if (!found) throw new Error("the archive's atmospheres page did not open a workspace");
  return url.origin + found[1] + "/atmospheres/tab1/data/" + url.searchParams.get("spec_path");
}

// The type to send for a FITS file, or null to keep the source's own.
export function fitsContentType(pathname, declared) {
  const name = decodeURIComponent(pathname || "").toLowerCase();
  const type = (declared || "").toLowerCase();
  if (/\.(fits?|fts|fz)\.gz$/.test(name)) return type.startsWith("application/gzip") || type.startsWith("application/x-gzip") ? null : "application/gzip";
  if (/\.(fits?|fts|fz)$/.test(name)) return type.startsWith("application/fits") || type.startsWith("image/fits") || type.startsWith("application/octet-stream") ? null : "application/fits";
  return null;
}

export function findRoute(target) {
  let url;
  try { url = new URL(target); } catch { return null; }
  if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
  // Review C item 5 (2026-12-26): a parameter given twice passes the checks on its first value while
  // the source sees both; an encoded slash or backslash in the path can read as a folder step upstream.
  const keys = [...url.searchParams.keys()];
  if (new Set(keys).size !== keys.length) return null;
  if (/%2f|%5c/i.test(url.pathname)) return null;
  const route = ROUTES.find((r) => r.host === url.hostname && r.path.test(url.pathname) && r.query(url.searchParams));
  return route ? { url, route } : null;
}
export function matchRoute(target) {
  const found = findRoute(target);
  return found ? found.url : null;
}

function allowedOrigin(request) {
  const origin = request.headers.get("Origin");
  if (origin) return SITE_ORIGINS.includes(origin) ? origin : null;
  const referer = request.headers.get("Referer") || "";
  const match = SITE_ORIGINS.find((o) => referer === o || referer.startsWith(o + "/"));
  return match || null;
}

function reply(status, message, origin) {
  const headers = { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" };
  if (origin) { headers["Access-Control-Allow-Origin"] = origin; headers["Vary"] = "Origin"; }
  return new Response(message + "\n", { status, headers });
}


// ------------------------------------------------------------------ keeper
// CTAS and WorldsIndex are built by GitHub Actions workflows. GitHub's own schedule
// fires only every few hours for this repository, so a Cloudflare cron trigger
// (wrangler.toml, every 20 minutes) calls keep(): for each workflow below that has no
// run queued or going and whose last real run (success or failure; skipped and
// cancelled runs do not count) finished more than `idleMinutes` ago, it starts one.
// "Finished" is the run's updated_at (GitHub moves it to the completion time), falling back
// to run_started_at and then created_at; until 2026-11-04 it was created_at (the queue time),
// so a 70-minute CTAS run that had just finished already looked 70 minutes idle and the keeper
// queued a second run behind the cycle's own next one.
// CTAS also starts its own next cycle; the keeper only restarts that chain if it breaks.
// The key (secret GH_DISPATCH_TOKEN) is used only for these GitHub API calls.
export const KEEP_REPO = "JackMcGuireAstro/JackMcGuireAstro.github.io";
export const KEEP = [
  { workflow: "ctas-cloud.yml", idleMinutes: 75 },
  { workflow: "worldsindex-cloud.yml", idleMinutes: 55 },
  { workflow: "freshness-watchdog.yml", idleMinutes: 55 },
];
const ACTIVE = ["queued", "in_progress", "waiting", "pending", "requested"];

// When a completed run finished: updated_at, else run_started_at, else created_at (epoch ms).
export function finishedAt(run) {
  for (const key of ["updated_at", "run_started_at", "created_at"]) {
    const value = Date.parse(run && run[key]);
    if (Number.isFinite(value)) return value;
  }
  return NaN;
}

export async function keep(env = {}, fetcher = fetch, now = Date.now()) {
  const token = env.GH_DISPATCH_TOKEN;
  if (!token) return [{ workflow: "*", action: "skipped: no GH_DISPATCH_TOKEN secret" }];
  const headers = {
    Authorization: "Bearer " + token, Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "jackmcguireastro-live-relay keeper",
  };
  const results = [];
  for (const { workflow, idleMinutes } of KEEP) {
    const base = `https://api.github.com/repos/${KEEP_REPO}/actions/workflows/${workflow}`;
    try {
      const listing = await fetcher(`${base}/runs?per_page=10`, { headers });
      if (!listing.ok) { results.push({ workflow, action: `could not list runs (HTTP ${listing.status})` }); continue; }
      const runs = (await listing.json()).workflow_runs || [];
      if (runs.some((r) => ACTIVE.includes(r.status))) { results.push({ workflow, action: "running" }); continue; }
      const real = runs.find((r) => r.conclusion === "success" || r.conclusion === "failure");
      const idle = real ? (now - finishedAt(real)) / 60000 : Infinity;
      if (idle < idleMinutes) { results.push({ workflow, action: `recent (${Math.round(idle)} min)` }); continue; }
      const started = await fetcher(`${base}/dispatches`, {
        method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify({ ref: "main" }),
      });
      results.push({ workflow, action: started.status === 204 ? "started" : `start refused (HTTP ${started.status})` });
    } catch (error) {
      results.push({ workflow, action: "error: " + String(error && error.message || error).slice(0, 120) });
    }
  }
  return results;
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(keep(env).then((r) => console.log(JSON.stringify(r))));
  },
  async fetch(request, env = {}) {
    const origin = allowedOrigin(request);
    if (request.method === "OPTIONS") {
      if (!origin) return reply(403, "This relay only serves jackmcguireastro.github.io.", null);
      return new Response(null, { status: 204, headers: {
        "Access-Control-Allow-Origin": origin, "Access-Control-Allow-Methods": "GET",
        "Access-Control-Max-Age": "86400", "Vary": "Origin" } });
    }
    if (request.method !== "GET") return reply(405, "Only GET is relayed.", origin);
    if (!origin) return reply(403, "This relay only serves jackmcguireastro.github.io.", null);
    const target = new URL(request.url).searchParams.get("url") || "";
    const found = findRoute(target);
    if (!found) return reply(400, "That address is not on the relay's list of public sources.", origin);
    const { url: upstream, route } = found;
    const headers0 = { "User-Agent": "jackmcguireastro.github.io live-data relay (https://jackmcguireastro.github.io)", "Accept": "*/*" };
    if (route.auth) {
      const key = env[route.auth.secret];
      if (!key) return reply(503, "This source needs an access key that has not been added to the relay yet.", origin);
      headers0.Authorization = route.auth.scheme + " " + key;
    }
    // A keyed request never follows a redirect: the key would travel to wherever the source pointed
    // (Cloudflare strips Authorization on cross-site redirects only from compatibility date 2025-09-01).
    let init = { method: "GET", headers: headers0, redirect: route.auth ? "manual" : "follow", cf: { cacheTtl: CACHE_SECONDS, cacheEverything: true } };
    let address = upstream.toString();
    if (route.postForm) {
      address = upstream.origin + upstream.pathname;
      init = { ...init, method: "POST", body: upstream.searchParams.toString(),
               headers: { ...headers0, "Content-Type": "application/x-www-form-urlencoded" } };
      delete init.cf;
    }

    // Sources whose files sit behind a per-visit address are cached here under the
    // stable request address instead, so repeat views do not reopen the source.
    const cache = route.resolve && typeof caches !== "undefined" ? caches.default : null;
    const cacheKey = new Request("https://relay.cache/" + encodeURIComponent(upstream.toString()));
    if (cache) {
      const hit = await cache.match(cacheKey);
      if (hit) {
        const headers = new Headers(hit.headers);
        headers.set("Access-Control-Allow-Origin", origin);
        return new Response(hit.body, { status: hit.status, headers });
      }
    }

    let response;
    try {
      if (route.resolve) { address = await route.resolve(upstream, init); delete init.cf; }
      response = await fetch(address, init);
    } catch (error) {
      return reply(502, "The source could not be reached: " + String(error && error.message || error).slice(0, 200), origin);
    }
    if (route.auth && response.status >= 300 && response.status < 400) return reply(502, "The source answered with a redirect, which the relay does not follow for a keyed source.", origin);
    // Redirects are followed: the request itself was allow-listed, and archives such as
    // MAST hand file downloads to their own storage hosts.
    const limit = route.maxBytes || MAX_BYTES;
    const length = Number(response.headers.get("Content-Length") || 0);
    if (length > limit) return reply(413, "The source file is larger than the relay's limit for this source.", origin);
    if (route.contentTypes && response.ok) {
      const type = String(response.headers.get("Content-Type") || "").split(";")[0].trim().toLowerCase();
      if (!route.contentTypes.includes(type)) return reply(415, "The source did not answer with an image.", origin);
    }

    let seen = 0;
    const limiter = new TransformStream({
      transform(chunk, controller) {
        seen += chunk.byteLength;
        if (seen > limit) { controller.error(new Error("response exceeded the relay's limit")); return; }
        controller.enqueue(chunk);
      },
    });
    const headers = new Headers();
    for (const name of ["Content-Type", "Content-Length", "Last-Modified", "ETag"]) {
      const value = response.headers.get(name);
      if (value) headers.set(name, value);
    }
    // FITS and gzipped files pass through byte for byte; a source that labels them as text
    // (or not at all) gets a binary type so nothing downstream re-encodes them.
    const fitsType = fitsContentType(upstream.pathname, headers.get("Content-Type"));
    if (fitsType) headers.set("Content-Type", fitsType);
    headers.set("Access-Control-Allow-Origin", origin);
    headers.set("Access-Control-Expose-Headers", "X-Relay-Source, Content-Length");
    headers.set("Vary", "Origin");
    headers.set("Cache-Control", "public, max-age=" + CACHE_SECONDS);
    headers.set("X-Relay-Source", upstream.hostname);
    const out = new Response(response.body ? response.body.pipeThrough(limiter) : null, { status: response.status, headers });
    if (cache && response.ok) {
      const [forPage, forCache] = out.body.tee();
      await cache.put(cacheKey, new Response(forCache, { status: out.status, headers }));
      return new Response(forPage, { status: out.status, headers });
    }
    return out;
  },
};
