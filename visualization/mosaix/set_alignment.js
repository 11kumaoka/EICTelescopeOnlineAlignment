'use strict';

function setNode(tag, text, cls) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}

function setSvg(name, attributes, text) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', name);
  for (const [k, v] of Object.entries(attributes)) el.setAttribute(k, v);
  if (text != null) el.textContent = text;
  return el;
}

// Both dashboard tabs and the standalone report use only the final, approved replays.
function renderStableResiduals(panel, run) {
  const rows = (run?.sets ?? []).filter(row => row.status === 'STABLE');
  // The live server rolls up only approved sets. An unrelated iteration
  // can change the set feed without changing a single residual.
  const summary = run?.residual_summary;
  const revision = summary?.revision && JSON.stringify([run.run_id, run.run_number,
    rows.length, summary.ready, summary.revision]);
  if (revision && panel.firstElementChild?.dataset.residualRevision === revision) return;
  const box = setNode('div', null, 'set-residuals');
  panel.replaceChildren(box);
  const valid = hist => Number.isSafeInteger(hist?.count) && hist.count >= 0 &&
    Number.isFinite(hist.sum) && Number.isFinite(hist.sum_squares) && hist.sum_squares >= 0 &&
    Array.isArray(hist.bins) && hist.bins.length === 402 &&
    hist.bins.every(v => Number.isSafeInteger(v) && v >= 0) &&
    hist.bins.reduce((a,b) => a+b, 0) === hist.count;
  const count = run?.layer_count ?? 6;
  const validLayers = data =>
    [data?.x, data?.y].every(h => Array.isArray(h) && h.length === count && h.every(valid)) &&
    data.x.every((hist, i) => hist.count === data.y[i].count);
  const ready = [];
  if (summary) {
    if (Number.isSafeInteger(summary.ready) && summary.ready > 0 && summary.ready <= rows.length &&
        validLayers(summary.histograms)) {
      ready.push(summary.histograms);
      if (revision) box.dataset.residualRevision = revision;
    }
  } else {
    // Standalone reports and existing archives carry per-set histograms.
    for (const row of rows)
      if (typeof row.calibration_id === 'string' && row.calibration_id.trim() && validLayers(row.stable_residuals))
        ready.push(row.stable_residuals);
  }
  box.append(setNode('h2', 'Stable residuals · Run ' + (run?.run_number ?? '—')));
  if (!ready.length) {
    box.append(setNode('small', rows.length ? 'No verified final residual histograms available for this run.' :
      run?.state && run.state !== 'RUNNING' ? 'No stable sets in this run.' : 'Waiting for the first stable set…'));
    return;
  }
  box.append(setNode('small', (summary?.ready ?? ready.length) + ' / ' + rows.length + ' stable sets · Final replay only · ' +
    'Resolved tracks · Biased residuals of fitted measurements · ' +
    'Measurements per 0.5 µm · Mean and σ include entries outside the plot.'));
  const grid = setNode('div', null, 'set-residual-grid');
  box.append(grid);
  for (const [key, name, color] of [['x', 'Global Y', '#008061'], ['y', 'Global Z', '#3864bf']]) {
    for (let layer = 0; layer < count; layer++) {
      const bins = Array(402).fill(0);
      let n = 0, sum = 0, squares = 0;
      for (const data of ready) {
        const hist = data[key][layer];
        n += hist.count;
        sum += hist.sum;
        squares += hist.sum_squares;
        hist.bins.forEach((v, i) => { bins[i] += v; });
      }
      const card = setNode('div', null, 'set-residual-plot');
      grid.append(card);
      const label = 'L' + layer + ' · ' + name + ' (µm)';
      const title = setNode('strong', label);
      title.style.color = color;
      card.append(title, setNode('small', n.toLocaleString('en-US') + ' entries'));
      if (!n) {
        card.append(setNode('small', 'No measurements'));
        continue;
      }
      const mean = sum / n, sigma = Math.sqrt(Math.max(0, squares / n - mean ** 2));
      card.append(setNode('small', 'Mean ' + mean.toFixed(3) + ' · σ ' + sigma.toFixed(3)));
      // Underflow and overflow contribute to the moments, never to the edge bars.
      const inner = bins.slice(1, -1), peak = Math.max(1, ...inner);
      const graph = setSvg('svg', {viewBox:'0 0 340 148', role:'img', 'aria-label':label + ' · stable residuals'});
      for (const v of [0, peak]) {
        const y = v === 0 ? 120 : 16;
        graph.append(setSvg('line', {x1:46,x2:326,y1:y,y2:y,stroke:'#dce5ee'}),
          setSvg('text', {x:40,y:y+4,'text-anchor':'end'}, v));
      }
      graph.append(setSvg('line', {x1:186,x2:186,y1:16,y2:120,stroke:'#97a9bc','stroke-dasharray':'4 3'}));
      for (const v of [-100,-50,0,50,100])
        graph.append(setSvg('text', {x:186+1.4*v,y:139}, v));
      const bars = inner.map((v, i) => v ? 'M' + i + ' 0v' + v + 'h1V0Z' : '').join('');
      if (bars) graph.append(setSvg('path', {d:bars,fill:color,transform:'translate(46 120) scale(.7 '+(-104/peak)+')'}));
      card.append(graph, setNode('small', 'Underflow ' + bins[0] + ' · Overflow ' + bins[401]));
    }
  }
}

