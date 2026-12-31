'use strict';

// One block is one (run, alignment version). Never pool blocks for this view.
function alignmentMoments(row) {
  const n = row?.count;
  if (!Number.isSafeInteger(n) || n <= 0 || !Number.isFinite(row.sum)) return {n};
  const mean = row.sum / n;
  if (!Number.isFinite(row.sum_squares)) return {n, mean};
  const variance = Math.max(0, row.sum_squares / n - mean ** 2);
  // Population width as on Tracks. Estimate the mean error with sample variance.
  return {n, mean, sigma: Math.sqrt(variance), error: n > 1 ? Math.sqrt(variance / (n - 1)) : undefined};
}

const layerColors = ['#007976', '#6551bc', '#c15a14', '#2872c1', '#b33573', '#617c16', '#225e8c'];

let alignmentSelection = {};
function alignmentView(meta, enabled) {
  const sheet = element('section', undefined, 'sheet alignment');
  const summary = meta.track_summary ?? {};
  const runs = [...new Set([...Object.keys(meta.run_numbers), ...Object.keys(summary)])];
  if (!enabled || !runs.length || !meta.track_summary) {
    sheet.append(element('div', enabled ? 'Alignment statistics N/A' :
      'Track monitoring disabled in this snapshot.', 'track-note'));
    return sheet;
  }

  const colors = layerColors;
  const mask = meta.active_layer_mask ?? 63;
  const active = layers.filter(i => mask & (1 << i));
  const controls = element('div', undefined, 'align-controls');
  const charts = element('div', undefined, 'align-charts');
  const detail = element('div', undefined, 'align-detail');
  sheet.append(controls, charts, detail);

  function select(label, name) {
    const field = element('label', label);
    const input = element('select');
    input.name = name;
    field.append(input);
    controls.append(field);
    return input;
  }
  const run = select('Run', 'run');
  const version = select('Inspect', 'version');
  const filter = select('Layers', 'layer');
  const saved = name => alignmentSelection[name];
  controls.onchange = () => {
    alignmentSelection = {run:run.value, version:version.value, layer:filter.value};
  };
  for (const id of runs) run.add(new Option(id, id));
  if (runs.includes(saved('run'))) run.value = saved('run');
  filter.add(new Option('All active', 'all'));
  for (const i of active) {
    filter.add(new Option(layerLabel(i, true), i));
    const label = element('span', layerLabel(i), 'layer-key');
    label.style.color = colors[i];
    controls.append(label);
  }
  if (active.includes(Number(saved('layer')))) filter.value = saved('layer');
  controls.append(element('span', 'Bars show ±1 SE of the mean · N/A for fewer than 2 samples', 'track-note'));

  let groups, versions;
  function updateRun(preferred) {
    groups = summary[run.value] ?? {};
    versions = Object.keys(groups).filter(key => key !== 'unassigned').map(key => {
      if (!/^(0|[1-9]\d*)$/.test(key) || !Number.isSafeInteger(Number(key)))
        throw new Error('Invalid alignment version');
      return Number(key);
    }).sort((a, b) => a - b);
    version.replaceChildren();
    let next = 1;
    version.add(new Option('v0 · Initial' + (groups[0] ? '' : ' · N/A'), '0'));
    for (const v of versions) {
      if (v === 0) continue;
      // One option per gap keeps sparse version ranges bounded.
      if (v > next) {
        const end = v === next + 1 ? '' : '–v' + (v - 1);
        version.add(new Option('v' + next + end + ' · N/A', String(next)));
      }
      version.add(new Option('v' + v, String(v)));
      next = v + 1;
    }
    if (groups.unassigned) version.add(new Option('Unassigned', 'unassigned'));
    if (preferred && Array.from(version.options).some(o => o.value === preferred)) version.value = preferred;
    else if (!versions.length && groups.unassigned) version.value = 'unassigned';
    render();
  }

  function residual(group, axis, layer) {
    return alignmentMoments(group?.['residual_' + axis + '_um']?.[layer]);
  }

  function inspect() {
    const group = groups[version.value];
    const ratio = alignmentMoments(group?.chi2_ndf);
    const count = n => Number.isSafeInteger(n) ? format(n) : 'N/A';
    const value = m => Number.isFinite(m.mean) ? decimal(m.mean) + ' ± ' + decimal(m.error) : 'N/A';
    const label = version.selectedOptions[0].textContent;
    const heading = element('div', undefined, 'align-heading');
    heading.append(element('strong', label), element('span', 'Resolved tracks ' + count(group?.tracks)),
      element('span', 'Mean χ²/NDF ' + value(ratio) + ' · n = ' + count(ratio.n)));
    if (groups.unassigned && version.value !== 'unassigned')
      heading.append(element('span', 'Unassigned · ' + count(groups.unassigned.tracks) + ' tracks outside graphs'));
    const table = element('table');
    const row = table.insertRow();
    for (const title of ['Layer', 'X entries', 'X mean ± SE (μm)', 'X σ (μm)', 'Y entries', 'Y mean ± SE (μm)', 'Y σ (μm)'])
      row.append(element('th', title));
    for (const i of layers) {
      const tr = table.insertRow();
      const cell = tr.insertCell();
      cell.textContent = layerLabel(i);
      cell.style.color = colors[i];
      if (!active.includes(i)) {
        const inactive = tr.insertCell();
        inactive.colSpan = 6;
        inactive.textContent = 'Inactive';
        continue;
      }
      for (const axis of ['x', 'y']) {
        const m = residual(group, axis, i);
        for (const text of [count(m.n), value(m), decimal(m.sigma)]) tr.insertCell().textContent = text;
      }
    }
    detail.replaceChildren(heading, table);
  }

  function render() {
    charts.replaceChildren();
    const selected = active.filter(i => filter.value === 'all' || +filter.value === i);
    function plot(title, series, metric, counts = false) {
      const lines = series.map(i => ({
        color: colors[i] ?? '#007976',
        label: i == null ? title : layerLabel(i),
        points: versions.map(v => ({v, ...metric(groups[v], i)})).filter(p => Number.isFinite(p.y))
      }));
      charts.append(versionChart(title, lines, versions.at(-1), v => {
        version.value = String(v);
        controls.onchange();
        inspect();
      }, {counts}));
    }
    plot('Mean χ² / NDF', [null], g => {
      const {mean, error, n} = alignmentMoments(g.chi2_ndf);
      return {y: mean, error, n};
    });
    for (const metric of ['mean', 'sigma']) {
      for (const axis of ['x', 'y']) {
        const title = axis.toUpperCase() + ' residual ' + (metric === 'mean' ? 'mean' : 'σ') + ' (μm)';
        plot(title, selected, (g, i) => {
          const m = residual(g, axis, i);
          return {y: m[metric], error: metric === 'mean' ? m.error : undefined, n: m.n};
        });
      }
      if (metric === 'mean') plot('Resolved tracks', [null], g => ({y: g.tracks}), true);
    }
    inspect();
  }
  run.onchange = () => updateRun();
  version.onchange = inspect;
  filter.onchange = render;
  updateRun(saved('run') === run.value ? saved('version') : undefined);
  return sheet;
}

