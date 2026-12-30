'use strict';

// One complete ROOT is the immutable base of a short chain. Each step stores
// absolute spatial bin values, not counts to add again after a skipped poll.
const liveMaps = (() => {
  const moments = ['fTsumw','fTsumw2','fTsumwx','fTsumwx2','fTsumwy','fTsumwy2','fTsumwxy'];
  const isMap = name => name.startsWith('hit_xy_l') || name.startsWith('corr_');
  const fullName = id => 'snapshot_' + String(id).padStart(6,'0') + '.root';
  function check(ok) {
    if (!ok) throw new Error('Missing or inconsistent spatial map update');
  }

  function decode(buffer, meta, after, names) {
    const bytes = new Uint8Array(buffer), decoder = new TextDecoder('utf-8',{fatal:true});
    const frames = [];
    let at = 0;
    for (let id = after + 1; id <= meta.snapshot_id; ++id) {
      const newline = bytes.indexOf(10, at);
      check(newline > at && newline-at <= 262144);
      const header = JSON.parse(decoder.decode(bytes.subarray(at, newline)));
      check(header.snapshot_id === id && header.map_base === meta.map_base && header.run_id === meta.run_id);
      at = newline + 1;
      let length = 0;
      const keys = Object.keys(header.maps);
      check(keys.length === names.length && names.every(name => Object.hasOwn(header.maps,name)));
      for (const key of keys) {
        const [offset,count,entries,stats] = header.maps[key];
        check(offset === length && Number.isSafeInteger(count) && count >= 0 &&
          Number.isSafeInteger(entries) && entries >= 0 && stats.length === 7 && stats.every(Number.isFinite));
        length += count * 12;
      }
      check(at + length <= bytes.length);
      frames.push({maps:header.maps, data:new DataView(buffer,at,length)});
      at += length;
    }
    check(at === bytes.length);
    return frames;
  }

  function apply(hist, frames, entries) {
    check(hist?._typename === 'TH2D');
    let expected = hist.fEntries;
    for (const {maps, data} of frames) {
      const [offset, count, total, stats] = maps[hist.fName];
      let last = -1;
      for (let pos = offset; pos < offset + count*12; pos += 12) {
        const index = data.getUint32(pos, true), value = data.getFloat64(pos+4,true);
        check(index > last && index < hist.fArray.length && Number.isSafeInteger(value) && value >= hist.fArray[index]);
        last = index;
        expected += value - hist.fArray[index];
        hist.fArray[index] = value;
        if (hist.fSumw2?.length) hist.fSumw2[index] = value;
      }
      check(total === expected);
      hist.fEntries = total;
      moments.forEach((key,i) => { hist[key] = stats[i]; });
    }
    check(expected === entries);
    return hist;
  }

  async function reader(meta, cache) {
    let base, other;
    if (cache.baseBytes) {
      base = await JSROOT.openFile(cache.baseBytes);
      const first = JSON.parse((await base.readObject('snapshot_metadata')).fString);
      check(first.snapshot_id === meta.map_base && first.file === fullName(meta.map_base) &&
            first.run_id === meta.run_id && first.reference_layer === meta.reference_layer &&
            first.active_layer_mask === meta.active_layer_mask && first.timeframes <= meta.timeframes &&
            first.monitoring_mask?.session === meta.monitoring_mask?.session &&
            first.monitoring_mask?.revision === meta.monitoring_mask?.revision);
    }
    if (cache.otherBytes) {
      other = await JSROOT.openFile(cache.otherBytes);
      check(JSON.stringify(JSON.parse((await other.readObject('snapshot_metadata')).fString)) === JSON.stringify(meta));
    }
    return {async readObject(name) {
      if (!isMap(name)) return other.readObject(name);
      const hist = await base.readObject(name);
      check(hist?.fName === name);
      return apply(hist, cache.frames, meta.entries[name]);
    }};
  }

  async function open(meta, cache, previous, names, pin, get) {
    const base = meta.map_base;
    check(Number.isSafeInteger(base) && base >= 1 && base < meta.snapshot_id && meta.snapshot_id-base < 32);
    const prior = previous?.meta?.run_id === meta.run_id ? previous : null;
    const old = prior?.meta.map_base === base ? prior.bytes : null;
    if (pin || !names.length) cache.otherBytes ??= await get(meta.file);
    if (pin || names.length) {
      cache.baseBytes ??= old?.baseBytes ?? (prior?.meta.snapshot_id === base ? prior.bytes : null)
                         ?? await get(fullName(base));
      const selection = pin ? 'all' : names.join(',');
      if (!cache.pinned && cache.selection !== selection) {
        const reuse = old?.selection === selection && prior.meta.snapshot_id <= meta.snapshot_id;
        const after = reuse ? prior.meta.snapshot_id : base;
        const frames = reuse ? old.frames : [];
        if (pin) names = Object.keys(meta.entries).filter(isMap);
        cache.frames = after === meta.snapshot_id ? frames : frames.concat(decode(
          await get('map-delta?base='+base+'&after='+after+'&end='+meta.snapshot_id+'&maps='+selection),
          meta, after, names));
        cache.selection = selection;
        cache.pinned = pin;
      }
    }
    return reader(meta,cache);
  }
  return {open,reader};
})();
