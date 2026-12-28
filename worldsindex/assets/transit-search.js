// Rules around the box least squares search (bls.js). Pure functions: no DOM, no network.

// The search was checked on single TESS 2-minute mission files only (WorldsIndex P07, R0005), so it is
// offered for exactly one such stream: not for packaged ground-based series, Kepler, K2, full-frame
// files or several files joined together.
export function searchable(streams) {
  return streams.length === 1 && streams[0].live === true
    && /mast:TESS\/product\/tess\d{13}-s\d{4}-\d{16}-\d{4}-s_lc\.fits$/.test(String(streams[0].dataset?.sourceUrl || ''));
}

// Weighted variance removed by one sine wave (with an offset) of this period.
function waveVariance(t, y, w, period) {
  let c = 0, s = 0, cc = 0, ss = 0, cs = 0, yc = 0, ys = 0;
  for (let i = 0; i < t.length; i++) {
    const a = 2 * Math.PI * t[i] / period, x = Math.cos(a), z = Math.sin(a), k = w[i];
    c += k * x; s += k * z; cc += k * x * x; ss += k * z * z; cs += k * x * z; yc += k * y[i] * x; ys += k * y[i] * z;
  }
  cc -= c * c; ss -= s * s; cs -= c * s;
  const det = cc * ss - cs * cs;
  return det > 1e-12 ? (yc * yc * ss - 2 * yc * ys * cs + ys * ys * cc) / det : 0;
}

// Weighted variance removed by the box a search reported.
function boxVariance(t, y, w, period, middle, duration) {
  let r = 0, s = 0;
  for (let i = 0; i < t.length; i++) {
    const c = (t[i] - middle) / period, phase = c - Math.round(c);
    if (Math.abs(phase * period) <= duration / 2) { r += w[i]; s += w[i] * y[i]; }
  }
  return r > 0 && r < 1 ? (s * s) / (r * (1 - r)) : 0;
}

// Does a smooth wave at 1/2 or 1/3 of the peak's period describe the data better than its box?
// `data` is prepare(points) from bls.js; `peak` is one entry of searchBls().peaks.
export function smoothVariation(data, peak, divisors = [2, 3]) {
  const { t, y, w, start } = data;
  const box = boxVariance(t, y, w, peak.period, peak.epoch - start, peak.durationDays);
  let wave = 0, divisor = null;
  for (const d of divisors) { const v = waveVariance(t, y, w, peak.period / d); if (v > wave) { wave = v; divisor = d; } }
  return { smooth: wave > box, divisor, wave, box };
}

// Seen in R0010 (TIC 161687211, sector 78): one drop to 55% brightness beat a real 2.5% dip in every
// box it fitted. A repeating dip should be carried by several events of similar depth. For the strongest
// peak, the mean drop of each transit event is measured; if one event holds most of the box's signal
// (its share of the summed drop is above `share`) the peak is called a single event, not a repeat.
export function singleEvent(data, peak, { share = 0.6 } = {}) {
  const { t, y, w, start } = data, middle = peak.epoch - start, half = peak.durationDays / 2;
  const events = new Map();
  for (let i = 0; i < t.length; i++) {
    const k = Math.round((t[i] - middle) / peak.period);
    if (Math.abs(t[i] - middle - k * peak.period) > half) continue;
    const e = events.get(k) || { drop: 0, weight: 0, n: 0 }; e.drop += -y[i] * w[i]; e.weight += w[i]; e.n += 1; events.set(k, e);
  }
  const drops = [...events.values()].filter((e) => e.n > 0).map((e) => Math.max(0, e.drop)).sort((a, b) => b - a);
  const total = drops.reduce((a, b) => a + b, 0);
  const top = total > 0 ? drops[0] / total : 0;
  return { single: drops.length < 2 || top > share, events: drops.length, topShare: top };
}
