'use strict';

// Keep the actual extrema and temporal ordering in every horizontal pixel.
// Detail views use the untouched TGraph, including sparse IDs and empty TFs.
function trackEnvelope(x, y, width) {
  const last = x.length - 1;
  if (x.length <= width * 2 || !(x[last] > x[0])) return {x, y};
  const outX = [], outY = [];
  const scale = width / (x[last] - x[0]);
  let previous = -1;
  function emit(i) {
    if (i === previous) return;
    previous = i;
    outX.push(x[i]);
    outY.push(y[i]);
  }
  emit(0);
  for (let i = 0; i <= last;) {
    const pixel = Math.floor((x[i] - x[0]) * scale);
    let low = i, high = i;
    while (++i <= last && Math.floor((x[i] - x[0]) * scale) === pixel) {
      if (y[i] < y[low]) low = i;
      if (y[i] > y[high]) high = i;
    }
    emit(Math.min(low, high));
    emit(Math.max(low, high));
  }
  emit(last);
  return {x:Float64Array.from(outX), y:Float64Array.from(outY)};
}

if (typeof WorkerGlobalScope !== 'undefined' && self instanceof WorkerGlobalScope) {
  self.onmessage = ({data:{x, y, width}}) => self.postMessage(trackEnvelope(x, y, width));
}

// Drawing is serialized by the dashboard. Keep one worker for large live runs.
// The self-contained offline page never needs a worker script or a network.
let seriesWorker;
async function previewGraph(hist, width) {
  const x = hist.fX, y = hist.fY;
  if (x.length <= width * 2) return hist;
  let points;
  if (x.length >= 50000 && !window.mosaixArchive && typeof Worker === 'function' && seriesWorker !== null) {
    try {
      seriesWorker ??= new Worker('/series.js');
      points = await new Promise((resolve, reject) => {
        const timer = setTimeout(reject, 3000);
        seriesWorker.onmessage = ({data}) => { clearTimeout(timer); resolve(data); };
        seriesWorker.onerror = () => { clearTimeout(timer); reject(); };
        // Do not detach the original graph. Expand needs its full-resolution arrays.
        seriesWorker.postMessage({x, y, width});
      });
    } catch {
      seriesWorker?.terminate();
      seriesWorker = null;
    } finally {
      if (seriesWorker) seriesWorker.onmessage = seriesWorker.onerror = null;
    }
  }
  points ??= trackEnvelope(x, y, width);
  return Object.assign(Object.create(Object.getPrototypeOf(hist)), hist,
    {fX:points.x, fY:points.y, fNpoints:points.x.length, fHistogram:null});
}
