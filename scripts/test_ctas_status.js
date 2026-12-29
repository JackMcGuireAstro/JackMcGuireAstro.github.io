// ctas/status.js in a bare JavaScript runtime: the link-address check (review C item 7). The page's
// boot() runs against a stub document that holds no elements and a fetch that never answers.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const context = {
  console, URLSearchParams, encodeURIComponent, Promise, Number, Math, String, Array, Object, JSON, Date, isFinite, Error, Intl,
  window: null, setTimeout,
  document: {addEventListener() {}, getElementById() { return null; }, querySelector() { return null; }, querySelectorAll() { return []; },
    documentElement: {classList: {remove() {}, add() {}}}, createElement() { return {addEventListener() {}, setAttribute() {}}; }},
  location: {origin: "https://example.test", pathname: "/ctas/status.html", search: "", href: "https://example.test/ctas/status.html"},
  fetch() { return new Promise(() => {}); },
};
context.window = context;
context.window.addEventListener = () => {};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ctas", "status.js"), "utf8"), context, {filename: "status.js"});
const page = context.CTASStatusPage;
assert.ok(page && typeof page.httpUrl === "function", "status.js exposes httpUrl");
assert.equal(page.httpUrl("https://github.com/x/y/actions/runs/1"), "https://github.com/x/y/actions/runs/1");
assert.equal(page.httpUrl("http://example.org/"), "http://example.org/");
for (const bad of ["javascript:alert(1)", "data:text/html,x", "vbscript:x", "//evil.example", "https://a b", "", 7, null, undefined]) {
  assert.equal(page.httpUrl(bad), null, String(bad));
}
const source = fs.readFileSync(path.join(__dirname, "..", "ctas", "status.js"), "utf8");
for (const field of ["marker.run_url", "issue.html_url", "asset.download_url"]) {
  assert.match(source, new RegExp("httpUrl\\(" + field.replace(".", "\\.") + "\\)"), field + " goes through httpUrl");
}
console.log("status page: link addresses checked");
