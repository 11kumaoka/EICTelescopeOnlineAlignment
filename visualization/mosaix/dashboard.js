'use strict';

const $ = selector => document.querySelector(selector);
const format = n => n.toLocaleString('en-US');
const layerCount = typeof sensorBounds === 'undefined' ? 6 : sensorBounds.length;
const layers = Array.from({length: layerCount}, (_, i) => i);
function layerLabel(i, full = false) {
  if (!daqPlanes) return (full ? 'Layer ' : 'L') + i;
  const plane = String(daqPlanes[i]).padStart(2, '0');
  return full ? `Plane ${plane} (L${i})` : `P${plane} · L${i}`;
}
const plots = $('#plots');
const notice = $('#notice');
const dialog = $('dialog');
// The server supplies the mode before any snapshot can be drawn. A delayed or
// unavailable set feed must never cause a fallback to acquisition residuals.
const setMode = window.mosaixSetMode !== false;
if (setMode) {
  plots.dataset.setMode = 'true';
  const panel = $('#stable-track-residuals');
  panel.hidden = false;
  panel.append(element('div', 'Waiting for stable track-set data…', 'track-note'));
  let latestRun, rendered;
  function showStable() {
    if (plots.dataset.view !== 'tracks' || document.hidden || latestRun === rendered) return;
    renderStableResiduals(panel, latestRun);
    rendered = latestRun;
  }
  document.addEventListener('mosaix-set-run', ({detail}) => { latestRun = detail; showStable(); });
  document.addEventListener('mosaix-view', showStable);
}
const views = {
  hits: () => layers.map(i => ({name: `hit_xy_l${i}`, title: layerLabel(i, true), layer: i, option: 'COLZ'})),
  correlations: (ref, tag = '', adjacent = false, acquisition = ref) => ['x', 'y'].flatMap(axis =>
    layers.filter(i => adjacent ? i > 0 : i !== ref).map(i => {
      const left = adjacent ? i - 1 : ref;
      const pair = adjacent ? {suffix: `_adj${left}_l${i}`} : spatialPairs.source(acquisition, left, i);
      return {name: `corr_${axis}${tag}${pair.suffix}`, reverse: pair.reverse,
              title: `${layerLabel(left)} × ${layerLabel(i)}`, left, layer: i, axis, option: 'COLZ'};
    })),
  quality: (hasLayerRawHits, hasMaskCounts) => [
    {name: 'timeframes', title: 'Timeframe counts'},
    ...(hasLayerRawHits ? [{name: 'raw_hits_by_layer', title: 'Raw hits per TF',
      rawDistribution: true, option: 'L LOGX LOGY'}] : []),
    ...(hasMaskCounts ? [{name: 'pixel_mask_counts', title: 'Pixel mask · Accepted TFs', option: 'COLZ TEXT'}] : [])
  ],
  windows: ref => layers.filter(i => i !== ref).map(i => ({
    name: `delta_time_ref${ref}_l${i}`, title: `${layerLabel(i)} − ${layerLabel(ref)}`, layer: i, option: 'COLZ'
  })),
  tracks: () => [
    ...(setMode ? [] : ['x', 'y']).flatMap(axis => layers.map(layer => ({
      name: `residual_${axis}_l${layer}`, title: layerLabel(layer, true), layer, residual: axis, option: 'HIST'
    }))),
    ...[['track_chi2', 'χ²'], ['track_chi2_ndf', 'χ² / NDF'], ['track_ndf', 'NDF'],
        ['track_measurements', 'Measurements'], ['tracks_per_event', 'Tracks / event']]
      .map(([name, title]) => ({name, title, option: 'HIST'}))
  ]
};

let current, timer, busy = false, paused = false;
let baseline;
let pendingRefresh, viewGeneration = 0;
let statusController;
const rootViews = new Set(['hits', 'correlations', 'quality', 'tracks']);

function seconds(view = plots.dataset.view) {
  const interval = Number($('#interval').value);
  return interval > 0 ? interval : (window.mosaixIntervals?.[view] ?? 2);
}

function sameSnapshot(a, b) {
  return !!a && !!b && a.run_id === b.run_id && a.snapshot_id === b.snapshot_id &&
    a.captured_unix_ms === b.captured_unix_ms && a.monitoring_mask?.session === b.monitoring_mask?.session &&
    a.monitoring_mask?.revision === b.monitoring_mask?.revision;
}


// A tab-local baseline is valid only within one monitoring mask revision.
function mapRange(meta, action, bytes) {
  if (action === 'reset') return {meta, bytes};
  if (!baseline || action === 'cumulative') return;
  const start = baseline.meta;
  const runs = m => Object.keys(m.run_numbers).sort().join(',');
  if (meta.monitoring_mask?.session !== start.monitoring_mask?.session ||
      meta.monitoring_mask?.revision !== start.monitoring_mask?.revision ||
      meta.run_id !== start.run_id || runs(meta) !== runs(start) ||
      meta.reference_layer !== start.reference_layer || meta.active_layer_mask !== start.active_layer_mask ||
      meta.snapshot_id < start.snapshot_id || meta.timeframes < start.timeframes ||
      meta.captured_unix_ms < start.captured_unix_ms) return;
  return baseline;
}

function mapZoom(hist, spec) {
  const axis = spec.axis === 'x' ? 0 : 1;
  const sensor = spec.axis
    ? [sensorBounds[spec.left][axis], sensorBounds[spec.layer][axis]]
    : sensorBounds[spec.layer];
  let bounds = sensor;
  const nx = hist.fXaxis.fNbins, ny = hist.fYaxis.fNbins;
  // Use bin edges so the outermost occupied bins are fully visible.
  // ROOT stores X fastest, with underflow and overflow on both axes.
  if (hist.fEntries) {
    let left = nx, right = 0, bottom = ny, top = 0;
    for (let j = 0; j < ny; ++j) {
      const start = (j + 1) * (nx + 2) + 1;
      for (let i = 0; i < nx; ++i) {
        if (!hist.fArray[start + i]) continue;
        left = Math.min(left, i);
        right = Math.max(right, i + 1);
        bottom = Math.min(bottom, j);
        top = Math.max(top, j + 1);
      }
    }
    function edges(axis, first, last) {
      const step = (axis.fXmax - axis.fXmin) / axis.fNbins;
      return [axis.fXmin + first * step, axis.fXmin + last * step];
    }
    if (left < right) {
      bounds = [edges(hist.fXaxis, left, right), edges(hist.fYaxis, bottom, top)];
      if ($('#map-fit').value === 'sensor') {
        bounds = bounds.map(([lo, hi], i) => [Math.min(lo, sensor[i][0]), Math.max(hi, sensor[i][1])]);
      }
    }
  }
  return bounds.flatMap(([lo, hi]) => {
    const margin = (hi - lo) * .10;
    return [lo - margin, hi + margin];
  });
}

