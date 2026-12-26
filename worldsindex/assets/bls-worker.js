import { searchBls, prepare } from './bls.js?v=20261223';
import { smoothVariation } from './transit-search.js?v=20261225';
self.onmessage = (event) => {
  try {
    const result = searchBls(event.data.points, { onProgress: (fraction) => self.postMessage({ progress: fraction }) });
    // Strongest peak only: is a smooth wave at half or a third of its period a better description?
    const smooth = result.peaks.length ? smoothVariation(prepare(event.data.points), result.peaks[0]) : null;
    self.postMessage({ result, smooth });
  } catch (error) {
    self.postMessage({ error: String(error?.message || error) });
  }
};
