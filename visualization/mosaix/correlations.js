'use strict';

// Spatial cuts are symmetric. ΔWindow and acquisition-time plots are not.
const spatialPairs = (() => {
  function source(reference, left, right) {
    if (left === reference) return {suffix: '_ref' + left + '_l' + right, reverse: false};
    if (right === reference) return {suffix: '_ref' + right + '_l' + left, reverse: true};
    const lo = Math.min(left, right), hi = Math.max(left, right);
    return {suffix: (hi === lo + 1 ? '_adj' : '_pair') + lo + '_l' + hi, reverse: left > right};
  }

  function inventory(meta, windows, adjacent) {
    const names = Object.keys(meta.entries).filter(k => k.startsWith('corr_') && k.includes('_pair'));
    if (!names.length) return 0; // Older snapshots only support their configured reference.
    const expected = new Set();
    for (let i = 0; i < (meta.layer_count ?? 6); ++i) {
      for (let j = i + 2; j < (meta.layer_count ?? 6); ++j) {
        if (i === meta.reference_layer || j === meta.reference_layer) continue;
        for (const axis of ['x', 'y']) {
          for (const tag of windows ? ['', '_w0', '_w1', '_w2'] : [''])
            expected.add('corr_' + axis + tag + source(meta.reference_layer, i, j).suffix);
        }
      }
    }
    if (!adjacent || expected.size !== names.length || names.some(name => !expected.has(name)))
      throw new Error('Incomplete spatial reference correlations');
    return names.length;
  }

  // Apply after baseline subtraction in the original histogram orientation.
  function transpose(hist) {
    const nx = hist.fXaxis.fNbins + 2, ny = hist.fYaxis.fNbins + 2;
    function swapBins(bins) {
      if (bins.length !== nx * ny) throw new Error('Invalid correlation bin array');
      const out = bins.slice();
      for (let y = 0; y < ny; ++y)
        for (let x = 0; x < nx; ++x) out[x * ny + y] = bins[y * nx + x];
      return out;
    }
    hist.fArray = swapBins(hist.fArray);
    if (hist.fSumw2?.length) hist.fSumw2 = swapBins(hist.fSumw2);
    [hist.fXaxis, hist.fYaxis] = [hist.fYaxis, hist.fXaxis];
    [hist.fTsumwx, hist.fTsumwy] = [hist.fTsumwy, hist.fTsumwx];
    [hist.fTsumwx2, hist.fTsumwy2] = [hist.fTsumwy2, hist.fTsumwx2];
  }

  return {source, inventory, transpose};
})();