async function subtractMap(hist, startFile, range) {
  // The reset baseline is one compressed immutable snapshot, even after server retention.
  // Subtract in the original orientation, including underflow, overflow and moments.
  const start = await startFile.readObject(hist.fName);
  if (!start || start.fName !== hist.fName || start.fEntries !== range.meta.entries[hist.fName] ||
      start.fArray.length !== hist.fArray.length ||
      ['fXaxis', 'fYaxis'].some(axis => ['fNbins','fXmin','fXmax'].some(k => start[axis][k] !== hist[axis][k])))
    throw new Error('Map axes changed · Show cumulative to clear the baseline');
  const sums = ['fEntries','fTsumw','fTsumw2','fTsumwx','fTsumwx2','fTsumwy','fTsumwy2','fTsumwxy'];
  let count = 0;
  for (let i = 0; i < hist.fArray.length; ++i) {
    const delta = hist.fArray[i] - start.fArray[i];
    if (delta < 0) throw new Error('Map counts decreased · Show cumulative to clear the baseline');
    hist.fArray[i] = delta;
    if (hist.fSumw2?.length) hist.fSumw2[i] = delta;
    count += delta;
  }
  sums.forEach(key => { hist[key] -= start[key]; });
  if (count !== hist.fEntries) throw new Error('Inconsistent map delta for ' + hist.fName);
}

function element(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

const hotLayer = $('#hot-layer');
for (const layer of layers) hotLayer.add(new Option(layerLabel(layer), layer));

const maskKey = p => [p.layer, p.tile, p.column, p.row].join('/');
const pixelOf = ({layer, tile, column, row}) => ({layer, tile, column, row});
let maskVersion, pendingMask, maskError = '';
let selectedPixels = new Map();
let runMessage = '';
function updateRunState(state) {
  if (window.mosaixArchive) return;
  const source = window.mosaixDirectMxtf ? 'MXTF acquisition' : 'Replay';
  const message = {
    failed: source + ' failed · Partial results · Last saved data only',
    stopped: source + ' stopped',
    completed: source + ' completed',
    aligning: 'Acquisition completed · Alignment in progress',
    'alignment-failed': 'Acquisition completed · Alignment failed · Partial results',
    'alignment-unavailable': 'Acquisition completed · Alignment status unavailable'
  }[state] || '';
  if (message === runMessage) return;
  runMessage = message;
  const banner = $('#run-state');
  if (banner) {
    banner.hidden = !message;
    banner.textContent = message;
  }
  showHotChannels(current?.hot_channels);
}

function canApplyMask(mask) {
  return mask?.live && !window.mosaixArchive && !runMessage;
}

function restoreSelection(mask) {
  selectedPixels = new Map((mask?.pixels ?? []).map(p => [maskKey(p), p]));
  maskError = '';
}

async function submitMask(pixels) {
  const mask = current.monitoring_mask;
  if (!canApplyMask(mask) || pendingMask) return;
  const command = {session: mask.session, revision: mask.revision + 1, pixels};
  pendingMask = command;
  maskError = '';
  showHotChannels(current.hot_channels);
  try {
    const response = await fetch('monitoring-mask', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(command)
    });
    if (!response.ok) throw new Error(response.status === 409
      ? 'Mask changed or run ended. Refresh before retrying.' : 'Cannot submit mask (' + response.status + ').');
  } catch (err) {
    if (pendingMask !== command) return;
    pendingMask = null;
    maskError = err.message;
    showHotChannels(current.hot_channels);
  }
}

function maskControls(rows) {
  const mask = current.monitoring_mask;
  const version = JSON.stringify([current.run_id, mask?.session, mask?.revision]);
  if (version !== maskVersion) {
    maskVersion = version;
    restoreSelection(mask);
    pendingMask = null;
  }
  if (pendingMask && !canApplyMask(mask)) {
    pendingMask = null;
    maskError = 'Run ended before the mask was applied.';
  }
  const active = new Map((mask?.pixels ?? []).map(p => [maskKey(p), p]));
  const changed = active.size !== selectedPixels.size || Array.from(active.keys()).some(k => !selectedPixels.has(k));
  const redraw = () => showHotChannels(current.hot_channels);
  const busy = !!pendingMask;
  $('#mask-select').disabled = busy || !rows.length;
  $('#mask-select').onclick = () => {
    for (const p of rows) selectedPixels.set(maskKey(p), pixelOf(p));
    redraw();
  };
  $('#mask-undo').disabled = busy || !changed;
  $('#mask-undo').onclick = () => { restoreSelection(mask); redraw(); };
  $('#mask-apply').disabled = busy || !canApplyMask(mask) || !changed || selectedPixels.size > 2048;
  $('#mask-apply').onclick = () => submitMask([...selectedPixels.values()]);
  $('#mask-clear').disabled = busy || !canApplyMask(mask) || !active.size;
  $('#mask-clear').onclick = () => { selectedPixels.clear(); submitMask([]); };
  $('#mask-export').disabled = !selectedPixels.size;
  $('#mask-export').onclick = () => {
    const json = JSON.stringify([...selectedPixels.values()], null, 2);
    const link = element('a');
    link.href = URL.createObjectURL(new Blob([json], {type: 'application/json'}));
    link.download = 'pixel_mask.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  $('#mask-state').textContent = maskError || (busy ? 'Waiting for the next snapshot to confirm the mask. If paused, click Refresh.' :
    selectedPixels.size > 2048 ? 'Select at most 2048 pixels for online use.' :
    canApplyMask(mask) ? 'Apply or clear resets hit maps and correlations for all viewers. Tracking is unchanged.' :
    'Offline snapshot · Select pixels to export a run mask.');
  $('#mask-summary').textContent = active.size + ' active · ' + selectedPixels.size + ' selected' +
    (changed ? ' · Unapplied edits' : '');
  const list = $('#mask-list');
  list.replaceChildren();
  for (const [key, p] of new Map([...active, ...selectedPixels])) {
    const checked = selectedPixels.has(key);
    const state = active.has(key) ? (checked ? 'Active' : 'Remove') : 'Add';
    const button = element('button', layerLabel(p.layer) + ' T' + p.tile + ' C' + p.column + ' R' + p.row +
      ' · ' + state + (checked ? ' ×' : ' ↶'));
    button.disabled = busy;
    button.onclick = () => {
      if (checked) selectedPixels.delete(key);
      else selectedPixels.set(key, p);
      redraw();
    };
    list.append(button);
  }
  return active;
}

