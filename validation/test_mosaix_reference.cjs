// No browser or ROOT installation required. Run with node --test.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../visualization/mosaix/correlations.js'), 'utf8');
const pairs = vm.runInNewContext(source + '\nspatialPairs;');

test('all ordered reference choices map onto a recorded pair in the correct orientation', () => {
  for (let ref = 0; ref < 6; ref++) for (const windows of [false, true]) {
    const meta = {reference_layer:ref, entries:{}};
    assert.equal(pairs.inventory(meta, windows, true), 0);
    const mapped = new Map();
    for (let i = 0; i < 6; i++) {
      if (i !== ref) mapped.set('_ref' + ref + '_l' + i, [ref,i]);
      if (i < 5) mapped.set('_adj' + i + '_l' + (i+1), [i,i+1]);
      for (let j = i+2; j < 6; j++) {
        if ([i,j].includes(ref)) continue;
        const tail = '_pair' + i + '_l' + j;
        mapped.set(tail, [i,j]);
        for (const axis of ['x','y'])
          for (const tag of windows ? ['', '_w0','_w1','_w2'] : [''])
            meta.entries['corr_' + axis + tag + tail] = 0;
      }
    }
    assert.equal(pairs.inventory(meta, windows, true), (ref === 0 || ref === 5 ? 6 : 7) * (windows ? 8 : 2));
    for (let l = 0; l < 6; l++) for (let r = 0; r < 6; r++) if (r !== l) {
      const {suffix, reverse} = pairs.source(ref,l,r);
      assert.deepEqual(mapped.get(suffix), reverse ? [r,l] : [l,r]);
    }
    delete meta.entries[Object.keys(meta.entries)[0]];
    assert.throws(() => pairs.inventory(meta, windows, true));
  }
});

test('axis reversal preserves all flow bins, statistical moments, and counts', () => {
  const hist = {fArray:Float64Array.from({length:20}, (_,i) => i),
    fSumw2:Float64Array.from({length:20}, (_,i) => i*i), fEntries:190,
    fXaxis:{fNbins:2},fYaxis:{fNbins:3},fTsumwx:2,fTsumwy:7,fTsumwx2:3,fTsumwy2:8,fTsumwxy:11};
  const original = structuredClone(hist);
  pairs.transpose(hist);
  assert.equal(hist.fXaxis.fNbins, 3);
  assert.equal(hist.fTsumwx, 7);
  for (let y = 0; y < 5; y++) for (let x = 0; x < 4; x++) {
    assert.equal(hist.fArray[x*5+y], y*4+x);
    assert.equal(hist.fSumw2[x*5+y], (y*4+x)**2);
  }
  pairs.transpose(hist);
  assert.deepEqual(original, hist);
});
