#!/usr/bin/env python3
"""The WorldsIndex light-curve tab with live MAST light curves, in a real browser.

MAST's search API and the site's relay are replaced by local stand-ins (no network): the
search answers with one TESS 2-minute and one TESS-SPOC full-frame observation, and the relay
serves the synthetic TESS light curve from tests/fixtures/worldsindex-lightcurves. The test
loads a file, checks the raw and folded views and the plain-word errors, that nothing scrolls
sideways at phone widths, and that axe-core finds no WCAG 2.1 AA violation (when installed).
"""
from __future__ import annotations

import contextlib
import functools
import gzip
import http.server
import json
import re
import socket
import threading
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_test_net import isolate_browser  # noqa: E402  (third-party requests are blocked)
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "worldsindex" / "data" / "catalog-index.json.gz"
FITS = ROOT / "tests" / "fixtures" / "worldsindex-lightcurves" / "tess-spoc-synthetic_lc.fits"
RELAY = "https://relay.test"
OBSERVATIONS = [
    {"obsid": 1, "obs_collection": "TESS", "target_name": "16740101", "sequence_number": 20, "t_min": 58842},
    {"obsid": 2, "obs_collection": "HLSP", "provenance_name": "TESS-SPOC", "target_name": "16740101", "sequence_number": 45, "t_min": 59500},
    {"obsid": 3, "obs_collection": "HLSP", "provenance_name": "QLP", "target_name": "16740101", "sequence_number": 45},
]
PRODUCTS = [
    {"parent_obsid": 1, "dataURI": "mast:TESS/product/tess2019357164649-s0020-0000000016740101-0165-s_lc.fits", "size": 1900000},
    {"parent_obsid": 1, "dataURI": "mast:TESS/product/tess2019357164649-s0020-0000000016740101-0165-s_tp.fits", "size": 40000000},
    {"parent_obsid": 2, "dataURI": "mast:HLSP/tess-spoc/s0045/target/0000/0000/1674/0101/hlsp_tess-spoc_tess_phot_0000000016740101-s0045_tess_v1_lc.fits", "size": 300000},
]


def _free_port() -> int:
    with contextlib.closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        return


def _toi_object() -> str:
    with gzip.open(CATALOG, "rt", encoding="utf-8") as stream:
        objects = json.load(stream)["objects"]
    preferred = [o for o in objects if o["objectId"].startswith("candidate-toi-1150-01")]
    pool = preferred or [o for o in objects if o.get("primarySourceId") == "nasa-toi" and o.get("normalizedStatus") in ("CONFIRMED", "CANDIDATE")]
    return pool[0]["objectId"]