function showHotChannels(data) {
  if (plots.dataset.view !== 'quality' || document.hidden) return;
  const panel = $('#hot-channels');
  panel.hidden = !data;
  if (!data) return;
  const threshold = Number($('#hot-min').value);
  const hideMasked = $('#hot-hide').checked;
  const rows = data.channels.filter(c =>
    (!hotLayer.value || c.layer === Number(hotLayer.value)) && !(hideMasked && c.masked)
    && 100 * c.frames >= threshold * data.accepted);
  rows.sort((a, b) => b.frames - a.frames || b.hits - a.hits || a.layer - b.layer ||
    a.tile - b.tile || a.column - b.column || a.row - b.row);
  $('#hot-count').textContent = format(rows.length) + ' shown';
  $('#hot-rule').textContent = 'Hits in ≥ ' + data.min_frames + ' distinct TFs · ' +
    format(data.accepted) + ' accepted TFs · Before masking and clustering · Top ' +
    data.limit_per_layer + ' per layer by TF occupancy';
  const active = maskControls(rows);
  const body = panel.querySelector('tbody');
  const scroll = panel.querySelector('.hot-scroll');
  const offset = scroll.scrollTop;
  body.replaceChildren();
  if (!rows.length) {
    const message = data.accepted < data.min_frames
      ? 'Waiting for ' + data.min_frames + ' accepted TFs' : 'No candidates match these filters';
    const cell = element('td', message);
    cell.colSpan = 9;
    body.insertRow().append(cell);
  }
  for (const c of rows) {
    const row = body.insertRow();
    for (const value of [layerLabel(c.layer), c.tile, c.column, c.row, format(c.hits), format(c.frames)])
      row.append(element('td', value));
    const pct = 100 * c.frames / data.accepted;
    const occupancy = element('td', pct < .01 ? '<0.01%' : pct.toFixed(2) + '%');
    const bar = element('span', undefined, 'hot-bar');
    bar.style.setProperty('--fill', pct + '%');
    occupancy.prepend(bar);
    const status = element('td');
    status.append(element('span', c.masked ? 'Masked' : 'Unmasked', c.masked ? 'masked' : 'unmasked'));
    const choice = element('td');
    const check = element('input');
    check.type = 'checkbox';
    const key = maskKey(c);
    check.setAttribute('aria-label', 'Monitoring mask ' + key);
    check.checked = selectedPixels.has(key);
    check.disabled = !!pendingMask;
    check.onchange = () => {
      if (check.checked) selectedPixels.set(key, pixelOf(c));
      else selectedPixels.delete(key);
      maskControls(rows);
    };
    choice.append(check);
    if (active.has(key)) choice.append(' Active');
    row.append(occupancy, status, choice);
  }
  scroll.scrollTop = offset;
}
for (const control of [hotLayer, $('#hot-min'), $('#hot-hide')]) {
  control.onchange = () => {
    $('#hot-channels .hot-scroll').scrollTop = 0;
    showHotChannels(current?.hot_channels);
  };
}

function summary(meta, reference) {
  const dl = element('dl');
  function item(label, value) {
    const field = element('div');
    const dd = element('dd', value);
    field.append(element('dt', label), dd);
    dl.append(field);
    return dd;
  }
  item('Run ID', meta.run_id || '—');
  item('Run number', Object.keys(meta.run_numbers).join(', '));
  item('Snapshot', '#' + meta.snapshot_id);
  item('Timeframes', format(meta.timeframes));
  if (meta.monitoring_mask?.revision) {
    item('Monitoring mask', format(meta.monitoring_mask.pixels.length) + ' px');
    item('Map TFs', format(meta.timeframes - meta.monitoring_mask.since_tf));
  }
  item(meta.monitoring_mask?.revision ? 'Map hits' : 'Total hits', format(layers.reduce((sum, i) => sum + meta.entries['hit_xy_l' + i], 0)));
  item('ΔWindow reference', layerLabel(meta.reference_layer, true));
  if (reference !== undefined) item('Spatial reference', layerLabel(reference, true));
  const versions = item('Alignment · TF');
  for (const [key, count] of Object.entries(meta.alignment_versions)) {
    const label = key === 'unassigned' ? 'Unassigned' : 'v' + key;
    versions.append(element('span', label + ' · ' + format(count)));
  }
  const disabled = layers.filter(i => !((meta.active_layer_mask ?? ((1 << layers.length) - 1)) & (1 << i)));
  if (disabled.length) item('Inactive', disabled.map(i => layerLabel(i)).join(', '));
  if (daqPlanes) {
    const row = element('div', 'Beam →', 'beam-order');
    for (const i of layers) row.append(element('span', layerLabel(i, true)));
    const summary = document.createDocumentFragment();
    summary.append(dl, row);
    return summary;
  }
  return dl;
}

// Combine raw moments across runs and versions, including histogram flow bins.
function trackStats(meta, specs) {
  const entries = meta.entries;
  const groups = Object.values(meta.track_summary ?? {}).flatMap(run => Object.values(run));
  const sum = (rows, key) => rows.every(row => Number.isFinite(row?.[key]))
    ? rows.reduce((total, row) => total + row[key], 0) : NaN;
  const check = (name, count) => {
    if (entries[name] !== count) throw new Error('Inconsistent track count for ' + name);
  };
  const events = entries.tracks_per_event, tracks = entries.track_chi2;
  if (meta.track_summary) {
    check('tracks_per_event', sum(groups, 'events'));
    check('track_chi2', sum(groups, 'tracks'));
    check('track_chi2_ndf', tracks - sum(groups, 'invalid_ndf'));
  }
  for (const key of ['track_chi2', 'track_ndf', 'track_measurements']) check(key, tracks);
  function moments(name, rows) {
    if (!meta.track_summary || rows.some(row => row?.count == null)) return {};
    const n = sum(rows, 'count');
    check(name, n);
    if (!n) return {};
    const mean = sum(rows, 'sum') / n;
    const variance = sum(rows, 'sum_squares') / n - mean ** 2;
    return {mean, sigma: Math.sqrt(Math.max(0, variance))};
  }
  const ratio = moments('track_chi2_ndf', groups.map(g => g.chi2_ndf));
  const totals = {x: 0, y: 0};
  for (const spec of specs) {
    if (!spec.residual) continue;
    const key = 'residual_' + spec.residual + '_um';
    spec.stats = moments(spec.name, groups.map(g => g[key]?.[spec.layer]));
    totals[spec.residual] += entries[spec.name];
    if (spec.residual === 'y') check(spec.name, entries['residual_x_l' + spec.layer]);
  }
  const dl = element('dl');
  const fields = [['PhysicsEvents', format(events)], ['Resolved tracks', format(tracks)],
    ['Mean χ² / NDF', decimal(ratio.mean)]];
  if (!setMode) fields.push(['X residuals', format(totals.x)], ['Y residuals', format(totals.y)]);
  for (const [label, value] of fields) {
    const field = element('div');
    field.append(element('dt', label), element('dd', value));
    dl.append(field);
  }
  return dl;
}