// Shared by the live Alignment tab, the dashboard archive and the small stand-alone report.
function setAlignmentView(panel, standalone) {
  const node = setNode, svg = setSvg;
  const stages = ['Y Z', 'Y Z Rx', 'X Y Z Rx', 'X Y Z Rx Ry Rz'];
  const axes = ['X', 'Y', 'Z', 'Rx', 'Ry', 'Rz'];
  const boundaries = {tracks:'Track limit', time:'Time limit', end:'End of input'};
  const reasons = {measurementCount:'Measurement count', duplicateLayer:'Duplicate layer',
    missingEndpoint:'Missing endpoint', outlier:'Outlier', invalidState:'Invalid state',
    nonFiniteDerivative:'Non-finite derivative'};
  const missing = '—';
  const count = v => Number.isFinite(v) ? v.toLocaleString('en-US') : missing;
  const decimal = v => Number.isFinite(v) ? Number(v.toPrecision(5)).toString() : missing;
  const scaled = v => Number.isFinite(v) ? decimal(1000 * v) : missing;
  const bytes = v => {
    if (!Number.isFinite(v)) return missing;
    const n = Math.min(4, Math.floor(Math.log2(Math.max(1, v)) / 10));
    return decimal(v / 1024 ** n) + [' B', ' KiB', ' MiB', ' GiB', ' TiB'][n];
  };
  function duration(value) {
    if (!Number.isFinite(value)) return missing;
    const seconds = Math.round(value);
    if (seconds < 60) return seconds + ' s';
    if (seconds < 3600) return Math.floor(seconds / 60) + ' min ' + seconds % 60 + ' s';
    return Math.floor(seconds / 3600) + ' h ' + Math.floor(seconds / 60) % 60 + ' min';
  }

  // Refresh this small region independently of the selected set and its fit plots.
  const backlog = node('section', null, 'set-backlog');
  backlog.setAttribute('aria-label', 'Alignment backlog');
  let sampling = false, samples = [];
  function showBacklog(data) {
    backlog.hidden = !data;
    backlog.replaceChildren();
    if (!data) return;
    const head = node('div', null, 'set-line');
    const grid = node('div', null, 'backlog-grid');
    const history = (data.history || []).filter(p => Number.isFinite(p.elapsed_s));
    const first = history[0]?.elapsed_s, span = history.at(-1)?.elapsed_s - first;
    head.append(node('h2', 'Alignment backlog'),
      node('small', data.retention === 'segmented' ? 'Segmented MXTF input' : 'MXTF input retained'));
    if (span > 0) head.append(node('small', 'Last ' + duration(span) + ' · Wall time · Independent scales'));
    function metric(field, label, value, note) {
      const tile = node('div');
      tile.dataset.metric = field;
      tile.append(node('small', label), node('strong', value), node('small', note));
      if (span > 0 && history.every(p => Number.isFinite(p[field]))) {
        const peak = Math.max(...history.map(p => p[field]));
        const top = field === 'buffered_bytes' ? bytes(peak) : count(peak);
        const title = label + ' · Last ' + duration(span) + ' · Peak ' + top;
        const chart = svg('svg', {viewBox:'0 0 260 30', preserveAspectRatio:'none', role:'img', 'aria-label':title});
        // One stepped path per counter, even for long captures. Preserve timing across missed samples.
        const y = p => (28 - 25 * p[field] / Math.max(1, peak)).toFixed(1);
        let path = 'M0 ' + y(history[0]);
        for (const p of history.slice(1))
          path += 'H' + (260 * (p.elapsed_s - first) / span).toFixed(1) + 'V' + y(p);
        chart.append(svg('title', {}, title), svg('path', {d:path, 'vector-effect':'non-scaling-stroke'}));
        tile.append(chart);
      }
      grid.append(tile);
    }
    metric('queued_sets', 'Queued sets', count(data.queued_sets),
      'Oldest wait ' + duration(data.oldest_wait_s) + ' · Peak ' + count(data.peak_queued_sets));
    metric('active_sets', 'Active sets', count(data.active_sets) + (data.jobs ? ' / ' + count(data.jobs) : ''),
      count(data.completed_sets) + ' completed · Oldest unfinished ' + duration(data.oldest_unfinished_s));
    metric('pending_tf', 'Pending TF', count(data.pending_tf),
      count(data.acquired_tf) + ' joined · ' + count(data.finalized_tf) + ' finalized');
    metric('buffered_bytes', 'MXTF on disk', bytes(data.buffered_bytes),
      'Peak ' + bytes(data.peak_buffered_bytes) + ' · ' + bytes(data.released_bytes) + ' released');
    const foot = node('div', null, 'set-line');
    foot.append(node('small', 'Forming set · ' + count(data.forming_tracks) + ' / ' + count(data.target_tracks) + ' tracks'),
      node('small', 'Pending TF includes forming, queued and active sets.'));
    if (Number.isFinite(data.contiguous_tf) && data.contiguous_tf < data.finalized_tf) {
      foot.append(node('small', 'Finalized from start · ' + count(data.contiguous_tf) + ' TF'));
    }
    foot.append(node('small', 'Disk free · ' + bytes(data.free_bytes)));
    backlog.append(head, grid, foot);
  }
  // A converged fit is provisional until the set's final replay is verified.
  const fitStatus = (set, step) => step.status === 'stable' && set.status !== 'STABLE'
    ? 'geometry_converged' : step.status;
  function badge(status) {
    status = (status || missing).toUpperCase();
    const el = node('span', status.replaceAll('_', ' '), 'set-status');
    el.dataset.status = status;
    return el;
  }
  function button(label, action, pressed) {
    const el = node('button', label);
    el.type = 'button';
    el.onclick = action;
    if (pressed !== undefined) el.setAttribute('aria-pressed', pressed);
    return el;
  }
  function choice(label, values, selected, change) {
    const field = node('label', label);
    const select = node('select');
    select.setAttribute('aria-label', label);
    for (const value of values) select.add(new Option(value));
    select.selectedIndex = selected;
    select.onchange = () => change(select.selectedIndex);
    field.append(select);
    return field;
  }
  function table(label, headers, rows) {
    const wrap = node('div', null, 'set-table');
    const grid = node('table');
    grid.setAttribute('aria-label', label);
    const head = node('tr');
    for (const text of headers) head.append(node('th', text));
    grid.append(head);
    for (const {cells, selected} of rows) {
      const tr = node('tr');
      if (selected) tr.className = 'set-current';
      for (const value of cells) {
        const td = node('td');
        if (value && typeof value === 'object') td.append(value);
        else td.textContent = value ?? missing;
        tr.append(td);
      }
      grid.append(tr);
    }
    wrap.append(grid);
    return wrap;
  }
  function pose(row) {
    return row.map((v, i) => i < 3 ? (Number.isFinite(v) ? v.toFixed(6) : missing) : scaled(v));
  }
  const poseHeaders = axes.map((name, i) => name + (i < 3 ? ' (mm)' : ' (mrad)'));
  function corrections(step) {
    const free = stages[step.stage]?.split(' ') ?? axes;
    const headers = axes.map((name, i) => 'Δ' + name + (i < 3 ? ' (µm)' : ' (mrad)'));
    return table('Fit corrections', ['Layer', ...headers], (step.proposal ?? step.delta).map((row, layer) => ({
      cells: ['L' + layer, ...row.map((v, axis) => !free.includes(axes[axis]) || v == null ? missing :
        scaled(v) + ' / ' + scaled(step.errors?.[layer]?.[axis]))]
    })));
  }

  // SVG percentages keep circles round and ticks legible even when the tab starts hidden.
  const palette = ['#007976', '#6551bc', '#c15a14', '#2872c1', '#b33573', '#617c16', '#225e8c'];
  let colors = palette.slice(0, 6);
  const stableColor = '#0959ec';
  function key(text, color, solid = false) {
    const label = node('span', text, solid ? 'set-key set-filled' : 'set-key');
    label.style.color = color;
    return label;
  }
  function scatter(title, sets, points, signed, inspect, byIteration = false) {
    const card = node('div', null, 'set-plot');
    const head = node('div', null, 'set-line');
    head.append(node('strong', title));
    card.append(head);
    const frame = node('div', null, 'set-graph');
    const axis = byIteration ? 'Alignment iteration' : 'Track set';
    const graph = svg('svg', {role:'img', 'aria-label':title + ' by ' + axis.toLowerCase()});
    frame.append(graph);
    card.append(frame, node('div', axis, 'set-axis'));
    const ticks = byIteration ? points.map(p => p.step.iteration) : sets.map(s => s.set_id);
    const low = ticks[0], high = ticks.at(-1);
    const span = high - low + 1;
    const x = (id, offset = 0) => 100 * (id - low + .5 + offset) / span + '%';
    const intervals = Math.min(ticks.length - 1, signed ? 6 : 8);
    for (let i = 0; i <= intervals; i++) {
      const id = ticks[Math.round(i * (ticks.length - 1) / (intervals || 1))];
      graph.append(svg('line', {x1:x(id), x2:x(id), y2:'100%', stroke:'#edf1f6'}),
        svg('text', {x:x(id), y:'100%', dy:18}, String(id)));
    }
    if (!points.length) {
      graph.append(svg('text', {x:'50%', y:'50%'}, 'No estimate available'));
      return {card, head};
    }
    const divisions = signed ? 2 : 4;
    const peak = points.reduce((m, p) => Math.max(m, Math.abs(p.y)), 0) || 1;
    const unit = 10 ** Math.floor(Math.log10(peak / divisions));
    const tick = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(v => v * unit * divisions >= peak) * unit;
    const top = divisions * tick, y = value => (1 - value / top) * (signed ? 50 : 100) + '%';
    for (let i = signed ? -divisions : 0; i <= divisions; i++) {
      const base = i === 0 && signed, pos = y(i * tick);
      graph.append(svg('line', {x2:'100%', y1:pos, y2:pos, stroke:base ? '#72859a' : '#dfe6ee',
        'stroke-dasharray':base ? '4 3' : 'none'}),
        svg('text', {x:-9, y:pos, dy:4, 'text-anchor':'end'}, decimal(i * tick)));
    }
    const radius = span > 45 ? 2.2 : span > 20 ? 3 : signed ? 3.5 : 4.5;
    let previous;
    for (const pt of points) {
      const {set, step, color, layerIndex, stable} = pt;
      // Separate layers slightly inside each set. All iterations share one x position.
      const offset = signed ? (layerIndex - (colors.length - 1) / 2) * Math.min(.14, .025 * span) : 0;
      const label = 'Set #' + set.set_id + ' · v' + step.iteration +
        (signed ? ' · L' + layerIndex : '') + ' · ' + title + ' ' + decimal(pt.y) +
        (stable ? ' · Stable' : ' · ' + (fitStatus(set, step) ?? missing).replaceAll('_', ' ')) +
        (signed ? '' : ' · ' + count(step.tracks) + ' accepted tracks');
      const cx = x(byIteration ? step.iteration : set.set_id, offset), cy = y(pt.y);
      if (byIteration && previous && previous.iteration + 1 === step.iteration)
        graph.append(svg('line', {x1:previous.cx, y1:previous.cy, x2:cx, y2:cy, stroke:'#8bbebc'}));
      previous = {iteration:step.iteration, cx, cy};
      const marker = svg('circle', {cx, cy, r:radius,
        stroke:color, fill:stable ? stableColor : 'none', 'data-set':set.set_id,
        'data-iteration':step.iteration, 'aria-label':label});
      marker.append(svg('title', {}, label));
      marker.onclick = () => inspect(set, step);
      graph.append(marker);
    }
    return {card, head};
  }

  let selectedVersion, selectedMetric;
  function charts(run, sets, inspect, refresh) {
    const steps = sets.flatMap(s => s.history);
    if (!steps.length) return [];
    const versions = [...new Set(steps.map(s => s.iteration))].sort((a,b) => a-b);
    const versionColor = i => 'hsl(' + (105 + 45 * i / Math.max(1, versions.at(-1))) +
      ', 74%, ' + (43 - 25 * i / Math.max(1, versions.at(-1))) + '%)';
    // Old captures only have the mean of the ratios. Never convert it into a mean χ².
    const metrics = [
      {name:'Mean χ² per track', read:s => s.mean_chi2},
      {name:'Mean χ²/NDF', read:s => s.chi2_ndf},
      ...colors.map((_, i) => ({name:'L' + i + ' · Mean hit χ²', read:s => s.layer_chi2?.[i]}))
    ].filter(m => steps.some(s => Number.isFinite(m.read(s))));
    const partial = steps.some(s => s.tracks && !Number.isFinite(s.mean_chi2));
    const selected = metrics.find(m => m.name === selectedMetric) ??
      (partial ? metrics.find(m => m.name === 'Mean χ²/NDF') : undefined) ?? metrics[0];
    const points = [];
    if (selected) for (const set of sets) {
      for (const step of set.history) {
        const y = selected.read(step);
        if (Number.isFinite(y)) points.push({set, step, y, color:versionColor(step.iteration),
          stable:set.status === 'STABLE' && step === set.history.at(-1)});
      }
    }
    const chart = scatter(selected?.name ?? 'Mean χ² per track', sets, points, false, inspect);
    if (metrics.length > 1)
      chart.head.replaceChildren(choice('Metric', metrics.map(m => m.name), metrics.indexOf(selected),
        i => { selectedMetric = metrics[i].name; refresh(); }));
    chart.head.append(node('small', partial ? 'ACTS · Mean χ² unavailable for some steps' : 'ACTS · Accepted tracks'));
    if (run.sets.length > sets.length)
      chart.head.append(node('small', 'Sets ' + sets[0].set_id + '–' + sets.at(-1).set_id));
    const legend = node('div', null, 'set-keys');
    versions.forEach((v, i) => {
      if (versions.length <= 14 || i === 0 || i === versions.length-1) legend.append(key('v' + v, versionColor(v)));
      else if (i === 1) legend.append(node('span', '…'));
    });
    legend.append(key('Stable', stableColor, true));
    chart.head.append(legend);
    const controls = node('div', null, 'set-line');
    const grid = node('div', null, 'set-grid');
    const fromStart = run.sets.some(set => set.history.some(s => s.run_proposal));
    const proposed = steps.some(s => s.proposal);
    if (!versions.includes(selectedVersion)) selectedVersion = undefined;
    const labels = ['Latest available', ...versions.map(v => 'v' + v)];
    controls.append(node('strong', fromStart ? 'Proposed displacement from initial geometry' :
      proposed ? 'Proposed corrections' : 'Geometry steps'),
      choice('Iteration', labels, versions.indexOf(selectedVersion)+1,
        i => { selectedVersion = versions[i-1]; draw(); }),
      node('small', fromStart ? 'Zero = each layer at run start · Includes the proposed step before limits' :
        proposed ? 'Per-iteration estimates · Run reference unavailable' : 'Recorded updates only · Step limits included'));
    const layers = node('div', null, 'set-keys');
    colors.forEach((color, i) => layers.append(key('L' + i, color)));
    controls.append(layers);
    function draw() {
      const selected = sets.map(set => ({set, step:set.history.findLast(s =>
        (selectedVersion == null || selectedVersion === s.iteration) &&
        (proposed ? s.proposal : s.status === 'update' && s.delta))}));
      grid.replaceChildren(...axes.map((axis, j) => {
        const dots = [];
        for (const {set, step} of selected) {
          if (!step || !stages[step.stage]?.split(' ').includes(axis)) continue;
          const rows = fromStart ? step.run_proposal : proposed ? step.proposal : step.delta;
          if (!rows) continue;
          colors.forEach((color, layerIndex) => {
            const value = rows[layerIndex][j];
            if (Number.isFinite(value)) dots.push({set, step, color, layerIndex, y:1000 * value});
          });
        }
        return scatter('Δ' + axis + (j < 3 ? ' (µm)' : ' (mrad)'), sets, dots, true, inspect).card;
      }));
    }
    draw();
    return [chart.card, controls, grid];
  }

  function fitCharts(range, active, inspect) {
    // The total is for a single reconstruction, never a sum over replays.
    const measured = s => Number.isFinite(s.mean_chi2) && s.tracks > 0 && Number.isInteger(s.iteration);
    const sets = range.filter(s => s.history.some(measured));
    if (!sets.length) return [];
    // A trailing incomplete set has no fit. Show a labelled convergence trace
    // from the longest recorded fit in that case.
    const fit = sets.includes(active) ? active : sets.reduce((a, b) => a.history.length >= b.history.length ? a : b);
    function point(set, step, y) {
      const stable = set.status === 'STABLE' && step === set.history.at(-1) && step.status === 'stable';
      return {set, step, y, stable, color:stable ? stableColor : colors[0]};
    }
    const means = fit.history.filter(measured).map(step => point(fit, step, step.mean_chi2));
    const mean = scatter('Mean χ² per track', null, means, false, inspect, true);
    mean.head.append(choice('Fit set', sets.map(s => '#' + s.set_id), sets.indexOf(fit),
      i => inspect(sets[i], sets[i].history.at(-1))));
    const totals = [];
    for (const set of range) {
      const step = set.history.at(-1);
      if (step && measured(step)) totals.push(point(set, step, step.mean_chi2 * step.tracks));
    }
    const total = scatter('Total χ² per track set', range, totals, false, inspect);
    total.head.append(node('small', 'Latest iteration · Accepted tracks only'));
    const title = node('div', null, 'set-line');
    title.append(node('h2', 'Alignment fits'), node('small', 'ACTS · Click a point to inspect its fit'),
      key('Trial', colors[0]), key('Stable', stableColor, true));
    const pair = node('div', null, 'set-pair');
    pair.append(mean.card, total.card);
    return [title, pair];
  }

  // Follow the latest set until the operator selects one. Keep that selection across polls.
  let selectedRun, pinned, iterationIndex, layer = 0;
  // Tracks and Statistics need the set data, but never the Alignment DOM.
  const views = !standalone && document.getElementById('plots');
  const visible = () => !views || (!document.hidden && views.dataset.view === 'alignment');
  let deferred;
  if (views) document.addEventListener('mosaix-view', () => {
    if (deferred && visible()) deferred();
  });
  function publishRun(run) {
    if (!standalone) document.dispatchEvent?.(new CustomEvent('mosaix-set-run', {detail:run}));
  }
  return feed => {
    if (!standalone) document.dispatchEvent?.(new CustomEvent('mosaix-set-feed', {detail:feed}));
    if (!feed.enabled || !feed.runs.length) {
      deferred = undefined;
      publishRun(null);
      panel.hidden = true;
      panel.replaceChildren();
      return;
    }
    const selectSet = id => { pinned = id; iterationIndex = undefined; display(); };
    function display() {
      const run = feed.runs.find(r => r.run_id === selectedRun) ?? feed.runs[0];
      colors = palette.slice(0, run.layer_count ?? 6);
      if (layer >= colors.length) layer = 0;
      if (run.run_id !== selectedRun) {
        selectedRun = run.run_id;
        pinned = iterationIndex = selectedVersion = selectedMetric = undefined;
      }
      publishRun(run);
      if (!visible()) {
        deferred = display;
        return;
      }
      deferred = undefined;
      const sets = run.sets.slice().reverse();
      const stable = sets.filter(s => s.status === 'STABLE');
      const active = sets.find(s => s.set_id === pinned) ?? sets[0];
      const sources = new Map(stable.filter(s => s.calibration_id).map(s => [s.calibration_id, s.set_id]));
      const origin = s => sources.has(s.initial_id) ? 'Set #' + sources.get(s.initial_id) :
        s.initial_id?.startsWith('v0-') || s.initial_id === 'nominal' ? 'Nominal' : missing;
      const title = node('div', null, 'set-line');
      title.append(node('h2', 'Track sets · Run ' + (run.run_number ?? missing)), badge(run.state));
      if (feed.runs.length > 1) {
        title.append(choice('Run', feed.runs.map(r => r.run_id), feed.runs.indexOf(run),
          i => { selectedRun = feed.runs[i].run_id; selectSet(undefined); }));
      } else title.append(node('code', run.run_id));
      const summary = node('div', null, 'set-line set-summary');
      summary.append(node('strong', count(stable.length) + ' / ' + count(sets.length) + ' stable'),
        node('span', 'Track limit ' + count(run.track_limit)),
        node('span', 'Scratch ' + bytes(run.scratch_bytes) + ' · Peak ' + bytes(run.peak_scratch_bytes)));
      if (run.chi2_diagnostic_only) {
        summary.append(node('small', 'Alignment χ² is diagnostic only · CKF cut unchanged'));
      }
      if (sets.length) summary.append(button('Follow latest', () => selectSet(undefined), pinned == null));
      if (feed.live_backlog && !sampling && !standalone) {
        sampling = true;
        pollAlignment('/set_alignment.json?backlog=1', backlog, 'Alignment backlog', data => {
          samples = data.runs;
          showBacklog(samples.find(row => row.run_id === selectedRun));
        });
      }
      showBacklog(run.backlog ?? samples.find(row => row.run_id === selectedRun));
      const parts = [title, summary, backlog, node('small',
        'Acquisition uses fixed geometry. Each set starts at its own v0, using the nominal geometry or a previous stable set.')];
      if (run.reason) parts.push(node('p', run.reason, 'set-reason'));
      if (active) {
        const id = active.set_id;
        function inspect(set, step) {
          pinned = set.set_id;
          iterationIndex = set.history.indexOf(step);
          display();
        }
        // Bound both sets of charts to the same range around the selected set.
        const start = Math.max(0, Math.min(run.sets.indexOf(active) - 50, run.sets.length - 100));
        const range = run.sets.slice(start, start + 100);
        parts.push(...charts(run, range, inspect, display));
        // Limit the number of live DOM rows, retaining the selected set across updates.
        function setTable(label, headers, entries, row) {
          const pageSize = 50;
          const start = Math.floor(Math.max(0, entries.indexOf(active)) / pageSize) * pageSize;
          const end = Math.min(entries.length, start + pageSize);
          const view = table(label, headers, entries.slice(start, end).map(s => ({
            selected:s === active,
            cells:[button('#' + s.set_id, () => selectSet(s.set_id), s === active), ...row(s)]
          })));
          if (entries.length <= pageSize) return view;
          const wrap = node('div', null, 'set-detail');
          const controls = node('div', null, 'set-line');
          if (start) controls.append(button('Newer', () => selectSet(entries[start - pageSize].set_id)));
          controls.append(node('small', count(start + 1) + '–' + count(end) + ' of ' + count(entries.length)));
          if (end < entries.length) controls.append(button('Older', () => selectSet(entries[end].set_id)));
          wrap.append(view, controls);
          return wrap;
        }
        const history = active.history;
        const step = history[iterationIndex] ?? history.at(-1);
        const lists = node('div', null, 'set-pair');
        const provisional = s => ['NOT_CONVERGED', 'GEOMETRY_CONVERGED'].includes(s.status) &&
          s.candidate_iteration != null;
        lists.append(setTable('Track sets', ['Set', 'TF range', 'Start (v0)', 'Accepted', 'Steps', 'Status'], sets, s => {
          const status = badge(s.status);
          if (provisional(s)) status.textContent += ' · Provisional v' + s.candidate_iteration;
          return [count(s.first_tf) + ' – ' + count(s.last_tf), origin(s), count(s.tracks), count(s.history.length), status];
        }));
        const selected = node('div', null, 'set-detail');
        const info = node('div', null, 'set-line');
        info.append(node('strong', 'Set #' + id), badge(active.status));
        if (active.selected != null) info.append(node('span', 'Initial selection ' + count(active.selected)));
        if (active.status === 'GEOMETRY_CONVERGED')
          info.append(node('span', active.calibration_id ? 'Not approved for later sets' : 'Awaiting final verification'));
        if (provisional(active))
          info.append(node('strong', 'Saved provisional geometry · v' + active.candidate_iteration + ' · Not inherited'));
        if (active.close_reason) info.append(node('span', boundaries[active.close_reason] ?? active.close_reason));
        if (active.reason) info.append(node('span', active.reason, 'set-reason'));
        selected.append(info, node('code', 'Initial · ' + (active.initial_id || missing)),
          node('code', 'Calibration · ' + (active.calibration_id || missing)));
        if (step) {
          selected.append(table('Iterations', ['Iteration', 'Free axes', 'CKF cut', 'Accepted / resolved',
            'Mean χ²/NDF', 'Fit'], history.map((s, i) => ({
            selected:s === step,
            cells:[button('#' + (s.iteration ?? missing), () => { pinned = id; iterationIndex = i; display(); }, s === step),
              stages[s.stage], decimal(s.cut), count(s.tracks) + ' / ' + count(s.resolved),
              decimal(s.chi2_ndf), badge(fitStatus(active, s))]
          }))));
          selected.append(node('small', 'ACTS · Accepted tracks only'));
          if (step.acts_ndf_sum != null || step.quality?.mille_ndf_sum != null)
            selected.append(node('small', 'NDF totals · ACTS (reported) ' + count(step.acts_ndf_sum) +
              ' · Mille (local fit) ' + count(step.quality?.mille_ndf_sum)));
          if (step.quality) {
            const q = step.quality;
            if (q.geometry_converged != null || q.downweighted_tracks != null) {
              const within = q.geometry_converged ? 'Geometry within tolerance' : 'Geometry outside tolerance';
              selected.append(node('small', [
                q.geometry_converged == null ? '' : within,
                q.geometry_converged && !['STABLE', 'GEOMETRY_CONVERGED'].includes(active.status)
                  ? 'Quality not approved' : '',
                q.downweighted_tracks == null ? '' : 'Downweighted tracks ' + count(q.downweighted_tracks)
              ].filter(Boolean).join(' · ')));
            }
            const validation = run.chi2_diagnostic_only
              ? 'Held-out RMS gain ' + decimal(q.cv_rms_gain_um) + ' ± ' + decimal(q.cv_rms_se_um) + ' µm'
              : 'Validation gain ' + decimal(q.cv_gain) + ' ± ' + decimal(q.cv_gain_se);
            selected.append(node('small', 'Mille χ²/NDF ' + decimal(q.chi2_ndf) +
              (q.parent_tfs == null ? '' : ' · Accepted parent TFs ' + count(q.parent_tfs)) +
              ' · TFs with all tracking layers ' + count(q.common_tfs) + ' · Rank ' + count(q.rank) + ' · ' + validation));
            const scaling = run.chi2_diagnostic_only ? 'Solver error scale ×' : 'Trial only · Error scale ×';
            selected.append(node('small', 'Pede status ' + (q.pede_status ?? 'unavailable') +
              (q.warning ? ' · ' + q.warning : '') +
              (q.sigma_scale > 1 ? ' · ' + scaling + decimal(q.sigma_scale) : '')));
          }
          const rejected = Object.entries(step.decisions ?? {}).filter(([, n]) => n > 0)
            .map(([name, n]) => reasons[name] + ' ' + count(n));
          if (rejected.length) selected.append(node('small', 'Excluded · ' + rejected.join(' · ')));
          if (step.reason && step.reason !== active.reason)
            selected.append(node('p', 'Iteration #' + step.iteration + ' · ' + step.reason, 'set-reason'));
        } else selected.append(node('p', 'No iterations recorded.'));
        lists.append(selected);
        parts.push(lists, ...fitCharts(range, active, inspect));
        const details = node('div', null, 'set-pair');
        if (step?.proposal || (step?.delta && step.status === 'update')) {
          const fit = node('div', null, 'set-detail');
          const label = step.proposal ? 'Proposed correction' : 'Geometry step';
          fit.append(node('strong', 'Iteration #' + step.iteration + ' · ' + label + ' / fit uncertainty'),
            corrections(step));
          if (step.proposal && step.status === 'update' && step.delta) {
            const free = stages[step.stage]?.split(' ') ?? axes;
            const moves = step.delta.map((row, i) => row.map((v, j) =>
              !free.includes(axes[j]) || step.proposal[i][j] == null ? missing : scaled(v)));
            const more = node('details');
            more.append(node('summary', 'Geometry step after limits'),
              table('Geometry step after limits', ['Layer', ...axes.map((a, j) =>
                'Δ' + a + (j < 3 ? ' (µm)' : ' (mrad)'))], moves.map((values, i) =>
                  ({cells:['L' + i, ...values]}))));
            fit.append(more);
          }
          details.append(fit);
        }
        if (active.positions && (active.status === 'STABLE' || provisional(active))) {
          const geometry = node('div', null, 'set-detail');
          const label = provisional(active) ? 'Provisional' : 'Stable';
          const version = provisional(active) ? ' · v' + active.candidate_iteration + ' · Provisional · not inherited'
            : ' · Stable positions and rotation corrections';
          geometry.append(node('strong', 'Set #' + id + version),
            table(label + ' geometry', ['Layer', ...poseHeaders], active.positions.map((row, i) =>
              ({cells:['L' + i, ...pose(row)]}))));
          details.append(geometry);
        }
        if (details.childElementCount) parts.push(details);
        if (stable.length) {
          const historyTitle = node('div', null, 'set-line');
          historyTitle.append(node('strong', 'Stable geometry history'),
            choice('Layer', colors.map((_, i) => 'L' + i), layer, i => { layer = i; display(); }));
          parts.push(historyTitle, setTable('Stable geometry history', ['Set', ...poseHeaders, 'Calibration ID'],
            stable, s => [...pose(s.positions?.[layer] ?? Array(6).fill(null)), node('code', s.calibration_id || missing)]));
        }
      } else parts.push(node('p', run.state === 'RUNNING' ? 'Waiting for the first track set.' : 'No track sets recorded.'));
      // The separate alignment report has no Tracks tab.
      if (standalone) {
        const residuals = node('section');
        renderStableResiduals(residuals, run);
        parts.push(residuals);
      }
      if (!standalone) parts.push(node('small',
        'Calibration IDs apply to individual track sets. Acquisition snapshots retain their original geometry.'));
      panel.replaceChildren(...parts);
      panel.hidden = false;
      for (const row of panel.querySelectorAll('.set-current')) {
        const box = row.closest('.set-table');
        if (row.offsetTop + row.offsetHeight > box.clientHeight)
          box.scrollTop = row.offsetTop + row.offsetHeight - box.clientHeight;
      }
    }
    display();
  };
}

document.addEventListener('DOMContentLoaded', () => {
  const panel = document.getElementById('set-alignment');
  const saved = document.getElementById('set-summary');
  const update = setAlignmentView(panel, Boolean(saved));
  if (saved) update(JSON.parse(saved.textContent));
  else pollAlignment('/set_alignment.json', panel, 'Track set alignment', update, 'alignment', true);
});