// Use numeric spacing, and break the line across missing versions or measurements.
function versionChart(title, lines, last, inspect, {counts, batchSize, batchEnds, rollback, display = decimal,
    xLabel, xTick, segments = [], focus = false} = {}) {
  const card = element('div', undefined, 'version-chart');
  card.append(element('strong', title));
  function svg(tag, attrs, text) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (text !== undefined) node.textContent = text;
    return node;
  }
  const axis = xLabel ?? (batchSize ? 'Batch end · alignment tracks' : rollback ? 'Geometry version' : 'Alignment version');
  const tick = xTick ?? (v => batchSize ? format(batchEnds?.[v] ?? (v + 1) * batchSize) : 'v' + v);
  const graph = svg('svg', {viewBox:'0 0 450 188', role:'img', 'aria-label': title + ' by ' + axis});
  card.append(graph);
  const x = v => {
    if (!last) return 240;
    // A timed set can close with fewer tracks than the configured limit.
    if (batchEnds) return 82 + (batchEnds[v] - batchEnds[0]) / (batchEnds[last] - batchEnds[0]) * 318;
    return batchSize || rollback ? 82 + v / last * 318 : 60 + v / last * 365;
  };
  if (rollback) for (const v of rollback) {
    graph.append(svg('rect', {x:x(v)-16, y:7, width:32, height:138, fill:'#fff0de', 'data-rollback':v}));
  }
  for (const {start, end, version} of segments) {
    const left = start ? x(start - .5) : 54;
    const right = end === last ? 432 : x(end + .5);
    if (start) graph.append(svg('path', {d:'M' + left + ' 4V144', stroke:'#b15b1d',
      'stroke-dasharray':'4 3', 'data-geometry-change':version}));
    if (right - left > 16 + String(version).length * 8)
      graph.append(svg('text', {x:(left + right) / 2, y:12, fill:layerColors[version % layerColors.length]},
        'v' + version));
  }
  let low = focus ? Infinity : 0, high = 0, size = 0;
  for (const line of lines) for (const p of line.points) {
    low = Math.min(low, p.y - (p.error ?? 0));
    high = Math.max(high, p.y + (p.error ?? 0));
    ++size;
  }
  if (focus && size) {
    const pad = Math.max((high - low) * .15, high * .01, 1e-6);
    low = Math.max(0, low - pad);
    high += pad;
  }
  if (high === low) {
    high = 1;
    if (rollback) low = -1;
  }
  const y = value => 139 - 122 * (value - low) / (high - low);
  if (size) {
    const ticks = counts ? Math.min(high, 4) : 4;
    if (counts) high = Math.ceil(high / ticks) * ticks;
    for (let k = 0; k <= ticks; ++k) {
      const value = low + (high - low) * k / ticks;
      graph.append(svg('path', {d:'M54 ' + y(value) + 'H432', stroke:'#dce5ee'}),
        svg('text', {x:47, y:y(value)+4, 'text-anchor':'end'}, Number(value.toPrecision(focus ? 5 : 3))));
    }
  } else graph.append(svg('text', {x:240, y:85}, 'N/A'));
  if (last !== undefined) {
    const step = Math.max(1, Math.ceil(last / (batchSize ? 5 : 7)));
    let previousTick = -Infinity;
    for (let v = 0; v <= last; v += step) {
      if (v && last - v < step) break;
      if (batchEnds && v && (x(v) - previousTick < 55 || x(last) - x(v) < 55)) continue;
      graph.append(svg('text', {x:x(v), y:157}, tick(v)));
      previousTick = x(v);
    }
    if (last) graph.append(svg('text', {x:x(last), y:157}, tick(last)));
  }
  graph.append(svg('text', {x:240, y:180}, axis));
  const markers = [];
  for (const {color, label, points} of lines) {
    let prev;
    for (const p of points) {
      const cx = x(p.v) + (p.offset ?? 0), cy = y(p.y);
      if (!batchSize && prev && p.v === prev.v + 1 && !p.breakBefore)
        graph.append(svg('line', {x1:x(prev.v) + (prev.offset ?? 0), y1:y(prev.y), x2:cx, y2:cy, stroke:p.color ?? color, 'stroke-width':1.8}));
      const point = svg('g', {[xLabel ? 'data-point' : batchSize ? 'data-batch' : 'data-version']:p.v, 'data-series':label});
      const error = p.error === undefined ? '' : ' ± ' + decimal(p.error);
      point.append(svg('title', {}, (p.label ?? label) + ' · ' + tick(p.v) + ' · ' + display(p.y) + error +
        (p.n === undefined ? '' : ' · n = ' + p.n)));
      if (p.error !== undefined) {
        const top = y(p.y + p.error), bottom = y(p.y - p.error);
        point.append(svg('path', {d:`M${cx} ${top}V${bottom} M${cx-4} ${top}h8 M${cx-4} ${bottom}h8`, stroke:color}));
      }
      point.append(svg('circle', {cx, cy, r:4, fill:p.color ?? color, stroke:'white'}));
      point.onclick = () => inspect(p.v);
      markers.push(point);
      prev = p;
    }
  }
  for (const point of markers) graph.append(point);
  return card;
}