function timeframeSpecs(meta) {
  const window = meta.mean_tracks_window;
  const runs = Object.entries(meta.run_numbers);
  if (!Number.isSafeInteger(window) || window < 1 ||
      meta.entries.track_multiplicity !== meta.timeframes ||
      runs.some(([, n]) => !Number.isSafeInteger(n) || n < 1) ||
      runs.reduce((sum, [, n]) => sum + n, 0) !== meta.timeframes)
    throw new Error('Invalid timeframe track totals');
  const specs = [{name: 'track_multiplicity', title: 'Track Multiplicity', option: 'HIST'}];
  for (const [run, points] of runs) {
    const suffix = runs.length > 1 ? '_run' + run : '';
    const label = suffix ? ' · Run ' + run : '';
    specs.push({name: 'tracks_per_timeframe' + suffix, title: 'Tracks per Timeframe' + label,
                option: 'AP', points},
               {name: 'mean_tracks_per_timeframe' + suffix,
                title: `Mean Tracks per Timeframe · ${window} TF` + label, option: 'ALP', points});
  }
  if (runs.length === 1) [specs[0], specs[1]] = [specs[1], specs[0]];
  specs[0].startTimeframes = true;
  return specs;
}

function decimal(value) {
  return Number.isFinite(value) ? value.toFixed(4) : 'N/A';
}

async function fetchData(path, json = false) {
  try {
    const live = path === 'latest.json' && !window.mosaixArchive && typeof liveMaps !== 'undefined';
    const {body, headers} = await monitorRead('/' + path + (live ? '?live=1' : ''), !json);
    if (path === 'latest.json' || path === 'latest.json?full=1') {
      updateRunState(headers?.get?.('X-Mosaix-Run-State'));
    }
    return json ? JSON.parse(body) : body;
  } catch (error) {
    if (error.status === 404 && json && !current) return null;
    error.expired = error.status === 404 && !json;
    throw error;
  }
}

// Manual refresh leaves the shared snapshot and the other sheets intact.
const localSnapshots = new Map();
let sharedSnapshot;
let displayedMaps = new Map();

// An unchanged map can keep its painter. Never infer identical bins from the
// entry count alone: check orientation, axes, mask, zoom, and every flow bin.
function reusableMap(record, hist, spec, meta, range) {
  if (!record || record.range !== range || record.run !== meta.run_id ||
      record.mask !== meta.monitoring_mask?.revision || record.session !== meta.monitoring_mask?.session ||
      record.reverse !== spec.reverse || record.option !== spec.option ||
      record.hist.fEntries !== hist.fEntries || spec.zoom.some((v, i) => record.zoom[i] !== v)) return false;
  for (const axis of ['fXaxis', 'fYaxis'])
    for (const k of ['fNbins', 'fXmin', 'fXmax'])
      if (record.hist[axis][k] !== hist[axis][k]) return false;
  const a = record.hist.fArray, b = hist.fArray;
  if (a.length !== b.length) return false;
  for (let i = 0; i < b.length; ++i) if (a[i] !== b[i]) return false;
  return true;
}
function showSnapshot() {
  const view = plots.dataset.view;
  const snapshot = localSnapshots.get(view) ?? sharedSnapshot;
  const banner = $('#map-range');
  banner.hidden = !snapshot?.range || !['hits', 'correlations'].includes(view);
  if (!banner.hidden) {
    const {meta, range} = snapshot;
    const start = range.meta;
    const hits = layers.reduce((n,i) => n + meta.entries['hit_xy_l'+i] - start.entries['hit_xy_l'+i], 0);
    banner.querySelector('span').textContent = 'Hit maps & correlations since #' + start.snapshot_id +
      ' (' + new Date(start.captured_unix_ms).toLocaleTimeString('en-GB') + ') · ' +
      format(meta.timeframes - start.timeframes) + ' TF · ' + format(hits) +
      ' hits · Run totals unchanged';
  }
  $('#summary').replaceChildren();
  $('#timestamp').textContent = $('#timestamp').title = $('#file').textContent = '';
  if (!snapshot) return;
  const {meta, acquired} = snapshot;
  $('#summary').append(summary(meta, view === 'correlations' && $('#pairs').value === 'reference' ? snapshot.reference : undefined));
  $('#timestamp').textContent = 'Retrieved ' + acquired.toLocaleTimeString('en-GB');
  $('#timestamp').title = acquired.toLocaleString();
  $('#file').textContent = meta.file + '  ·  Captured ' + new Date(meta.captured_unix_ms).toLocaleString('en-GB');
}

