import assert from 'node:assert/strict';
import { searchBls, periodGrid, prepare, MAX_PERIODS } from '../worldsindex/assets/bls.js';
import { searchable, smoothVariation, singleEvent } from '../worldsindex/assets/transit-search.js';

// Deterministic Gaussian noise (mulberry32 + Box-Muller).
const random = (seed) => () => { seed = (seed + 0x6d2b79f5) | 0; let x = Math.imul(seed ^ (seed >>> 15), 1 | seed); x = (x + Math.imul(x ^ (x >>> 7), 61 | x)) ^ x; return ((x ^ (x >>> 14)) >>> 0) / 4294967296; };
function series({ period, epoch, duration, depth, noise = 0.001, days = 27.4, step = 10 / 1440, seed = 1 }) {
  const r = random(seed), out = [];
  for (let t = 2459000; t < 2459000 + days; t += step) {
    const z = Math.sqrt(-2 * Math.log(1 - r())) * Math.cos(2 * Math.PI * r());
    const phase = ((((t - epoch) / period + 0.5) % 1) + 1) % 1 - 0.5;
    out.push([t, 1 + noise * z - (depth && Math.abs(phase * period) <= duration / 2 ? depth : 0), noise]);
  }
  return out;
}

const found = searchBls(series({ period: 3.217, epoch: 2459001.3, duration: 0.12, depth: 0.004 }));
assert.equal(found.state, 'SEARCHED');
const best = found.peaks[0];
assert.ok(Math.abs(best.period / 3.217 - 1) < 0.002, `period ${best.period}`);
assert.ok(Math.abs(best.depth - 0.004) < 0.0008, `depth ${best.depth}`);
const offset = ((((best.epoch - 2459001.3) / 3.217 + 0.5) % 1) + 1) % 1 - 0.5;
assert.ok(Math.abs(offset * 3.217) < 0.03, `epoch offset ${offset * 3.217}`);
assert.ok(best.sde > 7);
assert.ok(found.peaks.every((p, i) => found.peaks.slice(0, i).every((q) => Math.abs(p.period / q.period - 1) >= 0.01)), 'peaks are distinct');

assert.equal(searchBls(series({ period: 3, epoch: 0, duration: 0.1, depth: 0 }).slice(0, 50)).state, 'TOO_FEW_POINTS');
assert.equal(searchBls(series({ period: 3, epoch: 0, duration: 0.1, depth: 0, days: 0.9 })).state, 'BASELINE_TOO_SHORT');
assert.equal(searchBls(Array.from({ length: 500 }, (_, i) => [i * 0.05, 1, 0.001])).state, 'NO_DIP_FOUND');
const grid = periodGrid(100);
assert.ok(grid[0] === 0.5 && grid.at(-1) <= 30);
assert.throws(() => periodGrid(1e6), new RegExp(String(MAX_PERIODS)));
assert.equal(prepare([[1, NaN, 1], [2, 1, 1]]).n, 1);
// Offered for exactly one TESS 2-minute mission file.
const MAST = 'https://mast.stsci.edu/api/v0.1/Download/file?uri=mast:';
const stream = (uri, live = true) => ({ live, dataset: { sourceUrl: uri } });
const tess = stream(`${MAST}TESS/product/tess2019357164649-s0020-0000000016740101-0165-s_lc.fits`);
assert.equal(searchable([tess]), true);
assert.equal(searchable([]), false);
assert.equal(searchable([tess, tess]), false, 'several files joined together');
for (const other of [
  stream('https://exoplanetarchive.ipac.caltech.edu/data/HATNet.tbl', false), stream(tess.dataset.sourceUrl, false), { live: true },
  stream(`${MAST}HLSP/tess-spoc/s0045/target/0000/0000/1674/0101/hlsp_tess-spoc_tess_phot_0000000016740101-s0045_tess_v1_lc.fits`),
  stream(`${MAST}Kepler/lightcurves/0011/001161345/kplr001161345-2009131105131_llc.fits`),
  stream(`${MAST}K2/lightcurves/c0/200000000/00000/ktwo200000001-c00_llc.fits`),
]) assert.equal(searchable([other]), false, String(other.dataset?.sourceUrl));

// Smooth variation at a half or a third of the reported period is pointed out; a dip is not.
const dip = series({ period: 3.217, epoch: 2459001.3, duration: 0.12, depth: 0.004 });
assert.equal(smoothVariation(prepare(dip), found.peaks[0]).smooth, false);
const quiet = series({ period: 3, epoch: 0, duration: 0.1, depth: 0 });
for (const divisor of [2, 3]) {
  const waves = quiet.map(([t, f, e]) => [t, f + 0.004 * Math.sin(2 * Math.PI * divisor * t / 0.9), e]);
  const verdict = smoothVariation(prepare(waves), { period: 0.9, epoch: 2459000.5, durationDays: 0.12 });
  assert.deepEqual([verdict.smooth, verdict.divisor], [true, divisor]);
}
console.log('WorldsIndex box least squares: all checks passed');

// One deep drop is told from a repeating dip (R0010, item 10: a 45% drop in one sector beat a 2.5% transit).
{
  const repeat = series({ period: 3.217, epoch: 2459001.3, duration: 0.12, depth: 0.004 });
  const r1 = searchBls(repeat); const v1 = singleEvent(prepare(repeat), r1.peaks[0]);
  assert.equal(v1.single, false, `a real repeating dip is not a single event (${v1.events} events, top share ${v1.topShare.toFixed(2)})`);
  assert.ok(v1.events >= 7);
  const glitch = series({ period: 3, epoch: 0, duration: 0.1, depth: 0 }).map(([t, f, e]) => [t, t > 2459010 && t < 2459010.08 ? f - 0.45 : f, e]);
  const r2 = searchBls(glitch); const v2 = singleEvent(prepare(glitch), r2.peaks[0]);
  assert.equal(v2.single, true, `one deep drop is called a single event (top share ${v2.topShare.toFixed(2)})`);
  const both = repeat.map(([t, f, e]) => [t, t > 2459010 && t < 2459010.08 ? f - 0.45 : f, e]);
  const r3 = searchBls(both); const v3 = singleEvent(prepare(both), r3.peaks[0]);
  assert.ok(!(Math.abs(r3.peaks[0].period / 3.217 - 1) < 0.01) || !v3.single, 'if the search still finds the true period it is not flagged');
  if (Math.abs(r3.peaks[0].period / 3.217 - 1) >= 0.01) assert.equal(v3.single, true, 'when the glitch wins, the page says so');
}
console.log('single event: checks passed');