// Separate transport failures from unavailable or invalid monitoring data.
async function monitorRead(url, binary = false, timeout = 15000, etag) {
  try {
    const response = await fetch(url, {cache:'no-store', signal:AbortSignal.timeout(timeout),
      headers:etag ? {'If-None-Match':etag} : {}});
    if (etag && response.status === 304) return {unchanged:true};
    if (!response.ok) {
      const error = new Error(url + ' (HTTP ' + response.status + ')');
      error.status = response.status;
      throw error;
    }
    const body = binary ? await response.arrayBuffer() : await response.text();
    return {body, headers:response.headers};
  } catch (error) {
    if (error.status) throw error;
    const reason = error.name === 'TimeoutError' ? 'Monitor request timed out' :
      'Offline · Cannot reach the monitor server';
    throw Object.assign(new Error(reason + ' · ' + url), {offline:true});
  }
}

// Keep the status outside the panel so using its controls cannot erase a warning.
function monitorStatus(label, view) {
  const warning = element('div', undefined, 'monitor-warning');
  warning.dataset.feed = view;
  warning.setAttribute('role', 'status');
  plots.prepend(warning);
  let received;
  return (error, available = true) => {
    if (!error) {
      received = available ? new Date() : undefined;
      warning.textContent = '';
      return;
    }
    const reason = error.offline || error.status ? error.message : 'Invalid or inconsistent data';
    const stale = received ? ' · Last successful update ' + received.toLocaleTimeString('en-GB') + ' · Stale data' : '';
    const retry = window.mosaixArchive ? ' · Reload to retry' : paused ? ' · Resume to retry' : ' · Retrying…';
    warning.textContent = label + ' · ' + reason + stale + retry;
  };
}