async function load(action, target, generation, retry = true) {
  const view = plots.dataset.view;
  const changingView = ['view', 'fit', 'reference', 'hold'].includes(action);
  const previous = localSnapshots.get(view) ?? sharedSnapshot;
  // A view change is a local operation, including when paused. Manual refresh
  // advances only that tab. An automatic refresh rejoins all tabs.
  const pinned = changingView ? previous : null;
  const meta = pinned?.meta ?? await fetchData(retry ? 'latest.json' : 'latest.json?full=1', true);
  if (!meta) return null;
  if (!Number.isSafeInteger(meta.snapshot_id) || meta.snapshot_id < 1 ||
      meta.file !== (meta.map_base === undefined ? 'snapshot_' : 'live_') + String(meta.snapshot_id).padStart(6, '0') + '.root' ||
      !layers.includes(meta.reference_layer) || !Number.isSafeInteger(meta.timeframes))
    throw new Error('Invalid snapshot index');
  if (!retry && previous?.meta.run_id === meta.run_id &&
      previous.meta.monitoring_mask?.session === meta.monitoring_mask?.session &&
      meta.snapshot_id < previous.meta.snapshot_id)
    throw new Error('Waiting for the next complete snapshot. Keeping the current display.');
  const mask = meta.active_layer_mask ?? ((1 << layers.length) - 1);
  if (!Number.isInteger(mask) || mask < 1 || mask >= (1 << layers.length) || !(mask & (1 << meta.reference_layer)))
    throw new Error('Invalid active layer mask or inactive reference');
  const active = $('#active');
  if (!action && !target && !localSnapshots.size && sameSnapshot(meta, current) &&
      active?.dataset.view === view && active.dataset.ready === 'true') return current;
  const needsFile = rootViews.has(view) || action === 'reset' || action === 'hold';
  let bytes = pinned?.bytes ?? (sameSnapshot(meta, previous?.meta) ? previous.bytes : undefined);
  let file;
  const live = meta.map_base !== undefined;
  if (live && needsFile) bytes = {...bytes};
  if (needsFile && !live) {
    try {
      bytes ??= await fetchData(meta.file);
    } catch (error) {
      if (retry && error.expired && !(paused && pinned)) return load(undefined, target, generation, false);
      throw error;
    }
    if (new DataView(bytes).getUint32(0) !== 0x726f6f74) throw new Error('Invalid ROOT file');
    file = await JSROOT.openFile(bytes);
    const embedded = JSON.parse((await file.readObject('snapshot_metadata')).fString);
    if (JSON.stringify(embedded) !== JSON.stringify(meta)) throw new Error('Snapshot metadata mismatch');
  }
  if (generation !== viewGeneration && action !== 'reset') return;
  const stage = element('div', undefined, 'staging');
  plots.append(stage);
  try {
    const range = pinned ? pinned.range : mapRange(meta, action, bytes);
    if (Object.values(meta.entries).some(value => !Number.isSafeInteger(value) || value < 0))
      throw new Error('Invalid histogram entries');
    const enabled = Object.hasOwn(meta, 'track_summary') || Object.hasOwn(meta.entries, 'track_chi2');
    const hasWindows = views.windows(meta.reference_layer).some(spec => Object.hasOwn(meta.entries, spec.name));
    const adjacent = Object.hasOwn(meta.entries, 'corr_x_adj0_l1');
    const extraPairs = spatialPairs.inventory(meta, hasWindows, adjacent);
    const priorCorr = localSnapshots.get('correlations') ?? sharedSnapshot;
    const chosen = Number($('#reference').value || (priorCorr?.reference ?? meta.reference_layer));
    const reference = extraPairs && priorCorr?.meta.run_id === meta.run_id &&
        priorCorr?.meta.reference_layer === meta.reference_layer && (mask & (1 << chosen))
      ? chosen : meta.reference_layer;
    const hasMaskCounts = Object.hasOwn(meta.entries, 'pixel_mask_counts');
    const hasSelection = Object.hasOwn(meta.entries, 'raw_hits_per_tf');
    if (hasSelection && meta.entries.raw_hits_per_tf !== meta.timeframes)
      throw new Error('Incomplete raw hit distribution');
    const layerRawNames = layers.map(i => 'raw_hits_per_tf_l' + i);
    const hasLayerRawHits = layerRawNames.some(name => Object.hasOwn(meta.entries, name));
    const activeMask = meta.active_layer_mask ?? ((1 << layers.length) - 1);
    if (hasLayerRawHits && layerRawNames.some((name, i) =>
      meta.entries[name] !== ((activeMask & (1 << i)) ? meta.timeframes : 0)))
      throw new Error('Inconsistent per-layer raw hit distribution');
    const timeframePlots = Object.hasOwn(meta, 'mean_tracks_window');
    const expected = (enabled ? 5 * layers.length + 5 + Number(timeframePlots) : 3 * layers.length) + Number(hasSelection) + Number(hasMaskCounts)
      + extraPairs + (hasLayerRawHits ? layers.length : 0) + (hasWindows ? 8 * (layers.length - 1) : 0) + (adjacent ? (hasWindows ? 8 : 2) * (layers.length - 1) : 0);
    if (Object.keys(meta.entries).length !== expected)
      throw new Error('Incomplete histogram set');
    const sheets = [], retained = [], paints = [], nextMaps = new Map();
    if (view === 'correlations') {
      const pairs = adjacent ? $('#pairs').value : 'reference';
      const radius = hasWindows ? $('#radius').value : 'overlap';
      const tag = radius === 'overlap' ? '' : '_w' + radius;
      sheets.push([view, views.correlations(reference, tag, pairs === 'adjacent', meta.reference_layer),
                   hasWindows ? radius : undefined, pairs]);
    } else if (view === 'quality') {
      sheets.push([view, views.quality(hasLayerRawHits, hasMaskCounts)]);
      // Direct MXTF still has relative windows for correlations, but no acquisition origin.
      if (hasWindows && !window.mosaixDirectMxtf) sheets.push(['windows', views.windows(meta.reference_layer)]);
    } else if (view === 'hits' || view === 'tracks') {
      sheets.push([view, views[view]()]);
    } else if (view === 'alignment' && !setMode) stage.append(alignmentView(meta, enabled));
    const mapView = ['hits','correlations'].includes(view);
    if (live && needsFile) {
      const names = mapView ? sheets[0][1].map(spec => spec.name) : [];
      const pin = paused || !!target || action === 'hold' || action === 'reset';
      try {
        file = await liveMaps.open(meta,bytes,previous,names,pin,fetchData);
      } catch (error) {
        // Do not apply a partial chain or replace a newer view with an older checkpoint.
        if (retry && !(paused && pinned) && (error.expired || error.status === 503)) {
          dispose(stage);
          return load(action === 'reset' ? action : undefined, target, generation, false);
        }
        throw error;
      }
    }
    const startFile = range && mapView ? (range.meta.map_base === undefined
      ? await JSROOT.openFile(range.bytes) : await liveMaps.reader(range.meta,range.bytes)) : null;
    let sliceStart = Date.now();
    for (const [view, specs, radius, pairs] of sheets) {
      const sheet = element('section', undefined, 'sheet ' + view);
      sheet.dataset.snapshot = meta.snapshot_id;
      if (view === 'windows') sheet.append(element('h2', 'ΔWindow vs elapsed time'));
      if (pairs) sheet.dataset.pairs = pairs;
      if (radius !== undefined) sheet.dataset.radius = radius;
      stage.append(sheet);
      const tracks = view === 'tracks';
      let grid = sheet;
      if (tracks) {
        if (!enabled) {
          sheet.append(element('div', 'Track monitoring disabled in this snapshot.', 'track-note'));
          continue;
        }
        if (timeframePlots) specs.push(...timeframeSpecs(meta));
        const note = setMode ? 'Acquisition snapshot · Track counts and fit diagnostics' :
          'Cumulative across all runs and alignment versions · Biased residuals in μm · Unbinned statistics';
        sheet.append(trackStats(meta, specs), element('div', note, 'track-note'));
        if (!setMode) {
          grid = element('div', undefined, 'residual-grid');
          sheet.append(grid);
        }
      }
      for (const spec of specs) {
        // JSROOT can resolve many promises without yielding a frame for input.
        if (Date.now() - sliceStart > 24) {
          await new Promise(resolve => setTimeout(resolve, 0));
          sliceStart = Date.now();
        }
        if ((generation !== viewGeneration || document.hidden) && action !== 'reset') {
          dispose(stage);
          return;
        }
        if (spec.name === 'track_chi2') {
          grid = element('div', undefined, 'fit-grid');
          sheet.append(grid);
        }
        if (spec.startTimeframes) {
          grid = element('div', undefined, 'timeframe-grid');
          sheet.append(grid);
        }
        let hist;
        if (spec.rawDistribution) {
          spec.series = await rawSeries(file, meta, mask);
          hist = spec.series[0].hist;
          spec.count = format(meta.timeframes) + ' TF';
        } else {
          hist = await file.readObject(spec.name);
          if (!hist || hist.fName !== spec.name || (spec.points
            ? hist._typename !== 'TGraph' || hist.fNpoints !== spec.points
            : (tracks && hist._typename !== 'TH1D') || hist.fEntries !== meta.entries[spec.name]))
            throw new Error('Inconsistent histogram ' + spec.name);
        }
        if (range && (view === 'hits' || view === 'correlations'))
          await subtractMap(hist, startFile, range);
        if (spec.reverse) spatialPairs.transpose(hist);
        const card = element('article');
        card.dataset.hist = spec.name;
        const head = element('div', undefined, 'card-head');
        if (spec.residual) {
          const axis = spec.residual.toUpperCase();
          head.append(element('span', axis, 'axis ' + spec.residual));
          hist.fXaxis.fTitle = axis + ' residual [μm]';
        }
        if (spec.axis) {
          const axis = spec.axis.toUpperCase();
          head.append(element('span', axis + '–' + axis, 'axis ' + spec.axis));
          hist.fXaxis.fTitle = `${layerLabel(spec.left)} ${axis} [mm]`;
          hist.fYaxis.fTitle = `${layerLabel(spec.layer)} ${axis} [mm]`;
        }
        const inactive = [spec.left, spec.layer].find(i => i !== undefined && !(mask & (1 << i)));
        if (inactive !== undefined) {
          if (hist.fEntries) throw new Error('Entries on inactive layer ' + spec.layer);
          card.className = 'inactive';
          head.append(element('strong', spec.title), element('span', 'Inactive', 'count'));
          card.append(head, element('div', layerLabel(inactive, true) + ' excluded from run', 'excluded'));
          grid.append(card);
          continue;
        }
        if (view === 'hits' || view === 'correlations') spec.zoom = mapZoom(hist, spec);
        if (spec.points) {
          hist.fMarkerStyle = 20;
          hist.fMarkerSize = spec.points > 200 ? .35 : .7;
          hist.fMarkerColor = hist.fLineColor = spec.option === 'AP' ? 30 : 9;
        } else if (tracks) {
          hist.fFillStyle = 1001;
          hist.fLineColor = spec.residual === 'y' ? 9 : 8;
          hist.fFillColor = spec.residual === 'y' ? 38 : 30;
          if (spec.name === 'track_multiplicity') hist.fMinimum = 0;
          if (!hist.fEntries) hist.fMaximum = 1;
        }
        if (!tracks && view !== 'quality' && spec.option === 'COLZ' && hist.fEntries) {
          // Show singleton bins alongside hot pixels without clipping the peak.
          let peak = 0;
          for (let i = 0; i < hist.fArray.length; i++) peak = Math.max(peak, hist.fArray[i]);
          spec.peak = peak;
          if (peak >= 10) {
            hist.fMinimum = 0.5;
            spec.option += ' LOGZ';
            card.append(element('div', 'Log Z  ·  Peak bin ' + format(peak), 'scale'));
          }
        }
        if (spec.name.startsWith('delta_time_')) {
          const total = meta.entries[spec.name.replace('delta_time_', 'delta_window_')];
          if (hist.fEntries < total)
            card.append(element('div', 'Acquisition time missing for ' + format(total - hist.fEntries) + ' pairs', 'scale'));
        }
        if (spec.name === 'pixel_mask_counts') {
          const [before, removed, after] = [1, 2, 3].map(y => hist.getBinContent(1, y));
          if (before !== removed + after) throw new Error('Inconsistent pixel mask totals');
          spec.title = 'Pixel mask · Accepted TFs';
          spec.count = format(before) + ' before · ' + format(removed) + ' masked · ' + format(after) + ' after';
        }
        if (spec.name === 'timeframes') {
          const total = hist.fArray[1], empty = hist.fArray[2];
          const values = [['Total', total], ['Empty', empty]];
          if (total !== meta.timeframes || empty > total)
            throw new Error('Inconsistent timeframe counts');
          if (hasSelection) {
            const accepted = hist.fArray[5], rejected = hist.fArray[6];
            if (accepted + rejected !== total)
              throw new Error('Inconsistent timeframe selection counts');
            values.push(['Accepted', accepted], ['Rejected', rejected]);
          }
          head.append(element('strong', spec.title));
          const numbers = element('div', undefined, 'tf-quality-counts');
          for (const [label, value] of values) {
            const cell = element('div', undefined, 'tf-quality-count');
            cell.append(element('span', label), element('strong', format(value)));
            numbers.append(cell);
          }
          card.classList.add('tf-quality-summary');
          card.append(head, numbers);
          const diagnostics = element('div', undefined, 'quality-diagnostics');
          for (const [name, title, option] of [
            ['layer_quality', 'Layer quality', 'COLZ TEXT'],
            ['raw_hits_per_tf', 'Raw hits per TF · All layers', 'HIST']
          ]) {
            if (!Object.hasOwn(meta.entries, name)) continue;
            const data = await file.readObject(name);
            if (!data || data.fName !== name || data.fEntries !== meta.entries[name])
              throw new Error('Inconsistent histogram ' + name);
            const open = element('button', title);
            open.dataset.diagnostic = name;
            open.onclick = () => expand(data, {name, option}, meta);
            diagnostics.append(open);
          }
          diagnostics.append(element('span', 'A zero-hit TF can occur under zero suppression.', 'track-note'));
          card.append(diagnostics);
          if (!hasLayerRawHits)
            card.append(element('p', 'Per-layer raw hit distributions require new monitoring snapshots.', 'scale'));
          grid.append(card);
          continue;
        }
        if (spec.rawDistribution) {
          card.classList.add('raw-overlay');
          card.append(element('div', 'All timeframes · Log X / Log Y · Select layers in the legend', 'scale'));
        }
        const detail = element('button');
        detail.setAttribute('aria-label', 'Expand ' + spec.name);
        detail.innerHTML = '<svg><use href="#expand"/></svg>';
        detail.onclick = () => expand(hist, spec, meta);
        head.append(element('strong', spec.title),
          element('span', spec.count ?? format(spec.points ?? hist.fEntries) + (view === 'hits' ? ' hits' : ' entries'), 'count'), detail);
        const plot = element('div', undefined, 'plot');
        card.prepend(head);
        if (spec.residual) {
          const {mean, sigma} = spec.stats;
          const stats = element('div', undefined, 'moments');
          stats.append(element('span', 'Mean ' + decimal(mean)), element('span', 'σ ' + decimal(sigma)));
          card.append(stats);
          if (!hist.fEntries) card.append(element('div', 'No residuals', 'empty'));
        }
        card.append(plot);
        grid.append(card);
        if (spec.zoom) {
          const old = displayedMaps.get(spec.name);
          if (reusableMap(old, hist, spec, meta, range)) {
            // Move the existing plot only after the entire new view succeeds.
            retained.push([plot, old.plot]);
            nextMaps.set(spec.name, old);
            continue;
          }
          const raster = typeof prepareCanvasMap === 'function' && prepareCanvasMap(plot,hist,spec,old?.plot);
          nextMaps.set(spec.name, {plot:raster?.plot ?? plot, hist, zoom:spec.zoom, reverse:spec.reverse, option:spec.option,
            range, run:meta.run_id, mask:meta.monitoring_mask?.revision, session:meta.monitoring_mask?.session});
          if (raster) {
            paints.push(raster.commit);
            continue;
          }
        }
        let preview = hist;
        if (spec.points) {
          preview = await previewGraph(hist, Math.max(320, plot.clientWidth || 800));
          if (preview !== hist) {
            card.append(element('div', 'Extrema per pixel · Expand for all points', 'scale'));
          }
        }
        await draw(plot, preview, spec);
      }
    }
    // Staging is limited to one tab. A failed or superseded draw cannot replace it.
    if (generation !== viewGeneration && action !== 'reset') {
      dispose(stage);
      return;
    }
    const snapshot = {meta, bytes, acquired:pinned?.acquired ?? new Date(), range, reference};
    if (target || (pinned && localSnapshots.has(view))) {
      localSnapshots.set(view, snapshot);
    } else if (pinned) {
      Object.assign(sharedSnapshot, snapshot);
    } else {
      sharedSnapshot = snapshot;
      localSnapshots.clear();
      baseline = range;
    }
    for (const paint of paints) paint();
    for (const [placeholder, plot] of retained) placeholder.replaceWith(plot);
    displayedMaps = nextMaps;
    if (active) dispose(active);
    stage.className = '';
    stage.id = 'active';
    stage.dataset.view = view;
    stage.dataset.ready = 'true';
    stage.dataset.snapshot = meta.snapshot_id;
    if (view === 'correlations') {
      const input = $('#reference');
      input.replaceChildren(...layers.map(i => {
        const active = mask & (1 << i);
        const supported = extraPairs || i === meta.reference_layer;
        const option = new Option(layerLabel(i) + (!active ? ' · Inactive' : supported ? '' : ' · Unavailable'), i);
        option.disabled = !active || !supported;
        return option;
      }));
      input.value = String(reference);
      input.title = extraPairs ? 'Spatial correlations only' : 'This snapshot only stores the configured reference';
      $('#pair-control').hidden = !adjacent;
      $('#window-control').hidden = !hasWindows;
      selectRadius();
    }
    showSnapshot();
    return meta;
  } catch (error) {
    dispose(stage);
    throw error;
  }
}

