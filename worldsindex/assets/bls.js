// Box least squares (Kovacs, Zucker & Mazeh 2002) in the visitor's browser. Pure functions:
// no DOM, no network. A peak is an unreviewed candidate signal, never a detection of a planet.
export const DURATIONS_DAYS = [0.04, 0.06, 0.08, 0.12, 0.18, 0.25];
export const MAX_PERIODS = 400000;
const MIN_PERIOD = 0.5, MAX_PERIOD = 30, OVERSAMPLE = 2, BINS_PER_DURATION = 5, MAX_BINS = 4000;

// Trial periods, evenly spaced in ln(frequency) so the shortest box drifts by at most
// d_min / OVERSAMPLE over the whole baseline.
export function periodGrid(baselineDays, { minPeriod = MIN_PERIOD, maxPeriod = MAX_PERIOD, durations = DURATIONS_DAYS } = {}) {
  const top = Math.min(maxPeriod, baselineDays / 2);
  if (!(top > minPeriod)) return [];
  const step = Math.log1p(Math.min(...durations) / (OVERSAMPLE * baselineDays));
  const n = Math.floor(Math.log(top / minPeriod) / step) + 1;
  if (n > MAX_PERIODS) throw new Error(`This series needs ${n} trial periods; the limit in the browser is ${MAX_PERIODS}.`);
  const out = new Array(n);
  for (let i = 0; i < n; i++) out[i] = minPeriod * Math.exp(i * step);
  return out;
}

// points: [[time (days), relative flux, error], ...]. Returns typed arrays, weights summing to 1
// and flux with its weighted mean removed.
export function prepare(points) {
  const good = points.filter((p) => Number.isFinite(p[0]) && Number.isFinite(p[1]));
  const n = good.length, t = new Float64Array(n), y = new Float64Array(n), w = new Float64Array(n);
  const useErrors = good.every((p) => p[2] > 0);
  let t0 = Infinity, t1 = -Infinity, sum = 0, mean = 0;
  for (const p of good) { if (p[0] < t0) t0 = p[0]; if (p[0] > t1) t1 = p[0]; }
  for (let i = 0; i < n; i++) { t[i] = good[i][0] - t0; w[i] = useErrors ? 1 / (good[i][2] * good[i][2]) : 1; sum += w[i]; }
  for (let i = 0; i < n; i++) { w[i] /= sum; mean += w[i] * good[i][1]; }
  for (let i = 0; i < n; i++) y[i] = good[i][1] - mean;
  return { t, y, w, n, start: t0, baseline: t1 - t0 };
}

// Best box (dips only) at one period: { sr, depth, duration, phaseStart }.
function bestBox(data, period, durations, sy, sw) {
  const { t, y, w, n } = data;
  const nb = Math.min(MAX_BINS, Math.max(10, Math.ceil(period / (Math.min(...durations) / BINS_PER_DURATION))));
  sy.fill(0, 0, nb); sw.fill(0, 0, nb);
  for (let i = 0; i < n; i++) {
    const c = t[i] / period;
    const b = ((c - Math.floor(c)) * nb) | 0;
    sy[b] += w[i] * y[i]; sw[b] += w[i];
  }
  let best = 0, depth = 0, duration = 0, start = 0;
  for (const d of durations) {
    const k = Math.max(1, Math.round((d / period) * nb));
    if (k * 2 >= nb) continue;
    let s = 0, r = 0;
    for (let j = 0; j < k; j++) { s += sy[j]; r += sw[j]; }
    for (let i = 0; i < nb; i++) {
      if (s < -1e-12 && r > 1e-9 && r < 0.5) {
        const v = (s * s) / (r * (1 - r));
        if (v > best) { best = v; depth = -s / (r * (1 - r)); duration = d; start = i / nb; }
      }
      const add = i + k < nb ? i + k : i + k - nb;
      s += sy[add] - sy[i]; r += sw[add] - sw[i];
    }
  }
  return { sr: Math.sqrt(best), depth, duration, phaseStart: start };
}

const near = (a, b) => Math.abs(a / b - 1) < 0.01;
function harmonicOf(period, peaks) {
  for (const q of peaks) for (const f of [1 / 3, 0.5, 2, 3]) if (near(period, q.period * f)) return q.period;
  return null;
}

// Full search. Returns the strongest distinct periods, each with its signal detection
// efficiency SDE = (peak - mean) / standard deviation of the whole spectrum.
export function searchBls(points, { peaks = 5, durations = DURATIONS_DAYS, periods = null, onProgress = null } = {}) {
  const data = prepare(points);
  if (data.n < 100) return { state: 'TOO_FEW_POINTS', n: data.n, peaks: [] };
  const grid = periods || periodGrid(data.baseline, { durations });
  if (!grid.length) return { state: 'BASELINE_TOO_SHORT', n: data.n, peaks: [] };
  const sy = new Float64Array(MAX_BINS), sw = new Float64Array(MAX_BINS);
  const power = new Float64Array(grid.length);
  let sum = 0, sumSq = 0;
  for (let i = 0; i < grid.length; i++) {
    const v = bestBox(data, grid[i], durations, sy, sw).sr;
    power[i] = v; sum += v; sumSq += v * v;
    if (onProgress && i % 2000 === 0) onProgress(i / grid.length);
  }
  const mean = sum / grid.length, sd = Math.sqrt(Math.max(0, sumSq / grid.length - mean * mean));
  const order = Array.from(power.keys()).sort((a, b) => power[b] - power[a]);
  const found = [];
  for (const i of order) {
    if (found.length >= peaks || !(power[i] > 0)) break;
    const period = grid[i];
    if (found.some((q) => near(period, q.period))) continue;
    const box = bestBox(data, period, durations, sy, sw);
    found.push({
      period, sde: sd > 0 ? (power[i] - mean) / sd : 0, depth: box.depth, durationDays: box.duration,
      epoch: data.start + (box.phaseStart * period + box.duration / 2),
      harmonicOf: harmonicOf(period, found),
    });
  }
  return { state: found.length ? 'SEARCHED' : 'NO_DIP_FOUND', n: data.n, baselineDays: data.baseline, trialPeriods: grid.length, minPeriod: grid[0], maxPeriod: grid[grid.length - 1], peaks: found };
}