@unittest.skipUnless(CATALOG.exists(), "the published WorldsIndex catalog is not in this checkout")
class LightcurveBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise unittest.SkipTest(f"playwright is not installed: {exc}") from exc
        port = _free_port()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(_QuietHandler, directory=str(ROOT)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{port}"
        cls.object_id = _toi_object()
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = isolate_browser(cls.playwright.chromium.launch(), cls.base)
        except Exception as exc:  # pragma: no cover
            cls.playwright.stop()
            cls.server.shutdown()
            raise unittest.SkipTest(f"no Chromium available: {exc}") from exc

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def open(self, scheme="dark", width=1280, mast_status=200, relay_status=None, object_id=None, release_rows=None):
        page = self.browser.new_page(viewport={"width": width, "height": 900}, color_scheme=scheme)
        errors, self.mast_calls, self.relay_urls = [], [], []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def mast(route, request):
            self.mast_calls.append(request)
            data = OBSERVATIONS if request["service"].startswith("Mast.Caom.Filtered") else PRODUCTS
            route.fulfill(status=mast_status, content_type="application/json", headers={"Access-Control-Allow-Origin": "*"},
                          body=json.dumps({"status": "COMPLETE", "data": data}))

        def relay(route):
            target = parse_qs(urlsplit(route.request.url).query).get("url", [""])[0]
            if "/api/v0/invoke" in target:  # MAST searches go through the relay
                mast(route, json.loads(parse_qs(urlsplit(target).query)["request"][0]))
                return
            self.relay_urls.append(route.request.url)
            if "TAP%2Fsync" in route.request.url:  # TIC lookup in the NASA Exoplanet Archive
                route.fulfill(status=200, headers={"Access-Control-Allow-Origin": "*"}, content_type="application/json",
                              body=json.dumps([{"tic_id": "TIC 86396382"}]))
                return
            hlsp = "hlsp_tess-spoc" in route.request.url
            status = relay_status if relay_status is not None else (400 if hlsp else 200)
            route.fulfill(status=status, headers={"Access-Control-Allow-Origin": "*"}, content_type="application/fits" if status == 200 else "text/plain",
                          body=FITS.read_bytes() if status == 200 else "That address is not on the relay's list of public sources.\n")

        page.route("**/live-config.json", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"relay": RELAY})))
        page.route(f"{RELAY}/**", relay)
        columns = ["objectId", "name", "host", "raDeg", "decDeg", "status", "periodDays", "periodErrDays", "t0Bjd", "t0ErrDays", "durationHours",
                   "depthPpt", "hostMag", "hostMagBand", "timeSystem", "sourceId", "sourceTable", "sourceRecordId", "reference", "referenceUrl", "matchedVia"]
        release = gzip.compress(json.dumps({"schemaVersion": "worldsindex-transit-ephemerides.v1", "columns": columns,
                                            "rows": [[row.get(c) for c in columns] for row in (release_rows or [])]}).encode())
        page.route("**/worldsindex/data/transit-ephemerides.json.gz", lambda route: route.fulfill(
            status=200 if release_rows is not None else 404, content_type="application/gzip", body=release if release_rows is not None else b""))
        page.goto(f"{self.base}/worldsindex/?object={object_id or self.object_id}&section=object", wait_until="networkidle", timeout=90000)
        page.click("#object-tab-lightcurves")
        page.wait_for_selector("#lc-live-search", timeout=30000)
        return page, errors

    def load_first(self, page):
        page.click("#lc-live-search")
        page.wait_for_selector("#lc-live-load", timeout=20000)
        page.click("#lc-live-load")
        page.wait_for_function("document.querySelector('#lc-live-note').textContent.startsWith('Loaded')", timeout=20000)

    def test_identifier_search_load_and_fold(self):
        page, errors = self.open()
        self.assertIn("TIC ", page.text_content("#lc-live-note"))
        page.click("#lc-live-search")
        page.wait_for_selector("#lc-live-load", timeout=20000)
        self.assertEqual(self.mast_calls[0]["service"], "Mast.Caom.Filtered", "searched by identifier, not by position")
        self.assertEqual(self.mast_calls[0]["params"]["filters"][0]["paramName"], "target_name")
        groups = page.eval_on_selector_all("#lc-live-product optgroup", "els => els.map(e => e.label)")
        self.assertEqual(groups, ["TESS 2-minute (SPOC)", "TESS full-frame images (TESS-SPOC)"])
        self.assertEqual(page.locator("#lc-live-product option").count(), 2, "pixel files and other pipelines are not offered")
        page.click("#lc-live-load")
        page.wait_for_function("document.querySelector('#lc-live-note').textContent.startsWith('Loaded')", timeout=20000)
        self.assertIn("Download%2Ffile%3Furi%3Dmast%3ATESS%2Fproduct%2F", self.relay_urls[0])
        self.assertIn("532 measurements kept", page.text_content("#lc-live-note"))
        self.assertIn("file header names TIC 25155310", page.text_content("#lc-live-note"), "a header naming another star is pointed out")
        self.assertIn("TESS SPOC via MAST (live)", page.text_content("#lc-coverage"))
        self.assertFalse(page.eval_on_selector("#lc-fold", "e => e.hidden"))
        self.assertIn("measurements folded on P =", page.text_content("#lc-fold-summary"))
        self.assertGreater(page.eval_on_selector("#lc-fold-canvas", "c => c.width"), 0)
        page.select_option("#lc-fold-window", "full")
        self.assertIn("532 of 532", page.text_content("#lc-fold-summary"))
        # Box least squares runs in a worker on the loaded stream; every peak is a candidate.
        self.assertFalse(page.eval_on_selector("#lc-search", "e => e.hidden"))
        self.assertIn("unreviewed candidate signal", page.text_content("#lc-search"))
        page.click("#lc-search-run")
        page.wait_for_function("!document.querySelector('#lc-search-run').disabled", timeout=30000)
        self.assertRegex(page.text_content("#lc-search-status"), r"Searched [\d,]+ periods|No dip|too short")
        self.assertEqual(errors, [])
        page.close()

    def test_search_warns_about_smooth_variation(self):
        # The worker is replaced by one that answers with a smooth strongest peak, then a dip.
        for smooth in (True, False):
            page, errors = self.open()
            answer = {"result": {"state": "SEARCHED", "trialPeriods": 10, "minPeriod": 0.5, "maxPeriod": 12, "n": 532, "peaks": [
                {"period": 0.8, "sde": 7.5, "depth": 0.01, "durationDays": 0.1, "epoch": 2458843.0, "harmonicOf": None}]},
                "smooth": {"smooth": smooth, "divisor": 2}, "single": {"single": not smooth, "events": 3, "topShare": 0.81}}
            page.route("**/bls-worker.js*", lambda route: route.fulfill(status=200, content_type="text/javascript",
                       body=f"self.onmessage = () => self.postMessage({json.dumps(answer)});"))
            self.load_first(page)
            page.click("#lc-search-run")
            page.wait_for_selector("#lc-search-caution", timeout=20000)
            self.assertIn("more often a variable star or an eclipsing binary than a planet", page.text_content("#lc-search-caution"))
            self.assertEqual(page.locator("#lc-search-smooth").count(), int(smooth))
            self.assertIn("What noise alone gives: on 103 TESS stars", page.text_content("#lc-search-noise"))
            self.assertEqual(page.locator("#lc-search-single").count(), int(not smooth))
            if not smooth:
                self.assertIn("One of its 3 transit windows holds 81% of the drop", page.text_content("#lc-search-single"))
            if smooth:
                self.assertIn("A wave at half its period (0.40000 d)", page.text_content("#lc-search-smooth"))
            self.assertEqual(errors, [])
            page.close()

    def test_search_cannot_start_on_a_packaged_ground_based_series(self):
        page, errors = self.open(object_id="object-hat-p-12-b")
        page.wait_for_function("document.querySelector('#lc-coverage').textContent.startsWith('Observed photometry')", timeout=20000)
        self.assertTrue(page.eval_on_selector("#lc-search", "e => e.hidden"))
        workers = []
        page.on("worker", lambda w: workers.append(w.url))
        press = "() => { const b = document.querySelector('#lc-search-run'); b.disabled = false; b.click(); }"
        page.evaluate(press)
        page.wait_for_timeout(500)
        self.assertEqual((workers, page.text_content("#lc-search-status")), ([], ""), "a forced click starts nothing")
        self.load_first(page)
        self.assertFalse(page.eval_on_selector("#lc-search", "e => e.hidden"), "offered once a TESS 2-minute file is selected")
        page.evaluate(press)
        page.wait_for_function("!document.querySelector('#lc-search-run').disabled && document.querySelector('#lc-search-status').textContent", timeout=30000)
        self.assertEqual(len(workers), 1)
        ground = page.eval_on_selector_all("#lc-stream option", "els => els.map(e => e.value).filter(v => !v.includes('mast:'))")
        self.assertTrue(ground)
        page.select_option("#lc-stream", ground[0])
        self.assertTrue(page.eval_on_selector("#lc-search", "e => e.hidden"), "withdrawn when the ground-based series is selected again")
        page.evaluate(press)
        page.wait_for_timeout(500)
        self.assertEqual(len(workers), 1)
        self.assertEqual(errors, [])
        page.close()

    def test_calculated_quantities_population_marker_and_limb_darkened_model(self):
        # Track 3b: the System & orbit tab lists calculated quantities with formula and inputs,
        # "not computed" rows with a reason, and marks the planet on a population plot; the
        # light-curve model states its limb-darkening law. Skipped on a release without them.
        manifest = json.loads((ROOT / "worldsindex" / "data" / "manifest.json").read_text())
        if not manifest.get("derivedQuantities"):
            self.skipTest("this release has no calculated quantities")
        for width in (1280, 390):
            page, errors = self.open(width=width, object_id="object-hd-209458-b")
            page.click("#object-tab-system")
            page.wait_for_selector("#derived-section .derived-table tbody tr", timeout=30000)
            rows = page.locator("#derived-section .derived-table tbody tr")
            self.assertGreater(rows.count(), 15)
            self.assertGreater(page.locator('#derived-section tr[data-state="calculated"]').count(), 10)
            teq = page.text_content('#derived-section tr[data-code="equilibrium_temperature"]')
            self.assertIn("Archive value", teq, "the archive's own value is shown beside ours")
            self.assertIn("calculated", teq)
            for state in page.eval_on_selector_all('#derived-section tr[data-state="not-computed"] td:first-of-type', "els => els.map(e => e.textContent)"):
                self.assertIn("not computed", state)
            page.wait_for_selector("#derived-plot-svg svg .population-marker", timeout=30000)
            self.assertIn("red ring marks this planet", page.text_content("#derived-plot-summary"))
            overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            self.assertLessEqual(overflow, 1, f"no sideways scroll at {width} px")
            page.click("#object-tab-lightcurves")
            page.wait_for_function("document.querySelector('#lc-model-law') && document.querySelector('#lc-model-law').textContent.length > 0", timeout=30000)
            self.assertIn("quadratic limb darkening", page.text_content("#lc-model-law"))
            self.assertEqual(errors, [])
            page.close()

    def test_a_calculated_temperature_below_the_floor_is_not_printed(self):
        # 24b (R0015): the floor on equilibrium temperature holds for the value this release
        # calculates itself, not only for the catalogue's. WD 0806-661 b's 1.143 K is what the
        # formula gives for a companion 2,500 au from a white dwarf, not a temperature of the
        # object; 43 of the 5,509 calculated values in this release are under 20 K, 8 under the
        # 2.7 K of the sky itself. The number stays in the downloaded table.
        manifest = json.loads((ROOT / "worldsindex" / "data" / "manifest.json").read_text())
        if not manifest.get("derivedQuantities"):
            self.skipTest("this release has no calculated quantities")
        page, errors = self.open(object_id="object-wd-0806-661-b")
        page.click("#object-tab-system")
        page.wait_for_selector("#derived-section .derived-table tbody tr", timeout=30000)
        row = page.locator('#derived-section tr[data-code="equilibrium_temperature"]')
        if row.count() == 0:
            page.close()
            self.skipTest("this release calculates no equilibrium temperature for this object")
        self.assertEqual(row.get_attribute("data-state"), "not-shown")
        text = page.text_content('#derived-section tr[data-code="equilibrium_temperature"]')
        self.assertIn("not shown", text.lower())
        self.assertIn("below 20 K", text)
        self.assertNotIn("1.143", text, "the number itself is not printed as a temperature")
        self.assertIn("Equilibrium temperature", text, "the quantity and its formula stay in the table")
        csv = page.get_attribute("#derived-csv", "href")
        self.assertIn("equilibrium_temperature", csv, "the download keeps the value")
        self.assertEqual(errors, [])
        page.close()

    def test_observe_this_planet_windows_and_ical(self):
        # Track 4: the System & orbit tab's transit planner lists windows at WIRO over the next
        # nights from the release ephemeris, switches site, and downloads an iCal file.
        release = [{"objectId": "object-wasp-12-b", "name": "WASP-12 b", "host": "WASP-12", "raDeg": 97.636645, "decDeg": 29.6722662, "status": "CONFIRMED",
                    "periodDays": 1.0914304, "periodErrDays": 2e-7, "t0Bjd": 2458842.997159, "t0ErrDays": 5.6e-5, "durationHours": 3.05, "depthPpt": 15.4,
                    "sourceId": "nasa-toi", "sourceTable": "toi", "sourceRecordId": "toi:849", "matchedVia": "tic+period"}]
        for width in (1280, 390):
            page, errors = self.open(width=width, object_id="object-wasp-12-b", release_rows=release)
            page.click("#object-tab-system")
            page.wait_for_selector("#observe-section [data-observe-result] p", timeout=30000)
            section = page.locator("#observe-section")
            self.assertIn("Observe this planet", section.inner_text())
            self.assertIn("transit window", section.locator("[data-observe-result]").inner_text())
            self.assertGreater(section.locator(".observe-table tbody tr").count(), 0)
            section.locator('select[name="site"]').select_option("rbo")
            page.wait_for_function("document.querySelector('#observe-section [data-observe-result]').textContent.includes('Red Buttes')", timeout=10000)
            with page.expect_download() as info:
                section.locator('[data-observe-download="ics"]').click()
            ics = Path(info.value.path()).read_text()
            self.assertTrue(ics.startswith("BEGIN:VCALENDAR"))
            self.assertIn("WASP-12 b transit", ics.replace("\r\n ", ""))
            overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
            self.assertLessEqual(overflow, 1, f"{width}px")
            self.assertEqual(errors, [])
            page.close()

    def test_planet_page_folds_on_the_release_ephemeris(self):
        # A NASA planet whose own rows carry no mid-transit epoch: the fold uses the release's
        # chosen row (here a TOI row matched by TIC and period), and the TIC comes from the
        # rows or, for older releases, from the NASA Exoplanet Archive.
        release = [{"objectId": "object-wasp-12-b", "name": "WASP-12 b", "host": "WASP-12", "raDeg": 97.636645, "decDeg": 29.6722662, "status": "CONFIRMED",
                    "periodDays": 1.0914304, "periodErrDays": 2e-7, "t0Bjd": 2458842.997159, "t0ErrDays": 5.6e-5, "durationHours": 3.05, "depthPpt": 15.4,
                    "sourceId": "nasa-toi", "sourceTable": "toi", "sourceRecordId": "toi:849", "matchedVia": "tic+period"}]
        page, errors = self.open(object_id="object-wasp-12-b", release_rows=release)
        page.click("#lc-live-search")
        page.wait_for_selector("#lc-live-load", timeout=20000)
        self.assertRegex(page.text_content("#lc-live-note"), r"found by identifier \(TIC 86396382(, from the NASA Exoplanet Archive)?\)")
        self.assertIn("86396382", self.mast_calls[0]["params"]["filters"][0]["values"])
        page.click("#lc-live-load")
        page.wait_for_function("document.querySelector('#lc-live-note').textContent.startsWith('Loaded')", timeout=20000)
        page.wait_for_function("!document.querySelector('#lc-fold').hidden", timeout=20000)
        self.assertIn("release choice", page.eval_on_selector("#lc-fold-eph", "s => s.options[s.selectedIndex].textContent"))
        self.assertIn("TOI matched by TIC and period", page.text_content("#lc-fold-eph"))
        self.assertIn("P = 1.0914304 d", page.text_content("#lc-fold-summary"))
        self.assertEqual(errors, [])
        page.close()

    def test_relay_refusal_and_search_failure_are_plain_words(self):
        page, _ = self.open()
        page.click("#lc-live-search")
        page.wait_for_selector("#lc-live-load", timeout=20000)
        page.select_option("#lc-live-product", "1")
        page.click("#lc-live-load")
        page.wait_for_function("document.querySelector('#lc-live-note').textContent.startsWith('Could not load')", timeout=20000)
        self.assertIn("relay does not yet pass TESS-SPOC full-frame light curves", page.text_content("#lc-live-note"))
        page.close()
        page, _ = self.open(mast_status=503)
        page.click("#lc-live-search")
        page.wait_for_function("document.querySelector('#lc-live-note').textContent.includes('unavailable')", timeout=20000)
        self.assertIn("HTTP 503", page.text_content("#lc-live-note"))
        self.assertTrue(page.is_enabled("#lc-live-search"), "the search can be retried")
        page.close()

    def test_author_names_are_shown_with_their_letters(self):
        page, errors = self.open(object_id="object-hat-p-12-b")
        for tab in page.eval_on_selector_all(".object-tabs button:not([hidden])", "els => els.map(e => e.dataset.tab)"):
            page.click(f"#object-tab-{tab}")
            page.wait_for_timeout(1500)
            text = page.inner_text(f"#tab-{tab}")
            self.assertEqual(re.findall(r"&(?:#?\w+);", text), [], tab)
        page.click("#object-tab-measurements")
        self.assertIn("Öztürk & Erdem 2019", page.inner_text("#tab-measurements"))
        self.assertEqual(errors, [])
        page.close()

    def test_no_sideways_scroll_at_phone_widths(self):
        page, _ = self.open(width=390)
        self.load_first(page)
        for width in (320, 390, 768):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 800})
                page.wait_for_timeout(250)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 1)
        page.close()

    def test_axe_reports_no_wcag_violation(self):
        axe = next((p for p in (ROOT / "node_modules" / "axe-core" / "axe.min.js",
                                ROOT.parent / "node_modules" / "axe-core" / "axe.min.js") if p.exists()), None)
        if axe is None:
            self.skipTest("axe-core is not installed; run: npm install axe-core")
        for scheme in ("dark", "light"):
            with self.subTest(scheme=scheme):
                page, _ = self.open(scheme)
                self.load_first(page)
                page.add_script_tag(content=axe.read_text())
                result = page.evaluate("async () => await axe.run('#tab-lightcurves', {runOnly: {type: 'tag',"
                                       " values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})")
                self.assertEqual([f"{v['id']} ({len(v['nodes'])}): {v['help']} {[n['target'] for n in v['nodes']][:3]}"
                                  for v in result["violations"]], [])
                page.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