function dispose(container) {
  container.querySelectorAll('.plot').forEach(p => { if (!p.dataset.canvasMap) JSROOT.cleanup(p); });
  container.remove();
}

const hiddenRawLayers = new Set();
const rawPalette = new JSROOT.ObjectPainter();
const rawColors = layerColors.map(color => rawPalette.addColor(color));

async function rawSeries(file, meta, mask) {
  const series = [];
  let peak = 2, last = 1;
  for (const layer of layers) {
    if (!(mask & (1 << layer))) continue;
    const name = 'raw_hits_per_tf_l' + layer;
    const hist = await file.readObject(name);
    if (hist?._typename !== 'TH1D' || hist.fName !== name || hist.fEntries !== meta.timeframes)
      throw new Error('Inconsistent histogram ' + name);
    const bins = hist.fArray;
    if (bins.at(-1) || bins.reduce((sum, n) => sum + n, 0) !== hist.fEntries)
      throw new Error('Inconsistent raw hit histogram bins: ' + name);
    for (let i = 1; i <= hist.fXaxis.fNbins; ++i) {
      if (bins[i]) last = Math.max(last, i);
      peak = Math.max(peak, bins[i]);
    }
    hist.fLineColor = rawColors[layer];
    hist.fLineWidth = 2;
    hist.fFillStyle = 0;
    series.push({layer, hist});
  }
  // Keep a shared positive log range even when every TF has zero hits.
  for (const {hist} of series) {
    hist.fXaxis.fFirst = 1;
    hist.fXaxis.fLast = Math.min(hist.fXaxis.fNbins, Math.max(8, last + 1));
    hist.fXaxis.fBits |= (1 << 11);
    hist.fMinimum = .5;
    hist.fMaximum = peak * 1.3;
  }
  return series;
}