// Worker results and applied geometry can each change after the last ROOT snapshot.
function pollAlignment(url, panel, label, render, view = 'alignment') {
  let last, timer, etag, updating = false, continuing = false;
  const shared = url === '/set_alignment.json' && setMode;
  if (shared && !window.mosaixArchive) url += '?compact=1';
  const status = monitorStatus(label, shared ? 'sets' : view);
  const visible = () => !document.hidden && (plots.dataset.view === view ||
    (shared && ['tracks', 'statistics'].includes(plots.dataset.view)));
  function schedule() {
    clearTimeout(timer);
    if (paused || window.mosaixArchive || updating || !visible()) return;
    timer = setTimeout(poll, continuing ? 400 : seconds() * 1000);
  }
  async function poll() {
    clearTimeout(timer);
    if (updating || !visible() || ((window.mosaixArchive || paused) && last !== undefined)) return;
    updating = true;
    const frozen = paused;
    continuing = false;
    try {
      const {body:raw, headers, unchanged} = await monitorRead(url, false, 15000, etag);
      if (!visible() || (!frozen && paused && last !== undefined)) return;
      if (!unchanged && raw !== last) {
        const data = JSON.parse(raw);
        if (view === 'alignment' && (typeof data?.enabled !== 'boolean' || !Array.isArray(data.runs)) ||
            view === 'statistics' && !Array.isArray(data) ||
            view === 'events' && data !== null && !Array.isArray(data.events)) throw Error();
        try {
          render(data);
        } catch (error) {
          if (last !== undefined) render(JSON.parse(last));
          throw error;
        }
        last = raw;
        continuing = view === 'tracks' && !!data?.continuation;
      }
      if (!unchanged && !window.mosaixArchive) etag = headers?.get?.('ETag');
      status();
    } catch (error) {
      if (last === undefined) panel.replaceChildren();
      status(error);
    } finally {
      updating = false;
      schedule();
    }
  }
  document.addEventListener('mosaix-view', () => visible() ? poll() : schedule());
  if (visible()) poll();
}
