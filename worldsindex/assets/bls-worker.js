import { searchBls, prepare } from './bls.js?v=20261223';
import { smoothVariation, singleEvent } from './transit-search.js?v=20261228';
self.onmessage = (event) => {
  try {
    const result = searchBls(event.data.points, { onProgress: (fraction) => self.postMessage({ progress: fraction }) });
    // Strongest peak only: is a smooth wave at half or a third of its period a better description?
    const data = result.peaks.length ? prepare(event.data.points) : null;
    const smooth = data ? smoothVariation(data, result.peaks[0]) : null;
    const single = data ? singleEvent(data, result.peaks[0]) : null;
    self.postMessage({ result, smooth, single });
  } catch (error) {
    self.postMessage({ error: String(error?.message || error) });
  }
};