async function drawRawLayers(node, series, first) {
  const legend = element('div', undefined, 'raw-legend');
  node.before(legend);
  for (const [i, {layer, hist}] of series.entries()) {
    const painter = i ? await JSROOT.draw(node, JSROOT.clone(hist), 'L SAME NOSTAT') : first;
    const button = element('button', layerLabel(layer));
    button.dataset.layer = layer;
    button.style.setProperty('--color', layerColors[layer]);
    button.append(element('span', format(hist.fArray[0]) + ' TF with 0 hits'));
    function update() {
      const show = !hiddenRawLayers.has(layer);
      button.setAttribute('aria-pressed', String(show));
      painter.getG()?.style('display', show ? null : 'none');
    }
    button.addEventListener('layerchange', update);
    button.onclick = () => {
      if (hiddenRawLayers.has(layer)) hiddenRawLayers.delete(layer);
      else hiddenRawLayers.add(layer);
      // Keep the expanded view and the underlying plot in sync.
      for (const key of document.querySelectorAll('.raw-legend button[data-layer="' + layer + '"]'))
        key.dispatchEvent(new Event('layerchange'));
    };
    update();
    legend.append(button);
  }
}

async function draw(node, hist, spec) {
  JSROOT.settings.ToolBar = node.id === 'detail' ? 'popup' : false;
  const quality = spec.name === 'pixel_mask_counts' || spec.name === 'layer_quality';
  Object.assign(JSROOT.gStyle, {
    fOptTitle: 0, fOptStat: 0, fPadTopMargin: quality ? .10 : .06, fPadBottomMargin: quality ? .14 : .17,
    fPadLeftMargin: spec.name === 'layer_quality' ? .32 : .17, fPadRightMargin: .16
  });
  if (spec.points) {
    // Give JSROOT an explicit frame, including for a singleton or all-zero run.
    const frame = hist.fHistogram ??= JSROOT.createHistogram('TH1F', 100);
    frame.fXaxis.fTitle = 'Parent Timeframe ID';
    frame.fYaxis.fTitle = spec.option === 'AP' ? 'Tracks' : 'Mean tracks';
    const x = hist.fX, last = hist.fNpoints - 1;
    const margin = Math.max(.5, (x[last] - x[0]) * .02);
    frame.fXaxis.fXmin = x[0] - margin;
    frame.fXaxis.fXmax = x[last] + margin;
    frame.fMaximum = Math.max(1, hist.fY.reduce((a, b) => Math.max(a, b), 0) * 1.1);
    frame.fMinimum = -.04 * frame.fMaximum;
  }
  const compactTrack = (spec.points || spec.option === 'HIST') && node.id !== 'detail';
  if (compactTrack) Object.assign(JSROOT.gStyle, {
    fPadBottomMargin: .24, fPadLeftMargin: .19, fPadRightMargin: .07
  });
  if (!quality) {
    const scale = node.id === 'detail' ? 1.35 : 1;
    const frame = spec.points ? hist.fHistogram : hist;
    for (const axis of [frame.fXaxis, frame.fYaxis]) {
      axis.fTitleSize = 11 * scale;
      axis.fLabelSize = 10 * scale;
      axis.fTitleOffset = compactTrack ? (axis === frame.fYaxis ? 1.85 : 1.25)
        : (axis === frame.fYaxis ? 2.3 : 1.65);
      axis.fNdivisions = 505;
    }
  }
  if (spec.name === 'layer_quality') {
    hist.fYaxis.fTitle = '';
    hist.fXaxis.fTitleOffset = 1.55;
  }
  if (spec.rawDistribution) Object.assign(JSROOT.gStyle, {
    fPadLeftMargin: Math.min(.2, 74 / node.clientWidth), fPadRightMargin: .04
  });
  const painter = await JSROOT.draw(node, hist, spec.points ? spec.option : spec.option + ' NOSTAT');
  if (spec.rawDistribution) await drawRawLayers(node, spec.series, painter);
  if (spec.zoom) await painter.getFramePainter().zoom(...spec.zoom);
}

