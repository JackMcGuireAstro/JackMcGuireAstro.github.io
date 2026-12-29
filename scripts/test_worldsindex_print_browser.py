#!/usr/bin/env python3
"""The print view of a WorldsIndex planet page, in a real browser (R0012, queue item 35).

Under print media the fixed "Skip to WorldsIndex" link, the site navigation, the search box,
the toolbar buttons and the tab strip are hidden; the open tab's table stays inside the sheet
(no element wider than the page), and the heading says where the page was printed from.
"""
from __future__ import annotations

import contextlib
import functools
import gzip
import http.server
import json
import socket
import threading
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_test_net import isolate_browser  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "worldsindex" / "data" / "catalog-index.json.gz"
A4_CSS_PX = 794  # 210 mm at 96 px/in


def _free_port() -> int:
    with contextlib.closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        return


def _planet_object() -> str:
    with gzip.open(CATALOG, "rt", encoding="utf-8") as stream:
        objects = json.load(stream)["objects"]
    preferred = [o for o in objects if o["objectId"] == "object-wasp-43-b"]
    pool = preferred or [o for o in objects if o.get("primarySourceId") == "nasa-ps" and o.get("identityState") == "CANONICAL"]
    return pool[0]["objectId"]


@unittest.skipUnless(CATALOG.exists(), "the published WorldsIndex catalog is not in this checkout")
class PrintViewBrowserTests(unittest.TestCase):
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
        cls.object_id = _planet_object()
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

    def open(self, tab):
        page = self.browser.new_page(viewport={"width": A4_CSS_PX, "height": 1123})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{self.base}/worldsindex/?object={self.object_id}&section=object&tab={tab}", wait_until="networkidle", timeout=90000)
        page.wait_for_function("document.title.indexOf('WorldsIndex') > 0 && !document.title.startsWith('WorldsIndex')", timeout=90000)
        page.wait_for_selector(f"#tab-{tab}", state="attached", timeout=90000)
        page.emulate_media(media="print")
        return page, errors

    def visible(self, page, selector):
        return page.evaluate("(sel) => [...document.querySelectorAll(sel)].some((el) => { const s = getComputedStyle(el); return s.display !== 'none' && s.visibility !== 'hidden' && el.getClientRects().length > 0; })", selector)

    def test_print_hides_the_chrome_and_keeps_the_tables_inside_the_sheet(self):
        for tab in ("overview", "measurements"):
            page, errors = self.open(tab)
            for selector in (".skip-link", ".topbar", ".object-toolbar", ".tabs", "button", ".hero-search"):
                self.assertFalse(self.visible(page, selector), f"{selector} is printed on the {tab} tab")
            self.assertTrue(self.visible(page, f"#tab-{tab}"))
            wide = page.evaluate("(limit) => [...document.querySelectorAll('body *')].filter((el) => el.getClientRects().length && el.getBoundingClientRect().right > limit + 1).map((el) => el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + '.' + String(el.className).split(' ')[0]).slice(0, 8)", A4_CSS_PX)
            self.assertEqual(wide, [], f"wider than the sheet on the {tab} tab")
            self.assertIn("printed from jackmcguireastro.github.io/worldsindex", page.evaluate("() => getComputedStyle(document.querySelector('.object-heading h1'), '::after').content"))
            self.assertEqual(errors, [])
            page.close()


if __name__ == "__main__":
    unittest.main()
