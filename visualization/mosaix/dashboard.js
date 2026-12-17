'use strict';

const $ = selector => document.querySelector(selector);
const format = n => n.toLocaleString('en-US');
const layers = [0, 1, 2, 3, 4, 5];
const plots = $('#plots');
const notice = $('#notice');
const dialog = $('dialog');
const views = {
  correlations: ref => ['x', 'y'].flatMap(axis => layers.filter(i => i !== ref).map(i => ({
    name: `corr_${axis}_ref${ref}_l${i}`, title: `L${ref} × L${i}`, layer: i, axis, option: 'COLZ'
  }))),
  hits: () => layers.map(i => ({name: `hit_xy_l${i}`, title: `Layer ${i}`, layer: i, option: 'COLZ'})),
  quality: () => [
    {name: 'timeframes', title: 'Timeframe counts', option: 'HIST TEXT0'},
    {name: 'layer_quality', title: 'Layer quality', option: 'COLZ TEXT'}
  ]
};

let current, timer, busy = false, paused = false;

function element(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function summary(meta) {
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
  item('Total hits', format(layers.reduce((sum, i) => sum + meta.entries['hit_xy_l' + i], 0)));
  item('Reference', 'Layer ' + meta.reference_layer);
  const versions = item('Alignment · TF');
  for (const [key, count] of Object.entries(meta.alignment_versions)) {
    const label = key === 'unassigned' ? 'Unassigned' : 'v' + key;
    versions.append(element('span', label + ' · ' + format(count)));
  }
  const disabled = layers.filter(i => !((meta.active_layer_mask ?? 63) & (1 << i)));
  if (disabled.length) item('Inactive', disabled.map(i => 'L' + i).join(', '));
  return dl;
}

async function fetchData(path, json = false) {
  const response = await fetch('/' + path, {cache: 'no-store', signal: AbortSignal.timeout(15000)});
  if (!response.ok) {
    if (response.status === 404 && json && !current) return null;
    const error = new Error(path + ' (HTTP ' + response.status + ')');
    error.expired = response.status === 404 && !json;
    throw error;
  }
  return json ? response.json() : response.arrayBuffer();
}

async function load(retry = true) {
  const meta = await fetchData('latest.json', true);
  if (!meta) return null;
  if (!Number.isSafeInteger(meta.snapshot_id) || meta.snapshot_id < 1 ||
      meta.file !== 'snapshot_' + String(meta.snapshot_id).padStart(6, '0') + '.root' ||
      !layers.includes(meta.reference_layer) || !Number.isSafeInteger(meta.timeframes))
    throw new Error('Invalid snapshot index');
  const mask = meta.active_layer_mask ?? 63;
  if (!Number.isInteger(mask) || mask < 1 || mask > 63 || !(mask & (1 << meta.reference_layer)))
    throw new Error('Invalid active layer mask or inactive reference');
  if (current && meta.snapshot_id === current.snapshot_id &&
      meta.captured_unix_ms === current.captured_unix_ms) return current;
  let bytes;
  try {
    bytes = await fetchData(meta.file);
  } catch (error) {
    if (retry && error.expired) return load(false);
    throw error;
  }
  if (new DataView(bytes).getUint32(0) !== 0x726f6f74) throw new Error('Invalid ROOT file');
  const file = await JSROOT.openFile(bytes);
  const embedded = JSON.parse((await file.readObject('snapshot_metadata')).fString);
  // Both records are serialized together by SnapshotWriter.
  if (JSON.stringify(embedded) !== JSON.stringify(meta)) throw new Error('Snapshot metadata mismatch');
  const stage = element('div', undefined, 'staging');
  plots.append(stage);
  try {
    const fields = summary(meta);
    for (const [view, specs] of Object.entries(views)) {
      const sheet = element('section', undefined, 'sheet ' + view);
      stage.append(sheet);
      for (const spec of specs(meta.reference_layer)) {
        const hist = await file.readObject(spec.name);
        if (!hist || hist.fName !== spec.name || hist.fEntries !== meta.entries[spec.name])
          throw new Error('Inconsistent histogram ' + spec.name);
        const card = element('article');
        card.dataset.hist = spec.name;
        const head = element('div', undefined, 'card-head');
        if (spec.axis) {
          const axis = spec.axis.toUpperCase();
          head.append(element('span', axis + '–' + axis, 'axis ' + spec.axis));
          hist.fXaxis.fTitle = `L${meta.reference_layer} ${axis} [mm]`;
          hist.fYaxis.fTitle = `L${spec.name.slice(-1)} ${axis} [mm]`;
        }
        if (spec.layer !== undefined && !(mask & (1 << spec.layer))) {
          if (hist.fEntries) throw new Error('Entries on inactive layer ' + spec.layer);
          card.className = 'inactive';
          head.append(element('strong', spec.title), element('span', 'Inactive', 'count'));
          card.append(head, element('div', 'Layer ' + spec.layer + ' excluded from run', 'excluded'));
          sheet.append(card);
          continue;
        }
        if (view !== 'quality' && hist.fEntries) {
          // Show singleton bins alongside hot pixels without clipping the peak.
          const peak = hist.fArray.reduce((a, b) => Math.max(a, b), 0);
          if (peak >= 10) {
            hist.fMinimum = 0.5;
            spec.option += ' LOGZ';
            card.append(element('div', 'Log Z  ·  Peak bin ' + format(peak), 'scale'));
          }
        }
        if (spec.name === 'layer_quality' && mask !== 63)
          head.append(element('span', 'Inactive: ' + layers.filter(i => !(mask & (1 << i)))
            .map(i => 'L' + i).join(', '), 'disabled-layers'));
        const detail = element('button');
        detail.setAttribute('aria-label', 'Expand ' + spec.name);
        detail.innerHTML = '<svg><use href="#expand"/></svg>';
        detail.onclick = () => expand(hist, spec, meta);
        head.append(element('strong', spec.title),
          element('span', format(hist.fEntries) + (view === 'hits' ? ' hits' : ' entries'), 'count'), detail);
        const plot = element('div', undefined, 'plot');
        card.prepend(head);
        card.append(plot);
        sheet.append(card);
        await draw(plot, hist, spec);
      }
    }
    const acquired = new Date();
    const time = new Date(meta.captured_unix_ms);
    const timestamp = 'Retrieved ' + acquired.toLocaleTimeString('en-GB');
    const caption = meta.file + '  ·  Captured ' + time.toLocaleString('en-GB');
    const old = $('#active');
    stage.className = '';
    stage.id = 'active';
    stage.dataset.snapshot = meta.snapshot_id;
    $('#summary').replaceChildren(fields);
    $('#timestamp').textContent = timestamp;
    $('#timestamp').title = acquired.toLocaleString();
    $('#file').textContent = caption;
    if (old) dispose(old);
    return meta;
  } catch (error) {
    dispose(stage);
    throw error;
  }
}

function dispose(container) {
  container.querySelectorAll('.plot').forEach(p => JSROOT.cleanup(p));
  container.remove();
}

function draw(node, hist, spec) {
  JSROOT.settings.ToolBar = node.id === 'detail' ? 'popup' : false;
  const quality = spec.name === 'layer_quality' || spec.name === 'timeframes';
  Object.assign(JSROOT.gStyle, {
    fOptTitle: 0, fOptStat: 0, fPadTopMargin: quality ? .10 : .06, fPadBottomMargin: quality ? .14 : .17,
    fPadLeftMargin: spec.name === 'layer_quality' ? .32 : .17, fPadRightMargin: .16
  });
  if (!quality) {
    const scale = node.id === 'detail' ? 1.35 : 1;
    for (const axis of [hist.fXaxis, hist.fYaxis]) {
      axis.fTitleSize = 11 * scale;
      axis.fLabelSize = 10 * scale;
      axis.fTitleOffset = axis === hist.fYaxis ? 2.3 : 1.65;
      axis.fNdivisions = 505;
    }
  } else if (spec.name === 'layer_quality') {
    hist.fYaxis.fTitle = '';
    hist.fXaxis.fTitleOffset = 1.55;
  }
  if (spec.name === 'timeframes') {
    hist.fMaximum = Math.max(...hist.fArray) * 1.17 || 1;
    hist.fFillColor = 38;
    hist.fFillStyle = 1001;
  }
  return JSROOT.draw(node, hist, spec.option + ' NOSTAT');
}

async function expand(hist, spec, meta) {
  if (busy) return;
  clearTimeout(timer);
  $('dialog strong').textContent = `${spec.name} · Snapshot #${meta.snapshot_id} · ${format(hist.fEntries)} entries`;
  dialog.showModal();
  await draw($('#detail'), JSROOT.clone(hist), spec);
}

function schedule() {
  clearTimeout(timer);
  if (!paused && !busy && !dialog.open)
    timer = setTimeout(refresh, Number($('#interval').value) * 1000);
}

async function refresh() {
  if (busy || dialog.open) return;
  busy = true;
  clearTimeout(timer);
  $('#refresh').disabled = true;
  try {
    current = await load();
    notice.hidden = !!current;
    notice.className = '';
    notice.textContent = current ? '' : 'Waiting for the first snapshot…';
  } catch (error) {
    notice.hidden = false;
    notice.className = 'error';
    notice.textContent = 'Snapshot update failed · ' + error.message +
      (current ? ' · Showing snapshot #' + current.snapshot_id : '');
  } finally {
    busy = false;
    $('#refresh').disabled = false;
    schedule();
  }
}

$('#close').onclick = () => dialog.close();
dialog.onclose = () => { JSROOT.cleanup($('#detail')); schedule(); };
$('#interval').onchange = schedule;
$('#refresh').onclick = refresh;
$('#toggle').onclick = () => {
  paused = !paused;
  $('.controls').classList.toggle('paused', paused);
  $('#mode').textContent = paused ? 'Paused' : 'Auto-refresh';
  $('#toggle span').textContent = paused ? 'Resume' : 'Pause';
  $('#toggle use').setAttribute('href', paused ? '#play' : '#pause');
  if (paused) clearTimeout(timer);
  else refresh();
};
document.querySelectorAll('[data-tab]').forEach(button => {
  button.onclick = () => {
    plots.dataset.view = button.dataset.tab;
    document.querySelectorAll('[data-tab]').forEach(b => b.setAttribute('aria-pressed', b === button));
  };
});
window.addEventListener('resize', () => {
  document.querySelectorAll('#active .plot').forEach(p => JSROOT.resize(p));
  if (dialog.open) JSROOT.resize($('#detail'));
});
refresh();
