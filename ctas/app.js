/* CTAS public catalog: compact index first, complete evidence on demand. */
(function () {
  "use strict";

  var DATA_DIR = "ctas/data/";
  var PAGE = 100;
  var CACHE_KEY = "ctas-public-bootstrap-v4";
  var PUBLIC_LINK_HOSTS = {
    "api.fink-portal.org": 1, "api.ztf.fink-portal.org": 1, "fink-portal.org": 1,
    "apps.aavso.org": 1, "archive.eso.org": 1, "archive.gemini.edu": 1,
    "archive.stsci.edu": 1, "asas-sn.osu.edu": 1, "blackgem.org": 1,
    "cgbm.calet.jp": 1, "chime-experiment.ca": 1, "doc.lsst.fink-broker.org": 1,
    "docs.aavso.org": 1, "ep.bao.ac.cn": 1, "fallingstar-data.com": 1,
    "gcn.gsfc.nasa.gov": 1, "gcn.nasa.gov": 1, "github.com": 1,
    "goto-observatory.org": 1, "heasarc.gsfc.nasa.gov": 1,
    "irsa.ipac.caltech.edu": 1, "lasair.readthedocs.io": 1, "lasair-ztf.lsst.ac.uk": 1,
    "mast.stsci.edu": 1,
    "maxi.riken.jp": 1, "ned.ipac.caltech.edu": 1, "observ.pereplet.ru": 1,
    "outerspace.stsci.edu": 1, "roc-2.icecube.wisc.edu": 1,
    "roc.icecube.wisc.edu": 1, "rubinobservatory.org": 1,
    "simbad.cds.unistra.fr": 1, "ui.adsabs.harvard.edu": 1,
    "vizier.cds.unistra.fr": 1, "wfst.bao.ac.cn": 1, "www.aavso.org": 1,
    "www.cadc-ccda.hia-iha.nrc-cnrc.gc.ca": 1, "www.cosmos.esa.int": 1,
    "www.wis-tns.org": 1, "www.wiserep.org": 1, "yse.ucsc.edu": 1,
    "www.ivoa.net": 1, "tom-toolkit.readthedocs.io": 1,
    "ampelproject.github.io": 1, "antares.noirlab.edu": 1,
    "babamul.caltech.edu": 1, "pitt-broker.readthedocs.io": 1, "ztf.uw.edu": 1
  };

  var BASE_TITLE = document.title;
  // Delivery batch (2026-10-29): the first screen needs only the catalog model, the
  // presentation helpers, the chunk loader and this file. The dossier panels, the workbench,
  // the sky tools, the live-source fetchers and the spectrum readers are loaded by
  // loadDeferredModules() right after the page's load event (so the first paint and the
  // hero image are not competing with 470 kB of scripts) and, whatever the timing, before
  // any dossier is rendered (openCandidate waits for them). The order is the order ctas.html
  // used to list them; every file stays certificate-bound (BOUND_CODE_PATHS) and the budget
  // tests count them (test_ctas_browser, test_release_pages_browser).
  var DEFERRED_MODULES = [
    "ctas/astro-evidence.js?v=20260829-evidence1",
    "ctas/observability.js?v=20260830-workbench1",
    "ctas/screens.js?v=20261026",
    "ctas/comparison.js?v=20261027",
    "ctas/lightcurve-science.js?v=20261027",
    "ctas/host-association.js?v=20261029",
    "ctas/multimessenger.js?v=20261030",
    "ctas/observer.js?v=20261104",
    "ctas/followup.js?v=20261029",
    "ctas/workbench.js?v=20261019",
    "ctas/sky.js?v=20261226",
    "ctas/changelog.js?v=20261019",
    "ctas/lightcurve-summary.js?v=20261004",
    "ctas/spectrum-ascii.js?v=20261011",
    "ctas/spectrum-fits.js?v=20261011",
    "ctas/live-sources.js?v=20261017",
    "tools/lib/run-cart.js?v=20261105",
    "tools/lib/run-cart-ui.js?v=20261105"
  ];
  var deferredModules = {promise: null, loaded: false, failed: []};
  function loadDeferredModules() {
    if (deferredModules.promise) return deferredModules.promise;
    deferredModules.promise = new Promise(function (resolve) {
      var pending = DEFERRED_MODULES.length;
      function done() { if (--pending === 0) { deferredModules.loaded = true; afterDeferredModules(); resolve(); } }
      DEFERRED_MODULES.forEach(function (src) {
        var script = document.createElement("script");
        script.src = src; script.async = false; // async=false keeps the execution order
        script.onload = done;
        script.onerror = function () { deferredModules.failed.push(src.split("?")[0]); done(); };
        document.head.appendChild(script);
      });
    });
    return deferredModules.promise;
  }
  // The modules that subscribe to the page's events (workbench, sky atlas, changelog,
  // follow-up) joined after those events fired: replay the current state for them and
  // redraw what they decorate (compare/watch buttons, the follow-up examples).
  function afterDeferredModules() {
    if (deferredModules.failed.length) console.warn("CTAS panel modules did not load: " + deferredModules.failed.join(", "));
    if (state.snapshot) {
      window.dispatchEvent(new CustomEvent("ctas:snapshot", {detail: {snapshot: state.snapshot, status: state.status,
        candidates: state.candidates, sourceUniverse: state.sourceUniverse, releaseHistory: state.releaseHistory,
        catalogManifest: state.catalogManifest, cached: state.cachedSnapshot}}));
      if (state.completeCatalogLoaded) window.dispatchEvent(new CustomEvent("ctas:catalog-loaded", {detail: {candidates: state.candidates}}));
      window.dispatchEvent(new CustomEvent("ctas:filters-changed", {detail: {filters: currentFilters(), candidates: filteredRows()}}));
      renderTable(); renderFollowupExamples();
    }
    if (state.activeDetail && !el.workspace.hidden) {
      el.workspace.innerHTML = renderDetails(state.activeDetail); restoreDossierView(state.activeDetail);
      window.dispatchEvent(new CustomEvent("ctas:candidate-opened", {detail: {candidate: state.activeDetail, summary: state.activeSummary}}));
    }
  }
  function scheduleDeferredModules() {
    function start() { window.setTimeout(loadDeferredModules, 0); }
    if (document.readyState === "complete") start();
    else window.addEventListener("load", start, {once: true});
  }
  var state = {
    candidates: [], skyCandidates: [], resolvedCandidates: {}, releaseEpoch: 0, routeRequest: 0,
    snapshot: null, status: null, sourceUniverse: null, releaseHistory: null,
    catalogManifest: null, aliasIndex: null, aliasPromise: null,
    chunks: {}, activeSummary: null, activeDetail: null, cachedSnapshot: false,
    sortKey: "ctas_score", sortDir: -1, preset: "all", q: "", cls: "", msg: "",
    stat: "", survey: "", from: "", to: "", magMin: null, magMax: null,
    scoreMin: null, scoreMax: null, spectrum: "", conflict: "", lcfit: "", broker: "", host: "", prior: "", unusual: "", richness: "",
    coneRa: null, coneDec: null, coneRadius: null,
    shown: PAGE, skyDays: 7, skyPoints: [], skySelected: null,
    hoveredEventId: null, focusedEventId: null, linkedHighlightId: null,
    skyKeyboardIndex: -1, photBand: {}, lcLog: {}, activeOpener: null,
    autoRefreshPaused: false, exportBusy: false, refreshError: null, polling: false
  };

  // Page audit item 5: the document order matches the visual (CSS order) order, so Tab follows
  // the screen. ctas.html is written in this order too; the follow-up examples were missing here.
  function normalizeWorkspaceOrder() {
    var host = document.querySelector(".ctas-interface > .wrap");
    if (!host) return;
    ["celestial-sphere", "recent-stream", "ranked-candidates", "followup-examples", "ctas-learn", "about-ctas", "ctas-reference", "methods-and-use"].forEach(function (id) {
      var section = document.getElementById(id); if (section) host.appendChild(section);
    });
  }
  normalizeWorkspaceOrder();

  var el = {
    status: document.getElementById("ctas-status"),
    overviewSummary: document.getElementById("ctas-overview-summary"),
    metrics: document.getElementById("ctas-metrics"),
    eventStats: document.getElementById("ctas-event-stats"),
    messengerStats: document.getElementById("ctas-messenger-stats"),
    priorityStats: document.getElementById("ctas-priority-stats"),
    stream: document.getElementById("ctas-stream"),
    sources: document.getElementById("ctas-sources"),
    providerStats: document.getElementById("ctas-provider-stats"),
    surveys: document.getElementById("ctas-surveys"),
    sourceUniverseSummary: document.getElementById("ctas-source-universe-summary"),
    sourceUniverseGroups: document.getElementById("ctas-source-universe-groups"),
    releaseHistory: document.getElementById("ctas-release-history"),
    downloadStatus: document.getElementById("ctas-download-status"),
    downloadParts: document.getElementById("ctas-download-parts"),
    toolbar: document.getElementById("ctas-toolbar"),
    results: document.getElementById("ctas-results"),
    loadComplete: document.getElementById("ctas-load-complete"),
    completeStatus: document.getElementById("ctas-complete-status"),
    workspace: document.getElementById("candidate-workspace"),
    count: document.getElementById("ctas-count"),
    clear: document.getElementById("ctas-clear"),
    q: document.getElementById("ctas-q"),
    cls: document.getElementById("ctas-class"),
    msg: document.getElementById("ctas-messenger"),
    stat: document.getElementById("ctas-statusfilter"),
    survey: document.getElementById("ctas-survey"),
    from: document.getElementById("ctas-from"),
    to: document.getElementById("ctas-to"),
    scoreMin: document.getElementById("ctas-score-min"),
    scoreMax: document.getElementById("ctas-score-max"),
    magMax: document.getElementById("ctas-mag-max"),
    spectrum: document.getElementById("ctas-spectrum-filter"),
    conflict: document.getElementById("ctas-conflict-filter"),
    lcfit: document.getElementById("ctas-lcfit-filter"),
    broker: document.getElementById("ctas-broker-filter"),
    host: document.getElementById("ctas-host-filter"),
    prior: document.getElementById("ctas-prior-filter"),
    unusual: document.getElementById("ctas-unusual-filter"),
    richness: document.getElementById("ctas-richness-filter"),
    coneRa: document.getElementById("ctas-cone-ra"),
    coneDec: document.getElementById("ctas-cone-dec"),
    coneRadius: document.getElementById("ctas-cone-radius"),
    skyStage: document.getElementById("ctas-sky-stage"),
    sky: document.getElementById("ctas-sky-canvas"),
    skyTip: document.getElementById("ctas-sky-tooltip"),
    skyCount: document.getElementById("ctas-sky-count"),
    skyAccessible: document.getElementById("ctas-sky-accessible")
  };
  if (!el.results) return;

  function text(value) { return value === null || value === undefined ? "" : String(value); }
  function esc(value) {
    return text(value).replace(/[&<>"']/g, function (character) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"}[character];
    });
  }
  function num(value, digits) {
    if (value === null || value === undefined || value === "") return "";
    var parsed = Number(value);
    return isFinite(parsed) ? parsed.toFixed(digits === undefined ? 2 : digits) : "";
  }
  function finiteNumber(value) {
    return value !== null && value !== undefined && value !== "" && isFinite(Number(value));
  }
  function parseDate(value) {
    if (!value) return null;
    var parsed = new Date(value);
    return isNaN(parsed.getTime()) ? null : parsed;
  }
  function absolute(value) {
    var parsed = parseDate(value);
    if (!parsed) return "unknown";
    return parsed.toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC").replace("Z", " UTC");
  }
  function relative(value) {
    var parsed = parseDate(value);
    if (!parsed) return "";
    var minutes = Math.max(0, Math.round((Date.now() - parsed.getTime()) / 60000));
    if (minutes < 1) return "just now";
    if (minutes === 1) return "1 minute ago";
    if (minutes < 60) return minutes + " minutes ago";
    var hours = Math.round(minutes / 60);
    if (hours === 1) return "1 hour ago";
    if (hours < 48) return hours + " hours ago";
    return Math.round(hours / 24) + " days ago";
  }
  function sexagesimal(ra, dec) {
    return window.CTASCatalogModel ? window.CTASCatalogModel.sexagesimal(ra, dec) : "";
  }
  function fact(label, value) {
    if (value === null || value === undefined || value === "") return "";
    return "<div><dt>" + esc(label) + "</dt><dd>" + esc(value) + "</dd></div>";
  }
  function humanKey(value) {
    return text(value).replace(/[_-]+/g, " ").replace(/\b\w/g, function (letter) { return letter.toUpperCase(); });
  }
  function shortHash(value) { return text(value).slice(0, 12); }
  function reducedMotion() {
    return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }
  function qualityText(value) {
    if (!Array.isArray(value)) return text(value);
    return value.map(function (item) {
      if (!item || typeof item !== "object") return text(item);
      return Object.keys(item).sort().map(function (key) { return humanKey(key) + ": " + text(item[key]); }).join("; ");
    }).filter(Boolean).join(" · ");
  }
  function parsedValue(value, fallback) {
    if (value === null || value === undefined || value === "") return fallback;
    if (typeof value === "object") return value;
    try { return JSON.parse(value); } catch (_) { return fallback; }
  }
  function structuredText(value, emptyLabel) {
    if (value === null || value === undefined || value === "") return emptyLabel || "Not retained";
    var parsed = parsedValue(value, value);
    return typeof parsed === "string" ? parsed : JSON.stringify(parsed, null, 2);
  }
  function retainedRecordDetails(label, row) {
    return '<details class="ctas-record-details"><summary>' + esc(label || "Complete retained record") +
      '</summary><pre>' + esc(structuredText(row, "No retained fields")) + '</pre></details>';
  }
  function sourceObjectId(row) {
    var match = text(row && row.summary).match(/\b(ZTF\d{2}[a-z]+)\b/i);
    return match ? match[1] : null;
  }

  function classifyReference(url, hint, row) {
    if (!url) return null;
    var parsed;
    try { parsed = new URL(url, window.location.href); }
    catch (_) { return {unavailable: true, label: "Original link unavailable (malformed source URL)"}; }
    if (parsed.protocol !== "https:" || parsed.username || parsed.password || parsed.port) {
      return {unavailable: true, label: "Original link unavailable (not verified for public use)"};
    }
    var host = parsed.hostname.toLowerCase();
    if (!PUBLIC_LINK_HOSTS[host]) {
      return {unavailable: true, label: "Original link unavailable (unverified provider host)"};
    }
    var path = parsed.pathname;
    var label = hint || "Open provider source";
    var kind = "reference";
    if (host === "www.wis-tns.org" && /^\/object\/\d{4}[a-z]+$/i.test(path)) {
      label = "Open TNS object record"; kind = "object";
    } else if (host === "www.wis-tns.org" && path.indexOf("/object") === 0) {
      return {unavailable: true, label: "Original TNS link unavailable (not an exact public object path)"};
    } else if (host === "lasair-ztf.lsst.ac.uk" && /^\/object\/ZTF\d{2}[a-z]+\/?$/i.test(path)) {
      label = "Open Lasair object record"; kind = "object";
    } else if (host === "lasair-ztf.lsst.ac.uk") {
      return {unavailable: true, label: "Original Lasair link unavailable (not an exact public object path)"};
    } else if (host === "fink-portal.org" && /^\/ZTF\d{2}[a-z]+\/?$/i.test(path)) {
      label = "Open Fink object record"; kind = "object";
    } else if (host.indexOf("fink-portal.org") !== -1) {
      label = "Open Fink API index"; kind = "documentation";
    } else if ((host === "gcn.nasa.gov" || host === "gcn.gsfc.nasa.gov") &&
               (/^\/circulars\//.test(path) || /^\/other\//.test(path))) {
      label = "Open exact GCN notice or circular"; kind = "record";
    } else if (host === "gcn.nasa.gov" || host === "gcn.gsfc.nasa.gov") {
      label = "Open GCN provider documentation"; kind = "documentation";
    } else if (host === "www.wiserep.org" && /^\/form-edit\/spectrum\//.test(path)) {
      label = "Open WISeREP spectrum record"; kind = "record";
    } else if (host === "www.wiserep.org") {
      label = /search|spectra/i.test(parsed.href) ? "Open WISeREP public data query" : "Open WISeREP source";
      kind = "query";
    } else if (host === "irsa.ipac.caltech.edu") {
      label = "Re-run IRSA cone query"; kind = "query";
    } else if (host === "ned.ipac.caltech.edu") {
      label = /byname|objsearch/i.test(parsed.href) ? "Open NED object page" : "Open NED API record";
      kind = "record";
    } else if (host === "simbad.cds.unistra.fr") {
      label = "Open SIMBAD object record"; kind = "record";
    } else if (host === "vizier.cds.unistra.fr") {
      label = "Open VizieR catalog query"; kind = "query";
    } else if (host === "ui.adsabs.harvard.edu") {
      label = "Open ADS publication record"; kind = "record";
    } else if (/download|fits|\.csv$|\.json$|\.xml$/i.test(parsed.href) || hint === "Download source artifact") {
      label = hint || "Download source artifact"; kind = "artifact";
    } else if (/docs?|help|missions?|about|readthedocs/i.test(parsed.href)) {
      label = hint || "Open provider documentation"; kind = "documentation";
    }
    return {url: parsed.href, label: label, kind: kind, row: row};
  }

  function renderReference(reference) {
    if (!reference) return "";
    if (reference.unavailable) return '<span class="ctas-link-unavailable">' + esc(reference.label) + "</span>";
    return '<a class="ctas-source-link ctas-source-link--' + esc(reference.kind) + '" href="' + esc(reference.url) +
      '" target="_blank" rel="noopener">' + esc(reference.label) +
      '<span class="sr-only"> (opens in a new tab)</span></a>';
  }

  function referencesForRow(row, fields) {
    var references = [], seen = {};
    var finkId = sourceObjectId(row);
    if (finkId) {
      var exact = classifyReference("https://fink-portal.org/" + finkId, "Open Fink object record", row);
      references.push(exact); seen[exact.url] = true;
    }
    (fields || [
      ["url", null], ["source_url", null], ["citation_url", null], ["canonical_url", null],
      ["public_download_url", "Download source artifact"], ["skymap_url", "Open source sky map"],
      ["object_specific_result_url", null], ["query_evidence_url", "Open source query or evidence"],
      ["documentation_url", "Open provider documentation"]
    ]).forEach(function (field) {
      var value = row && row[field[0]];
      if (!value || seen[value]) return;
      var reference = classifyReference(value, field[1], row);
      if (reference && reference.url && seen[reference.url]) return;
      if (reference && reference.url) seen[reference.url] = true;
      references.push(reference);
    });
    return references;
  }

  function renderReferences(rows, fields, showEmpty) {
    var references = [], seen = {};
    (rows || []).forEach(function (row) {
      referencesForRow(row, fields).forEach(function (reference) {
        var key = reference && (reference.url || reference.label);
        if (!key || seen[key]) return;
        seen[key] = true; references.push(reference);
      });
    });
    if (showEmpty === undefined) showEmpty = true;
    return references.length
      ? '<div class="ctas-source-links">' + references.map(renderReference).join("") + "</div>"
      : showEmpty ? '<p class="ctas-link-empty">No verified object-specific source link is retained for this record.</p>' : "";
  }

  function downloadBlob(filename, content, type) {
    var blob = new Blob([content], {type: type || "application/octet-stream"});
    var url = URL.createObjectURL(blob);
    var anchor = document.createElement("a");
    anchor.href = url; anchor.download = filename; document.body.appendChild(anchor); anchor.click(); anchor.remove();
    window.setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }
  function rowsToCsv(rows) {
    var keys = {};
    (rows || []).forEach(function (row) { Object.keys(row || {}).forEach(function (key) { keys[key] = true; }); });
    var columns = Object.keys(keys).sort();
    function cell(value) {
      var rendered = value && typeof value === "object" ? JSON.stringify(value) : text(value);
      return '"' + rendered.replace(/"/g, '""') + '"';
    }
    return [columns.map(cell).join(",")].concat((rows || []).map(function (row) {
      return columns.map(function (column) { return cell(row[column]); }).join(",");
    })).join("\n") + "\n";
  }

  // A dossier record refers to its release's one score clock instead of carrying a
  // copy (so unchanged records keep identical bytes between releases). The compact
  // row and the complete-catalog manifest both state it.
  function scoreClockFor(candidate) {
    var summary = candidateSummaryById(candidate.event_id) || {};
    return summary.score_as_of || ((state.catalogManifest || {}).score_clock || {}).score_as_of || "";
  }
  function scoreTermBasis(row, clock) {
    var basis = text(row.basis);
    var from = parseDate(row.reference_time), at = parseDate(clock);
    if (!from || !at) return basis;
    return basis + " (" + Math.max(0, (at.getTime() - from.getTime()) / 3600000).toFixed(2) + " h before the score clock)";
  }
  function renderScoreFactors(candidate) {
    var labels = {
      recency_points: "Recency", brightness_points: "Reported-brightness term",
      classification_gap_points: "Missing-classification term",
      classification_conflict_points: "Classification-conflict term",
      spectroscopy_gap_points: "Missing-spectrum term",
      coverage_reduction: "Existing-observation reduction",
      observation_gap_points: "Observation-age term", multimessenger_points: "Messenger-diversity term",
      status: "Status override"
    };
    var factors = candidate.score_factors || {}, model = candidate.score_model || {};
    var terms = Array.isArray(model.terms) ? model.terms : Object.keys(labels).filter(function (key) {
      return key !== "status" && factors[key] !== undefined && factors[key] !== null;
    }).map(function (key) {
      return {code: key, label: labels[key], points: (key === "coverage_reduction" ? -1 : 1) * Number(factors[key] || 0), basis: "persisted score factor"};
    });
    var clock = scoreClockFor(candidate);
    terms = terms.map(function (row) { return Object.assign({}, row, {basis: scoreTermBasis(row, clock)}); });
    var visualRows = [{code: "baseline", label: "Baseline", points: Number(model.baseline === undefined ? 35 : model.baseline), basis: "CTAS score model"}].concat(terms);
    if (Number(model.multimessenger_bonus || 0)) visualRows.push({code: "multimessenger_bonus", label: "Messenger diversity", points: Number(model.multimessenger_bonus), basis: "retained messenger channels"});
    if (Number(model.persisted_factor_rounding_residual || 0)) visualRows.push({code: "persisted_factor_rounding_residual", label: "Persisted-factor rounding", points: Number(model.persisted_factor_rounding_residual), basis: "explicit ≤0.01 residual from independently rounded persisted terms"});
    var bars = visualRows.map(function (row) {
      var negative = Number(row.points) < 0, size = Math.min(50, Math.abs(Number(row.points) || 0) / 100 * 100).toFixed(2) + "%";
      return '<div class="ctas-score-waterfall__row' + (negative ? " is-negative" : "") + '"><span>' + esc(row.label) + '<small class="ctas-table-sub">' + esc(row.basis || "") + '</small></span><span class="ctas-score-waterfall__track" aria-hidden="true"><i style="--size:' + size + '"></i></span><strong>' + (negative ? "−" : "+") + Math.abs(Number(row.points || 0)).toFixed(2) + '</strong></div>';
    }).join("");
    var arithmetic = '<div class="ctas-score-waterfall__row"><span>Core before clipping</span><span></span><strong>' + esc(num(model.core_preclip, 2) || "—") + '</strong></div><div class="ctas-score-waterfall__row"><span>Core after 0–100 clipping</span><span></span><strong>' + esc(num(model.core_postclip, 2) || "—") + '</strong></div><div class="ctas-score-waterfall__row"><span>Final before clipping</span><span></span><strong>' + esc(num(model.final_preclip, 2) || "—") + '</strong></div>' +
      (model.status_override ? '<div class="ctas-score-waterfall__row is-negative"><span>Terminal status override: ' + esc(humanKey(model.status_override)) + '</span><span></span><strong>0.00</strong></div>' : "") +
      '<div class="ctas-score-waterfall__row"><span><strong>Published CTAS score</strong></span><span></span><strong>' + esc(num(candidate.ctas_score, 2)) + '</strong></div>';
    var tableRows = visualRows.map(function (row) { return '<tr><th scope="row">' + esc(row.label) + '</th><td>' + esc(row.code) + '</td><td>' + (Number(row.points) < 0 ? "−" : "+") + Math.abs(Number(row.points || 0)).toFixed(2) + '</td><td>' + esc(row.basis || "") + '</td></tr>'; }).join("");
    var sandbox = '<details class="ctas-score-sandbox"><summary>Try an educational what-if scenario</summary><p>These controls demonstrate the arithmetic only. They never alter ranking, the URL event score, the retained dossier, or any export.</p><div class="ctas-score-sandbox__controls">' + terms.map(function (row) {
      return '<label>' + esc(row.label) + '<input type="range" min="-20" max="25" step=".5" value="' + esc(Number(row.points || 0)) + '" data-score-sandbox="' + esc(row.code) + '"></label>';
    }).join("") + '</div><p>Scenario result: <output data-score-sandbox-output>' + esc(num(candidate.ctas_score, 2)) + '</output></p><button type="button" data-reset-score-sandbox>Reset scenario</button></details>';
    return '<details class="ctas-score-factors" data-dossier-view="score"><summary>Why this candidate has this CTAS score <small>' + (model.reconciled ? "arithmetic reconciled" : "reconciliation unavailable") + '</small></summary><p>' +
      esc(candidate.score_explanation || "The displayed terms reproduce the public follow-up ordering score.") +
      (clock ? " Computed for this release's score clock, " + esc(absolute(clock)) + "." : "") +
      '</p><p class="ctas-claim-boundary">Operational follow-up ordering aid only—not probability, confidence, or scientific importance.</p><div class="ctas-score-waterfall" aria-label="CTAS score waterfall">' + bars + arithmetic + '</div><details><summary>Exact score arithmetic table</summary><div class="ctas-evidence-table-wrap"><table class="ctas-evidence-table"><caption>Signed persisted terms in evaluation order; any ≤0.01 factor-rounding residual, clipping, and terminal override are explicit.</caption><thead><tr><th>Term</th><th>Code</th><th>Points</th><th>Basis</th></tr></thead><tbody>' + tableRows + '</tbody></table></div></details>' + sandbox + '</details>';
  }

  function renderCompleteness(candidate) {
    var complete = candidate.record_completeness || {};
    var components = Array.isArray(complete.components) ? complete.components : [];
    return '<details class="ctas-completeness"><summary><span><strong>' + esc(complete.label || "Record not assessed") +
      "</strong><small>" + esc(complete.present || 0) + " of " + esc(complete.applicable || 0) +
      " applicable public-record components present</small></span></summary>" +
      "<p>Completeness describes retained fields. It is separate from priority, scientific importance, and validity.</p>" +
      (components.length ? "<ul>" + components.map(function (row) {
        return '<li class="is-' + esc(row.state) + '"><span>' + esc(row.label) + "</span><strong>" +
          esc(humanKey(row.state)) + "</strong></li>";
      }).join("") + "</ul>" : "") + "</details>";
  }

  function renderReceiptDetails(receipt, extension) {
    var nullableExtension = {
      receiptId: receipt.receiptId,
      sourceContractId: receipt.sourceContractId,
      targetIdentity: null,
      providerRelease: null,
      normalizedRequest: null,
      responseStatus: null,
      pagination: null,
      caps: null,
      immutableArtifactReference: null,
      latencyMs: null,
      retryCount: null,
      errorCategory: null,
      metadataCompleteness: "LEGACY_NULLABLE",
      executionState: null
    };
    var completeExtension = Object.assign(nullableExtension, extension || {});
    return '<details class="ctas-receipt-detail"><summary>Complete receipt details</summary>' +
      '<p>Core receipt and compatibility extension are joined by the stable receipt ID. Null means the value was not retained; it is not inferred.</p>' +
      '<div class="ctas-code-grid"><div><h4>Core persisted receipt</h4><pre>' +
      esc(JSON.stringify(receipt, null, 2)) + '</pre></div><div><h4>Receipt provenance extension</h4><pre>' +
      esc(JSON.stringify(completeExtension, null, 2)) + '</pre></div></div></details>';
  }

  function renderSourceCoverage(candidate) {
    var accounting = candidate.source_accounting || {}, rows = Array.isArray(candidate.source_matrix) ? candidate.source_matrix : [];
    var universeRows = ((state.sourceUniverse || {}).sources || []), sourceById = {};
    universeRows.forEach(function (row) { sourceById[row.source_key] = row; });
    var receiptRows = ((candidate.astro_evidence || {}).persistedQueryReceipts || []);
    var compatibility = candidate.compatibility_provenance || {};
    var receiptExtensions = compatibility.receiptExtensions || compatibility.receiptProvenance ||
      ((candidate.astro_evidence || {}).receiptExtensions || []), extensionByReceiptId = {};
    receiptExtensions.forEach(function (row) { if (row && row.receiptId) extensionByReceiptId[row.receiptId] = row; });
    var counts = [
      ["Declared", accounting.declaredSources, "contracts in this source-universe version"],
      ["Applicable", accounting.applicableSources, "contracts whose event rule applies"],
      ["Executed", accounting.executedQueryReceipts, "persisted query-attempt receipts"],
      ["Data-bearing", accounting.dataBearingSources, "providers with retained public evidence"]
    ];
    var metricHtml = '<div class="ctas-source-denominators">' + counts.map(function (item) {
      return '<div><strong>' + Number(item[1] || 0).toLocaleString() + '</strong><span>' + esc(item[0]) +
        '</span><small>' + esc(item[2]) + '</small></div>';
    }).join("") + "</div>";
    if (!rows.length) return '<details class="ctas-source-coverage" data-dossier-view="sources"><summary>Source accounting and receipts</summary>' +
      metricHtml + "<p>No applicable-source matrix is retained. This means not assessed—not searched with no match.</p></details>";
    var table = '<div class="ctas-evidence-table-wrap" role="region" aria-label="Applicable source coverage matrix" tabindex="0"><table class="ctas-evidence-table ctas-source-matrix">' +
      '<caption>Every applicable source has an explicit current terminal state. Query health and retained evidence are separate columns.</caption>' +
      '<thead><tr><th scope="col">Source</th><th scope="col">Current query health</th><th scope="col">Persisted attempts</th>' +
      '<th scope="col">Retained evidence</th><th scope="col">Evidence age / state</th><th scope="col">Contract</th></tr></thead><tbody>' +
      rows.map(function (row) {
        var source = sourceById[row.sourceContractId] || {name: row.sourceContractId};
        var types = Object.keys(row.retainedRecordTypes || {}).map(function (key) {
          return Number(row.retainedRecordTypes[key]).toLocaleString() + " " + humanKey(key).toLowerCase();
        }).join(" · ");
        var age = row.retainedEvidenceLatestAt ? relative(row.retainedEvidenceLatestAt) + " (" + absolute(row.retainedEvidenceLatestAt) + ")" : "No retained evidence clock";
        return '<tr><th scope="row"><strong>' + esc(source.name || row.sourceContractId) + '</strong><small>' + esc(row.sourceContractId) +
          '</small></th><td><span class="pill">' + esc(humanKey(row.currentQueryOutcome || "NOT_QUERIED")) + '</span><small>' +
          esc(row.currentQueryCheckedAt ? absolute(row.currentQueryCheckedAt) : "No event-specific query clock") + '</small></td><td class="num">' +
          Number(row.executedReceiptCount || 0).toLocaleString() + '</td><td><strong>' + Number(row.retainedRecordCount || 0).toLocaleString() +
          '</strong><small>' + esc(types || "No retained rows") + '</small></td><td><span class="ctas-evidence-state">' +
          esc(humanKey(row.retainedEvidenceState || "NO_RETAINED_EVIDENCE")) + '</span><small>' + esc(age) + '</small></td><td>' +
          renderReferences([source], [["documentation_url", "Open provider documentation"]]) + '<details class="ctas-inline-rule"><summary>Why applicable</summary><p>' +
          esc(row.applicabilityRule || "Referenced by the declared event rule.") + '</p></details></td></tr>';
      }).join("") + "</tbody></table></div>";
    var history = receiptRows.length ? '<details class="ctas-receipt-history"><summary>Append-only persisted receipt history <small>' + receiptRows.length +
      ' receipts</small></summary><div class="ctas-evidence-table-wrap" role="region" aria-label="Persisted source-query receipt history" tabindex="0"><table class="ctas-evidence-table"><caption>Legacy receipts retain null fields where the original provider release, latency, pagination, or response checksum was not stored.</caption>' +
      '<thead><tr><th scope="col">Completed</th><th scope="col">Source</th><th scope="col">Query</th><th scope="col">Outcome</th><th scope="col">Rows seen / retained / rejected</th><th scope="col">Response checksum</th><th scope="col">Full receipt</th></tr></thead><tbody>' +
      receiptRows.map(function (row) { return '<tr><td>' + esc(absolute(row.completedAt)) + '</td><td>' + esc(row.sourceContractId) +
        '</td><td>' + esc(humanKey(row.queryKind)) + '</td><td><span class="pill">' + esc(humanKey(row.outcome)) + '</span></td><td>' +
        esc([row.recordsSeen, row.recordsRetained, row.recordsRejected].map(function (value) { return value === null || value === undefined ? "unknown" : Number(value).toLocaleString(); }).join(" / ")) +
        '</td><td><code>' + esc(row.responseChecksumSha256 ? shortHash(row.responseChecksumSha256) + "…" : "not retained") + '</code></td><td>' +
        renderReceiptDetails(row, extensionByReceiptId[row.receiptId]) + '</td></tr>'; }).join("") +
      '</tbody></table></div></details>' : '<p>No persisted event-specific query receipt exists; applicable sources still retain explicit not-queried or link-only states.</p>';
    return '<details class="ctas-source-coverage" data-dossier-view="sources"><summary>Source accounting and receipts <small>' + rows.length +
      " applicable source contracts</small></summary>" + metricHtml +
      '<p>Provider failure, blockage, and unperformed searches are not “no match.” A failed current check does not erase an older rights-cleared measurement.</p>' + table + history + "</details>";
  }

  function candidateSummary(candidate) {
    var summary = candidate.candidate_summary;
    if (!summary || typeof summary !== "object") {
      return {intro: text(summary) || "Public CTAS event record.", details: ""};
    }
    var intro = summary.why_in_ctas || summary.known || "Public CTAS event record.";
    var details = '<div class="ctas-known-missing">' +
      (summary.known ? "<p><strong>Known in this snapshot</strong><span>" + esc(summary.known) + "</span></p>" : "") +
      (summary.missing ? "<p><strong>Not currently retained</strong><span>" + esc(summary.missing) + "</span></p>" : "") +
      (summary.non_claim ? "<p><strong>Claim boundary</strong><span>" + esc(summary.non_claim) + "</span></p>" : "") +
      "</div>";
    return {intro: intro, details: details};
  }

  function renderScienceBrief(candidate) {
    var brief = candidate.science_brief;
    if (!brief || typeof brief !== "object") return candidateSummary(candidate).details;
    function listRows(rows, renderer, empty) {
      return rows && rows.length ? "<ul>" + rows.slice(0, 4).map(renderer).join("") + "</ul>" : "<p>" + esc(empty) + "</p>";
    }
    var known = listRows(brief.confidently_known, function (row) { return "<li><strong>" + esc(/classification/i.test(row.label)&&!window.CTASPresentation.classInfo(candidate).physical?"Alert / provider label":row.label) + ":</strong> " + esc(row.value) + "</li>"; }, "No summary fact is promoted beyond the retained source record.");
    var uncertain = listRows(brief.uncertain_or_conflicting, function (row) { return "<li><strong>" + esc(/classification/i.test(row.label)&&!window.CTASPresentation.classInfo(candidate).physical?"Reported label probability":humanKey(row.label)) + ":</strong> " + esc(humanKey(row.state)) + "</li>"; }, "No explicit conflict state is retained.");
    if (window.CTASComparison) uncertain += window.CTASComparison.briefLink(candidate);
    var missing = listRows(brief.missing_information, function (row) { return "<li>" + esc(row.label) + " <small>(" + esc(humanKey(row.state)) + ")</small></li>"; }, "No applicable component is marked missing or not assessed.");
    var changed = brief.most_recent_change ? "<p><strong>" + esc(humanKey(brief.most_recent_change.evidence_type)) + ":</strong> " + esc(brief.most_recent_change.title || "Retained evidence update") + "</p><p>" + esc([brief.most_recent_change.provider, brief.most_recent_change.public_available_at ? absolute(brief.most_recent_change.public_available_at) : "availability clock unavailable"].filter(Boolean).join(" · ")) + "</p>" : "<p>No provider change is retained.</p>";
    var visibility = "<p><strong>INSUFFICIENT_DATA:</strong> valid coordinates are not retained.</p>";
    if (window.CTASObservability && finiteNumber(candidate.ra_deg) && finiteNumber(candidate.dec_deg)) {
      var planning = window.CTASObservability.evaluate(candidate, {date: new Date().toISOString().slice(0, 10), latitude_deg: 41.0983,
        longitude_deg: -105.976, min_altitude_deg: 30, max_airmass: 3, max_sun_altitude_deg: -12, min_moon_separation_deg: 20});
      visibility = planning.intervals && planning.intervals.length
        ? "<p><strong>" + planning.intervals.length + " geometric window" + (planning.intervals.length === 1 ? "" : "s") + "</strong> pass the default WIR constraints today (UTC).</p><p>Open the observability planner to inspect or change the assumptions.</p>"
        : "<p>No interval passes the default WIR geometric constraints today (UTC).</p><p>This is not a weather or telescope-availability claim.</p>";
    }
    return '<details class="ctas-science-brief" data-dossier-view="brief"><summary><span id="ctas-science-brief-title">At a glance</span><small>' +
      Number((brief.confidently_known || []).length).toLocaleString() + " known · " + Number((brief.uncertain_or_conflicting || []).length).toLocaleString() +
      " uncertain · " + Number((brief.missing_information || []).length).toLocaleString() +
      ' missing</small></summary><div class="ctas-science-brief__body"><div class="ctas-science-brief__grid"><section><h5>What happened</h5><p>' + esc((brief.what_happened || {}).text || "Public CTAS event record.") + '</p></section><section><h5>Known</h5>' + known + '</section><section><h5>Uncertain</h5>' + uncertain + '</section><section><h5>Missing</h5>' + missing + '</section><section><h5>Latest evidence</h5>' + changed + '</section><section><h5>Visible from WIR today?</h5>' + visibility + '</section></div><p class="ctas-claim-boundary">' + esc(brief.claim_boundary) + '</p></div></details>';
  }

  function messengerProperties(row) {
    var parsed = parsedValue(row && row.properties, {});
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  }
  function messengerRevision(row) {
    var properties = messengerProperties(row), explicit = properties.revision;
    if (explicit === undefined || explicit === null || explicit === "") explicit = row && row.revision;
    if (explicit !== undefined && explicit !== null && explicit !== "") return text(explicit).replace(/^r/i, "");
    var match = text(row && row.provider_signal_id).match(/:r(\d+)$/i);
    return match ? match[1] : "";
  }
  function messengerBaseId(row) {
    return text(row && row.provider_signal_id).replace(/:r\d+$/i, "");
  }
  function messengerRole(row) {
    var role = text(row && (row.role || row.alert_type)).toLowerCase();
    if (/retract|withdraw|cancel/.test(role)) return "Retraction";
    var revision = messengerRevision(row);
    return revision !== "" && Number(revision) > 0 ? "Revision" : humanKey(row && (row.alert_type || row.role) || "Notice");
  }
  function messengerLineage(row, rows) {
    var properties = messengerProperties(row), base = messengerBaseId(row), revision = messengerRevision(row);
    var family = (rows || []).filter(function (candidate) { return base && messengerBaseId(candidate) === base; }).sort(function (a, b) {
      return Number(messengerRevision(a) || 0) - Number(messengerRevision(b) || 0);
    });
    var index = family.indexOf(row), previous = index > 0 ? family[index - 1] : null, next = index >= 0 && index < family.length - 1 ? family[index + 1] : null;
    return {
      revision: revision,
      supersedes: properties.supersedes || properties.supersedes_notice || row.supersedes || (previous && previous.provider_signal_id) || null,
      supersededBy: properties.superseded_by || properties.supersededBy || row.superseded_by || (next && next.provider_signal_id) || null,
      role: messengerRole(row),
      basis: (properties.supersedes || properties.supersedes_notice || properties.superseded_by || properties.supersededBy || row.supersedes || row.superseded_by)
        ? "provider-retained lineage" : family.length > 1 ? "provider identifier revision sequence" : "no linked revision retained"
    };
  }

  function renderTimeline(candidate) {
    var follow = candidate.follow_up || {}, entries = [];
    function add(rows, kind, timeKey, title, summary) {
      (rows || []).forEach(function (row) {
        entries.push({kind: typeof kind === "function" ? kind(row) : kind,
          time: row[timeKey] || row.source_published_at || row.published_at || row.ctas_received_at,
          title: title(row), summary: summary(row), provider: row.provider, row: row});
      });
    }
    add((follow.classifications || []).concat(follow.classification_history || []), function (row) {
      return row.retracted ? "Classification retraction" : row.superseded ? "Classification revision" : "Reported classification";
    }, "asserted_at", function (row) { return row.classification || "Unclassified"; }, function (row) {
      return [row.subtype, row.method, finiteNumber(row.probability) ? num(100 * row.probability, 1) + "% reported probability" : ""].filter(Boolean).join(" · ");
    });
    add(follow.spectra, "Spectrum", "observed_at", function (row) { return row.file_name || row.provider_spectrum_id || "Spectrum metadata"; },
      function (row) { return [row.telescope, row.instrument, row.calibration_state].filter(Boolean).join(" · "); });
    add(follow.messenger_signals, function (row) { return messengerRole(row); }, "observed_at", function (row) {
      return [row.messenger, row.alert_type || row.role].filter(Boolean).join(" · ") || "Messenger notice";
    }, function (row) { return row.summary || row.measurement || "Provider notice"; });
    add(follow.publications, "Public report", "published_at", function (row) { return row.title || row.publication_type || "Public report"; },
      function (row) { return row.abstract || row.authors_text || "Provider report"; });
    if (candidate.discovery_time) entries.push({kind: "Discovery record", time: candidate.discovery_time,
      title: candidate.name, summary: [candidate.discovery_survey, num(candidate.discovery_magnitude, 2) ? num(candidate.discovery_magnitude, 2) + " mag" : ""].filter(Boolean).join(" · "),
          provider: candidate.discovery_survey, row: null});
    entries.sort(function (a, b) {
      var at = parseDate(a.time), bt = parseDate(b.time);
      return (bt ? bt.getTime() : 0) - (at ? at.getTime() : 0);
    });
    return '<details class="ctas-timeline" data-dossier-view="timeline"><summary>Concise scientific timeline <small>' + entries.length +
      " entries</small></summary><ol>" + entries.map(function (entry) {
        return '<li><div class="ctas-timeline__clocks"><span>' + esc(entry.time ? absolute(entry.time) : "Time not recorded") +
          '</span></div><div><span class="pill">' + esc(entry.kind) + "</span><strong>" + esc(entry.title) +
          "</strong><small>" + esc(entry.provider || "Provider not recorded") + "</small>" +
          (entry.summary ? "<p>" + esc(entry.summary) + "</p>" : "") + (entry.row ? renderReferences([entry.row], undefined, false) : "") + "</div></li>";
      }).join("") + "</ol></details>";
  }

  // ---------------------------------------------------------------- light curves
  // One combined plot per dossier: magnitude (brighter upward) against days since
  // discovery, coloured by band, detections with error bars, upper limits as downward
  // triangles, forced photometry as squares; arithmetic lives in ctas/lightcurve-summary.js.
  // Band colours keep the usual astronomical associations (g green, r red, ATLAS o amber and
  // c blue); identity never rests on colour alone (legend, direct labels, table, band menu).
  // Deeper shades since 2026-11-14: every band is at least 4:1 against the light plot.
  var BAND_COLOURS = {g: "#17865f", r: "#d44f4f", o: "#9a7400", c: "#2f7ad4", i: "#7a6fd6", z: "#c44373", y: "#c24d1d", u: "#2b8a99", G: "#6f7268"};
  var OTHER_BAND_COLOUR = "#6c7480";
  var lcPlots = {};
  function bandColour(band) { return BAND_COLOURS[band] || OTHER_BAND_COLOUR; }
  function dayText(days) { var value = Number(days); return (value > 0 ? "+" : value < 0 ? "−" : "") + Math.abs(value).toFixed(Math.abs(value) >= 100 ? 0 : 1); }
  function lightcurveSvg(plot) {
    var lib = window.CTASLightcurve, prepared = plot.prepared, all = prepared.points;
    var cap = 1500, detections = all.filter(function (p) { return p.kind === "detection"; }), limits = all.filter(function (p) { return p.kind === "limit"; });
    var budget = Math.max(0, cap - detections.length);
    var keptLimits = limits.length <= budget ? limits : Array.from({length: budget}, function (_, index) { return limits[Math.floor(index * limits.length / budget)]; });
    var drawn = detections.concat(keptLimits);
    plot.drawnCount = drawn.length;
    var logAxis = Boolean(plot.logAxis), tx = logAxis ? lib.symlog : function (days) { return days; };
    var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    drawn.forEach(function (p) {
      var at = tx(p.days), err = p.error || 0;
      minX = Math.min(minX, at); maxX = Math.max(maxX, at);
      minY = Math.min(minY, p.magnitude - err); maxY = Math.max(maxY, p.magnitude + err);
    });
    var zero = tx(0);
    if (zero >= minX - (maxX - minX) * 0.1 && zero <= maxX + (maxX - minX) * 0.1) { minX = Math.min(minX, zero); maxX = Math.max(maxX, zero); }
    if (maxX - minX < (logAxis ? 0.2 : 1)) { var middle = (minX + maxX) / 2; minX = middle - (logAxis ? 0.1 : 0.5); maxX = middle + (logAxis ? 0.1 : 0.5); }
    var padX = (maxX - minX) * 0.03; minX -= padX; maxX += padX;
    if (maxY - minY < 0.6) { var mid = (minY + maxY) / 2; minY = mid - 0.3; maxY = mid + 0.3; }
    minY -= 0.25; maxY += 0.25;
    var narrow = narrowPlot(), width = narrow ? 380 : 820, height = narrow ? 320 : 360, left = narrow ? 46 : 56, right = 14, top = 18, bottom = 50;
    function x(p) { return left + (tx(typeof p === "number" ? p : p.days) - minX) / (maxX - minX) * (width - left - right); }
    function y(magnitude) { return top + (magnitude - minY) / (maxY - minY) * (height - top - bottom); }
    var clipId = "ctas-" + plot.key + "-clip", titleId = "ctas-" + plot.key + "-title", descId = "ctas-" + plot.key + "-desc";
    var magTicks = lib.niceTicks(minY, maxY, narrow ? 5 : 7);
    var dayTicks = lib.dayTicks(logAxis ? lib.symlogInverse(minX) : minX, logAxis ? lib.symlogInverse(maxX) : maxX, logAxis, narrow ? 4 : 7);
    var grid = magTicks.map(function (value) {
      return '<line x1="' + left + '" x2="' + (width - right) + '" y1="' + num(y(value), 1) + '" y2="' + num(y(value), 1) + '" class="ctas-plot-grid"/>' +
        '<text x="' + (left - 7) + '" y="' + num(y(value) + 4, 1) + '" text-anchor="end" class="ctas-axis-label">' + esc(Number(value.toFixed(2)).toString()) + "</text>";
    }).join("");
    var xAxis = dayTicks.map(function (value) {
      var at = num(x(value), 1);
      return '<line x1="' + at + '" x2="' + at + '" y1="' + (height - bottom) + '" y2="' + (height - bottom + 5) + '" class="ctas-axis"/>' +
        '<text x="' + at + '" y="' + (height - bottom + 18) + '" text-anchor="middle" class="ctas-axis-label">' + esc(value === 0 ? "0" : dayText(value).replace(/\.0$/, "")) + "</text>";
    }).join("");
    var zeroLine = zero >= minX && zero <= maxX ? '<line x1="' + num(x(0), 1) + '" x2="' + num(x(0), 1) + '" y1="' + top + '" y2="' + (height - bottom) + '" class="ctas-lc-zero"/>' : "";
    var marks = drawn.slice().sort(function (a, b) { return (a.kind === "limit" ? 0 : 1) - (b.kind === "limit" ? 0 : 1) || a.time - b.time; }).map(function (p) {
      var cx = x(p), cy = y(p.magnitude), colour = bandColour(p.band), shape;
      var label = [dayText(p.days) + " d", absolute(new Date(p.time).toISOString()), p.band + " band",
        p.kind === "limit" ? "upper limit: fainter than " + num(p.magnitude, 2) : num(p.magnitude, 2) + (p.error !== null ? " ± " + num(p.error, 2) : "") + " mag",
        p.forced ? "forced photometry" : "", p.converted ? "converted from flux" : "", p.system, p.provider].filter(Boolean).join(" · ");
      if (p.kind === "limit") {
        shape = '<path d="M' + num(cx - 5, 1) + " " + num(cy - 4, 1) + "h10l-5 8z" + '" class="ctas-lc-limit' + (p.forced ? " is-forced" : "") + '" stroke="' + colour + '"' +
          (p.forced ? ' fill="' + colour + '"' : "") + "/>";
      } else {
        var bar = p.error ? '<line x1="' + num(cx, 1) + '" x2="' + num(cx, 1) + '" y1="' + num(y(p.magnitude - p.error), 1) + '" y2="' + num(y(p.magnitude + p.error), 1) + '" stroke="' + colour + '" class="ctas-lc-error"/>' : "";
        shape = bar + (p.forced
          ? '<rect x="' + num(cx - 4, 1) + '" y="' + num(cy - 4, 1) + '" width="8" height="8" fill="' + colour + '" class="ctas-lc-point"/>'
          : '<circle cx="' + num(cx, 1) + '" cy="' + num(cy, 1) + '" r="4.2" fill="' + colour + '" class="ctas-lc-point"/>');
      }
      return "<g><title>" + esc(label) + "</title>" + shape + "</g>";
    }).join("");
    var summary = plot.summary, labelled = summary.bands.filter(function (band) { return band.peak; });
    var direct = labelled.length <= 4 ? labelled.map(function (band) {
      var peakDays = band.peak.days;
      return '<text x="' + num(x(peakDays) + 7, 1) + '" y="' + num(y(band.peak.magnitude) - 7, 1) + '" class="ctas-lc-direct">' + esc(band.band) + "</text>";
    }).join("") : "";
    var reference = prepared.reference, axisName = "Days since " + (reference.basis === "discovery" ? "discovery" : reference.basis) +
      (reference.iso ? " (" + reference.iso.slice(0, 10) + ")" : "") + (logAxis ? ", logarithmic" : "");
    var bandsText = summary.bands.map(function (band) { return band.band; }).join(", ");
    var description = detections.length.toLocaleString() + " detections and " + limits.length.toLocaleString() + " upper limits in " +
      (summary.bands.length === 1 ? "band " : "bands ") + bandsText + ", from day " + dayText(all[0].days) + " to day " + dayText(all[all.length - 1].days) +
      (summary.peak ? "; brightest detection " + num(summary.peak.magnitude, 2) + " mag in " + summary.peak.band + " on day " + dayText(summary.peak.days) : "") +
      ". Magnitude increases downward. The plotted values are in the table after the plot.";
    return '<svg viewBox="0 0 ' + width + " " + height + '"' + (narrow ? ' class="is-narrow"' : "") + ' role="img" aria-labelledby="' + titleId + " " + descId + '">' +
      '<title id="' + titleId + '">Light curve of ' + esc(plot.name) + "</title><desc id=\"" + descId + '">' + esc(description) + "</desc>" +
      '<defs><clipPath id="' + clipId + '"><rect x="' + (left - 6) + '" y="' + (top - 6) + '" width="' + (width - left - right + 12) + '" height="' + (height - top - bottom + 12) + '"/></clipPath></defs>' +
      '<rect x="' + left + '" y="' + top + '" width="' + (width - left - right) + '" height="' + (height - top - bottom) + '" class="ctas-plot-bg"/>' + grid + zeroLine +
      '<g clip-path="url(#' + clipId + ')">' + marks + direct + "</g>" +
      '<line x1="' + left + '" y1="' + top + '" x2="' + left + '" y2="' + (height - bottom) + '" class="ctas-axis"/>' +
      '<line x1="' + left + '" y1="' + (height - bottom) + '" x2="' + (width - right) + '" y2="' + (height - bottom) + '" class="ctas-axis"/>' + xAxis +
      '<text x="' + ((left + width - right) / 2) + '" y="' + (height - 10) + '" text-anchor="middle" class="ctas-axis-label">' + esc(axisName) + "</text>" +
      '<text x="13" y="' + ((top + height - bottom) / 2) + '" transform="rotate(-90 13 ' + ((top + height - bottom) / 2) + ')" text-anchor="middle" class="ctas-axis-label">Magnitude (brighter up)</text></svg>';
  }
  function photometrySvg(rows, options) {
    options = options || {};
    var lib = window.CTASLightcurve;
    if (!lib) return '<p class="ctas-link-empty">The light-curve module did not load.</p>';
    var prepared = lib.toPoints(rows, {discovery: options.discovery});
    if (!prepared.points.length) return '<p class="ctas-link-empty">No plottable magnitude and time pairs are retained.</p>';
    var key = "lc-" + text(options.key || "plot").replace(/[^a-z0-9-]/gi, "");
    var first = prepared.points[0].days, last = prepared.points[prepared.points.length - 1].days;
    var wide = last - first > 60;
    var plot = lcPlots[key] = {key: key, prepared: prepared, summary: lib.summarise(rows, {discovery: options.discovery}), name: options.name || "this candidate",
      logAxis: options.logAxis === undefined ? last - first > 400 : Boolean(options.logAxis) && wide, onLogChange: options.onLogChange};
    var svg = lightcurveSvg(plot);
    var counts = plot.summary.counts;
    var perBand = {}, bandOrder = [];
    prepared.points.forEach(function (p) {
      if (!perBand[p.band]) { perBand[p.band] = {detections: 0, limits: 0}; bandOrder.push(p.band); }
      perBand[p.band][p.kind === "limit" ? "limits" : "detections"] += 1;
    });
    bandOrder.sort(function (a, b) { return perBand[b].detections - perBand[a].detections || perBand[b].limits - perBand[a].limits || (a < b ? -1 : 1); });
    var legend = '<ul class="ctas-lc-legend" aria-label="Bands">' + bandOrder.map(function (band) {
      return '<li><span class="ctas-lc-swatch" style="background:' + bandColour(band) + '" aria-hidden="true"></span><strong>' + esc(band) + "</strong> <small>" +
        esc(perBand[band].detections + " det" + (perBand[band].limits ? " · " + perBand[band].limits + " lim" : "")) + "</small></li>";
    }).join("") + '</ul><ul class="ctas-lc-key" aria-label="Marker shapes"><li><span aria-hidden="true">●</span> detection</li><li><span aria-hidden="true">■</span> forced-photometry detection</li>' +
      '<li><span aria-hidden="true">▽</span> upper limit</li><li><span aria-hidden="true">▼</span> forced upper limit</li><li><span aria-hidden="true">┃</span> ±1σ error</li></ul>';
    var toggle = wide ? '<label class="ctas-lc-log"><input type="checkbox" data-lc-log="' + key + '"' + (plot.logAxis ? " checked" : "") + "> Logarithmic time axis</label>" : "";
    var notes = [];
    if (counts.duplicates) notes.push(counts.duplicates + " detection" + (counts.duplicates === 1 ? "" : "s") + " reported by two brokers drawn twice");
    if (counts.superseded) notes.push(counts.superseded + " superseded revision" + (counts.superseded === 1 ? "" : "s") + " left out");
    if (counts.converted) notes.push(counts.converted + " converted from positive flux to AB magnitude");
    if (counts.unplottable) notes.push(counts.unplottable + " row" + (counts.unplottable === 1 ? "" : "s") + " without a usable magnitude or limit not drawn");
    if (plot.drawnCount < prepared.points.length) notes.push((prepared.points.length - plot.drawnCount).toLocaleString() + " upper limits thinned for drawing (all are in the tables)");
    var tableRows = prepared.points.map(function (p) {
      return "<tr><td>" + esc(dayText(p.days)) + "</td><td>" + esc(absolute(new Date(p.time).toISOString())) + "</td><td>" + esc(p.band) + "</td><td>" +
        esc((p.kind === "limit" ? "upper limit" : "detection") + (p.forced ? " (forced)" : "")) + "</td><td>" +
        esc(p.kind === "limit" ? "> " + num(p.magnitude, 2) : num(p.magnitude, 2) + (p.error !== null ? " ± " + num(p.error, 2) : "")) + "</td><td>" + esc(p.provider || "—") + "</td></tr>";
    }).join("");
    return '<figure class="ctas-lightcurve" data-lc-figure="' + key + '"><div class="ctas-lc-head">' + legend + toggle + "</div>" +
      '<div class="ctas-lc-svg" data-lc-svg="' + key + '">' + svg + "</div><figcaption>" +
      esc(prepared.points.length.toLocaleString() + " points: " + counts.detections.toLocaleString() + " distinct detections and " + counts.limits.toLocaleString() + " upper limits" +
        (counts.forced ? ", " + counts.forced.toLocaleString() + " from forced photometry" : "") + ". Day 0 is the " +
        (prepared.reference.basis === "discovery" ? "reported discovery time" : prepared.reference.basis) + (prepared.reference.iso ? " (" + absolute(prepared.reference.iso) + ")" : "") + ". " +
        (notes.length ? notes.join("; ") + ". " : "") + "Hover or focus a point for its values.") + "</figcaption>" +
      '<details class="ctas-lc-table"><summary>Show the plotted points as a table (' + prepared.points.length.toLocaleString() + ")</summary>" +
      '<div class="ctas-evidence-table-wrap ctas-evidence-table-wrap--tall" role="region" aria-label="Plotted light-curve points" tabindex="0"><table class="ctas-evidence-table">' +
      "<caption>Every plotted point, in time order; days are relative to day 0 above.</caption><thead><tr><th scope=\"col\">Day</th><th scope=\"col\">Time (UTC)</th><th scope=\"col\">Band</th>" +
      '<th scope="col">Type</th><th scope="col">Magnitude</th><th scope="col">Provider</th></tr></thead><tbody>' + tableRows + "</tbody></table></div></details></figure>";
  }
  function updateLightcurvePlot(control) {
    var key = control.getAttribute("data-lc-log"), plot = lcPlots[key], holder = plot && document.querySelector('[data-lc-svg="' + key + '"]');
    if (!holder) return;
    plot.logAxis = control.checked;
    if (plot.onLogChange) plot.onLogChange(plot.logAxis);
    holder.innerHTML = lightcurveSvg(plot);
  }
  // Rough numbers from the retained points (ctas/lightcurve-summary.js), labelled as such.
  function renderLightcurveEstimates(candidate, rows) {
    var lib = window.CTASLightcurve;
    if (!lib) return "";
    var summary = lib.summarise(rows, {discovery: candidate.discovery_time}), id = "ctas-lc-estimates-" + text(candidate.event_id).slice(0, 8);
    var dayName = summary.reference.basis === "discovery" ? "discovery" : summary.reference.basis;
    var head = '<section class="ctas-lc-estimates" aria-labelledby="' + id + '"><h5 id="' + id + '">Simple estimates <small>rough numbers from the retained points, not model fits</small></h5>';
    if (!summary.counts.detections) {
      return head + "<p>No retained detections" + (summary.counts.limits ? " (" + summary.counts.limits.toLocaleString() + " upper limits only)" : "") + ", so there is nothing to estimate.</p></section>";
    }
    var peaks = '<div class="ctas-evidence-table-wrap" role="region" aria-label="Brightest detection per band" tabindex="0"><table class="ctas-evidence-table ctas-lc-peaks">' +
      "<caption>Peak = brightest retained detection in each band that another detection within " + lib.SUPPORT_DAYS + " days and " + lib.SUPPORT_MAG +
      " mag backs up (“single point” where none does); day counted from " + esc(dayName) + ".</caption><thead><tr><th scope=\"col\">Band</th><th scope=\"col\">Peak mag</th><th scope=\"col\">Date (UTC)</th>" +
      '<th scope="col">Day</th><th scope="col">Detections</th></tr></thead><tbody>' +
      summary.bands.filter(function (band) { return band.peak; }).map(function (band) {
        return '<tr><th scope="row"><span class="ctas-lc-swatch" style="background:' + bandColour(band.band) + '" aria-hidden="true"></span>' + esc(band.band) + "</th><td>" +
          esc(num(band.peak.magnitude, 2) + (band.peak.error !== null ? " ± " + num(band.peak.error, 2) : "") + (band.peak.confirmed ? "" : " (single point)")) + "</td><td>" + esc(band.peak.iso.slice(0, 16).replace("T", " ")) + "</td><td>" +
          esc(dayText(band.peak.days)) + "</td><td>" + band.detections.toLocaleString() + "</td></tr>";
      }).join("") + "</tbody></table></div>";
    var skipped = summary.bands.filter(function (band) { return band.unconfirmedBrighter; }).map(function (band) {
      return "a brighter lone " + band.band + " point on day " + dayText(band.unconfirmedBrighter.days) + " (" + num(band.unconfirmedBrighter.magnitude, 2) + " mag)";
    });
    if (skipped.length) peaks += "<p><small>Not used as a peak, because no other detection backs it up: " + esc(skipped.join("; ")) + ". It is still plotted.</small></p>";
    var rise = summary.rise, riseText;
    if (rise.detections < 2) riseText = "Not measurable: only one detection in " + rise.band + ".";
    else if (rise.peakIsFirst) riseText = "Not observed: the brightest " + rise.band + " detection came within a night of the first (day " + dayText(rise.first.days) + "), so the object was found at or after its peak.";
    else riseText = (rise.peakIsLast ? "At least " : "About ") + num(rise.days, 1) + " days in " + rise.band + ", from the first detection (day " + dayText(rise.first.days) +
      ") to the brightest (day " + dayText(rise.peak.days) + ")" + (rise.peakIsLast ? "; still brightening at the last retained detection" : "") + ".";
    if (rise.lastLimitBefore) {
      var gapDays = rise.lastLimitBefore.daysBeforeFirst;
      riseText += " The last " + rise.band + " upper limit before that detection was " + (gapDays < 1 ? Math.max(1, Math.round(gapDays * 24)) + " hour" + (Math.round(gapDays * 24) > 1 ? "s" : "") : num(gapDays, 1) + " days") +
        " earlier (fainter than " + num(rise.lastLimitBefore.magnitude, 2) + ").";
    }
    var declineText = summary.decline.length ? summary.decline.map(function (item) {
      return item.band + ": " + (item.rate >= 0 ? "fading " : "brightening ") + num(Math.abs(item.rate), 3) + (item.rateError !== null ? " ± " + num(item.rateError, 3) : "") +
        " mag/day over " + num(item.spanDays, 1) + " days (" + item.points + " detections)";
    }).join("; ") + "." : "Not enough points: this needs at least three detections spanning a day or more within " + lib.DECLINE_WINDOW_DAYS + " days after a band’s peak.";
    var colour = summary.colour;
    var colourText = colour ? (colour.value >= 0 ? "+" : "−") + num(Math.abs(colour.value), 2) + (colour.error !== null ? " ± " + num(colour.error, 2) : "") + " mag, from g and r " +
      num(colour.separationDays * 24, 1) + " hours apart, " + num(Math.abs(colour.offsetDays), 1) + " days " + (colour.offsetDays >= 0 ? "after" : "before") + " the " + colour.referenceBand + "-band peak."
      : "No g and r detections within " + lib.COLOUR_PAIR_DAYS + " day of each other within ±" + lib.COLOUR_NEAR_PEAK_DAYS + " days of the peak.";
    var episode = summary.episode;
    var episodeText = episode && episode.leftOut ? " These use the " + episode.detections.toLocaleString() + " detections from day " + dayText(episode.fromDays) + " to day " + dayText(episode.toDays) +
      " around " + (summary.reference.basis === "discovery" ? "discovery" : "the best-sampled stretch") + "; " + episode.leftOut.toLocaleString() + " detection" + (episode.leftOut === 1 ? "" : "s") +
      " more than " + lib.EPISODE_GAP_DAYS + " days away (for example earlier activity at this position) " + (episode.leftOut === 1 ? "is" : "are") + " plotted but left out." : "";
    return head + "<p>Day 0 is the " + (summary.reference.basis === "discovery" ? "reported discovery time" : esc(summary.reference.basis)) + " (" + esc(absolute(summary.reference.iso)) + "). " +
      "Magnitudes are as the sources report them, band by band" + (summary.counts.duplicates ? "; the same alert received through two brokers counts once" : "") + "." + esc(episodeText) + "</p>" + peaks +
      '<dl class="ctas-lc-estimates__facts"><div><dt>Observed rise</dt><dd>' + esc(riseText) + "</dd></div>" +
      "<div><dt>Early decline <small>straight line, first " + lib.DECLINE_WINDOW_DAYS + " days after peak</small></dt><dd>" + esc(declineText) + "</dd></div>" +
      "<div><dt>g − r near peak</dt><dd>" + esc(colourText) + "</dd></div></dl>" +
      "<p><small>Gaps in coverage, limits and the brightest point being a noisy outlier all bias these numbers; treat them as a first look, not measurements.</small></p></section>";
  }

  // Shared with ctas/live-sources.js so live provider data is drawn exactly like retained data.
  window.CTASRender = {photometrySvg: function (rows, options) { return photometrySvg(rows, options); }, spectrumSvg: function (row, points, index) { return spectrumSvg(row, points, index); },
    liveSpectrum: function (row, parsed, candidate, index, fetchedAt) { return liveSpectrumFigure(row, parsed, candidate, spectrumKey(candidate, index, "live"), fetchedAt); }};

  function renderPhotometry(candidate) {
    var rows = (candidate.follow_up || {}).observations || [];
    if (!rows.length) return "";
    var bands = {}, selected = state.photBand[candidate.event_id] || "*";
    rows.forEach(function (row) { if (row.band) bands[row.band] = true; });
    var filtered = selected === "*" ? rows : rows.filter(function (row) { return text(row.band) === selected; });
    return '<details class="ctas-evidence-panel" data-phot-panel data-dossier-view="photometry"><summary>Photometry <small>' + rows.length.toLocaleString() +
      ' retained rows</small></summary><div class="ctas-evidence-panel__body"><div class="ctas-evidence-tools"><label>Band <select data-phot-band>' +
      '<option value="*">All bands</option>' + Object.keys(bands).sort().map(function (band) {
        return '<option value="' + esc(band) + '"' + (selected === band ? " selected" : "") + ">" + esc(band) + "</option>";
      }).join("") + '</select></label><button type="button" data-download-evidence="observations" data-format="csv">Download CSV</button>' +
      '<button type="button" data-download-evidence="observations" data-format="json">Download JSON</button></div>' +
      photometrySvg(filtered, {discovery: candidate.discovery_time, key: text(candidate.event_id).slice(0, 8), name: candidate.name,
        logAxis: state.lcLog[candidate.event_id], onLogChange: function (on) { state.lcLog[candidate.event_id] = on; }}) +
      renderLightcurveEstimates(candidate, rows) + (window.CTASScreens ? window.CTASScreens.colourScreen(candidate) : "") +
      (window.CTASLightcurveScience ? window.CTASLightcurveScience.panel(candidate) : "") + renderReferences(rows) +
      '<div class="ctas-evidence-table-wrap ctas-evidence-table-wrap--tall" role="region" aria-label="Complete source-native photometry table" tabindex="0"><table class="ctas-evidence-table"><caption>All ' + filtered.length.toLocaleString() +
      " matching rows are inspectable here" + (selected === "*" ? "." : "; the candidate retains " + rows.length.toLocaleString() + " rows across all bands.") +
      '</caption><thead><tr><th scope="col">Observed</th><th scope="col">Band</th><th scope="col">Detection / limit</th><th scope="col">Source-native value</th><th scope="col">System · method</th><th scope="col">Facility</th><th scope="col">Assertion / source</th></tr></thead><tbody>' +
      filtered.map(function (row) {
        var measure = finiteNumber(row.magnitude) ? num(row.magnitude, 3) + (finiteNumber(row.magnitude_error) ? " ± " + num(row.magnitude_error, 3) : "") :
          finiteNumber(row.flux) ? num(row.flux, 6) + (finiteNumber(row.flux_error) ? " ± " + num(row.flux_error, 6) : "") + " " + esc(row.flux_unit || "") :
          finiteNumber(row.limiting_magnitude) ? "magnitude &gt; " + esc(num(row.limiting_magnitude, 3)) :
          finiteNumber(row.limiting_flux) ? "flux ≤ " + esc(num(row.limiting_flux, 6)) + " " + esc(row.flux_unit || "") : "not reported";
        var semantics = row.detection ? "Detection" : finiteNumber(row.limiting_flux) ? "Nondetection · flux upper limit" : finiteNumber(row.limiting_magnitude) ? "Nondetection · magnitude lower bound" : "Nondetection reported";
        if (row.superseded) semantics += " · superseded by revision " + text(row.superseded_by_revision || "not identified");
        return "<tr><td>" + esc(absolute(row.observed_at)) + "</td><td>" + esc(row.band || row.original_band || "—") + "</td><td><strong>" + esc(semantics) +
          "</strong></td><td>" + measure + "</td><td>" + esc([row.magnitude_system, row.photometry_method || row.pipeline,
            row.difference_photometry ? "difference photometry" : "direct/unspecified"].filter(Boolean).join(" · ") || "—") + "</td><td>" +
          esc(row.telescope || row.observatory || row.instrument || "—") + "</td><td><code>" + esc(shortHash(row.assertion_id || row.provider_observation_id || "not retained")) +
          (row.assertion_id || row.provider_observation_id ? "…" : "") + "</code>" + renderReferences([row]) + "</td></tr>";
      }).join("") + "</tbody></table></div></div></details>";
  }

  function spectrumPreviewPoints(row) {
    var raw = parsedValue(row && row.preview_points, []);
    if (!Array.isArray(raw)) return [];
    return raw.map(function (point, index) {
      var wavelength, flux;
      if (Array.isArray(point)) { wavelength = point[0]; flux = point[1]; }
      else if (point && typeof point === "object") {
        wavelength = point.wavelength;
        if (wavelength === undefined) wavelength = point.wavelength_value;
        if (wavelength === undefined) wavelength = point.wavelength_angstrom;
        if (wavelength === undefined) wavelength = point.lambda;
        flux = point.flux;
        if (flux === undefined) flux = point.flux_value;
        if (flux === undefined) flux = point.flux_density;
      }
      return {index: index + 1, wavelength: Number(wavelength), flux: Number(flux)};
    }).filter(function (point) { return isFinite(point.wavelength) && isFinite(point.flux); });
  }
  function spectrumNumber(value) {
    var number = Number(value), absoluteValue = Math.abs(number);
    if (!isFinite(number)) return "";
    return absoluteValue && (absoluteValue < 0.001 || absoluteValue >= 100000) ? number.toExponential(6) : Number(number.toPrecision(8)).toString();
  }
  function spectrumSvg(row, points, index) {
    if (!points.length) return '<p class="ctas-link-empty">No rights-cleared numerical preview points are retained for this spectrum.</p>';
    var cap = 900, plotted = points.length <= cap ? points : Array.from({length: cap}, function (_, pointIndex) {
      return points[Math.floor(pointIndex * (points.length - 1) / (cap - 1))];
    });
    var minX = points[0].wavelength, maxX = points[0].wavelength, minY = points[0].flux, maxY = points[0].flux;
    points.forEach(function (point) {
      minX = Math.min(minX, point.wavelength); maxX = Math.max(maxX, point.wavelength);
      minY = Math.min(minY, point.flux); maxY = Math.max(maxY, point.flux);
    });
    if (minX === maxX) { minX -= 0.5; maxX += 0.5; }
    if (minY === maxY) { minY -= Math.abs(minY || 1) * 0.05; maxY += Math.abs(maxY || 1) * 0.05; }
    var yPadding = (maxY - minY) * 0.04; minY -= yPadding; maxY += yPadding;
    var width = 820, height = 310, left = 76, right = 22, top = 24, bottom = 52;
    function x(point) { return left + (point.wavelength - minX) / (maxX - minX) * (width - left - right); }
    function y(point) { return top + (maxY - point.flux) / (maxY - minY) * (height - top - bottom); }
    var path = plotted.map(function (point, pointIndex) {
      return (pointIndex ? "L" : "M") + num(x(point), 2) + " " + num(y(point), 2);
    }).join(" ");
    var titleId = "ctas-spectrum-title-" + index, descriptionId = "ctas-spectrum-description-" + index;
    var wavelengthUnit = row.wavelength_unit || "source-native wavelength units", fluxUnit = row.flux_unit || "source-native flux units";
    return '<figure class="ctas-spectrum-preview"><svg viewBox="0 0 ' + width + " " + height + '" role="img" aria-labelledby="' +
      titleId + " " + descriptionId + '"><title id="' + titleId + '">Spectrum preview for ' +
      esc(row.file_name || row.provider_spectrum_id || "retained spectrum") + '</title><desc id="' + descriptionId + '">' +
      esc(points.length.toLocaleString() + " retained wavelength and flux pairs, spanning " + spectrumNumber(minX) + " to " + spectrumNumber(maxX) + " " + wavelengthUnit + ". The complete numerical table follows the plot.") +
      '</desc><rect x="' + left + '" y="' + top + '" width="' + (width - left - right) + '" height="' + (height - top - bottom) + '" class="ctas-plot-bg"/>' +
      '<line x1="' + left + '" y1="' + top + '" x2="' + left + '" y2="' + (height - bottom) + '" class="ctas-axis"/>' +
      '<line x1="' + left + '" y1="' + (height - bottom) + '" x2="' + (width - right) + '" y2="' + (height - bottom) + '" class="ctas-axis"/>' +
      '<path d="' + path + '" class="ctas-spectrum-line"/><text x="12" y="' + (height / 2) + '" transform="rotate(-90 12 ' + (height / 2) + ')" class="ctas-axis-label">Flux (' + esc(fluxUnit) + ')</text>' +
      '<text x="' + (width / 2) + '" y="' + (height - 12) + '" text-anchor="middle" class="ctas-axis-label">Wavelength (' + esc(wavelengthUnit) + ')</text>' +
      '<text x="' + left + '" y="' + (height - 31) + '" class="ctas-axis-label">' + esc(spectrumNumber(minX)) + '</text><text x="' + (width - right) + '" y="' + (height - 31) + '" text-anchor="end" class="ctas-axis-label">' + esc(spectrumNumber(maxX)) + '</text>' +
      '<text x="' + (left - 8) + '" y="' + (top + 4) + '" text-anchor="end" class="ctas-axis-label">' + esc(spectrumNumber(maxY)) + '</text><text x="' + (left - 8) + '" y="' + (height - bottom) + '" text-anchor="end" class="ctas-axis-label">' + esc(spectrumNumber(minY)) + '</text></svg>' +
      '<figcaption>' + esc(plotted.length.toLocaleString()) + " of " + esc(points.length.toLocaleString()) +
      ' retained points drawn for browser performance; every point is available in the table and downloads below.</figcaption></figure>';
  }
  function renderSpectrumPreview(row, index) {
    var points = spectrumPreviewPoints(row);
    if (!points.length) return '<p class="ctas-link-empty">Metadata-only record: no rights-cleared numerical preview points are retained.</p>';
    return spectrumSvg(row, points, index) + '<div class="ctas-evidence-tools"><button type="button" data-download-spectrum="' + index +
      '" data-format="csv">Download preview CSV</button><button type="button" data-download-spectrum="' + index +
      '" data-format="json">Download preview JSON</button></div><details class="ctas-spectrum-points"><summary>Inspect all ' +
      points.length.toLocaleString() + ' numerical preview points</summary><div class="ctas-evidence-table-wrap ctas-evidence-table-wrap--tall" role="region" aria-label="Complete retained spectrum preview point table" tabindex="0"><table class="ctas-evidence-table ctas-spectrum-table"><caption>All rights-cleared numerical points retained in this public preview.</caption>' +
      '<thead><tr><th scope="col">Point</th><th scope="col">Wavelength (' + esc(row.wavelength_unit || "source-native units") +
      ')</th><th scope="col">Flux (' + esc(row.flux_unit || "source-native units") + ')</th></tr></thead><tbody>' + points.map(function (point) {
        return '<tr><th scope="row">' + point.index.toLocaleString() + '</th><td>' + esc(spectrumNumber(point.wavelength)) +
          '</td><td>' + esc(spectrumNumber(point.flux)) + '</td></tr>';
      }).join("") + '</tbody></table></div></details>';
  }
  // ---------------------------------------------------------------- live spectrum plots
  // A public TNS or WISeREP spectrum file is fetched through the live-data relay only when
  // the reader presses "Plot spectrum" (ctas/live-sources.js), read by ctas/spectrum-ascii.js
  // or ctas/spectrum-fits.js and kept in memory for the open page only; nothing is stored
  // or added to the snapshot.
  var spectrumPlots = {};
  function candidateRedshift(candidate) {
    var values = [candidate && candidate.redshift, candidate && candidate.host_redshift];
    for (var i = 0; i < values.length; i += 1) {
      if (finiteNumber(values[i]) && Number(values[i]) >= 0 && Number(values[i]) < 10) return Number(values[i]);
    }
    return null;
  }
  function spectrumKey(candidate, index, prefix) {
    return "sp-" + (prefix ? prefix + "-" : "") + text(candidate && candidate.event_id).replace(/[^a-z0-9]/gi, "").slice(0, 8) + "-" + text(index).replace(/[^a-z0-9]/gi, "");
  }
  // Phone-width plots use a narrower drawing so their labels stay readable when scaled.
  function narrowPlot() { return Boolean(window.matchMedia && window.matchMedia("(max-width: 640px)").matches); }
  function wavelengthText(value) { return String(Math.round(Number(value))); }
  function fluxText(value) { return Number(Number(value).toPrecision(3)).toString(); }
  function spectrumLiveSvg(plot) {
    var lib = window.CTASSpectrum, z = plot.z, frame = plot.frame === "rest" && z > 0 ? "rest" : "observed";
    if (!plot.normal) plot.normal = lib.normalise(plot.parsed.points);
    var points = lib.toFrame(plot.normal.points, z, frame), drawn = lib.decimate(points, 1600);
    var minX = points[0].wavelength, maxX = points[points.length - 1].wavelength;
    if (maxX === minX) { minX -= 1; maxX += 1; }
    var yRange = lib.robustRange(points.map(function (point) { return point.flux; })), minY = yRange[0], maxY = yRange[1];
    var narrow = narrowPlot(), width = narrow ? 360 : 820, height = narrow ? 300 : 350, left = narrow ? 50 : 58, right = 14, top = 62, bottom = 52;
    var charWidth = narrow ? 7.8 : 6.6, rowHeight = narrow ? 15 : 14;
    function x(value) { return left + (value - minX) / (maxX - minX) * (width - left - right); }
    function y(value) { return top + (maxY - value) / (maxY - minY) * (height - top - bottom); }
    var clipId = "ctas-" + plot.key + "-clip", titleId = "ctas-" + plot.key + "-title", descId = "ctas-" + plot.key + "-desc";
    var line = drawn.map(function (point, index) { return (index ? "L" : "M") + num(x(point.wavelength), 1) + " " + num(y(point.flux), 1); }).join(" ");
    var band = "";
    if (plot.parsed.hasError) {
      var withError = drawn.filter(function (point) { return point.error !== null; });
      if (withError.length > 1) {
        band = '<path class="ctas-spectrum-error" d="' + withError.map(function (point, index) {
          return (index ? "L" : "M") + num(x(point.wavelength), 1) + " " + num(y(point.flux + point.error), 1);
        }).join(" ") + " " + withError.slice().reverse().map(function (point) {
          return "L" + num(x(point.wavelength), 1) + " " + num(y(point.flux - point.error), 1);
        }).join(" ") + ' Z"/>';
      }
    }
    var grid = lib.ticks(minY, maxY, 4).map(function (value) {
      return '<line x1="' + left + '" x2="' + (width - right) + '" y1="' + num(y(value), 1) + '" y2="' + num(y(value), 1) + '" class="ctas-plot-grid"/>' +
        '<text x="' + (left - 8) + '" y="' + num(y(value) + 4, 1) + '" text-anchor="end" class="ctas-axis-label">' + esc(fluxText(value)) + "</text>";
    }).join("");
    var xTicks = lib.ticks(minX, maxX, narrow ? 3 : 6).map(function (value) {
      return '<line x1="' + num(x(value), 1) + '" x2="' + num(x(value), 1) + '" y1="' + (height - bottom) + '" y2="' + (height - bottom + 5) + '" class="ctas-axis"/>' +
        '<text x="' + num(x(value), 1) + '" y="' + (height - bottom + 18) + '" text-anchor="middle" class="ctas-axis-label">' + esc(wavelengthText(value)) + "</text>";
    }).join("");
    var markers = plot.lines ? lib.lineMarkers(minX, maxX, z || 0, frame) : [];
    var rows = lib.labelRows(markers, x, 8, charWidth, width - right);
    // Labels that would need a fourth row are left off (the marker keeps its tooltip).
    var markerSvg = markers.map(function (marker, index) {
      var row = rows[index].row, labelX = rows[index].x;
      return '<g class="ctas-spectrum-marker"><title>' + esc(marker.label + " " + marker.rest.join(", ") + " Å rest" + (frame === "observed" && z > 0 ? " (shown at z = " + z + ")" : "")) + "</title>" +
        marker.positions.map(function (position) {
          return '<line x1="' + num(x(position), 1) + '" x2="' + num(x(position), 1) + '" y1="' + (top - 4) + '" y2="' + (height - bottom) + '"/>';
        }).join("") + (row > 2 ? "" : '<text x="' + num(labelX, 1) + '" y="' + (16 + row * rowHeight) + '">' + esc(marker.label) + "</text>") + "</g>";
    }).join("");
    var axisName = frame === "rest" ? "Rest-frame wavelength (Å, z = " + z + ")" : "Observed wavelength (Å)";
    var description = points.length.toLocaleString() + " points of normalised flux (median 1) against " + axisName.toLowerCase() +
      " from " + wavelengthText(minX) + " to " + wavelengthText(maxX) + " Å" +
      (markers.length ? "; dashed markers for " + markers.map(function (marker) { return marker.label; }).join(", ") : "") +
      ". The binned values are in the table after the plot.";
    return '<svg viewBox="0 0 ' + width + " " + height + '"' + (narrow ? ' class="is-narrow"' : "") + ' role="img" aria-labelledby="' + titleId + " " + descId + '">' +
      '<title id="' + titleId + '">Spectrum ' + esc(plot.fileName) + " of " + esc(plot.name) + "</title><desc id=\"" + descId + '">' + esc(description) + "</desc>" +
      '<defs><clipPath id="' + clipId + '"><rect x="' + left + '" y="' + (top - 4) + '" width="' + (width - left - right) + '" height="' + (height - top - bottom + 4) + '"/></clipPath></defs>' +
      '<rect x="' + left + '" y="' + (top - 4) + '" width="' + (width - left - right) + '" height="' + (height - top - bottom + 4) + '" class="ctas-plot-bg"/>' + grid +
      '<g clip-path="url(#' + clipId + ')">' + band + '<path d="' + line + '" class="ctas-spectrum-line"/></g>' + markerSvg +
      '<line x1="' + left + '" y1="' + (top - 4) + '" x2="' + left + '" y2="' + (height - bottom) + '" class="ctas-axis"/>' +
      '<line x1="' + left + '" y1="' + (height - bottom) + '" x2="' + (width - right) + '" y2="' + (height - bottom) + '" class="ctas-axis"/>' + xTicks +
      '<text x="' + ((left + width - right) / 2) + '" y="' + (height - 10) + '" text-anchor="middle" class="ctas-axis-label">' + esc(axisName) + "</text>" +
      '<text x="14" y="' + ((top + height - bottom) / 2) + '" transform="rotate(-90 14 ' + ((top + height - bottom) / 2) + ')" text-anchor="middle" class="ctas-axis-label">Normalised flux</text></svg>';
  }
  // Where a spectrum record's file lives and how it is reached: a public TNS upload is
  // fetched by its address; a WISeREP record names the object's public listing, from
  // which the file's address is read first (ctas/spectrum-ascii.js wiserepFile). Only
  // public files are fetched; nothing asks for or stores WISeREP credentials.
  function spectrumSource(row) {
    var lib = window.CTASSpectrum;
    if (!lib || !row) return null;
    var file = lib.tnsFile(row.public_download_url);
    if (file) return {provider: "TNS", url: file.url, fileName: file.fileName, format: file.format, recordUrl: "", listingUrl: ""};
    var record = lib.wiserepRecord(row);
    if (record) {
      return {provider: "WISeREP", url: "", fileName: record.fileName || ("WISeREP spectrum " + record.spectrumId), format: record.format,
        recordUrl: record.recordUrl || record.listingUrl, listingUrl: record.listingUrl, record: record};
    }
    return null;
  }
  function sourceLinks(source) {
    if (source.provider === "WISeREP") {
      return (source.url ? '<a href="' + esc(source.url) + '" target="_blank" rel="noopener">Download the file from WISeREP<span class="sr-only"> (opens in a new tab)</span></a> ' : "") +
        '<a href="' + esc(source.recordUrl) + '" target="_blank" rel="noopener">Open the record at WISeREP<span class="sr-only"> (opens in a new tab)</span></a>';
    }
    return '<a href="' + esc(source.url) + '" target="_blank" rel="noopener">Open the original file at TNS<span class="sr-only"> (opens in a new tab)</span></a>';
  }
  function fitsFacts(parsed) {
    var header = parsed.header || {}, medium = parsed.medium;
    var exptime = typeof header.exptime === "number" ? num(header.exptime, 1) + " s" : header.exptime;
    return '<dl class="ctas-detail__facts ctas-spectrum-fits">' + fact("OBJECT", header.object) + fact("DATE-OBS", header.dateObs) +
      fact("TELESCOP", header.telescope) + fact("INSTRUME", header.instrument) + fact("EXPTIME", exptime) + fact("BUNIT", header.bunit) +
      fact("Wavelengths", (medium === "air" ? "Air" : medium === "vacuum" ? "Vacuum" : "Air or vacuum not stated") + " (as labelled; not converted)") + "</dl>";
  }
  function fitsLayoutText(parsed) {
    var hdu = parsed.hdu || {}, where = hdu.index ? "extension " + hdu.index + (hdu.name ? " (" + hdu.name + ")" : "") : "the primary HDU";
    var layout = parsed.layout === "image-1d" ? "a 1-D image with linear wavelength keywords" : parsed.layout === "bintable-rows" ? "a binary table with one row per pixel"
      : parsed.layout === "bintable-vector" ? "a binary table of vector columns" : "a " + String(parsed.layout).replace("image-", "") + " image array";
    return "FITS file read from " + where + ": " + layout + (parsed.columnNames ? " (columns " + parsed.columnNames.join(", ") + ")" : "") +
      (parsed.notes && parsed.notes.length ? "; " + parsed.notes.join("; ") : "") + ".";
  }
  function liveSpectrumFigure(row, parsed, candidate, key, fetchedAt, source) {
    var lib = window.CTASSpectrum;
    source = source || spectrumSource(row) || {provider: "TNS", url: row.public_download_url, fileName: row.file_name || "spectrum file", format: "ascii"};
    var file = {url: source.url || source.recordUrl, fileName: source.fileName};
    var z = candidateRedshift(candidate), isFits = parsed.format === "fits";
    var plot = spectrumPlots[key] = {key: key, row: row, parsed: parsed, z: z, frame: "observed", lines: true,
      name: candidate && candidate.name || "this candidate", fileName: file.fileName};
    var frameControls = z > 0 ? '<fieldset class="ctas-spectrum-frame"><legend>Wavelength axis</legend>' +
      '<label><input type="radio" name="' + key + '-frame" value="observed" data-spectrum-frame="' + key + '" checked> Observed</label>' +
      '<label><input type="radio" name="' + key + '-frame" value="rest" data-spectrum-frame="' + key + '"> Rest frame (z = ' + esc(z) + ")</label></fieldset>" : "";
    var unitText = parsed.unit === "Å" ? (parsed.unitBasis === "header" ? "in Å, as the file header says" : "in Å (judged from the values)")
      : "converted to Å from " + parsed.unit + (parsed.unitBasis === "header" ? " (as the file header says)" : " (judged from the values)");
    var markerText = z > 0 ? "Markers show common lines at their rest wavelengths, moved to the reported redshift z = " + z + " on the observed axis"
      : z === 0 ? "Markers show common lines at their rest wavelengths (reported redshift 0)"
      : "No redshift is reported, so markers sit at rest wavelengths on the observed axis";
    var binned = lib.bin(plot.normal ? plot.normal.points : (plot.normal = lib.normalise(parsed.points)).points, 150);
    var readText = isFits ? parsed.points.length.toLocaleString() + " pixels read" + (parsed.skipped ? " (" + parsed.skipped + " blank or non-finite pixels ignored)" : "") + ". " + fitsLayoutText(parsed)
      : parsed.points.length.toLocaleString() + " rows read" + (parsed.skipped ? " (" + parsed.skipped + " non-numeric or non-finite rows ignored)" : "");
    var fluxNote = isFits && parsed.header && parsed.header.bunit ? "flux divided by its median (the file’s BUNIT is " + parsed.header.bunit + ")" : "flux divided by its median, because the file’s flux units are not assumed";
    return '<figure class="ctas-spectrum-live__figure" data-spectrum-figure="' + key + '"><div class="ctas-spectrum-controls">' + frameControls +
      '<label class="ctas-spectrum-lines"><input type="checkbox" data-spectrum-lines="' + key + '" checked> Mark common lines</label></div>' +
      '<div class="ctas-spectrum-live__svg" data-spectrum-svg="' + key + '">' + spectrumLiveSvg(plot) + "</div>" + (isFits ? fitsFacts(parsed) : "") +
      "<figcaption>Fetched from " + esc(source.provider) + " through the site’s live-data relay at " + esc(absolute(fetchedAt)) + "; nothing is stored and this plot is <strong>not part of the verified snapshot</strong>. " +
      esc(readText + "; wavelengths " + unitText + "; " + fluxNote + (parsed.hasError ? "; the shaded band is the file’s error " + (isFits ? "data" : "column") : "") + ". " +
        markerText + ". Supernova absorption minima usually sit blueward of these markers because the ejecta move toward us.") +
      " " + sourceLinks(source) + "</figcaption>" +
      '<details class="ctas-spectrum-points"><summary>Show the plotted spectrum as a table (' + binned.length.toLocaleString() + " binned values)</summary>" +
      '<div class="ctas-evidence-table-wrap ctas-evidence-table-wrap--tall" role="region" aria-label="Binned values of the plotted spectrum" tabindex="0"><table class="ctas-evidence-table ctas-spectrum-table">' +
      "<caption>Mean normalised flux in " + binned.length.toLocaleString() + " consecutive wavelength bins of the fetched file.</caption><thead><tr><th scope=\"col\">Observed wavelength (Å)</th>" +
      (z > 0 ? '<th scope="col">Rest-frame wavelength (Å)</th>' : "") + '<th scope="col">Normalised flux</th></tr></thead><tbody>' +
      binned.map(function (point) {
        return "<tr><td>" + esc(num(point.wavelength, 1)) + "</td>" + (z > 0 ? "<td>" + esc(num(point.wavelength / (1 + z), 1)) + "</td>" : "") +
          "<td>" + esc(fluxText(point.flux)) + "</td></tr>";
      }).join("") + "</tbody></table></div></details></figure>";
  }
  function renderSpectrumLive(candidate, row, index) {
    var source = spectrumSource(row);
    if (!source) return "";
    var link = sourceLinks(source);
    if (source.format === "archive" || source.format === "document") {
      return '<div class="ctas-spectrum-live"><p>This ' + esc(source.provider) + " file is a " + (source.format === "archive" ? "compressed archive" : "document or image") +
        ", not a spectrum table or FITS spectrum, so it is not plotted here. " + link + "</p></div>";
    }
    var kind = source.format === "fits" ? "FITS file" : "text file";
    var note = source.provider === "WISeREP"
      ? "WISeREP’s public listing for this object, then the public " + kind + " it names, are fetched through the site’s live-data relay only when you ask; nothing is stored. Spectra that WISeREP keeps proprietary cannot be fetched and are reported as such."
      : "The public TNS " + kind + " is fetched through the site’s live-data relay only when you ask; nothing is stored.";
    return '<div class="ctas-spectrum-live" data-spectrum-live="' + spectrumKey(candidate, index) + '" data-spectrum-provider="' + esc(source.provider) + '"><div class="ctas-evidence-tools">' +
      '<button type="button" data-plot-spectrum="' + index + '">Plot spectrum</button>' + link + "</div>" +
      '<p class="ctas-spectrum-live__status" data-spectrum-status role="status" aria-live="polite">' + esc(note) + "</p>" +
      '<div data-spectrum-plot></div></div>';
  }
  function plotSpectrum(button, candidate) {
    var lib = window.CTASSpectrum, live = window.CTASLive, box = button.closest("[data-spectrum-live]");
    var index = Number(button.getAttribute("data-plot-spectrum"));
    var row = ((candidate.follow_up || {}).spectra || [])[index], source = row && spectrumSource(row);
    if (!box || !source) return;
    var status = box.querySelector("[data-spectrum-status]"), target = box.querySelector("[data-spectrum-plot]");
    function say(message, problem) { status.textContent = message; status.classList.toggle("is-problem", Boolean(problem)); box.classList.toggle("is-proprietary", problem === "proprietary"); }
    if (!live || !live.fetchSpectrumFile) { say(lib.failureMessage({kind: "no-relay", provider: source.provider}), true); return; }
    button.disabled = true;
    var fetched;
    if (source.provider === "WISeREP") {
      say("Asking WISeREP’s public listing where " + source.fileName + " is…");
      fetched = live.fetchViaRelay(source.listingUrl).then(function (listing) {
        var found = lib.wiserepFile(listing.text, source.record);
        if (!found.ok) throw found;
        source.url = found.url; source.fileName = found.fileName || source.fileName; source.format = found.format;
        say("Fetching " + source.fileName + " from WISeREP through the relay…");
        return live.fetchSpectrumFile(found.url);
      });
    } else {
      say("Fetching " + source.fileName + " from TNS through the relay…");
      fetched = live.fetchSpectrumFile(source.url);
    }
    fetched.then(function (parsed) {
      if (state.activeDetail !== candidate || !document.body.contains(box)) return;
      target.innerHTML = liveSpectrumFigure(row, parsed, candidate, box.getAttribute("data-spectrum-live"), new Date().toISOString(), source);
      say("Plotted " + parsed.points.length.toLocaleString() + " points from " + source.fileName + (parsed.format === "fits" ? " (FITS)." : "."));
      button.textContent = "Fetch again";
    }).catch(function (problem) {
      var known = problem && (problem.kind || problem.reason);
      if (known) problem.provider = source.provider;
      // a web page or a refusal from WISeREP instead of a file means the spectrum is proprietary there
      var proprietary = source.provider === "WISeREP" && known && (problem.reason === "proprietary" || problem.reason === "html" ||
        (problem.kind === "http" && (problem.status === 401 || problem.status === 403)));
      say(known ? lib.failureMessage(problem)
        : "The spectrum could not be plotted (" + text(problem && problem.message || problem) + "). " + (source.provider === "WISeREP" ? "Open the record at WISeREP." : "Open the original file at TNS."),
        proprietary ? "proprietary" : true);
    }).then(function () { button.disabled = false; });
  }
  function updateSpectrumPlot(control) {
    var key = control.getAttribute("data-spectrum-frame") || control.getAttribute("data-spectrum-lines"), plot = spectrumPlots[key];
    var holder = plot && document.querySelector('[data-spectrum-svg="' + key + '"]');
    if (!holder) return;
    if (control.hasAttribute("data-spectrum-frame")) plot.frame = control.value;
    else plot.lines = control.checked;
    holder.innerHTML = spectrumLiveSvg(plot);
  }

  function renderSpectra(candidate) {
    var rows = (candidate.follow_up || {}).spectra || [];
    if (!rows.length) return "";
    return '<details class="ctas-evidence-panel" data-dossier-view="spectra"><summary>Spectra <small>' + rows.length +
      " public record" + (rows.length === 1 ? "" : "s") +
      '</small></summary><div class="ctas-evidence-panel__body"><p>Numerical previews appear only when rights-cleared wavelength and flux pairs are retained. Metadata-only records remain explicit, and provider record links are distinct from downloadable artifacts. A record with a public TNS file (text or FITS), or a public WISeREP file, can also be plotted on request with “Plot spectrum”, which fetches the file live through the site’s relay; spectra that WISeREP keeps proprietary are reported as such and never fetched.</p>' +
      '<div class="ctas-evidence-tools"><button type="button" data-download-evidence="spectra" data-format="json">Download all spectra JSON</button></div><ul class="ctas-record-list ctas-spectrum-list">' +
      rows.map(function (row, index) {
        return '<li><details class="ctas-spectrum-record"><summary><span><strong>' + esc(row.file_name || row.provider_spectrum_id || "Spectrum") + '</strong><small>' +
          esc([row.observed_at ? absolute(row.observed_at) : "time unavailable", row.telescope, row.instrument,
            row.wavelength_unit, row.calibration_state].filter(Boolean).join(" · ")) + '</small></span></summary><div class="ctas-spectrum-record__body">' +
          (row.file_checksum || row.checksum_sha256 ? "<p><strong>File SHA-256:</strong> <code>" + esc(row.file_checksum || row.checksum_sha256) + "</code></p>" : "") +
          renderReferences([row], [["source_url", null], ["public_download_url", "Download source artifact"]]) +
          renderSpectrumLive(candidate, row, index) +
          renderSpectrumPreview(row, index) + retainedRecordDetails("Inspect complete retained spectrum record", row) + '</div></details></li>';
      }).join("") + "</ul></div></details>";
  }

  function renderMessenger(candidate) {
    var rows = (candidate.follow_up || {}).messenger_signals || [];
    if (!rows.length) return "";
    return '<details class="ctas-evidence-panel" data-dossier-view="messenger"><summary>Messenger notices <small>' + rows.length +
      '</small></summary><div class="ctas-evidence-panel__body"><div class="ctas-evidence-tools"><button type="button" data-download-evidence="messenger_signals" data-format="csv">Download CSV</button><button type="button" data-download-evidence="messenger_signals" data-format="json">Download JSON</button></div>' +
      '<div class="ctas-evidence-table-wrap ctas-evidence-table-wrap--tall" role="region" aria-label="Complete messenger notice and revision table" tabindex="0"><table class="ctas-evidence-table ctas-messenger-table"><caption>All retained notices are shown. Retractions remain visible, and revision lineage is explicit rather than silently replacing earlier messages.</caption><thead><tr><th scope="col">Scientific time</th><th scope="col">Notice / revision</th><th scope="col">State and lineage</th><th scope="col">Messenger / detection</th><th scope="col">Significance / false-alarm rate</th><th scope="col">Localization / distance</th><th scope="col">Source and complete record</th></tr></thead><tbody>' +
      rows.map(function (row) {
        var lineage = messengerLineage(row, rows), roleClass = lineage.role === "Retraction" ? " is-retracted" : "";
        var lineageText = [lineage.supersedes ? "Supersedes " + lineage.supersedes : "",
          lineage.supersededBy ? "Superseded by " + lineage.supersededBy : "Current/latest retained revision",
          lineage.basis].filter(Boolean).join(" · ");
        return "<tr><td>" + esc(absolute(row.observed_at || row.event_time)) + "</td><th scope=\"row\"><strong>" +
          esc(row.provider_signal_id || row.assertion_id || "Provider notice") + "</strong><small>" +
          esc(lineage.revision === "" ? "Revision not encoded" : "Revision r" + lineage.revision) + "</small></th><td><span class=\"pill" + roleClass + "\">" +
          esc(lineage.role) + "</span><small>" + esc(lineageText) + "</small></td><td>" +
          esc([row.messenger, row.alert_type || row.role, row.detection === undefined || row.detection === null ? "" : row.detection ? "detection" : "nondetection"].filter(Boolean).join(" · ") || "—") +
          (row.detector_network ? "<small>Detector network: " + esc(structuredText(row.detector_network)) + "</small>" : "") + "</td><td>" +
          esc(row.significance_sigma === undefined || row.significance_sigma === null ? "Significance not retained" : num(row.significance_sigma, 3) + " σ") + "<small>" +
          esc(row.false_alarm_rate_hz === undefined || row.false_alarm_rate_hz === null ? "False-alarm rate not retained" : text(row.false_alarm_rate_hz) + " Hz") + "</small></td><td>" +
          esc([row.sky_area_90_sq_deg === undefined || row.sky_area_90_sq_deg === null ? "" : num(row.sky_area_90_sq_deg, 2) + " deg² (90%)",
            row.sky_area_50_sq_deg === undefined || row.sky_area_50_sq_deg === null ? "" : num(row.sky_area_50_sq_deg, 2) + " deg² (50%)",
            row.distance_mpc === undefined || row.distance_mpc === null ? "" : num(row.distance_mpc, 2) + (row.distance_std_mpc === undefined || row.distance_std_mpc === null ? "" : " ± " + num(row.distance_std_mpc, 2)) + " Mpc"].filter(Boolean).join(" · ") || "—") +
          "</td><td>" + renderReferences([row]) + retainedRecordDetails("Inspect complete retained notice", row) + "</td></tr>";
      }).join("") + "</tbody></table></div></div></details>";
  }

  function renderClassifications(candidate) {
    var follow = candidate.follow_up || {};
    var classifications = (follow.classifications || []).concat(follow.classification_history || []);
    var reports = follow.publications || [], revisions = follow.publication_revisions || [], publicationGroups = {};
    function publicationKey(row) {
      return text(row.publication_assertion_id || row.assertion_id || [row.provider, row.provider_publication_id].filter(Boolean).join(":"));
    }
    reports.forEach(function (row) {
      var key = publicationKey(row); publicationGroups[key] = publicationGroups[key] || {report: null, revisions: []}; publicationGroups[key].report = row;
    });
    revisions.forEach(function (row) {
      var key = publicationKey(row); publicationGroups[key] = publicationGroups[key] || {report: null, revisions: []}; publicationGroups[key].revisions.push(row);
    });
    Object.keys(publicationGroups).forEach(function (key) {
      publicationGroups[key].revisions.sort(function (a, b) {
        var sequence = Number(a.source_revision_sequence || 0) - Number(b.source_revision_sequence || 0);
        return sequence || text(a.retrieved_at).localeCompare(text(b.retrieved_at));
      });
    });
    if (!classifications.length && !reports.length && !revisions.length) return "";
    return '<details class="ctas-evidence-panel" data-dossier-view="classifications"><summary>Reported classifications and public reports <small>' +
      classifications.length + " classification rows · " + reports.length + " reports · " + revisions.length + ' revision rows</small></summary><div class="ctas-evidence-panel__body"><div class="ctas-detail__grid">' +
      (classifications.length ? '<section class="ctas-detail__section"><h4>Classification assertions</h4><ul>' + classifications.map(function (row) {
        return "<li><strong>" + esc((window.CTASAstroEvidence.classificationProperty(row.classification)==="transient.classification"?"Physical class: ":"Provider label: ")+(row.classification || "Unclassified")) + "</strong><span>" +
          esc([row.asserted_at ? absolute(row.asserted_at) : "time unavailable", row.provider, row.method,
            finiteNumber(row.probability) ? num(100 * row.probability, 1) + "% reported probability" : "",
            row.retracted ? "retracted" : row.superseded ? "superseded" : ""].filter(Boolean).join(" · ")) +
          "</span><small>Assertion " + esc(row.assertion_id || "identifier not retained") + "</small>" + renderReferences([row]) +
          retainedRecordDetails("Inspect complete classification assertion", row) + "</li>";
      }).join("") + "</ul></section>" : "") +
      (Object.keys(publicationGroups).length ? '<section class="ctas-detail__section ctas-publication-section"><h4>Public reports and revision history</h4><ul>' +
        Object.keys(publicationGroups).sort().map(function (key) {
          var group = publicationGroups[key], row = group.report || group.revisions[group.revisions.length - 1] || {};
          return '<li><details class="ctas-publication-record"><summary><span><strong>' + esc(row.title || row.publication_type || "Public report") + '</strong><small>' +
            esc([row.published_at ? absolute(row.published_at) : "publication time unavailable", row.authors_text, row.provider].filter(Boolean).join(" · ")) +
            '</small></span></summary><div class="ctas-publication-record__body">' + (row.abstract ? "<p>" + esc(row.abstract) + "</p>" : "") +
            renderReferences([row]) + retainedRecordDetails("Inspect current retained report record", row) +
            (group.revisions.length ? '<div class="ctas-evidence-table-wrap ctas-evidence-table-wrap--tall" role="region" aria-label="Complete publication revision history" tabindex="0"><table class="ctas-evidence-table ctas-publication-revisions"><caption>All ' +
              group.revisions.length.toLocaleString() + ' retained revisions for this publication. A superseded revision remains part of the public history.</caption><thead><tr><th scope="col">Revision</th><th scope="col">Retrieved</th><th scope="col">State</th><th scope="col">Title / authors</th><th scope="col">Content checksums</th><th scope="col">Source and complete record</th></tr></thead><tbody>' +
              group.revisions.map(function (revision) {
                return '<tr><th scope="row">' + esc(revision.source_revision_sequence === undefined || revision.source_revision_sequence === null ? "Sequence not retained" : "Revision " + revision.source_revision_sequence) +
                  '</th><td>' + esc(absolute(revision.retrieved_at)) + '</td><td><span class="pill' + (revision.superseded ? " is-superseded" : "") + '">' +
                  esc(revision.superseded ? "Superseded" : "Current/latest retained") + '</span></td><td><strong>' + esc(revision.title || "Title not retained") +
                  '</strong><small>' + esc(revision.authors_text || "Authors not retained") + '</small></td><td><small>Content <code>' +
                  esc(revision.content_checksum ? shortHash(revision.content_checksum) + "…" : "not retained") + '</code></small><small>Source <code>' +
                  esc(revision.source_content_checksum ? shortHash(revision.source_content_checksum) + "…" : "not retained") + '</code></small></td><td>' +
                  renderReferences([revision]) + retainedRecordDetails("Inspect complete publication revision", revision) + '</td></tr>';
              }).join("") + '</tbody></table></div>' : '<p>No separate publication-revision rows are retained.</p>') + '</div></details></li>';
        }).join("") + "</ul></section>" : "") + "</div></div></details>";
  }

  function renderEnvironment(candidate) {
    var follow = candidate.follow_up || {};
    var hosts = follow.host_context || [], counterparts = follow.catalog_counterparts || [], products = follow.archive_products || [];
    if (!hosts.length && !counterparts.length && !products.length) return "";
    return '<details class="ctas-evidence-panel" data-dossier-view="environment"><summary>Environment and released archive context <small>' +
      (hosts.length + counterparts.length + products.length) + '</small></summary><div class="ctas-evidence-panel__body"><p>Positional catalog candidates are context, not host associations, unless a retained host record explicitly says otherwise.</p><div class="ctas-detail__grid">' +
      (hosts.length ? '<section class="ctas-detail__section"><h4>Reported host context</h4><ul>' + hosts.map(function (row) {
        return '<li><details class="ctas-environment-record"><summary><span><strong>' + esc(row.canonical_name || row.queried_name || "Host record") + '</strong><small>' +
          esc([row.redshift === undefined || row.redshift === null ? "" : "z " + num(row.redshift, 5), row.physical_type, row.morphology,
            row.transient_offset_arcsec === undefined || row.transient_offset_arcsec === null ? "" : num(row.transient_offset_arcsec, 2) + " arcsec reported offset"].filter(Boolean).join(" · ") || "Host values retained") +
          '</small></span></summary><div class="ctas-environment-record__body"><dl class="ctas-detail__facts">' +
          fact("Queried / canonical name", [row.queried_name, row.canonical_name].filter(Boolean).join(" → ") || "Not retained") +
          fact("Host ICRS position", finiteNumber(row.ra_deg) && finiteNumber(row.dec_deg) ? num(row.ra_deg, 7) + "°, " + num(row.dec_deg, 7) + "°" : "Not retained") +
          fact("Reported transient offset", finiteNumber(row.transient_offset_arcsec) ? num(row.transient_offset_arcsec, 3) + " arcsec" : "Not retained") +
          fact("Redshift", finiteNumber(row.redshift) ? num(row.redshift, 7) + (finiteNumber(row.redshift_error) ? " ± " + num(row.redshift_error, 7) : "") : "Not retained") +
          fact("Redshift reference", row.redshift_reference || "Not retained") +
          fact("Heliocentric velocity", finiteNumber(row.heliocentric_velocity_km_s) ? num(row.heliocentric_velocity_km_s, 2) + " km s⁻¹" : "Not retained") +
          fact("Hubble-flow distance", finiteNumber(row.hubble_flow_distance_mpc) ? num(row.hubble_flow_distance_mpc, 3) + " Mpc" : "Not retained") +
          fact("Mean distance", finiteNumber(row.mean_distance_mpc) ? num(row.mean_distance_mpc, 3) + (finiteNumber(row.mean_distance_error_mpc) ? " ± " + num(row.mean_distance_error_mpc, 3) : "") + " Mpc" : "Not retained") +
          fact("Physical / morphology / activity", [row.physical_type, row.morphology, row.activity_type].filter(Boolean).join(" · ") || "Not retained") +
          fact("Angular / physical major axis", [finiteNumber(row.major_axis_arcsec) ? num(row.major_axis_arcsec, 3) + " arcsec" : "", finiteNumber(row.physical_major_axis_kpc) ? num(row.physical_major_axis_kpc, 3) + " kpc" : ""].filter(Boolean).join(" · ") || "Not retained") +
          fact("Galactic V extinction", finiteNumber(row.galactic_extinction_v_mag) ? num(row.galactic_extinction_v_mag, 4) + " mag" : "Not retained") +
          fact("Queried", row.queried_at ? absolute(row.queried_at) : "Not retained") + fact("Response checksum", row.response_checksum || "Not retained") +
          '</dl>' + (row.cross_identifications ? '<details class="ctas-record-details"><summary>Cross-identifications</summary><pre>' + esc(structuredText(row.cross_identifications)) + '</pre></details>' : "") +
          (row.overview_note ? '<p><strong>Provider overview:</strong> ' + esc(row.overview_note) + '</p>' : "") +
          (row.attribution ? '<p><strong>Required attribution:</strong> ' + esc(row.attribution) + '</p>' : "") + renderReferences([row]) +
          retainedRecordDetails("Inspect complete retained host assertion", row) + '</div></details></li>';
      }).join("") + "</ul></section>" : "") +
      (counterparts.length ? '<section class="ctas-detail__section"><h4>Positional catalog candidates</h4><ul>' + counterparts.map(function (row) {
        return '<li><details class="ctas-environment-record"><summary><span><strong>' + esc(row.catalog_record_id || row.catalog_description || "Catalog row") + '</strong><small>' +
          esc([row.catalog, finiteNumber(row.separation_arcsec) ? num(row.separation_arcsec, 3) + " arcsec separation" : "separation not retained", row.counterpart_type].filter(Boolean).join(" · ")) +
          '</small></span></summary><div class="ctas-environment-record__body"><dl class="ctas-detail__facts">' +
          fact("Catalog", [row.catalog, row.catalog_description].filter(Boolean).join(" · ") || "Not retained") +
          fact("Catalog record ID", row.catalog_record_id || "Not retained") +
          fact("Catalog ICRS position", finiteNumber(row.ra_deg) && finiteNumber(row.dec_deg) ? num(row.ra_deg, 7) + "°, " + num(row.dec_deg, 7) + "°" : "Not retained") +
          fact("Separation", finiteNumber(row.separation_arcsec) ? num(row.separation_arcsec, 4) + " arcsec" : "Not retained") +
          fact("Position uncertainty", finiteNumber(row.position_error_arcsec) ? num(row.position_error_arcsec, 4) + " arcsec" : "Not retained") +
          fact("Counterpart type", row.counterpart_type || "Not retained") + fact("Queried", row.queried_at ? absolute(row.queried_at) : "Not retained") +
          fact("Response checksum", row.response_checksum || "Not retained") + '</dl>' +
          (row.description ? '<p><strong>Provider description:</strong> ' + esc(row.description) + '</p>' : "") +
          '<div class="ctas-code-grid"><div><h4>Photometry</h4><pre>' + esc(structuredText(row.photometry, "Not retained")) +
          '</pre></div><div><h4>Motion</h4><pre>' + esc(structuredText(row.motion, "Not retained")) +
          '</pre></div><div><h4>Quality flags</h4><pre>' + esc(structuredText(row.quality_flags, "Not retained")) +
          '</pre></div><div><h4>Rights and source-row boundary</h4><pre>' + esc([row.rights_basis, row.source_row_exclusion].filter(Boolean).join("\n\n") || "Not retained") + '</pre></div></div>' +
          (row.attribution ? '<p><strong>Required attribution:</strong> ' + esc(row.attribution) + '</p>' : "") +
          renderReferences([row], [["source_url", null], ["catalog_documentation_url", "Open catalog documentation"]]) +
          retainedRecordDetails("Inspect complete retained catalog assertion", row) + '</div></details></li>';
      }).join("") + "</ul></section>" : "") +
      (products.length ? '<section class="ctas-detail__section"><h4>Released archive products</h4><ul>' + products.map(function (row) {
        return '<li><details class="ctas-environment-record"><summary><span><strong>' + esc(row.product_filename || row.provider_product_id || "Archive product") + '</strong><small>' +
          esc([row.mission, row.instrument, row.data_product_type || row.product_type, finiteNumber(row.angular_distance_arcsec) ? num(row.angular_distance_arcsec, 3) + " arcsec" : ""].filter(Boolean).join(" · ")) +
          '</small></span></summary><div class="ctas-environment-record__body">' + (row.description ? "<p>" + esc(row.description) + "</p>" : "") +
          renderReferences([row], [["source_url", null], ["public_download_url", "Download source artifact"], ["product_documentation_url", "Open product documentation"]]) +
          retainedRecordDetails("Inspect complete retained archive product", row) + '</div></details></li>';
      }).join("") + "</ul></section>" : "") + "</div></div></details>";
  }

  function renderIdentity(candidate) {
    var identity = candidate.identity_resolution || {}, aliases = candidate.designations || [];
    var warning = identity.state && identity.state !== "RESOLVED"
      ? '<p class="ctas-identity-warning"><strong>' + esc(humanKey(identity.state)) + ' identity:</strong> CTAS will not guess between colliding aliases. Use provider plus alias or the stable UUID.</p>' : "";
    var rows = aliases.map(function (row) {
      var sourceLink = (candidate.links || []).find(function (link) {
        return link.source_key === row.source_key && link.designation === row.designation;
      });
      return '<tr><th scope="row">' + esc(row.designation) + '</th><td>' + esc(row.source || row.source_key) + '</td><td>' +
        esc(row.is_preferred ? "Preferred by source" : "Source alias") + (row.ambiguous ? ' · <strong>Ambiguous binding</strong>' : "") +
        '</td><td>' + esc(row.asserted_at ? absolute(row.asserted_at) : "Assertion time not retained") + '</td><td>' +
        (sourceLink ? renderReferences([sourceLink]) : '<span class="ctas-link-unavailable">No verified object link retained</span>') + '</td></tr>';
    }).join("");
    var near = ((candidate.positional_neighbours || {}).neighbours || []);
    var nearHtml = near.length ? '<section class="ctas-detail__section ctas-neighbours"><h4>Other records at this position</h4><p>' +
      esc((candidate.positional_neighbours || {}).policy || "") + '</p><ul>' + near.map(function (row) {
        return '<li><button type="button" class="ctas-link-button" data-open-event="' + esc(row.event_id) + '">' + esc(row.name || row.event_id) +
          '</button> <small>' + esc(num(row.separation_arcsec, 2) + "″ away") + (row.discovery_time ? " · discovered " + esc(absolute(row.discovery_time)) : "") + '</small></li>';
      }).join("") + '</ul></section>' : "";
    return '<details class="ctas-evidence-panel ctas-identity" data-dossier-view="identity"><summary>Identity and aliases <small>' +
      aliases.length + ' source-native aliases' + (near.length ? " · " + near.length + " other record" + (near.length === 1 ? "" : "s") + " at this position" : "") +
      '</small></summary><div class="ctas-evidence-panel__body">' + warning + nearHtml +
      '<dl class="ctas-detail__facts">' + fact("Stable event UUID", candidate.event_id) + fact("Identity state", humanKey(identity.state || "UNREVIEWED")) +
      fact("Lookup policy", identity.policy || "Provider-scoped exact alias; unscoped ambiguity is explicit") + '</dl>' +
      (rows ? '<div class="ctas-evidence-table-wrap" role="region" aria-label="Provider-scoped event aliases" tabindex="0"><table class="ctas-evidence-table"><caption>Source-native aliases remain attached to the stable event UUID through display-name changes.</caption><thead><tr><th scope="col">Alias</th><th scope="col">Provider</th><th scope="col">Binding</th><th scope="col">Asserted</th><th scope="col">Original source</th></tr></thead><tbody>' + rows + '</tbody></table></div>' : '<p>No source-native alias is retained.</p>') +
      '</div></details>';
  }

  function renderEvidenceLedger(candidate) {
    var descriptor = candidate.astro_evidence || {}, conflicts = descriptor.conflictSets || [];
    var selections = ((candidate.compatibility_provenance || {}).selectionProvenance || []);
    var conflictHtml = conflicts.length ? '<ul class="ctas-conflict-list">' + conflicts.map(function (row) {
      return '<li><div><span class="pill">' + esc((row.relations || []).map(humanKey).join(" · ")) + '</span><strong>' +
        esc(humanKey(row.propertyCode)) + '</strong></div><p>' + esc(row.explanation) + '</p><small>' +
        Number((row.measurementIds || []).length).toLocaleString() + ' source assertions · ' + esc(row.assessmentState) +
        (row.significanceSigma === null || row.significanceSigma === undefined ? "" : " · " + num(row.significanceSigma, 2) + "σ") + '</small></li>';
    }).join("") + '</ul>' : '<p class="ctas-no-conflict"><strong>No automated compatible-assertion conflict is retained.</strong> This is not proof that the source values are scientifically equivalent.</p>';
    var selectionHtml = selections.length ? '<ul class="ctas-selection-list">' + selections.map(function (row) {
      return '<li><strong>' + esc(humanKey(row.propertyCode)) + '</strong><p>' + esc(row.rationale) + '</p><small>Selected ' +
        esc((row.selectedAssertionIds || []).join(", ")) + (row.rejectedAssertionIds && row.rejectedAssertionIds.length ? ' · Rejected ' + esc(row.rejectedAssertionIds.join(", ")) : " · No rejected assertion") +
        ' · ' + esc(row.actor) + ' · ' + esc(absolute(row.selectedAt)) + '</small></li>';
    }).join("") + '</ul>' : '<p>No display value is represented as an assertion-backed selection. Existing summary fields remain clearly labeled as source-reported or legacy summaries.</p>';
    return '<details class="ctas-evidence-panel" data-dossier-view="assertions"><summary>Assertion ledger, conflicts, and selections <small>' +
      Number(descriptor.measurementCount || 0).toLocaleString() + ' projected measurements</small></summary><div class="ctas-evidence-panel__body">' +
      '<p>Classification labels and probabilities, detections and limits, and host redshifts remain separate source assertions. The panels below expose their source-native values; the deterministic exports contain the complete normalized ledger and stable assertion IDs.</p>' +
      '<div class="ctas-detail__grid"><section class="ctas-detail__section"><h4>Grouped conflicts</h4>' + conflictHtml +
      '</section><section class="ctas-detail__section"><h4>Recorded display selections</h4>' + selectionHtml + '</section></div></div></details>';
  }

  function renderAnalysis(candidate) {
    var runs = (candidate.astro_evidence || {}).analysisRuns || [];
    if (!runs.length) return '<details class="ctas-evidence-panel" data-dossier-view="analysis"><summary>Read-only CTAS analysis <small>INSUFFICIENT_DATA</small></summary><div class="ctas-evidence-panel__body"><p><strong>INSUFFICIENT_DATA:</strong> no rights-cleared light-curve inference run is retained for this event, so CTAS makes no analysis claim.</p></div></details>';
    return '<details class="ctas-evidence-panel ctas-analysis" data-dossier-view="analysis"><summary>Read-only CTAS analysis <small>' +
      runs.length.toLocaleString() + ' retained run' + (runs.length === 1 ? "" : "s") + '</small></summary><div class="ctas-evidence-panel__body"><p class="ctas-claim-boundary">This panel is read-only. Opening it does not rerun a model, send an alert, or request follow-up.</p><div class="ctas-analysis-runs">' +
      runs.map(function (row) {
        var warnings = row.warnings || [], inputs = row.inputRecordIds || [];
        var statusCopy = row.status === "INSUFFICIENT_DATA"
          ? "Prerequisites were not met, so CTAS made no light-curve parameter claim."
          : row.status === "COMPLETE" ? "The existing result completed; warnings and quality limitations remain part of the record." : "The existing analysis did not produce an adopted scientific result.";
        return '<details class="ctas-analysis-run"><summary><span><strong>' +
          esc(humanKey(row.analysisType || "Analysis run")) + '</strong><small>' + esc(humanKey(row.status || "unknown")) +
          ' · ' + esc(row.createdAt ? absolute(row.createdAt) : "completion time unavailable") + '</small></span></summary><div class="ctas-analysis-run__body"><div class="ctas-analysis__status"><span class="pill">' +
          esc(humanKey(row.status)) + '</span><p>' + esc(statusCopy) + '</p></div><dl class="ctas-detail__facts">' +
          fact("Analysis", humanKey(row.analysisType)) + fact("Method", [row.methodName, row.methodVersion ? "version " + row.methodVersion : ""].filter(Boolean).join(" · ") || "Not retained") +
          fact("Input assertion IDs", inputs.length ? inputs.length.toLocaleString() + " checksum-bound inputs" : "None; prerequisite gate failed") +
          fact("Input checksum", row.inputChecksumSha256 || "No input checksum retained") + fact("Result checksum", row.resultChecksumSha256 || "No result checksum retained") +
          fact("Review state", humanKey(row.reviewState || "not recorded")) + fact("Completed", row.createdAt ? absolute(row.createdAt) : "Not retained") + '</dl>' +
          (warnings.length ? '<div class="ctas-analysis__warnings"><h4>Warnings</h4><ul>' + warnings.map(function (warning) { return '<li>' + esc(warning) + '</li>'; }).join("") + '</ul></div>' : "") +
          '<details class="ctas-record-details"><summary>Parameters, software, inputs, result, and complete run</summary><div class="ctas-code-grid"><div><h4>Parameters</h4><pre>' + esc(JSON.stringify(row.parameters || {}, null, 2)) +
          '</pre></div><div><h4>Software versions</h4><pre>' + esc(JSON.stringify(row.softwareVersions || {}, null, 2)) +
          '</pre></div><div><h4>Input assertion IDs</h4><pre>' + esc(inputs.join("\n") || "None") +
          '</pre></div><div><h4>Result</h4><pre>' + esc(JSON.stringify(row.result || {}, null, 2)) +
          '</pre></div><div><h4>Complete retained run</h4><pre>' + esc(JSON.stringify(row, null, 2)) + '</pre></div></div></details></div></details>';
      }).join("") + '</div></div></details>';
  }

  function renderExports(candidate) {
    return '<details class="ctas-evidence-panel ctas-exports" data-dossier-view="exports"><summary>Reproducible dossier exports <small>JSON · ECSV · VOTable · manifest</small></summary>' +
      '<div class="ctas-evidence-panel__body"><p>Exports are generated deterministically from this exact snapshot, stable event UUID, source-native rows, versioned source contracts, persisted receipts, conflicts, selections, and the existing read-only analysis product.</p>' +
      '<div class="ctas-evidence-tools"><button type="button" data-export-format="json">AstroEvidence JSON</button>' +
      '<button type="button" data-export-format="ecsv">ECSV evidence table</button><button type="button" data-export-format="vot">IVOA VOTable</button>' +
      '<button type="button" data-export-format="manifest">Checksum manifest</button></div>' +
      '<p class="ctas-export-status" data-export-status role="status" aria-live="polite">Ready. Nothing is sent to a server; files are assembled in this browser.</p></div></details>';
  }

  // The suggested follow-up card (ctas/followup.js): the published clock-free draft, or the
  // same rules run here for an older release, plus tonight's windows at WIRO and Red Buttes
  // and S/N-20 exposure estimates once the exposure model has loaded.
  function renderFollowup(candidate) {
    if (!window.CTASFollowup) return "";
    try { return window.CTASFollowup.render(candidate); } catch (error) {
      return '<section class="ctas-followup" data-followup-card aria-labelledby="ctas-followup-title"><h4 id="ctas-followup-title">Suggested follow-up</h4><p>The follow-up draft could not be drawn: ' + esc(error.message) + '</p></section>';
    }
  }

  // A prefilled GitHub issue on the website repository (label data-problem, created by
  // the deploy workflow): the stable event id, the release checksum and the panel travel
  // in the body, so a report can be matched to the exact release. No account is needed
  // to read it; GitHub asks for one to post, and nothing is sent until the reader does.
  // The shared run list (tools/lib/run-cart.js, a deferred module): a button carrying what the
  // run sheet needs (name and position), wired by tools/lib/run-cart-ui.js. Events without a
  // position cannot be observed from a run sheet, so they get no button.
  function runlistButton(candidate, compact) {
    var ra = Number(candidate.ra_deg), dec = Number(candidate.dec_deg);
    if (candidate.ra_deg === null || candidate.ra_deg === undefined || candidate.dec_deg === null || candidate.dec_deg === undefined || !isFinite(ra) || !isFinite(dec)) return "";
    return '<button type="button" data-runcart-toggle' + (compact ? " data-runcart-compact" : "") + ' data-kind="ctas" data-id="' + esc(candidate.event_id) + '" data-name="' + esc(candidate.name) +
      '" data-ra="' + esc(String(ra)) + '" data-dec="' + esc(String(dec)) + '" aria-pressed="false">' + (compact ? "+ Run list" : "Add to run list") + "</button>";
  }
  function reportProblemUrl(candidate, panel) {
    var status = state.status || {}, release = (status.static_snapshot_verification || {}).content_release_id || status.catalog_content_checksum_sha256 || "unknown";
    var body = ["<!-- Thank you. Keep the lines below so the report can be matched to the exact release. -->",
      "Stable event id: " + candidate.event_id, "Name shown: " + candidate.name,
      "Release checksum (content_release_id): " + release, "Catalog checksum: " + (status.catalog_content_checksum_sha256 || "unknown"),
      "Panel: " + (panel || "whole dossier"), "Dossier: " + window.location.origin + window.location.pathname + "?event=" + encodeURIComponent(candidate.event_id) + "#dossier",
      "", "What is wrong (the value you expected, the source that says so):", ""].join("\n");
    return "https://github.com/JackMcGuireAstro/JackMcGuireAstro.github.io/issues/new?title=" + encodeURIComponent(candidate.name + " (" + candidate.event_id + ")") +
      "&labels=" + encodeURIComponent("data-problem") + "&body=" + encodeURIComponent(body);
  }

  function renderDetails(candidate) {
    var counts = candidate.follow_up_counts || {};
    var evidence = Object.keys(counts).filter(function (key) { return Number(counts[key]) > 0; }).map(function (key) {
      return Number(counts[key]).toLocaleString() + " " + humanKey(key).toLowerCase();
    });
    var labelKind = humanKey(candidate.reported_label_kind || "provider-reported");
    var summary = candidateSummary(candidate);
    var magnitude = candidate.discovery_magnitude === undefined || candidate.discovery_magnitude === null
      ? "Not retained as a scientific magnitude" : num(candidate.discovery_magnitude, 3) + " mag (source reported)";
    var quality = Array.isArray(candidate.data_quality_flags) && candidate.data_quality_flags.length
      ? '<div class="ctas-quality-note"><strong>Source-value quality note</strong><p>' +
        esc(qualityText(candidate.data_quality_flags)) +
        (candidate.reported_discovery_magnitude !== undefined ? " · Raw provider value retained: " + esc(candidate.reported_discovery_magnitude) : "") +
        ". The flagged value is excluded from the plotted magnitude and brightness-derived score term.</p></div>" : "";
    return '<div id="dossier" class="ctas-dossier"><div class="ctas-workspace__head"><div><p class="eyebrow">Candidate dossier</p><h3 id="ctas-dossier-title" tabindex="-1" data-dossier-focus>' + window.CTASPresentation.thumbnail(candidate) + esc(candidate.name) +
      '</h3><p>' + esc(summary.intro) +
      '</p></div><div class="ctas-detail__score"><span>CTAS follow-up score</span><strong>' + esc(num(candidate.ctas_score, 1)) +
      '</strong><small>ordering aid · not probability</small></div></div>' +
      '<div class="ctas-workspace__actions"><button type="button" data-close-candidate>Close dossier</button>' + runlistButton(candidate, false) + '<a class="ctas-runlist-link" data-runcart-badge href="tonight/runsheet.html">Run list</a><span class="ctas-runlist-status" data-runcart-status role="status" aria-live="polite"></span><details class="ctas-more-actions"><summary>More actions</summary><div><button type="button" data-copy-link>Copy link</button><button type="button" data-download-candidate>Download JSON</button><button type="button" data-compare-event="' + esc(candidate.event_id) + '" aria-pressed="false">Compare</button><button type="button" data-watch-event="' + esc(candidate.event_id) + '" aria-pressed="false">Watch locally</button><a class="ctas-more-link" data-open-notebook href="tools/notebook/?ctas=' + encodeURIComponent(candidate.event_id) + '">Open in a notebook</a><a class="ctas-more-link" href="tools/follow/">Follow lists</a></div></details>' +
      '<a class="ctas-report-problem" data-report-problem href="' + esc(reportProblemUrl(candidate)) + '" target="_blank" rel="noopener">Report a problem<span class="sr-only"> (opens a prefilled GitHub issue in a new tab)</span></a></div>' + (window.CTASScreens ? window.CTASScreens.badge(candidate) : "") + renderFollowup(candidate) + renderScienceBrief(candidate) +
      '<dl class="ctas-detail__facts ctas-detail__facts--essential">' + fact("Event / messenger", humanKey(candidate.event_type || "Not recorded") + " · " + humanKey(candidate.primary_messenger || "Not recorded")) +
      fact("Physical classification", window.CTASPresentation.classInfo(candidate).physical || "Not reported") +
      fact("Alert / provider label", window.CTASPresentation.classInfo(candidate).alert || "None retained") +
      fact("Follow-up outcomes", window.CTASPresentation.outcomeText(candidate)) +
      fact("Current record status", humanKey(candidate.status || "unknown")) +
      fact("ICRS coordinates", sexagesimal(candidate.ra_deg, candidate.dec_deg) || "Unavailable") +
      fact("Discovery", [candidate.discovery_time ? absolute(candidate.discovery_time) : "time unavailable", candidate.discovery_survey || "survey unavailable"].join(" · ")) +
      fact("Source-reported magnitude", magnitude) + fact("Available evidence", evidence.join(" · ") || "Event record only") + "</dl>" +
      '<details class="ctas-secondary-facts"><summary>Identifiers and additional facts</summary><dl class="ctas-detail__facts">' +
      fact("Stable event UUID", candidate.event_id) + fact("Label kind", labelKind) +
      fact("Reported label probability", candidate.classification_probability === undefined ? "Not reported" : num(100 * candidate.classification_probability, 1) + "% (calibration not assumed)") +
      fact("Redshift", num(candidate.redshift, 5)) + fact("Host", candidate.host_name) + "</dl></details>" + quality +
      '<section class="ctas-original-sources"><h4>Original sources</h4>' + renderReferences(candidate.links || []) +
      ((candidate.links || []).some(function (row) { return row.source_key === "tns"; })
        ? "<p>TNS hourly intake does not itself expose every current object-page flag. Open the exact TNS record above for the provider’s current object page and status.</p>" : "") + "</section>" +
      (window.CTASWorkbench && window.CTASWorkbench.skyContextPanel ? window.CTASWorkbench.skyContextPanel(candidate) : "") +
      renderIdentity(candidate) + renderScoreFactors(candidate) + renderCompleteness(candidate) + renderSourceCoverage(candidate) +
      (window.CTASLightcurveScience ? window.CTASLightcurveScience.brokerPanel(candidate) : "") +
      (window.CTASMultimessenger ? window.CTASMultimessenger.panel(candidate) : "") +
      (window.CTASHostAssociation ? window.CTASHostAssociation.panel(candidate) : "") +
      (window.CTASComparison ? window.CTASComparison.panel(candidate) : "") + renderEvidenceLedger(candidate) +
      renderPhotometry(candidate) + renderSpectra(candidate) +
      (window.CTASLive && window.CTASLive.panel ? window.CTASLive.panel(candidate) : "") + renderMessenger(candidate) +
      renderClassifications(candidate) + renderEnvironment(candidate) + renderTimeline(candidate) + renderAnalysis(candidate) +
      (window.CTASWorkbench && window.CTASWorkbench.candidatePanels ? window.CTASWorkbench.candidatePanels(candidate) : "") +
      renderExports(candidate) + "</div>";
  }

  function statusCell(label, value) {
    return '<span class="ctas-status__cell"><span class="ctas-status__label">' + esc(label) +
      '</span><strong class="ctas-status__value">' + value + "</strong></span>";
  }
  function renderStatus() {
    if (!el.status) return;
    var previousDetails = el.status.querySelector("details");
    var detailsOpen = Boolean(previousDetails && previousDetails.open);
    var focusedStatusControl = el.status.contains(document.activeElement) && document.activeElement.matches("summary, [data-toggle-refresh]")
      ? (document.activeElement.matches("summary") ? "summary" : "[data-toggle-refresh]") : null;
    var status = state.status || {}, snapshot = state.snapshot || {};
    var generated = status.last_successful_update || snapshot.catalog_as_of || snapshot.generated_at;
    var degraded = status.pipeline_status === "degraded";
    var cached = state.cachedSnapshot;
    var localPreview = window.location.protocol === "file:";
    var validUntilMs = status.valid_until ? new Date(status.valid_until).getTime() : NaN;
    // Site review A4 (2026-11-14): visitors read "out of date" as broken, and CTAS publishes
    // about every 45 minutes, so the page calls a snapshot stale only once it is more than
    // 3 hours old (status.valid_until stays in the release for machines and the watchdog).
    var generatedMs = generated ? new Date(generated).getTime() : NaN;
    var stale = Number.isFinite(generatedMs) ? Date.now() - generatedMs > 3 * 3600 * 1000
      : Number.isFinite(validUntilMs) && Date.now() > validUntilMs;
    var skyHeading = document.querySelector(".ctas-console-identity h1 span");
    var liveDot = document.querySelector(".ctas-live-dot");
    if (skyHeading) skyHeading.textContent = "Sky catalog";
    if (liveDot) liveDot.style.opacity = localPreview || stale || cached || !state.snapshot ? "0.35" : "1";
    var assurance = status.static_snapshot_verification || status.static_catalog_assurance || {};
    // verified-with-warnings: every integrity gate passed; only advisory gates (budgets, page copy) failed
    var verifiedWithWarnings = assurance.status === "verified-with-warnings";
    var snapshotVerified = assurance.status === "verified-static-snapshot" || assurance.status === "certified-static-catalog" || verifiedWithWarnings;
    var failedGateIds = Array.isArray(assurance.failed_gate_ids) ? assurance.failed_gate_ids : [];
    var publicationBindingGates = ["deployed-code-binding", "local-origin-code-alignment"];
    var publicationBindingPending = failedGateIds.length > 0 && failedGateIds.every(function (gateId) {
      return publicationBindingGates.indexOf(gateId) !== -1;
    });
    var checkCount = Number(assurance.check_count);
    var passedCheckCount = Number(assurance.passed_check_count);
    var integrityValue = snapshotVerified ? (verifiedWithWarnings ? "Verified, with warnings" : "Verified") : publicationBindingPending && Number.isFinite(checkCount) && Number.isFinite(passedCheckCount)
      ? passedCheckCount + " of " + checkCount + " checks passed"
      : humanKey(assurance.status || "pending");
    var integrityDetail = publicationBindingPending
      ? "At compilation, the final local commit and origin publication bindings had not yet been recorded"
      : verifiedWithWarnings
        ? "Every integrity check passed; advisory checks with warnings: " + esc((Array.isArray(assurance.warning_gate_ids) ? assurance.warning_gate_ids : failedGateIds).join(", "))
      : assurance.content_release_id
        ? "Checksums and public-file consistency · Snapshot " + esc(shortHash(assurance.content_release_id)) + "…"
        : "Checksum report available below";
    el.status.classList.toggle("is-degraded", !localPreview && (degraded || cached || stale));
    var pipelineValue = localPreview ? "Local preview" : cached ? "Cached snapshot" : stale ? "Snapshot out of date" : degraded ? "Source limits" : relative(generated) ? "Updated " + relative(generated) : "Operational";
    var pipelineDetail = localPreview ? "This file is a bundled development snapshot, not the live publishing endpoint. Its age does not describe the public CTAS publisher."
      : cached ? "A live refresh failed; the last successfully loaded public snapshot remains usable."
      : stale ? "This snapshot has passed its freshness window. That alone does not establish whether the publisher is stopped, still exporting, or unable to publish."
      : degraded ? "Individual source availability is reported in Catalog details. Snapshot build time is separate from the latest retained record update."
      : "This snapshot is within its publication window. Build time does not by itself establish that new observations were ingested.";
    el.status.innerHTML = '<div class="ctas-status__line">' +
      statusCell("Pipeline", esc(pipelineValue)) +
      statusCell(localPreview ? "Bundled snapshot" : "Snapshot built", esc(relative(generated) || "unavailable")) +
      statusCell("Latest record", esc(relative(status.latest_record_update) || "unavailable")) +
      statusCell("Public candidates", Number(status.candidate_count || snapshot.candidate_count || state.candidates.length).toLocaleString()) +
      statusCell("Snapshot integrity", esc(integrityValue)) +
      statusCell("Browser check", localPreview ? "Public site only" : state.autoRefreshPaused ? "Paused" : "Every 2 minutes") +
      '</div>' + (state.refreshError ? '<p role="status" class="ctas-cache-warning">Refresh not applied: ' + esc(state.refreshError) + ' The last coherent snapshot remains visible; the next browser check will retry.</p>' : '') +
      '<details class="ctas-status__details"><summary>Status details</summary><div><p>' + esc(pipelineDetail) +
      '</p><p>The browser checks every two minutes. Export, verification, and GitHub publication take longer; this is not a two-minute publication guarantee.' +
      '</p><p><strong>Snapshot built:</strong> ' + esc(absolute(generated)) + '</p><p><strong>Integrity:</strong> ' + integrityDetail +
      (localPreview ? '</p><p><a href="https://jackmcguireastro.github.io/ctas.html">Open the current public CTAS catalog</a>' : "") +
      '</p><button type="button" class="ctas-refresh-toggle" data-toggle-refresh aria-pressed="' + (state.autoRefreshPaused ? "true" : "false") + '">' +
      (state.autoRefreshPaused ? "Resume 2-minute checks" : "Pause 2-minute checks") + "</button></div></details>";
    el.status.querySelector("details").open = detailsOpen;
    if (focusedStatusControl) el.status.querySelector(focusedStatusControl).focus({preventScroll: true});
    Array.prototype.forEach.call(document.querySelectorAll("[data-score-valid-until]"), function (label) {
      label.textContent = Date.now() > Date.parse(label.getAttribute("data-score-valid-until")) ? "" : "";
    });
  }

  function barRows(values, labels) {
    values = values || {};
    var rows = Object.keys(values).map(function (key) { return {key: key, count: Number(values[key] || 0)}; })
      .sort(function (a, b) { return b.count - a.count; });
    var max = Math.max.apply(null, rows.map(function (row) { return row.count; }).concat([1]));
    return rows.map(function (row) {
      return '<div class="ctas-bar"><span>' + esc(labels && labels[row.key] || humanKey(row.key)) + '</span><i style="--bar:' +
        (100 * row.count / max).toFixed(1) + '%"></i><strong>' + row.count.toLocaleString() + "</strong></div>";
    }).join("");
  }
  function renderOverview() {
    var stats = (state.snapshot || {}).statistics || {};
    var items = [
      ["Public candidates", stats.public_candidates], ["With follow-up", stats.candidates_with_follow_up],
      ["Observations", stats.observations], ["Spectra", stats.spectra],
      ["Messenger notices", stats.messenger_signals], ["Reported classifications", stats.classifications],
      ["Classification revisions", stats.classification_history], ["Public reports", stats.publications]
    ];
    el.metrics.innerHTML = items.map(function (item) {
      return '<div class="ctas-metric"><strong>' + Number(item[1] || 0).toLocaleString() + "</strong><span>" + esc(item[0]) + "</span></div>";
    }).join("");
    if (el.overviewSummary) el.overviewSummary.textContent = Number(stats.public_candidates || 0).toLocaleString() +
      " candidates · " + Number(stats.observations || 0).toLocaleString() + " observations · " + Number(stats.spectra || 0).toLocaleString() + " spectra";
    if (el.eventStats) el.eventStats.innerHTML = barRows(stats.event_types);
    if (el.messengerStats) el.messengerStats.innerHTML = barRows(stats.messengers);
    if (el.priorityStats) el.priorityStats.innerHTML = barRows(stats.priority_bands, {
      urgent_75_100: "Urgent 75–100", high_50_74: "High 50–74", routine_25_49: "Routine 25–49", low_0_24: "Low 0–24"
    });
    renderStream();
    renderRepresentedSources();
  }

  function renderStream() {
    if (!el.stream) return;
    var cutoff = Date.now() - 24 * 60 * 60 * 1000;
    var stream = filteredRows().filter(function (candidate) {
      var discovery = Date.parse(candidate.discovery_time || "");
      return Number.isFinite(discovery) && discovery >= cutoff;
    }).sort(function (a, b) { return Date.parse(b.discovery_time) - Date.parse(a.discovery_time); });
    var title = document.getElementById("ctas-stream-title");
    if (title) title.textContent = "Latest 3 of " + recentReportCount(stream.length).toLocaleString() + " reported in the last 24 hours";
    el.stream.innerHTML = stream.slice(0, 3).map(function (candidate, index) {
      var counts = candidate.follow_up_counts || {};
      var evidence = [counts.observations ? counts.observations + " obs" : "", counts.spectra ? counts.spectra + " spectra" : "",
        counts.messenger_signals ? counts.messenger_signals + " notices" : "", counts.classifications ? counts.classifications + " classifications" : ""].filter(Boolean).join(" · ") || "event record only";
      return '<li data-candidate-id="' + esc(candidate.event_id) + '"><span class="ctas-stream__number">0' + (index + 1) + '</span><div><button type="button" data-open-event="' + esc(candidate.event_id) + '"><strong>' + window.CTASPresentation.thumbnail(candidate) + esc(candidate.name) + "</strong></button><p>" +
        esc(window.CTASPresentation.classInfo(candidate).physical || (window.CTASPresentation.classInfo(candidate).alert ? "Alert: "+window.CTASPresentation.classInfo(candidate).alert : "Unclassified")) + " · " + esc(candidate.primary_messenger || "messenger unavailable") +
        "</p><small>" + esc(absolute(candidate.updated_at || candidate.discovery_time)) + " · " + esc(evidence) +
        '</small><div class="ctas-card-actions"><button type="button" data-compare-event="' + esc(candidate.event_id) + '" aria-pressed="false">Compare</button><button type="button" data-watch-event="' + esc(candidate.event_id) + '" aria-pressed="false">Watch locally</button>' + runlistButton(candidate, true) + '</div></div><strong class="ctas-stream__score">' + esc(num(candidate.ctas_score, 1)) + "<span>CTAS score</span></strong></li>";
    }).join("") || '<li><div><strong>No matching candidates have a reported discovery time in the last 24 hours.</strong><p>Clear linked filters or use the leaderboard and complete catalog below.</p></div></li>';
  }

  function safeCatalogDownloadPath(value) {
    var path = text(value);
    return /^ctas\/data\/(?:live-summary\.json|catalog-index\.json|source-matrix-patterns\.json|catalog-pages\/(?:manifest|\d{4})\.json|candidate-chunks\/(?:manifest|[0-9a-f]{2,4}|[0-9a-f]{3}\.part-\d{6})\.json)$/.test(path) ? path : null;
  }
  function renderCatalogDownloads() {
    if (!el.downloadStatus || !el.downloadParts) return;
    var manifest = state.catalogManifest;
    // Page audit item 3: GitHub Pages serves the chunk files gzip-compressed (<name>.json.gz,
    // scripts/compress_ctas_chunks.sh), so links to <name>.json were 404s there.
    if (manifest && Array.isArray(manifest.chunks) && state.chunkEncodingValue === undefined) {
      el.downloadStatus.textContent = "Reading how this deployment serves the catalog files…";
      el.downloadParts.innerHTML = "";
      chunkEncoding().then(function (encoding) { state.chunkEncodingValue = encoding; renderCatalogDownloads(); });
      return;
    }
    var gzipped = state.chunkEncodingValue === "gzip";
    // Delivery batch: when the deployment reads the dossier files from the release's data
    // commit on raw.githubusercontent.com, the download links point there (plain JSON).
    var remote = state.chunkDeliveryValue && state.chunkDeliveryValue.origins[0] && state.chunkDeliveryValue.origins[0].base ? state.chunkDeliveryValue.origins[0] : null;
    if (remote) gzipped = remote.encoding === "gzip";
    if (!manifest || !Array.isArray(manifest.chunks)) {
      el.downloadStatus.textContent = state.catalogManifestPromise
        ? "Loading the complete-catalog download manifest…"
        : "The complete-catalog download manifest loads on request; catalog browsing does not need it.";
      el.downloadParts.innerHTML = "";
      return;
    }
    var validChunks = manifest.chunks.filter(function (row) {
      return row && safeCatalogDownloadPath(row.path) && finiteNumber(row.bytes) && finiteNumber(row.candidate_count) && /^[0-9a-f]{64}$/.test(text(row.sha256));
    });
    var supplementalParts = (manifest.parts || []).filter(function (row) {
      return row && /^ctas\/data\/candidate-chunks\/[0-9a-f]{3}\.part-\d{6}\.json$/.test(text(row.path)) &&
        finiteNumber(row.bytes) && /^[0-9a-f]{64}$/.test(text(row.sha256));
    });
    var downloads = validChunks.concat(supplementalParts);
    var totalBytes = downloads.reduce(function (sum, row) { return sum + Number(row.bytes); }, 0);
    el.downloadStatus.textContent = Number(manifest.candidate_count || 0).toLocaleString() +
      " complete records in " + validChunks.length + " catalog buckets and " + supplementalParts.length +
      " supplemental files · " + (totalBytes / 1048576).toFixed(1) + " MiB total. Download every listed file to reconstruct the complete catalog." +
      (remote ? " This deployment serves the files from the release's data commit on raw.githubusercontent.com" +
        (state.chunkDeliveryValue.pinned ? " (commit " + state.chunkDeliveryValue.pinned.slice(0, 10) + ")" : "") + "; the manifest above is this site's and binds every file." : "") +
      (gzipped ? " Each file is served gzip-compressed (.json.gz); sizes and SHA-256 checksums are those of the decompressed JSON." : "");
    el.downloadParts.innerHTML = '<ol aria-label="Complete catalog download parts">' + downloads.map(function (row, index) {
      var path = safeCatalogDownloadPath(row.path), supplemental = index >= validChunks.length;
      return '<li><div><strong>' + esc(path.split("/").pop()) + '</strong><span>' +
        (supplemental ? "Supplemental record data" : Number(row.candidate_count).toLocaleString() + " candidates") +
        " · " + (Number(row.bytes) / 1048576).toFixed(1) +
        ' MiB</span><code aria-label="SHA-256 checksum">' + esc(row.sha256) + '</code></div><a href="' + esc((remote ? remote.base : "") + (gzipped ? path + ".gz" : path)) +
        '" download>Download part <span class="sr-only">' + (index + 1) + " of " + downloads.length + "</span></a></li>";
    }).join("") + "</ol>";
  }

  function renderRepresentedSources() {
    var statusRows = (state.status || {}).sources || [];
    var represented = statusRows.filter(function (row) {
      return Object.keys(row.record_counts || {}).some(function (key) { return Number(row.record_counts[key] || 0) > 0; });
    });
    el.sources.innerHTML = represented.map(function (row) {
      var counts = Object.keys(row.record_counts || {}).filter(function (key) { return Number(row.record_counts[key]) > 0; })
        .map(function (key) { return Number(row.record_counts[key]).toLocaleString() + " " + humanKey(key).toLowerCase(); }).join(" · ");
      return '<li><div><strong>' + esc(row.label || row.source) + '</strong><p class="ctas-sources__counts">' + esc(counts) +
        "</p><small>" + esc([humanKey(row.state || "represented"), row.facility, row.protocol].filter(Boolean).join(" · ")) +
        "</small></div>" + renderReferences([row], [["documentation_url", "Open provider documentation"]]) + "</li>";
    }).join("") || "<li>No represented source summary is available.</li>";
    el.providerStats.innerHTML = ((state.snapshot || {}).provider_statistics || []).map(function (row) {
      var counts = Object.keys(row).filter(function (key) { return key !== "provider"; }).map(function (key) {
        return Number(row[key]).toLocaleString() + " " + humanKey(key).toLowerCase();
      }).join(" · ");
      return "<div><strong>" + esc(row.provider) + "</strong><span>" + esc(counts) + "</span></div>";
    }).join("");
    el.surveys.innerHTML = ((state.snapshot || {}).surveys || []).map(function (row) {
      return "<span>" + esc(row.survey) + " <strong>" + Number(row.candidate_count || 0).toLocaleString() + "</strong></span>";
    }).join("");
  }

  function renderSourceUniverse() {
    var universe = state.sourceUniverse;
    if (!universe || !Array.isArray(universe.sources)) return;
    var groups = {}, states = {};
    universe.sources.forEach(function (row) {
      var family = row.primary_family || row.source_family || "other";
      (groups[family] = groups[family] || []).push(row);
      states[row.operational_state || "unknown"] = (states[row.operational_state || "unknown"] || 0) + 1;
    });
    var representation = {};
    universe.sources.forEach(function (row) { representation[row.representation_state || "none"] = (representation[row.representation_state || "none"] || 0) + 1; });
    el.sourceUniverseSummary.innerHTML = '<span><strong>' + universe.source_count + "</strong> maintained contracts—not every astronomical source</span>" +
      '<span><strong>' + Number(representation.direct || 0) + "</strong> directly represented</span>" +
      '<span><strong>' + Number(representation["through-provider"] || 0) + "</strong> represented through providers</span>" +
      '<span><strong>' + Number(representation["dispositions-only"] || 0) + "</strong> checked without retained records</span>" +
      '<span><strong>' + Number(representation.none || 0) + "</strong> not represented in this snapshot</span>" +
      '<span><strong>' + universe.family_count + "</strong> source families</span>" + Object.keys(states).sort().map(function (key) {
        return "<span><strong>" + states[key] + "</strong> " + esc(humanKey(key).toLowerCase()) + "</span>";
      }).join("");
    el.sourceUniverseGroups.innerHTML = Object.keys(groups).sort().map(function (family) {
      return "<details><summary><strong>" + esc(humanKey(family)) + "</strong><small>" + groups[family].length +
        " sources</small></summary><ul>" + groups[family].map(function (row) {
          return "<li><div><strong>" + esc(row.name) + '</strong><span class="pill">' + esc(humanKey(row.operational_state)) +
            "</span></div><p>" + esc(row.data_types ? row.data_types.join(", ") : "Data products not specified") +
            "</p><small>" + esc([humanKey(row.implementation_state), humanKey(row.representation_state), row.organization_or_facility].filter(Boolean).join(" · ")) +
            "</small>" + renderReferences([row], [["documentation_url", "Open provider documentation"]]) +
            '<details class="ctas-source-constraints"><summary>Access, pagination, rights, and limits</summary><dl>' +
            fact("Access / authentication", row.authentication_requirement || "Not documented") +
            fact("Pagination / completeness", row.pagination_policy || "Provider documentation does not state a separate pagination rule") +
            fact("Rate or cadence", row.rate_or_cadence_limit || "Provider documentation does not state a numeric limit") +
            fact("Rights / redistribution", row.redistribution_constraint || row.rights_or_public_access_basis || "Unresolved") +
            fact("Known limitations", row.known_limitations) + fact("Documentation checked", row.last_verified) +
            "</dl></details></li>";
        }).join("") + "</ul></details>";
    }).join("");
  }

  function renderReleaseHistory() {
    var history = state.releaseHistory || {}, entries = Array.isArray(history.entries) ? history.entries : [];
    if (!entries.length) { el.releaseHistory.innerHTML = "<p>No release-history entries are available.</p>"; return; }
    el.releaseHistory.innerHTML = '<p class="ctas-claim-boundary">' + esc(history.claim_boundary || "Catalog changes are not scientific validation.") +
      '</p><div class="ctas-release-scroll" role="region" aria-label="Complete public catalog release history" tabindex="0"><ol class="ctas-release-list">' + entries.map(function (entry) {
        var delta = (entry.added_count ? "+" + entry.added_count + " added" : "0 added") + " · " + entry.removed_count + " removed · " + entry.changed_count + " changed";
        return "<li><div><strong>" + esc(absolute(entry.published_at)) + "</strong><span>" + esc(delta) + "</span></div><p>" +
          esc(entry.summary) + "</p>" + (entry.evidence ? "<small>" + esc(entry.evidence) + "</small>" : "") +
          '<code title="Catalog checksum">' + esc(shortHash(entry.catalog_content_checksum_sha256)) + "…</code></li>";
      }).join("") + "</ol></div>";
  }

  function currentFilters() {
    return {
      q: state.q, class: state.cls, msg: state.msg, status: state.stat, survey: state.survey,
      from: state.from, to: state.to, magMin: state.magMin, magMax: state.magMax,
      scoreMin: state.scoreMin, scoreMax: state.scoreMax, spectrum: state.spectrum,
      conflict: state.conflict, richness: state.richness, preset: state.preset,
      window: String(state.skyDays), coneRa: state.coneRa, coneDec: state.coneDec,
      coneRadius: state.coneRadius, lcfit: state.lcfit, broker: state.broker, host: state.host, prior: state.prior, unusual: state.unusual
    };
  }
  function filteredRows() {
    return window.CTASCatalogModel
      ? window.CTASCatalogModel.filteredCandidates(state.candidates, currentFilters(), Date.now())
      : state.candidates.slice();
  }
  function syncFilterRoute() {
    if (!window.CTASCatalogModel) return;
    var url = new URL(window.location.href), params = window.CTASCatalogModel.serializeFilters(currentFilters());
    ["q", "class", "msg", "status", "survey", "from", "to", "magMin", "magMax", "scoreMin", "scoreMax",
      "spectrum", "conflict", "richness", "preset", "window", "coneRa", "coneDec", "coneRadius", "lcfit", "broker", "host", "prior", "unusual"].forEach(function (key) { url.searchParams.delete(key); });
    params.forEach(function (value, key) { url.searchParams.set(key, value); });
    history.replaceState(null, "", url.pathname + (url.searchParams.toString() ? "?" + url.searchParams.toString() : "") + url.hash);
  }
  function notifyFilterChange() {
    renderStream(); drawSky(); syncFilterRoute();
    window.dispatchEvent(new CustomEvent("ctas:filters-changed", {detail: {filters: currentFilters(), candidates: filteredRows()}}));
  }
  function visible() {
    function sortValue(candidate, key) {
      if (key === "record_completeness") return Number((candidate.record_completeness || {}).fraction || 0);
      return candidate[key];
    }
    return filteredRows().sort(function (a, b) {
      var av = sortValue(a, state.sortKey), bv = sortValue(b, state.sortKey);
      if (av === undefined || av === null || av === "") return 1;
      if (bv === undefined || bv === null || bv === "") return -1;
      if (typeof av === "number" && typeof bv === "number") return (av - bv) * state.sortDir;
      return String(av).localeCompare(String(bv)) * state.sortDir;
    });
  }

  function triageReasons(candidate) {
    var counts = candidate.follow_up_counts || {}, reasons = [];
    var discovered = Date.parse(candidate.discovery_time || "");
    if (Number.isFinite(discovered) && discovered >= Date.now() - 86400000) reasons.push("New <24h");
    if (!candidate.classification || candidate.classification === "Unclassified") reasons.push("Unclassified");
    if (!Number(counts.spectra || 0) && (candidate.score_applicable_terms || []).indexOf("spectroscopy_gap_points") !== -1) reasons.push("No spectrum retained");
    if ((candidate.score_detected_messengers || []).length >= 2) reasons.push("Multiple detected messengers");
    if (Number(candidate.conflict_count || 0) > 0) reasons.push("Conflicting evidence");
    return reasons.slice(0, 3);
  }
  function renderTriageReasons(candidate) {
    var reasons = triageReasons(candidate);
    return reasons.length ? reasons.map(function (reason) { return '<span class="ctas-reason">' + esc(reason) + "</span>"; }).join("") : '<span class="ctas-reason ctas-reason--quiet">Score-ranked</span>';
  }

  var COLUMNS = [
    {key: "name", label: "Candidate"}, {key: "ctas_score", label: "Score"},
    {key: "triage", label: "Why now", nosort: true}, {key: "classification", label: "Physical class / alert"},
    {key: "discovery_time", label: "Age / magnitude"}, {key: "record_completeness", label: "Evidence"},
    {key: "links", label: "Original source", nosort: true}
  ];
  function renderFollowupExamples() {
    var box=document.getElementById('ctas-followup-examples'); if(!box)return;
    var selector=document.getElementById('ctas-followup-sort'),key=selector?selector.value:'total';
    var rows=window.CTASPresentation.examples(state.candidates,key);var classified=document.getElementById('ctas-followup-classified');if(classified&&classified.checked)rows=rows.filter(function(c){var n=c.follow_up_counts||{};return Number(n.spectra)>0&&Boolean(window.CTASPresentation.classInfo(c).physical);});var shown=rows.slice(0,50);
    box.innerHTML='<p role="status">'+(state.completeCatalogLoaded?'Complete retained catalog':'Loaded summary only — load the complete catalog to find the richest examples')+' · '+rows.length.toLocaleString()+' records with photometry or spectra; showing '+shown.length+'.</p><div class="ctas-evidence-table-wrap"><table class="ctas-evidence-table"><caption>Most compiled follow-up records, ordered by '+esc(key)+'. Counts are retained rows. Detections are source-reported; forced measurements can include detections or limits. Spectra and reported classes do not alone certify a successful classification.</caption><thead><tr><th>Candidate / archival field</th><th>Physical class / alert</th><th>Follow-up outcomes</th><th>Photometry</th><th>Spectra</th><th>Classifications</th><th>Reports</th><th>Total</th><th>Evidence</th></tr></thead><tbody>'+shown.map(function(c){c=state.resolvedCandidates[c.event_id]||c;var n=c.follow_up_counts||{},info=window.CTASPresentation.classInfo(c);return '<tr><td><button type="button" data-open-event="'+esc(c.event_id)+'">'+window.CTASPresentation.thumbnail(c)+esc(c.name)+'</button></td><td>'+esc(info.physical||(info.alert?'Alert: '+info.alert:'Unclassified'))+'</td><td>'+esc(window.CTASPresentation.outcomeText(c))+'<br><button type="button" data-open-event="'+esc(c.event_id)+'">Inspect evidence &amp; timeline</button></td>'+['observations','spectra','classifications','publications'].map(function(k){return '<td>'+Number(n[k]||0).toLocaleString()+'</td>';}).join('')+'<td>'+window.CTASPresentation.weight(c).toLocaleString()+'</td><td>'+renderReferences(c.links||[])+'</td></tr>';}).join('')+'</tbody></table></div>';
  }
  // Page audit item 1: the search box sits in the sticky navigation, far from the table,
  // so the answer (match count, the first matches, alias-loading state) is shown under it.
  function renderSearchAnswer(rows) {
    var box = document.getElementById("ctas-q-answer");
    if (!box) return;
    var query = text(state.q).trim();
    if (!query) { box.hidden = true; box.innerHTML = ""; return; }
    var top = rows.slice(0, 5);
    var scope = state.completeCatalogLoaded ? "the complete catalog" : "the loaded summary";
    var aliasNote = state.aliasIndex ? "" : (state.aliasPromise ? " Provider aliases are still loading; more matches may appear." : "");
    box.hidden = false;
    box.innerHTML = "<p>" + (rows.length
      ? rows.length.toLocaleString() + (rows.length === 1 ? " match" : " matches") + " for \u201c" + esc(query) + "\u201d in " + scope + "."
      : "No match for \u201c" + esc(query) + "\u201d in " + scope + ".") + esc(aliasNote) + "</p>" +
      (top.length ? '<ul aria-label="First matches">' + top.map(function (candidate) {
        return '<li><button type="button" data-open-event="' + esc(candidate.event_id) + '">' + esc(candidate.name) + "</button></li>";
      }).join("") + "</ul>" : "") +
      (rows.length > top.length ? '<a href="#ranked-candidates" data-search-show-all>Show all ' + rows.length.toLocaleString() + " in the table</a>" : "");
  }
  function renderTable() {
    if (tableNeedsCompleteCatalog() && !state.completeCatalogLoaded) loadCompleteCatalog().catch(function () {});
    renderFollowupExamples();
    var rows = visible(), shown = rows.slice(0, state.shown);
    renderSearchAnswer(rows);
    var defaultLeaderboard = state.preset === "all" && !state.q && !state.cls && !state.msg && !state.stat && !state.survey &&
      !state.from && !state.to && state.scoreMin === null && state.scoreMax === null && state.magMax === null &&
      !state.spectrum && !state.conflict && !state.lcfit && !state.broker && !state.host && !state.prior && !state.unusual && !state.richness && state.coneRa === null && state.coneDec === null && state.coneRadius === null;
    if (defaultLeaderboard && state.shown <= PAGE && state.sortKey === "ctas_score" && state.sortDir === -1 && (state.snapshot || {}).leaderboard) {
      var byId = {}; state.candidates.forEach(function (candidate) { byId[candidate.event_id] = candidate; });
      shown = state.snapshot.leaderboard.event_ids.map(function (id) { return byId[id]; }).filter(Boolean);
    }
    var retainedTotal = Number((state.snapshot || {}).candidate_count || state.candidates.length).toLocaleString();
    el.count.textContent = defaultLeaderboard && state.shown <= PAGE
      ? "Top " + shown.length.toLocaleString() + " follow-up candidates · " + retainedTotal + " retained records"
      : "Showing " + shown.length.toLocaleString() + " of " + rows.length.toLocaleString() +
        " matches in " + (state.completeCatalogLoaded ? "the complete catalog" : "the loaded summary") + " · " + retainedTotal + " retained total";
    if (!state.candidates.length) {
      el.results.innerHTML = '<div class="ctas-empty"><h3>No current candidates</h3><p>The next automatic two-minute check will preserve or update this state.</p></div>'; return;
    }
    if (!rows.length) {
      el.results.innerHTML = '<div class="ctas-empty"><h3>Nothing matches those filters</h3><p>Use “Clear filters” to return to the complete catalog.</p><button type="button" data-clear-inline>Clear filters</button></div>'; return;
    }
    var head = COLUMNS.map(function (column) {
      var sorted = state.sortKey === column.key ? (state.sortDir === 1 ? "ascending" : "descending") : "none";
      return '<th scope="col"' + (column.nosort ? ">" : ' aria-sort="' + sorted + '">') +
        (column.nosort ? esc(column.label) : '<button type="button" data-sort="' + column.key + '">' + esc(column.label) + "</button>") + "</th>";
    }).join("");
    var body = shown.map(function (candidate) {
      var counts = candidate.follow_up_counts || {};
      var evidence = [counts.observations ? counts.observations + " obs" : "", counts.spectra ? counts.spectra + " spectra" : "",
        counts.messenger_signals ? counts.messenger_signals + " notices" : "", counts.publications ? counts.publications + " reports" : ""].filter(Boolean).join(" · ") || "event only";
      var classInfo=window.CTASPresentation.classInfo(candidate);
      var label = classInfo.physical || (classInfo.alert ? "Alert: "+classInfo.alert : "Unclassified");
      return '<tr data-candidate-id="' + esc(candidate.event_id) + '"><td><button type="button" class="ctas-candidate" data-open-event="' + esc(candidate.event_id) + '"><span>' +
        window.CTASPresentation.thumbnail(candidate) + esc(candidate.name) + '</span><small>' + esc(candidate.discovery_survey || "Survey unavailable") + " · " + esc(sexagesimal(candidate.ra_deg, candidate.dec_deg) || "position unavailable") +
        '</small></button><div class="ctas-card-actions"><button type="button" data-compare-event="' + esc(candidate.event_id) + '" aria-pressed="false">Compare</button><button type="button" data-watch-event="' + esc(candidate.event_id) + '" aria-pressed="false">Watch locally</button>' + runlistButton(candidate, true) + '</div></td><td class="num ctas-score-cell">' + esc(num(candidate.ctas_score, 1)) +
        '<small data-score-valid-until="' + esc(candidate.score_valid_until || "") + '" title="' + esc(candidate.score_as_of ? "Score computed " + absolute(candidate.score_as_of) : "Score clock not included in this release") + '">' +
        (candidate.score_valid_until && Date.now() > Date.parse(candidate.score_valid_until) ? "" : "") + '</small></td><td><div class="ctas-reasons">' + renderTriageReasons(candidate) + '</div></td><td><span class="pill">' + esc(label) +
        '</span><small class="ctas-label-kind">' + esc(humanKey(candidate.reported_label_kind || "provider-reported")) +
        '</small></td><td><strong>' + esc(candidate.discovery_time ? relative(candidate.discovery_time) : "Time unavailable") +
        '</strong><small class="ctas-table-sub">' + esc(num(candidate.discovery_magnitude, 2) ? num(candidate.discovery_magnitude, 2) + " mag · source reported" : "Magnitude unavailable") +
        '</small></td><td><strong>' + esc((candidate.record_completeness || {}).label || "Not assessed") + '</strong><small class="ctas-table-sub">' + esc(evidence) +
        '</small></td><td>' + renderReferences(candidate.links || []) + "</td></tr>";
    }).join("");
    el.results.innerHTML = '<div class="ctas-table-wrap" role="region" aria-label="Candidate table" tabindex="0"><table class="ctas-table"><caption>Public CTAS candidates. Positions are ICRS; source-reported discovery magnitudes may use heterogeneous bands and systems.</caption><thead><tr>' +
      head + "</tr></thead><tbody>" + body + "</tbody></table></div>" + (rows.length > state.shown
        ? '<p class="ctas-more"><button type="button" id="ctas-more">' + (defaultLeaderboard && state.shown <= PAGE
          ? "Show more loaded candidates (" + rows.length.toLocaleString() + ")"
          : "Show the next " + Math.min(PAGE, rows.length - state.shown).toLocaleString()) + "</button></p>" : "");
    if (window.CTASWorkbench && window.CTASWorkbench.refreshActions) window.CTASWorkbench.refreshActions();
    repaintCandidateLinks(false);
  }

  function recentReportCount(carried) {
    // The summary carries full rows for the best-scored reports only; its count covers them all.
    var recent = (state.snapshot || {}).recent_reports || {};
    if (state.completeCatalogLoaded || recent.event_ids_complete !== false || !filtersAreDefault()) return carried;
    return Math.max(carried, Number(recent.count) || 0);
  }
  function filtersAreDefault() {
    return !(state.q || state.cls || state.msg || state.stat || state.survey || state.from || state.to || state.spectrum || state.conflict ||
      state.lcfit || state.broker || state.host || state.prior || state.unusual || state.richness || state.magMin !== null && state.magMin !== undefined ||
      state.magMax !== null && state.magMax !== undefined || state.scoreMin !== null && state.scoreMin !== undefined || state.scoreMax !== null && state.scoreMax !== undefined ||
      state.coneRadius !== null && state.coneRadius !== undefined);
  }
  function skyRowsDays() {
    var days = Number((((state.snapshot || {}).sky) || {}).rows_window_days);
    return Number.isFinite(days) ? days : 90;
  }
  function tableNeedsCompleteCatalog() {
    return state.preset === "today" && ((state.snapshot || {}).recent_reports || {}).event_ids_complete === false;
  }
  function skyNeedsCompleteCatalog() {
    return state.skyDays > skyRowsDays() || Boolean(state.q || state.msg || state.stat || state.survey || state.spectrum || state.conflict || state.lcfit || state.broker || state.host || state.prior || state.unusual || state.richness ||
      ["all", "priority", "today", "newest", "bright", "unclassified"].indexOf(state.preset) === -1);
  }
  function skyRows() {
    if (!window.CTASCatalogModel) return [];
    var rows = state.completeCatalogLoaded || !state.snapshot.sky || skyNeedsCompleteCatalog()
      ? filteredRows() : window.CTASCatalogModel.filteredCandidates(state.skyCandidates, currentFilters(), Date.now());
    return window.CTASCatalogModel.skyCandidates(rows, state.skyDays, Date.now());
  }
  function mollweide(ra, dec, width, height) {
    var longitude = (180 - Number(ra)) * Math.PI / 180, latitude = Number(dec) * Math.PI / 180, theta = latitude;
    for (var index = 0; index < 8; index += 1) {
      var denominator = 2 + 2 * Math.cos(2 * theta);
      if (Math.abs(denominator) < 1e-7) break;
      theta -= (2 * theta + Math.sin(2 * theta) - Math.PI * Math.sin(latitude)) / denominator;
    }
    var margin = 18, sx = (width - margin * 2) / (4 * Math.SQRT2), sy = (height - margin * 2) / (2 * Math.SQRT2);
    return {x: width / 2 + (2 * Math.SQRT2 / Math.PI) * longitude * Math.cos(theta) * sx,
      y: height / 2 - Math.SQRT2 * Math.sin(theta) * sy};
  }
  function magnitudeColor(value) {
    var magnitude = Number(value);
    if (!finiteNumber(value)) return "#a9b3c7";
    var t = Math.max(0, Math.min(1, (magnitude - 13) / 10));
    var stops = [[255, 211, 105], [88, 210, 226], [132, 94, 247]];
    var a = t < 0.5 ? stops[0] : stops[1], b = t < 0.5 ? stops[1] : stops[2], u = t < 0.5 ? t * 2 : (t - 0.5) * 2;
    return "rgb(" + a.map(function (value_, i) { return Math.round(value_ + (b[i] - value_) * u); }).join(",") + ")";
  }
  function emphasizedEventId() {
    return state.focusedEventId || state.hoveredEventId ||
      (state.activeSummary && state.activeSummary.event_id) ||
      (state.skySelected && state.skySelected.event_id) || null;
  }
  function repaintCandidateLinks(redrawSky) {
    var eventId = emphasizedEventId();
    var unchanged = eventId === state.linkedHighlightId;
    state.linkedHighlightId = eventId;
    Array.prototype.forEach.call(document.querySelectorAll("[data-candidate-id]"), function (element) {
      element.classList.toggle("is-candidate-emphasized", Boolean(eventId && element.getAttribute("data-candidate-id") === eventId));
      element.classList.toggle("is-active-candidate", Boolean(state.activeSummary && element.getAttribute("data-candidate-id") === state.activeSummary.event_id));
    });
    if (!unchanged || redrawSky === true) { if (redrawSky !== false) drawSky(); }
  }
  function drawCurve(context, samples, project) {
    context.beginPath();
    samples.forEach(function (sample, index) {
      var point = project(sample); if (!index) context.moveTo(point.x, point.y); else context.lineTo(point.x, point.y);
    });
    context.stroke();
  }
  function drawSky() {
    if (!el.sky || !el.skyStage || el.skyStage.offsetParent === null) return;
    var width = Math.max(1, Math.floor(el.skyStage.getBoundingClientRect().width));
    var height = Math.max(260, Math.min(520, Math.round(width * 0.5)));
    var ratio = Math.min(window.devicePixelRatio || 1, 2);
    el.sky.width = width * ratio; el.sky.height = height * ratio; el.sky.style.height = height + "px";
    var context = el.sky.getContext("2d"); context.scale(ratio, ratio); context.clearRect(0, 0, width, height);
    var margin = 18;
    context.fillStyle = "#07101d"; context.strokeStyle = "rgba(184,200,223,.34)"; context.lineWidth = 1;
    context.beginPath(); context.ellipse(width / 2, height / 2, (width - margin * 2) / 2, (height - margin * 2) / 2, 0, 0, Math.PI * 2); context.fill(); context.stroke();
    context.save(); context.beginPath(); context.ellipse(width / 2, height / 2, (width - margin * 2) / 2, (height - margin * 2) / 2, 0, 0, Math.PI * 2); context.clip();
    context.strokeStyle = "rgba(184,200,223,.16)";
    [-60, -30, 0, 30, 60].forEach(function (dec) {
      var samples = []; for (var ra = 0; ra <= 360; ra += 4) samples.push({ra: ra, dec: dec});
      drawCurve(context, samples, function (sample) { return mollweide(sample.ra, sample.dec, width, height); });
    });
    for (var meridian = 0; meridian < 360; meridian += 30) {
      var meridianSamples = []; for (var d = -89; d <= 89; d += 3) meridianSamples.push({ra: meridian, dec: d});
      drawCurve(context, meridianSamples, function (sample) { return mollweide(sample.ra, sample.dec, width, height); });
    }
    context.restore();
    var rows = skyRows();
    state.skyPoints = rows.map(function (candidate) {
      var point = mollweide(candidate.ra_deg, candidate.dec_deg, width, height); point.candidate = candidate; return point;
    });
    state.skyPoints.forEach(function (point) {
      var selected = state.skySelected && state.skySelected.event_id === point.candidate.event_id;
      var emphasized = state.linkedHighlightId === point.candidate.event_id;
      if (emphasized) {
        context.beginPath(); context.arc(point.x, point.y, selected ? 10 : 8, 0, Math.PI * 2);
        context.strokeStyle = "rgba(255,255,255,.9)"; context.lineWidth = 1.4; context.stroke();
      }
      context.beginPath(); context.arc(point.x, point.y, selected ? 6.5 : emphasized ? 5.4 : 4.2, 0, Math.PI * 2);
      context.fillStyle = magnitudeColor(point.candidate.discovery_magnitude); context.fill();
      context.strokeStyle = selected ? "#fff" : "rgba(255,255,255,.56)"; context.lineWidth = selected ? 2.2 : 0.7; context.stroke();
    });
    var windowLabel = state.skyDays === 1 ? "24 hours" : state.skyDays === 7 ? "week" : state.skyDays === 30 ? "month" : state.skyDays === 90 ? "90 days" : "retained catalog window";
    var skyMessage = rows.length.toLocaleString() + " candidates with coordinates reported in the " + windowLabel + ".";
    if (!state.completeCatalogLoaded && skyNeedsCompleteCatalog()) skyMessage += " Summary-only until the complete catalog is loaded for these filters.";
    if (el.skyCount.textContent !== skyMessage) el.skyCount.textContent = skyMessage;
    el.sky.setAttribute("aria-label", "Interactive all-sky map of " + rows.length + " CTAS candidates; use the synchronized accessible list or arrow keys and Enter.");
    if (el.skyAccessible) {
      var options = '<option value="">Choose a plotted candidate…</option>' + rows.map(function (candidate) {
        return '<option value="' + esc(candidate.event_id) + '">' + esc(candidate.name + " — " + (candidate.classification || "Unclassified") + " — " + sexagesimal(candidate.ra_deg, candidate.dec_deg) + " — magnitude " + (num(candidate.discovery_magnitude, 2) || "unknown")) + "</option>";
      }).join("");
      if (el.skyAccessible.dataset.options !== options) { el.skyAccessible.innerHTML = options; el.skyAccessible.dataset.options = options; }
      if (state.skySelected && rows.some(function (candidate) { return candidate.event_id === state.skySelected.event_id; })) el.skyAccessible.value = state.skySelected.event_id;
    }
  }
  function nearestSkyPoint(event) {
    var rect = el.sky.getBoundingClientRect(), x = event.clientX - rect.left, y = event.clientY - rect.top;
    var best = null, distanceBest = 100;
    state.skyPoints.forEach(function (point) {
      var distance = Math.pow(point.x - x, 2) + Math.pow(point.y - y, 2);
      if (distance < distanceBest) { distanceBest = distance; best = point; }
    });
    return best && distanceBest <= 100 ? {point: best, x: x, y: y} : null;
  }
  function selectSky(candidate, open, opener) {
    state.skySelected = candidate;
    state.skyKeyboardIndex = state.skyPoints.map(function (point) { return point.candidate.event_id; }).indexOf(candidate.event_id);
    repaintCandidateLinks();
    if (open) openResolvedCandidate(candidate.event_id, true, opener, false);
  }
  function bindSky() {
    Array.prototype.forEach.call(document.querySelectorAll("[data-sky-days]"), function (button) {
      button.addEventListener("click", function () {
        state.skyDays = Number(button.getAttribute("data-sky-days")); state.skySelected = null; state.skyKeyboardIndex = -1;
        Array.prototype.forEach.call(document.querySelectorAll("[data-sky-days]"), function (item) {
          var active = item === button; item.classList.toggle("is-active", active); item.setAttribute("aria-pressed", active ? "true" : "false");
        });
        drawSky(); syncFilterRoute();
        if (state.skyDays > skyRowsDays() && !state.completeCatalogLoaded) loadCompleteCatalog().catch(function () {});
      });
    });
    if (!el.sky) return;
    el.sky.addEventListener("pointermove", function (event) {
      var hit = nearestSkyPoint(event);
      if (!hit) { el.skyTip.hidden = true; el.sky.style.cursor = "default"; state.hoveredEventId = null; repaintCandidateLinks(); return; }
      var candidate = hit.point.candidate; el.sky.style.cursor = "pointer"; el.skyTip.hidden = false;
      if (state.hoveredEventId !== candidate.event_id) { state.hoveredEventId = candidate.event_id; repaintCandidateLinks(); }
      el.skyTip.style.left = Math.min(hit.x + 14, el.sky.clientWidth - 220) + "px"; el.skyTip.style.top = Math.max(8, hit.y - 64) + "px";
      el.skyTip.innerHTML = "<strong>" + window.CTASPresentation.thumbnail(candidate) + esc(candidate.name) + "</strong><span>" + esc(window.CTASPresentation.classInfo(candidate).physical || (window.CTASPresentation.classInfo(candidate).alert ? "Alert: "+window.CTASPresentation.classInfo(candidate).alert : "Unclassified")) +
        " · reported mag " + esc(num(candidate.discovery_magnitude, 2) || "unknown") + "</span><span>" + esc(sexagesimal(candidate.ra_deg, candidate.dec_deg)) + "</span><span>Click to open the dossier and comparison controls</span>";
    });
    el.sky.addEventListener("pointerleave", function () { el.skyTip.hidden = true; state.hoveredEventId = null; repaintCandidateLinks(); });
    el.sky.addEventListener("click", function (event) { var hit = nearestSkyPoint(event); if (hit) selectSky(hit.point.candidate, true, el.sky); });
    el.sky.addEventListener("keydown", function (event) {
      var keys = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "Enter", " "];
      if (!state.skyPoints.length || keys.indexOf(event.key) === -1) return;
      event.preventDefault();
      if (event.key === "Enter" || event.key === " ") {
        if (state.skyKeyboardIndex < 0) state.skyKeyboardIndex = 0;
        selectSky(state.skyPoints[state.skyKeyboardIndex].candidate, true, el.sky); return;
      }
      if (event.key === "Home") state.skyKeyboardIndex = 0;
      else if (event.key === "End") state.skyKeyboardIndex = state.skyPoints.length - 1;
      else {
        var direction = event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 1;
        state.skyKeyboardIndex = (state.skyKeyboardIndex + direction + state.skyPoints.length) % state.skyPoints.length;
      }
      selectSky(state.skyPoints[state.skyKeyboardIndex].candidate, false);
      el.skyCount.textContent = "Selected " + state.skySelected.name + ". Press Enter to open the complete public record.";
    });
    if (el.skyAccessible) el.skyAccessible.addEventListener("change", function () {
      var candidate = state.skyPoints.map(function (point) { return point.candidate; }).find(function (row) { return row.event_id === el.skyAccessible.value; });
      if (candidate) selectSky(candidate, true, el.skyAccessible);
    });
    var timer;
    window.addEventListener("resize", function () { clearTimeout(timer); timer = setTimeout(drawSky, 120); });
  }

  function getJSON(name, attempts) {
    attempts = attempts === undefined ? 3 : attempts;
    return fetch(DATA_DIR + name, {cache: "no-cache"}).then(function (response) {
      if (!response.ok) throw new Error(name + " returned HTTP " + response.status);
      return response.json();
    }).catch(function (error) {
      if (attempts <= 1) throw error;
      return new Promise(function (resolve) { setTimeout(resolve, (4 - attempts) * 350); })
        .then(function () { return getJSON(name, attempts - 1); });
    });
  }
  function sha256Hex(bytes) {
    if (!window.crypto || !window.crypto.subtle) return Promise.reject(new Error("This browser cannot verify SHA-256 detail-shard integrity."));
    return window.crypto.subtle.digest("SHA-256", bytes).then(function (digest) {
      return Array.prototype.map.call(new Uint8Array(digest), function (value) { return value.toString(16).padStart(2, "0"); }).join("");
    });
  }
  function assertCurrentRelease(epoch) {
    if (epoch !== state.releaseEpoch) throw new Error("The catalog release changed while this request was loading. Please retry.");
  }
  function ensureCatalogManifest() {
    if (state.catalogManifest) return Promise.resolve(state.catalogManifest);
    if (!state.catalogManifestPromise) {
      var epoch = state.releaseEpoch;
      state.catalogManifestPromise = getJSON("candidate-chunks/manifest.json").then(function (manifest) {
        assertCurrentRelease(epoch);
        if (!manifest || manifest.catalog_content_checksum_sha256 !== (state.snapshot || {}).catalog_content_checksum_sha256) {
          throw new Error("The detail manifest belongs to a different catalog release. Refresh after publication finishes.");
        }
        if (manifest.parts !== undefined && !Array.isArray(manifest.parts)) throw new Error("The detail manifest has invalid supplemental parts.");
        state.catalogManifest = manifest;
        renderCatalogDownloads();
        return manifest;
      }).catch(function (error) {
        if (epoch === state.releaseEpoch) state.catalogManifestPromise = null;
        throw error;
      });
    }
    return state.catalogManifestPromise;
  }
  function chunkMetadata(path) {
    var rows = (state.catalogManifest || {}).chunks || [];
    return rows.find(function (row) { return text(row.path).replace(/^ctas\/data\//, "") === path; });
  }
  function trackApplicationHeaderHeight() {
    // The CTAS bar sticks below the global site header rather than underneath
    // it. The header's height changes with viewport width, so measure it
    // rather than freezing a number that is wrong on the next breakpoint.
    // The shared site header (assets/partials/header.html) scrolls away on this
    // page, so the bar sticks at the top (ctas.css sets the height to 0).
    var header = document.querySelector(".jm-header");
    if (!header || ["sticky", "fixed"].indexOf(getComputedStyle(header).position) === -1) return;
    function apply() {
      var height = Math.round(header.getBoundingClientRect().height);
      if (height > 0) {
        document.documentElement.style.setProperty("--ctas-app-header-height", height + "px");
      }
    }
    apply();
    if (window.ResizeObserver) new ResizeObserver(apply).observe(header);
    window.addEventListener("resize", apply, {passive: true});
  }
  function loadCompleteCatalog() {
    // The first screen holds the Top 100 per channel and the last 24 hours.
    // Everything else arrives only here, in bounded checksum-bound pages, so a
    // reader who never asks never downloads the complete catalog.
    if (state.completeCatalogPromise) return state.completeCatalogPromise;
    var release = (state.snapshot || {}).catalog_content_checksum_sha256;
    var epoch = state.releaseEpoch;
    state.completeCatalogPromise = getJSON("catalog-pages/manifest.json").then(function (manifest) {
      assertCurrentRelease(epoch);
      if (!manifest || manifest.catalog_content_checksum_sha256 !== release) {
        throw new Error("The catalog pages belong to a different release. Refresh after publication finishes.");
      }
      var pages = Array.isArray(manifest.pages) ? manifest.pages : [];
      if (!pages.length) throw new Error("The catalog page manifest lists no pages.");
      var columns = manifest.candidate_columns, loaded = 0;
      function report() {
        assertCurrentRelease(epoch);
        if (el.completeStatus) {
          el.completeStatus.textContent = "Loading complete catalog… page " + loaded + " of " + pages.length + ".";
        }
      }
      report();
      return pages.reduce(function (chain, row) {
        return chain.then(function (collected) {
          var path = "catalog-pages/" + String(row.page).padStart(4, "0") + ".json";
          return fetch(DATA_DIR + path, {cache: "no-cache"}).then(function (response) {
            if (!response.ok) throw new Error(path + " returned HTTP " + response.status);
            return response.arrayBuffer();
          }).then(function (bytes) {
            if (bytes.byteLength !== Number(row.bytes)) throw new Error("Catalog page " + row.page + " byte length does not match its manifest.");
            return sha256Hex(bytes).then(function (checksum) {
              if (checksum !== row.sha256) throw new Error("Catalog page " + row.page + " SHA-256 does not match its manifest.");
              var document_ = JSON.parse(new TextDecoder("utf-8", {fatal: true}).decode(bytes));
              loaded += 1; report();
              return collected.concat(window.CTASCatalogModel.inflateBootstrap({
                candidate_columns: columns, candidate_rows: document_.candidate_rows
              }));
            });
          });
        });
      }, Promise.resolve([])).then(function (all) {
        assertCurrentRelease(epoch);
        if (all.length !== Number(manifest.candidate_count) || new Set(all.map(function (candidate) { return candidate.event_id; })).size !== all.length) {
          throw new Error("The complete catalog count or event identities do not match its manifest.");
        }
        var byId = {};
        state.candidates.forEach(function (candidate) { byId[candidate.event_id] = candidate; });
        all.forEach(function (candidate) { byId[candidate.event_id] = candidate; });
        state.candidates = Object.keys(byId).map(function (key) { return byId[key]; });
        state.completeCatalogLoaded = true;
        if (el.completeStatus) {
          el.completeStatus.textContent = "Complete catalog loaded: " + state.candidates.length.toLocaleString() + " retained records.";
        }
        if (el.loadComplete) { el.loadComplete.disabled = true; el.loadComplete.textContent = "Complete catalog loaded"; }
        populateFilters(); restoreFiltersFromRoute(); renderOverview(); renderTable(); drawSky();
        window.dispatchEvent(new CustomEvent("ctas:catalog-loaded", {detail: {candidates: state.candidates}}));
        return state.candidates;
      });
    }).catch(function (error) {
      if (epoch === state.releaseEpoch) {
        state.completeCatalogPromise = null;
        if (el.loadComplete) el.loadComplete.disabled = false;
        if (el.completeStatus) el.completeStatus.textContent = "The complete catalog could not be loaded: " + (error.message || "unknown error") + " The records already shown remain usable.";
      }
      throw error;
    });
    return state.completeCatalogPromise;
  }
  function loadSourceMatrixPatterns() {
    if (!state.sourceMatrixPatternsPromise) {
      var epoch = state.releaseEpoch;
      state.sourceMatrixPatternsPromise = getJSON("source-matrix-patterns.json").then(function (document_) {
        assertCurrentRelease(epoch);
        if (document_ && document_.catalog_content_checksum_sha256 !== (state.snapshot || {}).catalog_content_checksum_sha256) {
          throw new Error("Source-matrix patterns belong to a different catalog release.");
        }
        state.sourceMatrixPatterns = (document_ || {}).patterns || {};
        return state.sourceMatrixPatterns;
      }).catch(function (error) {
        if (epoch === state.releaseEpoch) state.sourceMatrixPatternsPromise = null;
        throw error;
      });
    }
    return state.sourceMatrixPatternsPromise;
  }
  // How this deployment serves dossier chunks: "gzip" on GitHub Pages, "identity" in a
  // checkout of main. A missing or unreadable descriptor means plain JSON.
  function chunkDescriptor() {
    if (!state.chunkDescriptorPromise) {
      state.chunkDescriptorPromise = fetch("ctas/delivery.json", {cache: "no-cache"}).then(function (response) {
        return response.ok ? response.json() : null;
      }).catch(function () { return null; });
    }
    return state.chunkDescriptorPromise;
  }
  function chunkEncoding() {
    if (!state.chunkEncodingPromise) {
      state.chunkEncodingPromise = chunkDescriptor().then(function (descriptor) {
        state.chunkDeliveryValue = window.CTASChunkLoader.chunkDelivery(descriptor);
        return window.CTASChunkLoader.chunkEncoding(descriptor);
      });
    }
    return state.chunkEncodingPromise;
  }
  // Where the dossier roots and parts are read from (delivery batch): the release's data
  // commit on raw.githubusercontent.com when ctas/delivery.json names it, else this site.
  function chunkDelivery() {
    return chunkEncoding().then(function () { return state.chunkDeliveryValue; });
  }
  function loadChunk(path) {
    if (!state.chunks[path]) {
      var epoch = state.releaseEpoch;
      function checkRelease() { assertCurrentRelease(epoch); }
      function readBytes(publicPath) {
        checkRelease();
        if (!safeCatalogDownloadPath(publicPath)) return Promise.reject(new Error("Invalid candidate data path."));
        if (!window.CTASChunkLoader) return Promise.reject(new Error("The candidate data loader is unavailable. Refresh to load the current application."));
        return chunkDelivery().then(function (delivery) {
          checkRelease();
          return window.CTASChunkLoader.fetchChunk(publicPath, delivery, undefined, DATA_DIR);
        }).then(function (bytes) { checkRelease(); return bytes; });
      }
      state.chunks[path] = ensureCatalogManifest().then(function (manifest) {
        checkRelease();
        var metadata = chunkMetadata(path);
        if (!metadata) throw new Error("The release manifest does not bind this detail shard.");
        if (!window.CTASChunkLoader) throw new Error("The candidate data loader is unavailable. Refresh to load the current application.");
        return readBytes(metadata.path).then(function (bytes) {
          checkRelease();
          return window.CTASChunkLoader.decode(bytes, metadata, manifest.parts === undefined ? [] : manifest.parts,
            readBytes, sha256Hex, checkRelease);
        }).then(function (document_) {
          checkRelease();
          return loadSourceMatrixPatterns().then(function (patterns) {
            checkRelease();
            document_.candidates.forEach(function (candidate) {
              candidate.source_matrix = window.CTASCatalogModel.expandSourceMatrix(candidate.source_matrix, patterns);
            });
            return document_;
          });
        });
      }).catch(function (error) { if (epoch === state.releaseEpoch) delete state.chunks[path]; throw error; });
    }
    return state.chunks[path];
  }
  function applyAliasIndex(document_) {
    if (!document_ || document_.catalog_content_checksum_sha256 !== (state.snapshot || {}).catalog_content_checksum_sha256) {
      throw new Error("Alias index belongs to a different catalog release.");
    }
    var columns = document_.columns || [], rows = document_.rows || [], byId = {};
    if (!Array.isArray(columns) || !Array.isArray(rows) || columns.indexOf("event_id") === -1) throw new Error("Alias index table is invalid.");
    rows.forEach(function (values) {
      if (!Array.isArray(values) || values.length !== columns.length) throw new Error("Alias index row width is invalid.");
      var row = {}; columns.forEach(function (column, index) { row[column] = values[index]; });
      (byId[row.event_id] = byId[row.event_id] || []).push({source_key: row.source_key, source: row.source_key,
        designation: row.designation, ambiguous: Boolean(row.ambiguous)});
    });
    state.candidates.forEach(function (candidate) {
      candidate.designations = byId[candidate.event_id] || [];
      candidate.search_aliases = candidate.designations.map(function (row) { return row.designation; });
    });
    state.aliasIndex = document_;
  }
  function ensureAliasIndex() {
    if (state.aliasIndex) return Promise.resolve(state.aliasIndex);
    var epoch = state.releaseEpoch;
    if (!state.aliasPromise) state.aliasPromise = getJSON("alias-index.json", 2).then(function (document_) {
      assertCurrentRelease(epoch);
      applyAliasIndex(document_); return document_;
    }).catch(function (error) { if (epoch === state.releaseEpoch) state.aliasPromise = null; throw error; });
    return state.aliasPromise;
  }
  function legacyCandidateFromHash() {
    var match = window.location.hash.match(/^#candidate=(.+)$/);
    if (!match) return null;
    try { return decodeURIComponent(match[1]); } catch (_) { return null; }
  }
  function candidateRoute(summary, view, band) {
    var url = new URL(window.location.href);
    if (text(url.searchParams.get("event")).toLowerCase() !== summary.event_id) url.searchParams.delete("at");
    ["alias", "source", "candidate"].forEach(function (key) { url.searchParams.delete(key); });
    url.searchParams.set("event", summary.event_id);
    if (view) url.searchParams.set("view", view); else url.searchParams.delete("view");
    if (band && band !== "*") url.searchParams.set("band", band); else url.searchParams.delete("band");
    url.hash = "dossier";
    return url.pathname + (url.searchParams.toString() ? "?" + url.searchParams.toString() : "") + url.hash;
  }
  function setCandidateRoute(summary, replace) {
    var view = new URL(window.location.href).searchParams.get("view") || "";
    var band = state.photBand[summary.event_id] || new URL(window.location.href).searchParams.get("band") || "*";
    var target = candidateRoute(summary, view, band);
    if (window.location.pathname + window.location.search + window.location.hash === target) return;
    history[replace ? "replaceState" : "pushState"](null, "", target);
  }
  function routeMatches() {
    var url = new URL(window.location.href), eventId = url.searchParams.get("event");
    if (eventId) return {kind: "event UUID", value: eventId, matches: state.candidates.filter(function (candidate) { return candidate.event_id === eventId; })};
    var alias = url.searchParams.get("alias"), source = url.searchParams.get("source");
    var legacy = legacyCandidateFromHash();
    if (!alias && legacy) alias = legacy;
    if (!alias) return {kind: null, value: null, matches: []};
    var normalized = alias.toLowerCase();
    var matches = state.candidates.filter(function (candidate) {
      if (!source && text(candidate.name).toLowerCase() === normalized) return true;
      return (candidate.designations || []).some(function (row) {
        return text(row.designation).toLowerCase() === normalized && (!source || text(row.source_key).toLowerCase() === source.toLowerCase());
      });
    });
    return {kind: source ? "provider-scoped alias" : "unscoped alias", value: alias, source: source, matches: matches};
  }
  function revealFragment(hash) {
    var fragment = String(hash || window.location.hash || "").replace(/^#/, "");
    if (!fragment || fragment.indexOf("candidate=") === 0) return;
    try { fragment = decodeURIComponent(fragment); } catch (_) { return; }
    var target = document.getElementById(fragment);
    if (!target) return;
    if (target.tagName === "DETAILS") target.open = true;
    var parent = target.parentElement && target.parentElement.closest("details");
    while (parent) {
      parent.open = true;
      parent = parent.parentElement && parent.parentElement.closest("details");
    }
  }
  function focusDossierTarget() {
    var target = el.workspace.querySelector("[data-dossier-focus]");
    if (target && typeof target.focus === "function") target.focus({preventScroll: true});
  }
  function rememberCandidateOpener(opener, summary) {
    var eventId = opener && opener.getAttribute && opener.getAttribute("data-open-event");
    state.activeOpener = {
      element: opener || null,
      elementId: opener && opener.id || null,
      eventId: eventId || summary && summary.event_id || null
    };
  }
  function restoreCandidateOpener(opener, summary) {
    opener = opener || {};
    var target = opener.element && document.contains(opener.element) ? opener.element : null;
    if (!target && opener.elementId) target = document.getElementById(opener.elementId);
    if (!target && (opener.eventId || summary && summary.event_id)) {
      target = document.querySelector('[data-open-event="' + CSS.escape(opener.eventId || summary.event_id) + '"]');
    }
    if (!target) target = el.q || document.getElementById("ranked-title");
    if (target && typeof target.focus === "function") {
      if (!target.matches("button, a, input, select, textarea, [tabindex]")) target.setAttribute("tabindex", "-1");
      target.focus({preventScroll: true});
    }
  }
  function renderAliasAmbiguity(route) {
    state.activeSummary = null; state.activeDetail = null; el.workspace.hidden = false;
    el.workspace.innerHTML = '<div class="ctas-ambiguity"><p class="eyebrow">Explicit identity ambiguity</p><h3 tabindex="-1" data-dossier-focus>' + esc(route.value || "Candidate identifier") +
      '</h3><p>' + esc(route.matches.length ? "This unscoped identifier matches more than one stable CTAS event. Choose a UUID; CTAS will not guess." : "No public candidate matches this exact identifier in the loaded snapshot.") +
      '</p>' + (route.matches.length ? '<ul>' + route.matches.map(function (candidate) {
        var aliases = (candidate.designations || []).map(function (row) { return row.source_key + ":" + row.designation; }).join(" · ");
        return '<li><button type="button" data-open-event="' + esc(candidate.event_id) + '"><strong>' + window.CTASPresentation.thumbnail(candidate) + esc(candidate.name) +
          '</strong><span>' + esc(candidate.event_id) + '</span><small>' + esc(aliases || "No source alias") + '</small></button></li>';
      }).join("") + '</ul>' : "") + '<button type="button" data-close-candidate>Close</button></div>';
    focusDossierTarget();
  }
  function restoreDossierView(candidate) {
    var url = new URL(window.location.href), view = url.searchParams.get("view"), band = url.searchParams.get("band");
    if (band) state.photBand[candidate.event_id] = band;
    if (view) {
      var panel = el.workspace.querySelector('[data-dossier-view="' + CSS.escape(view) + '"]');
      if (panel && panel.tagName === "DETAILS") panel.open = true;
    }
  }
  function openCandidate(summary, scroll, opener, replaceRoute, quietRefresh) {
    if (!summary || !summary.detail_chunk) return;
    var request = ++state.routeRequest;
    var focusReplacement = !quietRefresh || el.workspace.contains(document.activeElement);
    if (opener) rememberCandidateOpener(opener, summary);
    else if (!state.activeOpener) rememberCandidateOpener(null, summary);
    state.activeSummary = summary; state.activeDetail = null; repaintCandidateLinks(); setCandidateRoute(summary, Boolean(replaceRoute));
    var requestedBand = new URL(window.location.href).searchParams.get("band");
    if (requestedBand) state.photBand[summary.event_id] = requestedBand;
    var requestedEventId = summary.event_id, epoch = state.releaseEpoch;
    el.workspace.hidden = false;
    el.workspace.innerHTML = '<div class="ctas-loading" role="status" aria-live="polite" tabindex="-1" data-dossier-focus><strong>Loading ' + esc(summary.name) + '…</strong><span>Fetching its checksum-bound public evidence shard.</span><button type="button" data-close-candidate>Close</button></div>';
    if (scroll && !(window.matchMedia && window.matchMedia("(min-width: 961px)").matches)) el.workspace.scrollIntoView({behavior: reducedMotion() ? "auto" : "smooth", block: "start"});
    if (focusReplacement) focusDossierTarget();
    Promise.all([loadChunk(summary.detail_chunk), loadDeferredModules()]).then(function (results) {
      var document_ = results[0];
      if (request !== state.routeRequest || epoch !== state.releaseEpoch || !state.activeSummary || state.activeSummary.event_id !== requestedEventId || el.workspace.hidden) return;
      var detail = (document_.candidates || []).find(function (candidate) { return candidate.event_id === summary.event_id; });
      if (!detail) throw new Error("Candidate was not found in its published detail shard.");
      state.activeDetail = detail; el.workspace.innerHTML = renderDetails(detail); restoreDossierView(detail);
      document.title = text(summary.name) + " · CTAS · Jack McGuire";
      // Page audit item 4: a deep link opened on a phone lands on the dossier, not 2,000+ px above it.
      if (state.scrollAfterLoad) {
        state.scrollAfterLoad = false;
        if (!(window.matchMedia && window.matchMedia("(min-width: 961px)").matches)) el.workspace.scrollIntoView({behavior: "auto", block: "start"});
      }
      window.dispatchEvent(new CustomEvent("ctas:candidate-opened", {detail: {candidate: detail, summary: summary}}));
      if (focusReplacement) focusDossierTarget();
    }).catch(function (error) {
      if (request !== state.routeRequest || epoch !== state.releaseEpoch || !state.activeSummary || state.activeSummary.event_id !== requestedEventId || el.workspace.hidden) return;
      state.scrollAfterLoad = false;
      el.workspace.innerHTML = '<div class="ctas-empty ctas-empty--error"><h3 tabindex="-1" data-dossier-focus>Candidate details could not be loaded</h3><p>' +
        esc(error.message) + '</p><button type="button" data-retry-candidate>Retry this record</button><button type="button" data-close-candidate>Close</button></div>';
      if (focusReplacement) focusDossierTarget();
    });
  }
  function closeCandidate() {
    state.routeRequest += 1;
    var opener = state.activeOpener, summary = state.activeSummary;
    state.activeSummary = null; state.activeDetail = null; el.workspace.hidden = true; el.workspace.innerHTML = ""; repaintCandidateLinks();
    document.title = BASE_TITLE;
    window.dispatchEvent(new CustomEvent("ctas:candidate-closed"));
    var url = new URL(window.location.href);
    ["event", "view", "band", "alias", "source", "candidate", "at"].forEach(function (key) { url.searchParams.delete(key); });
    url.hash = "ranked-candidates";
    history.pushState(null, "", url.pathname + (url.searchParams.toString() ? "?" + url.searchParams.toString() : "") + url.hash);
    state.activeOpener = null;
    restoreCandidateOpener(opener, summary);
  }
  function clearCandidateForHistoryNavigation() {
    state.routeRequest += 1;
    state.activeSummary = null;
    state.activeDetail = null;
    state.activeOpener = null;
    state.exportBusy = false;
    document.title = BASE_TITLE;
    el.workspace.hidden = true;
    el.workspace.innerHTML = "";
    repaintCandidateLinks();
  }
  function openRouteCandidate(scroll, quietRefresh) {
    var route = routeMatches();
    if (!route.kind) return false;
    if (route.kind === "event UUID") { openResolvedCandidate(route.value, scroll, null, true, quietRefresh); return true; }
    openByName(route.value, route.source, scroll, true, quietRefresh); return true;
  }
  function reconcileHistoryRoute() {
    restoreFiltersFromRoute();
    renderTable(); renderStream(); drawSky();
    var route = routeMatches();
    if (!route.kind) {
      clearCandidateForHistoryNavigation();
      revealFragment();
      return;
    }
    if (legacyCandidateFromHash() || window.location.hash === "#dossier") {
      openRouteCandidate(false);
      return;
    }
    revealFragment();
  }

  function populateFilters() {
    function fill(select, key, blank) {
      if (!select) return; var values = {};
      state.candidates.forEach(function (candidate) { if (candidate[key]) values[candidate[key]] = true; });
      select.innerHTML = '<option value="">' + blank + "</option>" + Object.keys(values).sort().map(function (value) {
        return '<option value="' + esc(value) + '">' + esc(value) + "</option>";
      }).join("");
    }
    fill(el.cls, "classification", "All labels"); fill(el.msg, "primary_messenger", "All messengers");
    fill(el.stat, "status", "All statuses"); fill(el.survey, "discovery_survey", "All surveys");
  }
  function restoreFiltersFromRoute() {
    if (!window.CTASCatalogModel) return;
    var filters = window.CTASCatalogModel.parseFilters(new URL(window.location.href).searchParams);
    state.q = filters.q; state.cls = filters.class[0] || ""; state.msg = filters.msg[0] || "";
    state.stat = filters.status[0] || ""; state.survey = filters.survey[0] || "";
    state.from = filters.from; state.to = filters.to; state.magMin = filters.magMin; state.magMax = filters.magMax;
    state.scoreMin = filters.scoreMin; state.scoreMax = filters.scoreMax; state.spectrum = filters.spectrum;
    state.conflict = filters.conflict; state.lcfit = filters.lcfit || ""; state.broker = filters.broker || ""; state.host = filters.host || ""; state.prior = filters.prior || ""; state.unusual = filters.unusual || ""; state.richness = filters.richness; state.preset = filters.preset || "all";
    state.coneRa = filters.coneRa; state.coneDec = filters.coneDec; state.coneRadius = filters.coneRadius;
    if (filters.window && isFinite(Number(filters.window))) state.skyDays = Number(filters.window);
    var values = [[el.q, state.q], [el.cls, state.cls], [el.msg, state.msg], [el.stat, state.stat], [el.survey, state.survey],
      [el.from, state.from], [el.to, state.to], [el.scoreMin, state.scoreMin], [el.scoreMax, state.scoreMax], [el.magMax, state.magMax],
      [el.spectrum, state.spectrum], [el.conflict, state.conflict], [el.lcfit, state.lcfit], [el.broker, state.broker], [el.host, state.host], [el.prior, state.prior], [el.unusual, state.unusual], [el.richness, state.richness], [el.coneRa, state.coneRa],
      [el.coneDec, state.coneDec], [el.coneRadius, state.coneRadius]];
    values.forEach(function (pair) { if (pair[0]) pair[0].value = pair[1] === null || pair[1] === undefined ? "" : pair[1]; });
    Array.prototype.forEach.call(document.querySelectorAll("[data-preset]"), function (button) {
      var active = button.getAttribute("data-preset") === state.preset; button.classList.toggle("is-active", active); button.setAttribute("aria-pressed", active ? "true" : "false");
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-sky-days]"), function (button) {
      var active = Number(button.getAttribute("data-sky-days")) === state.skyDays; button.classList.toggle("is-active", active); button.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }
  function clearFilters() {
    state.q = state.cls = state.msg = state.stat = state.survey = state.from = state.to = state.spectrum = state.conflict = state.lcfit = state.broker = state.host = state.prior = state.unusual = state.richness = "";
    state.magMin = state.magMax = state.scoreMin = state.scoreMax = state.coneRa = state.coneDec = state.coneRadius = null;
    state.preset = "all"; state.sortKey = "ctas_score"; state.sortDir = -1; state.shown = PAGE;
    [el.q, el.cls, el.msg, el.stat, el.survey, el.from, el.to, el.scoreMin, el.scoreMax, el.magMax, el.spectrum, el.conflict, el.lcfit, el.broker, el.host, el.prior, el.unusual, el.richness, el.coneRa, el.coneDec, el.coneRadius].forEach(function (field) { if (field) field.value = ""; });
    Array.prototype.forEach.call(document.querySelectorAll("[data-preset]"), function (button) {
      var active = button.getAttribute("data-preset") === "all"; button.classList.toggle("is-active", active); button.setAttribute("aria-pressed", active ? "true" : "false");
    });
    renderTable(); notifyFilterChange();
  }
  function updateDossierRoute(view, band) {
    if (!state.activeSummary) return;
    var url = new URL(window.location.href);
    url.searchParams.set("event", state.activeSummary.event_id);
    if (view) url.searchParams.set("view", view);
    if (band && band !== "*") url.searchParams.set("band", band); else if (band !== undefined) url.searchParams.delete("band");
    url.hash = "dossier";
    history.replaceState(null, "", url.pathname + "?" + url.searchParams.toString() + url.hash);
  }
  function downloadAstroEvidence(format, button) {
    if (!state.activeDetail || state.exportBusy) return;
    var status = el.workspace.querySelector("[data-export-status]");
    if (!window.CTASAstroEvidence) {
      if (status) status.textContent = "The AstroEvidence exporter did not load. Refresh the page and try again.";
      return;
    }
    state.exportBusy = true;
    Array.prototype.forEach.call(el.workspace.querySelectorAll("[data-export-format]"), function (item) { item.disabled = true; });
    if (status) status.textContent = "Building the checksum-bound " + format.toUpperCase() + " export…";
    window.CTASAstroEvidence.buildExportBundle(state.activeDetail, state.sourceUniverse).then(function (bundle) {
      var names = Object.keys(bundle.files), chosen;
      if (format === "manifest") chosen = bundle.manifestName;
      else chosen = names.find(function (name) { return name.endsWith("." + format); });
      if (!chosen) throw new Error("The requested export was not generated.");
      var file = bundle.files[chosen]; downloadBlob(chosen, file.content, file.contentType);
      if (status) status.textContent = "Downloaded " + chosen + ". Its checksum is recorded in the companion manifest.";
      if (button) button.textContent = "Downloaded " + format.toUpperCase();
    }).catch(function (error) {
      if (status) status.textContent = "Export failed: " + error.message;
    }).finally(function () {
      state.exportBusy = false;
      Array.prototype.forEach.call(el.workspace.querySelectorAll("[data-export-format]"), function (item) { item.disabled = false; });
    });
  }
  function rerenderForFilters() {
    state.shown = PAGE; renderTable(); notifyFilterChange();
    if (skyNeedsCompleteCatalog() && !state.completeCatalogLoaded) loadCompleteCatalog().catch(function () {});
    if (window.CTASWorkbench && window.CTASWorkbench.refreshActions) window.CTASWorkbench.refreshActions();
  }
  function inputNumber(field) { return field && field.value !== "" && isFinite(Number(field.value)) ? Number(field.value) : null; }
  function updateScoreSandbox() {
    if (!state.activeDetail || !window.CTASCatalogModel || !state.activeDetail.score_model) return;
    var overrides = {};
    Array.prototype.forEach.call(el.workspace.querySelectorAll("[data-score-sandbox]"), function (input) { overrides[input.getAttribute("data-score-sandbox")] = Number(input.value); });
    var scenario = window.CTASCatalogModel.scoreScenario(state.activeDetail.score_model, overrides);
    var output = el.workspace.querySelector("[data-score-sandbox-output]");
    if (output) output.value = num(scenario.final_score, 2);
  }
  function bindInterface() {
    if (el.q) el.q.addEventListener("input", function () {
      state.q = el.q.value; rerenderForFilters();
      if (state.q && !state.aliasIndex) ensureAliasIndex().then(rerenderForFilters).catch(function () { /* name and UUID search remain usable */ });
    });
    if (el.q) el.q.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || !text(state.q).trim()) return;
      event.preventDefault();
      var ranked = document.getElementById("ranked-candidates");
      if (ranked) ranked.scrollIntoView({behavior: reducedMotion() ? "auto" : "smooth", block: "start"});
    });
    if (el.cls) el.cls.addEventListener("change", function () { state.cls = el.cls.value; rerenderForFilters(); });
    if (el.msg) el.msg.addEventListener("change", function () { state.msg = el.msg.value; rerenderForFilters(); });
    if (el.stat) el.stat.addEventListener("change", function () { state.stat = el.stat.value; rerenderForFilters(); });
    if (el.survey) el.survey.addEventListener("change", function () { state.survey = el.survey.value; rerenderForFilters(); });
    if (el.from) el.from.addEventListener("change", function () { state.from = el.from.value; rerenderForFilters(); });
    if (el.to) el.to.addEventListener("change", function () { state.to = el.to.value; rerenderForFilters(); });
    if (el.scoreMin) el.scoreMin.addEventListener("input", function () { state.scoreMin = inputNumber(el.scoreMin); rerenderForFilters(); });
    if (el.scoreMax) el.scoreMax.addEventListener("input", function () { state.scoreMax = inputNumber(el.scoreMax); rerenderForFilters(); });
    if (el.magMax) el.magMax.addEventListener("input", function () { state.magMax = inputNumber(el.magMax); rerenderForFilters(); });
    if (el.spectrum) el.spectrum.addEventListener("change", function () { state.spectrum = el.spectrum.value; rerenderForFilters(); });
    if (el.conflict) el.conflict.addEventListener("change", function () { state.conflict = el.conflict.value; rerenderForFilters(); });
    if (el.richness) el.richness.addEventListener("change", function () { state.richness = el.richness.value; rerenderForFilters(); });
    if (el.lcfit) el.lcfit.addEventListener("change", function () { state.lcfit = el.lcfit.value; rerenderForFilters(); });
    if (el.broker) el.broker.addEventListener("change", function () { state.broker = el.broker.value; rerenderForFilters(); });
    if (el.host) el.host.addEventListener("change", function () { state.host = el.host.value; rerenderForFilters(); });
    if (el.prior) el.prior.addEventListener("change", function () { state.prior = el.prior.value; rerenderForFilters(); });
    if (el.unusual) el.unusual.addEventListener("change", function () { state.unusual = el.unusual.value; rerenderForFilters(); });
    if (el.coneRa) el.coneRa.addEventListener("input", function () { state.coneRa = inputNumber(el.coneRa); rerenderForFilters(); });
    if (el.coneDec) el.coneDec.addEventListener("input", function () { state.coneDec = inputNumber(el.coneDec); rerenderForFilters(); });
    if (el.coneRadius) el.coneRadius.addEventListener("input", function () { state.coneRadius = inputNumber(el.coneRadius); rerenderForFilters(); });
    trackApplicationHeaderHeight();
    if (el.clear) el.clear.addEventListener("click", clearFilters);
    var downloadPanel = document.getElementById("catalog-downloads");
    if (downloadPanel) {
      downloadPanel.addEventListener("toggle", function () {
        if (downloadPanel.open && !state.catalogManifest) {
          renderCatalogDownloads();
          ensureCatalogManifest().catch(function (error) {
            if (el.downloadStatus) el.downloadStatus.textContent = "The download manifest could not be loaded: " + (error.message || "unknown error");
          });
        }
      });
    }
    if (el.loadComplete) {
      el.loadComplete.addEventListener("click", function () {
        el.loadComplete.disabled = true;
        loadCompleteCatalog().catch(function () {});
      });
    }
    document.addEventListener("pointerover", function (event) {
      var row = event.target.closest && event.target.closest("[data-candidate-id]");
      if (!row || (event.relatedTarget && row.contains(event.relatedTarget))) return;
      state.hoveredEventId = row.getAttribute("data-candidate-id"); repaintCandidateLinks();
    });
    document.addEventListener("pointerout", function (event) {
      var row = event.target.closest && event.target.closest("[data-candidate-id]");
      if (!row || (event.relatedTarget && row.contains(event.relatedTarget))) return;
      state.hoveredEventId = null; repaintCandidateLinks();
    });
    document.addEventListener("focusin", function (event) {
      var row = event.target.closest && event.target.closest("[data-candidate-id]");
      if (!row) return; state.focusedEventId = row.getAttribute("data-candidate-id"); repaintCandidateLinks();
    });
    document.addEventListener("focusout", function (event) {
      var row = event.target.closest && event.target.closest("[data-candidate-id]");
      if (!row || (event.relatedTarget && row.contains(event.relatedTarget))) return;
      state.focusedEventId = null; repaintCandidateLinks();
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-preset]"), function (button) {
      button.addEventListener("click", function () {
        state.preset = button.getAttribute("data-preset") || "all"; state.shown = PAGE;
        if (["all", "priority", "needs-follow-up"].indexOf(state.preset) !== -1) { state.sortKey = "ctas_score"; state.sortDir = -1; }
        if (state.preset === "today") { state.sortKey = "discovery_time"; state.sortDir = -1; }
        if (state.preset === "newest") state.sortKey = "discovery_time";
        if (state.preset === "updated") state.sortKey = "updated_at";
        if (state.preset === "classified") state.sortKey = "latest_classification_at";
        if (state.preset === "retracted") state.sortKey = "status";
        if (state.preset === "spectra") state.sortKey = "latest_spectrum_at";
        if (state.preset === "messenger") state.sortKey = "latest_messenger_at";
        if (state.preset === "bright") { state.sortKey = "discovery_magnitude"; state.sortDir = 1; }
        Array.prototype.forEach.call(document.querySelectorAll("[data-preset]"), function (item) {
          var active = item === button; item.classList.toggle("is-active", active); item.setAttribute("aria-pressed", active ? "true" : "false");
        });
        renderTable(); notifyFilterChange();
      });
    });
    document.addEventListener("click", function (event) {
      var fragmentLink = event.target.closest('a[href^="#"]');
      if (fragmentLink) revealFragment(fragmentLink.getAttribute("href"));
      var open = event.target.closest("[data-open-event]");
      if (open) {
        openResolvedCandidate(open.getAttribute("data-open-event"), true, open, false); return;
      }
      if (event.target.closest("[data-close-candidate]")) { closeCandidate(); return; }
      if (event.target.closest("[data-retry-candidate]")) {
        if (state.activeSummary) { delete state.chunks[state.activeSummary.detail_chunk]; openCandidate(state.activeSummary, false, null, true); } return;
      }
      if (event.target.closest("[data-copy-link]") && state.activeDetail) {
        var url = new URL(candidateRoute(state.activeDetail,
          new URL(window.location.href).searchParams.get("view") || "",
          state.photBand[state.activeDetail.event_id] || "*"), window.location.origin).href;
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(url);
        event.target.closest("[data-copy-link]").textContent = "Permalink copied"; return;
      }
      if (event.target.closest("[data-download-candidate]") && state.activeDetail) {
        downloadBlob(state.activeDetail.name + "-ctas.json", JSON.stringify(state.activeDetail, null, 2) + "\n", "application/json"); return;
      }
      var plotButton = event.target.closest("[data-plot-spectrum]");
      if (plotButton && state.activeDetail) { plotSpectrum(plotButton, state.activeDetail); return; }
      var spectrumButton = event.target.closest("[data-download-spectrum]");
      if (spectrumButton && state.activeDetail) {
        var spectrumIndex = Number(spectrumButton.getAttribute("data-download-spectrum"));
        var spectrum = ((state.activeDetail.follow_up || {}).spectra || [])[spectrumIndex];
        var spectrumPoints = spectrumPreviewPoints(spectrum), spectrumFormat = spectrumButton.getAttribute("data-format") || "json";
        if (!spectrum || !spectrumPoints.length) return;
        var spectrumName = text(spectrum.file_name || spectrum.provider_spectrum_id || "spectrum-preview").replace(/[^A-Za-z0-9._-]+/g, "-");
        downloadBlob(state.activeDetail.name + "-" + spectrumName + "-preview." + spectrumFormat,
          spectrumFormat === "csv" ? rowsToCsv(spectrumPoints) : JSON.stringify(spectrumPoints, null, 2) + "\n",
          spectrumFormat === "csv" ? "text/csv;charset=utf-8" : "application/json"); return;
      }
      var evidenceButton = event.target.closest("[data-download-evidence]");
      if (evidenceButton && state.activeDetail) {
        var kind = evidenceButton.getAttribute("data-download-evidence"), rows = (state.activeDetail.follow_up || {})[kind] || [];
        var format = evidenceButton.getAttribute("data-format");
        downloadBlob(state.activeDetail.name + "-" + kind + "." + format,
          format === "csv" ? rowsToCsv(rows) : JSON.stringify(rows, null, 2) + "\n",
          format === "csv" ? "text/csv" : "application/json"); return;
      }
      var exportButton = event.target.closest("[data-export-format]");
      if (exportButton) { downloadAstroEvidence(exportButton.getAttribute("data-export-format"), exportButton); return; }
      if (event.target.closest("[data-toggle-refresh]")) {
        state.autoRefreshPaused = !state.autoRefreshPaused; renderStatus(); return;
      }
      var sort = event.target.closest("[data-sort]");
      if (sort) {
        var key = sort.getAttribute("data-sort");
        if (state.sortKey === key) state.sortDir *= -1; else { state.sortKey = key; state.sortDir = key === "name" ? 1 : -1; }
        renderTable(); return;
      }
      if (event.target.closest("#ctas-more")) { state.shown += PAGE; renderTable(); return; }
      if (event.target.closest("[data-clear-inline]")) clearFilters();
      if (event.target.closest("[data-reset-score-sandbox]") && state.activeDetail) {
        var termByCode = {}; ((state.activeDetail.score_model || {}).terms || []).forEach(function (term) { termByCode[term.code] = term.points; });
        Array.prototype.forEach.call(el.workspace.querySelectorAll("[data-score-sandbox]"), function (input) { input.value = termByCode[input.getAttribute("data-score-sandbox")] || 0; });
        updateScoreSandbox(); return;
      }
      var dossierSummary = event.target.closest("summary");
      var dossierPanel = dossierSummary && dossierSummary.parentElement && dossierSummary.parentElement.matches("[data-dossier-view]") ? dossierSummary.parentElement : null;
      if (dossierPanel) window.setTimeout(function () {
        if (dossierPanel.open) updateDossierRoute(dossierPanel.getAttribute("data-dossier-view"));
      }, 0);
    });
    document.addEventListener("change", function (event) {
      if (event.target.matches("[data-spectrum-frame], [data-spectrum-lines]")) { updateSpectrumPlot(event.target); return; }
      if (event.target.matches("[data-lc-log]")) { updateLightcurvePlot(event.target); return; }
      if (!event.target.matches("[data-phot-band]") || !state.activeDetail) return;
      state.photBand[state.activeDetail.event_id] = event.target.value;
      updateDossierRoute("photometry", event.target.value);
      var panel = el.workspace.querySelector("[data-phot-panel]");
      if (panel) {
        panel.outerHTML = renderPhotometry(state.activeDetail);
        var rebuiltPanel = el.workspace.querySelector("[data-phot-panel]"), rebuiltFilter = rebuiltPanel && rebuiltPanel.querySelector("[data-phot-band]");
        if (rebuiltPanel) rebuiltPanel.open = true;
        if (rebuiltFilter) rebuiltFilter.focus({preventScroll: true});
      }
    });
    document.addEventListener("input", function (event) { if (event.target.matches("[data-score-sandbox]")) updateScoreSandbox(); });
    window.addEventListener("hashchange", reconcileHistoryRoute);
    window.addEventListener("popstate", reconcileHistoryRoute);
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !el.workspace.hidden) closeCandidate();
    });
  }

  function applySnapshot(index, status, universe, releaseHistory, catalogManifest, cached, quietRefresh) {
    // Decode the successor completely before replacing any visible release state.
    var candidates = window.CTASCatalogModel.inflateBootstrap(index);
    var sky = window.CTASCatalogModel.inflateSky(index);
    state.releaseEpoch += 1; state.routeRequest += 1;
    state.chunks = {}; state.aliasIndex = null; state.aliasPromise = null;
    state.resolvedCandidates = {}; state.sourceMatrixPatterns = null; state.sourceMatrixPatternsPromise = null;
    state.catalogManifestPromise = null; state.completeCatalogLoaded = false; state.completeCatalogPromise = null;
    state.activeSummary = null; state.activeDetail = null; state.skySelected = null;
    state.refreshError = null;
    if (el.loadComplete) { el.loadComplete.disabled = false; el.loadComplete.textContent = "Browse complete catalog"; }
    if (el.completeStatus) el.completeStatus.textContent = "Showing the compact summary. Browse the complete catalog to load all " + Number(index.candidate_count).toLocaleString() + " retained records in this release.";
    state.snapshot = index;
    state.candidates = candidates; state.skyCandidates = sky;
    state.status = status || {pipeline_status: "unknown", last_successful_update: index.catalog_as_of || index.generated_at, candidate_count: state.candidates.length};
    state.sourceUniverse = universe; state.releaseHistory = releaseHistory;
    state.catalogManifest = catalogManifest; state.cachedSnapshot = Boolean(cached);
    if (cached) state.status = Object.assign({}, state.status, {pipeline_status: "cached"});
    if (el.toolbar) el.toolbar.hidden = !state.candidates.length;
    populateFilters(); restoreFiltersFromRoute();
    renderStatus(); renderOverview(); renderCatalogDownloads(); renderSourceUniverse(); renderReleaseHistory(); renderTable(); drawSky();
    if ((skyNeedsCompleteCatalog() || tableNeedsCompleteCatalog()) && !state.completeCatalogLoaded) loadCompleteCatalog().catch(function () {});
    window.dispatchEvent(new CustomEvent("ctas:snapshot", {detail: {snapshot: state.snapshot, status: state.status,
      candidates: state.candidates, sourceUniverse: state.sourceUniverse, releaseHistory: state.releaseHistory,
      catalogManifest: state.catalogManifest, cached: state.cachedSnapshot}}));
    if (!quietRefresh && !state.initialRouteHandled && routeMatches().kind) state.scrollAfterLoad = true;
    state.initialRouteHandled = true;
    openRouteCandidate(false, quietRefresh);
    revealFragment();
  }
  function showLoadError(error) {
    var cached = null;
    try { cached = JSON.parse(sessionStorage.getItem(CACHE_KEY)); } catch (_) { cached = null; }
    if (cached && cached.index) {
      applySnapshot(cached.index, cached.status, cached.universe, cached.history, cached.manifest, true);
      el.results.insertAdjacentHTML("beforebegin", '<div class="ctas-cache-warning"><strong>Showing the last successfully loaded snapshot.</strong> The current compact catalog could not be refreshed. <button type="button" id="ctas-retry-load">Retry now</button></div>');
      document.getElementById("ctas-retry-load").addEventListener("click", function () { window.location.reload(); });
      return;
    }
    el.results.innerHTML = '<div class="ctas-empty ctas-empty--error"><h3>CTAS data could not be loaded</h3><p>' + esc(error.message || "Unknown loading error") +
      '.</p><button type="button" onclick="window.location.reload()">Retry now</button></div>';
  }
  function assertReleaseConsistency(index, status, universe, manifest) {
    var checksum = index && index.catalog_content_checksum_sha256, problems = [];
    if (!checksum) problems.push("browser bootstrap has no catalog checksum");
    if (status && status.catalog_content_checksum_sha256 !== checksum) problems.push("status belongs to a different catalog checksum");
    if (manifest && manifest.catalog_content_checksum_sha256 !== checksum) problems.push("detail manifest belongs to a different catalog checksum");
    // The detail manifest is fetched lazily, so its absence here is normal.
    if (Number(index && index.candidate_count) !== Number(status && status.candidate_count)) problems.push("status and bootstrap candidate counts differ");
    if (manifest && Number(index && index.candidate_count) !== Number(manifest.candidate_count)) problems.push("manifest and bootstrap candidate counts differ");
    var expectedUniverse = ((index || {}).source_universe || {}).contract_set_checksum_sha256;
    if (expectedUniverse && universe && universe.contract_set_checksum_sha256 !== expectedUniverse) problems.push("source universe contract set differs from the bootstrap binding");
    if (problems.length) throw new Error("CTAS detected a staggered or mixed static release: " + problems.join("; ") + ". Refresh after publication finishes.");
  }
  function fetchReleaseBundle(cacheBust) {
    var suffix = cacheBust ? "?coherence=" + encodeURIComponent(cacheBust) : "";
    return Promise.all([
      getJSON("live-summary.json" + suffix, 1).catch(function () {
        // Transitional: a release published before the summary-first layout
        // still carries the old columnar bootstrap. Never leave the page blank
        // because one artifact name changed between releases.
        return getJSON("catalog-bootstrap.json" + suffix);
      }), getJSON("status.json" + suffix).catch(function () { return null; }),
      getJSON("source-universe.json" + suffix).catch(function () { return null; }),
      getJSON("release-history.json" + suffix).catch(function () { return null; }),
      Promise.resolve(null)
    ]).then(function (result) { assertReleaseConsistency(result[0], result[1], result[2], result[4]); return result; });
  }
  function boot() {
    el.results.innerHTML = '<p class="ctas-loading">Loading the compact public catalog…</p>';
    fetchReleaseBundle().catch(function (error) {
      if (!/mixed static release|staggered/.test(error.message)) throw error;
      return new Promise(function (resolve) { setTimeout(resolve, 700); }).then(function () { return fetchReleaseBundle(Date.now()); });
    }).then(function (result) {
      try { sessionStorage.setItem(CACHE_KEY, JSON.stringify({index: result[0], status: result[1], universe: result[2], history: result[3], manifest: result[4]})); }
      catch (_) { /* cache is best effort */ }
      applySnapshot(result[0], result[1], result[2], result[3], result[4], false);
    }).catch(showLoadError);
  }
  function pollStatus() {
    renderStatus();
    if (state.autoRefreshPaused || document.hidden || state.polling) return Promise.resolve();
    state.polling = true;
    return getJSON("status.json", 2).then(function (status) {
      var previousStatus = state.status || {};
      var oldCatalogChecksum = (state.snapshot || {}).catalog_content_checksum_sha256;
      var oldPublicationChecksum = previousStatus.publication_state_checksum_sha256;
      var catalogChanged = Boolean(status.catalog_content_checksum_sha256) && oldCatalogChecksum !== status.catalog_content_checksum_sha256;
      var publicationStateChanged = Boolean(status.publication_state_checksum_sha256) && oldPublicationChecksum !== status.publication_state_checksum_sha256;
      if (catalogChanged || publicationStateChanged) {
        return fetchReleaseBundle(Date.now()).then(function (result) {
          var index = result[0];
          applySnapshot(index, result[1], result[2], result[3], result[4], false, true);
          try { sessionStorage.setItem(CACHE_KEY, JSON.stringify({index: index, status: state.status, universe: result[2], history: result[3], manifest: result[4]})); }
          catch (_) { /* cache is best effort */ }
        });
      }
      assertReleaseConsistency(state.snapshot, status, state.sourceUniverse, null);
      state.status = status; state.refreshError = null; state.cachedSnapshot = false; renderStatus();
    }).catch(function (error) {
      state.refreshError = error.message || "The current release could not be loaded.";
      renderStatus();
    }).finally(function () { state.polling = false; });
  }

  function candidateSummaryById(eventId) {
    eventId = text(eventId).toLowerCase();
    return state.candidates.find(function (candidate) { return candidate.event_id === eventId; }) || state.resolvedCandidates[eventId] || null;
  }
  function loadCandidateDetail(eventId) {
    eventId = text(eventId).toLowerCase();
    var summary = candidateSummaryById(eventId), epoch = state.releaseEpoch;
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(text(eventId))) {
      return Promise.reject(new Error("A valid stable CTAS event UUID is required."));
    }
    var pathPromise = summary && summary.detail_chunk ? Promise.resolve(summary.detail_chunk) : ensureCatalogManifest().then(function (manifest) {
      // Match candidate_bucket(): SHA-256(UUID), first 32 bits modulo shard count.
      // The derived path is still required to exist in the checksum-bound manifest.
      var count = Number(manifest.chunk_count);
      if (count !== 4096 && count !== 256) throw new Error("This release uses an unsupported detail-shard layout.");
      return sha256Hex(new TextEncoder().encode(eventId.toLowerCase())).then(function (hash) {
        return "candidate-chunks/" + (parseInt(hash.slice(0, 8), 16) % count).toString(16).padStart(count === 4096 ? 3 : 2, "0") + ".json";
      });
    });
    return pathPromise.then(function (path) {
      assertCurrentRelease(epoch);
      return loadChunk(path).then(function (document_) {
      assertCurrentRelease(epoch);
      var detail = (document_.candidates || []).find(function (candidate) { return candidate.event_id === eventId; });
      if (!detail) throw new Error("Candidate is absent from its checksum-bound detail shard.");
      state.resolvedCandidates[eventId] = Object.assign({}, detail, {detail_chunk: path});
      renderFollowupExamples();
      return detail;
      });
    });
  }
  function showResolutionError(error) {
    el.workspace.hidden = false;
    el.workspace.innerHTML = '<div class="ctas-empty ctas-empty--error"><h3 tabindex="-1" data-dossier-focus>Candidate could not be resolved</h3><p>' + esc(error.message) + '</p><button type="button" data-close-candidate>Close</button></div>';
    focusDossierTarget();
  }
  function openResolvedCandidate(eventId, scroll, opener, replaceRoute, quietRefresh) {
    eventId = text(eventId).toLowerCase();
    var request = ++state.routeRequest, epoch = state.releaseEpoch;
    var summary = candidateSummaryById(eventId);
    if (summary) { openCandidate(summary, scroll, opener, replaceRoute, quietRefresh); return Promise.resolve(summary); }
    el.workspace.hidden = false;
    el.workspace.innerHTML = '<div role="status" class="ctas-loading">Resolving the archived record…<button type="button" data-close-candidate>Close</button></div>';
    return loadCandidateDetail(eventId).then(function () {
      if (request !== state.routeRequest || epoch !== state.releaseEpoch) return null;
      var resolved = candidateSummaryById(eventId);
      openCandidate(resolved, scroll, opener, replaceRoute, quietRefresh); return resolved;
    }).catch(function (error) {
      if (request === state.routeRequest && epoch === state.releaseEpoch) showResolutionError(error);
      return null;
    });
  }
  function openByName(name, source, scroll, replaceRoute, quietRefresh) {
    var normalized = text(name).trim().toLowerCase();
    if (!normalized) return Promise.reject(new Error("A candidate name or alias is required."));
    var request = ++state.routeRequest, epoch = state.releaseEpoch;
    function finish(matches) {
      if (request !== state.routeRequest || epoch !== state.releaseEpoch) return null;
      if (matches.length === 1) { openCandidate(matches[0], scroll !== false, null, Boolean(replaceRoute), quietRefresh); return matches[0]; }
      renderAliasAmbiguity({kind: "unscoped alias", value: name, matches: matches});
      return null;
    }
    return ensureAliasIndex().then(function (document_) {
      var columns = document_.columns, ids = new Set();
      if (!source) state.candidates.concat(state.skyCandidates).forEach(function (candidate) {
        if (text(candidate.name).toLowerCase() === normalized) ids.add(candidate.event_id);
      });
      document_.rows.forEach(function (row) {
        if (text(row[columns.indexOf("designation")]).toLowerCase() === normalized &&
          (!source || text(row[columns.indexOf("source_key")]).toLowerCase() === source.toLowerCase())) ids.add(row[columns.indexOf("event_id")]);
      });
      return Promise.all(Array.from(ids).map(function (id) {
        var summary = candidateSummaryById(id);
        return summary ? Promise.resolve(summary) : loadCandidateDetail(id).then(function () { return candidateSummaryById(id); });
      })).then(finish);
    }).catch(function (error) {
      if (request === state.routeRequest && epoch === state.releaseEpoch) showResolutionError(error);
      return null;
    });
  }

  window.CTASApp = {
    getStatus: function () { return state.status || {}; },
    getSnapshot: function () { return state.snapshot || {}; },
    getCandidates: function () { return state.candidates.slice(); },
    getVisibleCandidates: function () { return visible(); },
    getSkyCandidates: function () { return skyRows(); },
    reportProblemUrl: reportProblemUrl,
    getFilters: currentFilters,
    loadCandidateDetail: loadCandidateDetail,
    openById: function (eventId) {
      return openResolvedCandidate(eventId, true, null, false);
    },
    openByName: openByName
  };

  var followupSort=document.getElementById('ctas-followup-sort');
  if(followupSort)followupSort.addEventListener('change',renderFollowupExamples);
  var followupClassified=document.getElementById('ctas-followup-classified');if(followupClassified)followupClassified.addEventListener('change',renderFollowupExamples);
  var followupLoad=document.getElementById('ctas-followup-load');
  if(followupLoad)followupLoad.addEventListener('click',function(){followupLoad.disabled=true;followupLoad.textContent='Loading complete catalog…';loadCompleteCatalog().then(function(){renderFollowupExamples();followupLoad.textContent='Complete catalog loaded';}).catch(function(){followupLoad.disabled=false;followupLoad.textContent='Retry complete catalog';});});
  if(followupLoad && 'IntersectionObserver' in window){var followupObserver=new IntersectionObserver(function(entries){if(entries.some(function(entry){return entry.isIntersecting;})){followupObserver.disconnect();if(!state.completeCatalogLoaded&&!followupLoad.disabled)followupLoad.click();}},{rootMargin:'100px'});followupObserver.observe(followupLoad);}
  bindInterface(); bindSky(); boot(); scheduleDeferredModules(); window.setInterval(pollStatus, 120000);
  window.setInterval(renderStatus, 60000);
}());