async function expand(hist, spec, meta) {
  if (busy) return;
  clearTimeout(timer);
  clearTimeout(statusTimer);
  statusController?.abort();
  $('dialog strong').textContent = `${spec.name} · Snapshot #${meta.snapshot_id} · ${spec.count ?? format(spec.points ?? hist.fEntries) + ' entries'}`;
  dialog.showModal();
  await draw($('#detail'), JSROOT.clone(hist), spec);
}

let statusTimer;
function schedule() {
  clearTimeout(timer);
  clearTimeout(statusTimer);
  statusController?.abort();
  if (window.mosaixArchive || paused || busy || dialog.open || document.hidden) return;
  const period = seconds() * 1000;
  $('#interval').title = 'Current refresh interval: ' + seconds() + ' s';
  timer = setTimeout(refresh, period);
  // Keep failure/mask state responsive without downloading the ROOT payload.
  const beat = seconds('status') * 1000;
  if (beat < period) {
    const controller = statusController = new AbortController();
    async function heartbeat() {
      if (controller.signal.aborted || document.hidden || paused || busy || dialog.open) return;
      try {
        const reply = await fetch('/latest.json', {method:'HEAD', cache:'no-store', signal:controller.signal});
        if (reply.ok && !controller.signal.aborted) updateRunState(reply.headers.get('X-Mosaix-Run-State'));
      } catch { /* Main refresh reports failures and preserves the last good screen. */ }
      if (!controller.signal.aborted) statusTimer = setTimeout(heartbeat, beat);
    }
    statusTimer = setTimeout(heartbeat, beat);
  }
}

async function refresh(action, target) {
  if (document.hidden || dialog.open) return;
  if (busy) {
    pendingRefresh = {action, target};
    return;
  }
  const generation = viewGeneration, view = plots.dataset.view;
  busy = true;
  clearTimeout(timer);
  clearTimeout(statusTimer);
  statusController?.abort();
  $('#reference').disabled = $('#refresh').disabled = $('#map-fit').disabled = true;
  $('#reset-maps').disabled = $('#cumulative').disabled = true;
  try {
    const old = current;
    const result = await load(action, target, generation);
    if (result === undefined) return;
    current = sharedSnapshot?.meta ?? result;
    if (view === 'quality' && generation === viewGeneration && !document.hidden) {
      if (old !== current || action) showHotChannels(current?.hot_channels);
      await updateSubTF(current);
    }
    notice.hidden = !!result;
    notice.className = '';
    notice.textContent = result ? '' : 'Waiting for the first snapshot…';
  } catch (error) {
    if (generation !== viewGeneration) return;
    notice.hidden = false;
    notice.className = 'error';
    notice.textContent = 'Snapshot update failed · ' + error.message +
      (current ? ' · Showing the last successful snapshot' : '');
    if (view === 'quality' && current && error.offline) await updateSubTF(current, error);
  } finally {
    busy = false;
    const displayed = localSnapshots.get('correlations') ?? sharedSnapshot;
    if (displayed && !pendingRefresh) $('#reference').value = String(displayed.reference);
    $('#reference').disabled = !displayed?.bytes;
    $('#refresh').disabled = $('#map-fit').disabled = false;
    $('#reset-maps').disabled = !current;
    $('#cumulative').disabled = false;
    if (pendingRefresh) {
      const next = pendingRefresh;
      pendingRefresh = null;
      await refresh(next.action, next.target);
    } else schedule();
  }
}

function announceView() {
  document.dispatchEvent(new CustomEvent('mosaix-view', {detail:plots.dataset.view}));
  $('#interval').title = 'Current refresh interval: ' + seconds() + ' s';
}
function redisplay(action = 'view') {
  ++viewGeneration;
  return refresh(action);
}

$('#close').onclick = () => dialog.close();
dialog.onclose = () => {
  JSROOT.cleanup($('#detail'));
  dialog.querySelector('.raw-legend')?.remove();
  schedule();
};
$('#interval').onchange = () => { schedule(); announceView(); };
if (window.mosaixArchive) {
  $('#toggle').hidden = $('#reset-maps').hidden = $('#refresh').hidden = true;
  $('#interval').closest('label').hidden = true;
}
$('#map-fit').onchange = () => redisplay('fit');
function selectRadius() {
  const mode = $('#pair-control').hidden ? 'reference' : $('#pairs').value;
  $('#reference-control').hidden = mode !== 'reference';
}
$('#radius').onchange = () => redisplay();
$('#pairs').onchange = () => { selectRadius(); redisplay(); };
$('#reference').onchange = () => redisplay('reference');
$('#refresh').onclick = () => {
  const view = plots.dataset.view;
  if (['hits', 'correlations', 'tracks'].includes(view)) refresh(undefined, view);
};
$('#reset-maps').onclick = () => refresh('reset');
$('#cumulative').onclick = () => refresh('cumulative');
$('#toggle').onclick = () => {
  paused = !paused;
  $('.controls').classList.toggle('paused', paused);
  $('#mode').textContent = paused ? 'Paused' : 'Auto-refresh';
  $('#toggle span').textContent = paused ? 'Resume' : 'Pause';
  $('#toggle use').setAttribute('href', paused ? '#play' : '#pause');
  if (paused) {
    clearTimeout(timer);
    clearTimeout(statusTimer);
    statusController?.abort();
    // A user can inspect another view after the writer has retired this file.
    if (sharedSnapshot && (!sharedSnapshot.bytes ||
        (sharedSnapshot.meta.map_base && !sharedSnapshot.bytes.pinned))) refresh('hold');
  } else refresh();
  announceView();
};
document.querySelectorAll('[data-tab]').forEach(button => {
  button.onclick = () => {
    if (plots.dataset.view === button.dataset.tab) return;
    plots.dataset.view = button.dataset.tab;
    announceView();
    redisplay();
    document.querySelectorAll('[data-tab]').forEach(b => b.setAttribute('aria-pressed', b === button));
  };
});
document.addEventListener('visibilitychange', () => {
  ++viewGeneration;
  announceView();
  if (document.hidden) {
    clearTimeout(timer);
    clearTimeout(statusTimer);
    statusController?.abort();
  } else if (!dialog.open) refresh(paused || window.mosaixArchive ? 'view' : undefined);
});
let resizeTimer;
window.addEventListener('resize', () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if (document.hidden) return;
    document.querySelectorAll('#active .plot').forEach(p => { if (!p.dataset.canvasMap) JSROOT.resize(p); });
    if (dialog.open) JSROOT.resize($('#detail'));
  }, 120);
});
refresh();
startFits();
if (!setMode) startGeometry();
startStatistics();
startEvents();
startTrackingDiagnostics();
