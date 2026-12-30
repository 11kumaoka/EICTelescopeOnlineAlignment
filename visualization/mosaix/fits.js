'use strict';

const fitLabels = {
  collecting: 'Collecting', pending: 'Pending', fitting: 'Fitting', fitted: 'Fitted',
  fitted_with_warnings: 'Fitted with warnings', failed: 'Failed', incomplete: 'Incomplete'
};

// Older archives only recorded fixed-size sets.
const completeSet = (row, group) => row.complete ??
  (row.count === group.size && !['collecting', 'incomplete'].includes(row.status));

const closeLabels = {count: 'Track limit', time: 'Time limit', end: 'End of input'};

// Keep a single track-set axis across geometry changes, even when the
// detail table is filtered to one version. Failed or missing fits leave gaps.
function chi2History(run, choose) {
  const section = element('div', undefined, 'chi2-history');
  const means = [], sums = [], sets = [], segments = [];
  let unavailable = 0;
  for (const group of run.versions) {
    const rows = group.rows.filter(r => completeSet(r, group));
    if (!rows.length) continue;
    segments.push({start:sets.length, end:sets.length + rows.length - 1, version:group.version});
    let sum = 0, n = 0, missing = false;
    for (const row of rows) {
      const index = sets.length;
      sets.push({group, row});
      if (!['fitted', 'fitted_with_warnings'].includes(row.status)) continue;
      if (!Number.isFinite(row.chi2_sum)) {
        missing = true;
        ++unavailable;
        continue;
      }
      sum += row.chi2_sum;
      n += row.count;
      sums.push({v:index, y:row.chi2_sum, n:row.count, breakBefore:row === rows[0],
        color:layerColors[group.version % layerColors.length],
        label:'Geometry v' + group.version + ' · batch ' + row.sequence +
          ' · mean χ² ' + decimal(row.chi2_sum / row.count) + ' · Σχ²'});
    }
    if (n && !missing) means.push({v:group.version, y:sum / n, n});
  }
  const caption = element('div', undefined, 'track-note');
  caption.textContent = 'ACTS χ² · Fitted sets only · Iteration 0 = initial geometry · Dashed lines mark geometry changes';
  if (unavailable) caption.textContent += ' · Missing track data for ' + format(unavailable) + ' fitted sets';
  if (!sets.length) {
    const latest = run.versions.at(-1);
    const tail = latest?.rows.at(-1);
    const counts = latest ? format(tail?.count ?? 0) + ' / ' + format(latest.size) + ' alignment tracks' : '';
    caption.textContent += tail?.status === 'incomplete'
      ? ' · Incomplete set at run end · ' + counts + ' · No fit for this set'
      : ' · Waiting for a complete set · ' + counts;
  } else if (!sums.length && !unavailable) {
    const count = status => sets.filter(s => s.row.status === status).length;
    caption.textContent += ' · No fitted sets yet · ' + ['pending', 'fitting', 'failed']
      .filter(status => count(status)).map(status => fitLabels[status] + ' ' + format(count(status))).join(' · ');
  }
  section.append(caption);
  const line = (label, points) => [{label, points, color:'#007976'}];
  section.append(versionChart('Mean χ² per track', line('Mean χ²', means), run.versions.at(-1).version,
    v => choose(v), {xLabel:'Alignment iteration', xTick:String, focus:true}));
  section.append(versionChart('Total χ² per track set', line('Σχ²', sums), sets.length ? sets.length - 1 : undefined,
    i => choose(sets[i].group.version, sets[i].row.id),
    {xLabel:'Alignment track set', xTick:i => format(i + 1), segments, focus:true}));
  return section;
}

function fitSummary(run, group) {
  const summary = element('div', undefined, 'fit-summary');
  const online = run.online;
  if (online) {
    const line = element('div', undefined, 'align-heading online-state');
    line.dataset.state = online.state;
    line.append(element('strong', 'Online alignment · ' + (online.closed ? 'closed · ' : '') + online.state.replaceAll('_', ' ')),
      element('span', 'Active geometry v' + online.version),
      element('span', format(online.updates) + ' updates · ' + format(online.rollbacks) + ' rollbacks'),
      element('span', online.reason));
    summary.append(line);
  }
  const stats = group.selection;
  if (group.selection_warning?.code === 'interrupted_selection') {
    const n = group.selection_warning.unaccounted_tracks;
    summary.append(element('div', 'v' + group.version + ' · Selection totals unavailable · Run stopped with ' +
      format(n) + ' unaccounted ' + (n === 1 ? 'track' : 'tracks') +
      '. Only sealed batches are fit results.', 'monitor-warning'));
  } else if (stats) {
    const reasons = {outlier:'Outlier', measurementCount:'Measurement count', missingEndpoint:'Missing endpoint',
      duplicateLayer:'Duplicate layer', invalidState:'Invalid state', nonFiniteDerivative:'Non-finite derivative'};
    const line = element('div', undefined, 'align-heading fit-selection');
    line.append(element('strong', 'v' + group.version + ' · ' + format(stats.accepted) +
      ' / ' + format(stats.resolved) + ' tracks accepted'), element('b', 'Rejected'));
    for (const [key, n] of Object.entries(stats.rejected))
      line.append(element('span', (reasons[key] ?? key) + ' ' + format(n)));
    summary.append(line);
  }
  summary.hidden = !summary.childElementCount;
  return summary;
}

function startFits() {
  const panel = $('#fits');
  let data;
  let runKey, version, batch;
  const key = run => JSON.stringify([run.id, run.number]);

  function render() {
    panel.hidden = !data.enabled;
    if (!data.enabled) return;
    const run = data.runs.find(r => key(r) === runKey) ?? (setMode && runKey ? undefined : data.runs[0]);
    if (setMode && !run?.versions?.length) {
      panel.hidden = true;
      panel.replaceChildren();
      return;
    }
    if (!run) {
      panel.replaceChildren(element('div', 'Waiting for alignment batches…', 'track-note'));
      return;
    }
    runKey = key(run);
    const group = run.versions.find(g => g.version === version) ?? run.versions.at(-1);
    // In set mode these batches only delimit input. The set worker reports the
    // actual fits and applied calibrations in /set_alignment.json.
    if (setMode) {
      const title = element('div', undefined, 'align-controls');
      title.append(element('h2', 'Acquisition selection · Run ' + run.number),
        element('span', 'These tracks define the set boundaries. Each set is then re-tracked independently.', 'track-note'));
      panel.replaceChildren(title, fitSummary(run, group));
      return;
    }
    const rows = group.rows;
    const selected = rows.find(r => r.id === batch) ?? rows.filter(r => r.estimates.length).at(-1) ?? rows.at(-1);
    const controls = element('div', undefined, 'align-controls');
    controls.append(element('h2', 'Alignment fits'));
    function select(label, name, choices, currentValue, change) {
      const field = element('label', label);
      const input = element('select');
      input.name = name;
      for (const [text, value] of choices) input.add(new Option(text, value));
      input.value = currentValue;
      input.onchange = () => { change(input.value); batch = undefined; render(); };
      field.append(input);
      controls.append(field);
    }
    select('Fit run', 'fit-run', data.runs.map(r => [r.id + ' · ' + r.number, key(r)]), runKey,
      value => { runKey = value; version = undefined; });
    select('Geometry', 'fit-version', run.versions.map(g => ['v' + g.version, g.version]), group.version,
      value => { version = Number(value); });
    const cadence = group.max_set_windows
      ? 'up to ' + format(group.size) + ' tracks or ' + (group.max_set_windows / 20000) + ' s per set'
      : format(group.size) + ' tracks each';
    controls.append(element('span', 'Independent fits · ' + cadence + ' · ±1σ statistical error', 'track-note'));
    const charts = element('div', undefined, 'fit-charts');
    const oldList = panel.querySelector('.fit-list');
    const scroll = oldList?.scrollTop ?? 0;
    const follow = !oldList || scroll + oldList.clientHeight >= oldList.scrollHeight - 1;
    const list = element('div', undefined, 'align-detail fit-list');
    const detail = element('div', undefined, 'align-detail fit-detail');
    const bottom = element('div', undefined, 'fit-bottom');
    bottom.append(list, detail);
    const history = chi2History(run, (v, id) => {
      version = v;
      batch = id;
      render();
      const chosen = panel.querySelector('tr[aria-selected=true]');
      if (chosen) chosen.closest('.fit-list').scrollTop = Math.max(0, chosen.offsetTop - 40);
    });
    panel.replaceChildren(controls, fitSummary(run, group), history, charts, bottom);
    if (!selected) {
      list.append(element('p', 'No batches in this geometry version.', 'track-note'));
      return;
    }
    function choose(n) {
      version = group.version;
      batch = rows.find(r => r.sequence === n).id;
      render();
      const chosen = panel.querySelector('tr[aria-selected=true]');
      const container = chosen.closest('.fit-list');
      if (chosen.offsetTop < container.scrollTop || chosen.offsetTop + chosen.offsetHeight >
          container.scrollTop + container.clientHeight) container.scrollTop = chosen.offsetTop - 40;
    }
    function table(parent, titles) {
      const t = element('table');
      const header = t.insertRow();
      for (const text of titles) header.append(element('th', text));
      parent.append(t);
      return t;
    }
    const end = row => row.end ?? (row.sequence * group.size + row.count);
    const titles = ['Batch ID', 'Tracks', 'End', 'Fit status', 'Correction'];
    if (group.max_set_windows) titles.splice(3, 0, 'Closed by');
    const listTable = table(list, titles);
    for (const row of rows) {
      const tr = listTable.insertRow();
      tr.dataset.status = row.status;
      tr.setAttribute('aria-selected', row === selected);
      const button = element('button', row.id.slice(0, 10));
      button.title = row.id;
      tr.onclick = () => choose(row.sequence);
      tr.insertCell().append(button);
      tr.insertCell().textContent = format(row.count);
      tr.insertCell().textContent = format(end(row));
      if (group.max_set_windows) tr.insertCell().textContent = closeLabels[row.close_reason] ?? '—';
      tr.insertCell().append(element('span', fitLabels[row.status], 'fit-status'));
      tr.insertCell().textContent = row.output == null ? 'Not applied' : 'Applied → v' + row.output;
    }
    list.scrollTop = follow ? list.scrollHeight : scroll;
    const columns = new Map(['X','Y','Z','Rx','Ry','Rz'].map(p => [p, p.startsWith('R') ? 'mrad' : 'µm']));
    const measured = new Set();
    for (const row of rows) for (const e of row.estimates) {
      columns.set(e.parameter, e.unit);
      measured.add(e.parameter);
    }
    const active = layers.filter(i => !run.fixed.includes(i));
    const find = (row, i, name) => row.estimates.find(e => e.layer === i && e.parameter === name);
    const heading = element('div', undefined, 'align-heading');
    heading.append(element('strong', (selected.estimates.length ? 'Fit candidate · v' : 'v') + group.version + ' · ' + format(end(selected)) + ' tracks'),
      element('code', selected.id));
    if (selected.close_reason)
      heading.append(element('span', format(selected.count) + ' tracks in set · ' +
        closeLabels[selected.close_reason] + ' · Windows ' + format(selected.first_window) +
        '–' + format(selected.last_window) + ' (50 µs each)'));
    if (selected.estimates.length && Number.isFinite(selected.chi2_sum))
      heading.append(element('span', 'Σχ² ' + decimal(selected.chi2_sum) +
        ' · Mean χ² ' + decimal(selected.chi2_sum / selected.count)));
    if (selected.quality) {
      const q = selected.quality;
      heading.append(element('span', 'Quality · ' + q.status.replaceAll('_', ' ') +
        ' · Holdout set ' + format(q.holdout + 1) + ' · ' + q.reason, 'fit-quality'));
    }
    if (selected.warning) heading.append(element('span', selected.warning, 'fit-warning'));
    detail.append(heading);
    const params = table(detail, ['Layer', ...Array.from(columns, ([p, unit]) => p + ' (' + unit + ')')]);
    for (const i of layers) {
      const tr = params.insertRow();
      const cell = tr.insertCell();
      cell.textContent = layerLabel(i) + (run.fixed.includes(i) ? ' · Fixed' : '');
      cell.style.color = layerColors[i];
      for (const name of columns.keys()) {
        const e = find(selected, i, name);
        tr.insertCell().textContent = e ? decimal(e.value) + ' ± ' + decimal(e.error) : 'N/A';
      }
    }
    const completeRows = rows.filter(r => completeSet(r, group));
    const lastComplete = completeRows.at(-1)?.sequence;
    const batchEnds = group.max_set_windows ? completeRows.map(end) : undefined;
    for (const [name, unit] of columns) {
      if (!measured.has(name)) continue;
      const lines = active.map((i, index) => {
        const points = [];
        for (const row of rows) {
          const e = find(row, i, name);
          if (!e) continue;
          const spacing = Math.min(12, 260 / Math.max(1, lastComplete) / active.length);
          points.push({v:row.sequence, y:e.value, error:e.error, offset:(index - (active.length-1)/2)*spacing});
        }
        return {color:layerColors[i], label:layerLabel(i), points};
      });
      const card = versionChart((unit === 'mrad' ? 'Rotation ' : 'Translation ') + name + ' (' + unit + ')',
        lines, lastComplete, choose, {batchSize: group.size, batchEnds});
      for (const i of active) {
        const label = element('span', layerLabel(i), 'layer-key');
        label.style.color = layerColors[i];
        card.querySelector('strong').append(label);
      }
      charts.append(card);
    }
    if (!measured.size) charts.append(element('div', 'N/A · No fitted parameters in this version.', 'track-note'));
  }

  let pending = false;
  function showSelectedRun() {
    if (pending && data && !document.hidden && plots.dataset.view === 'alignment') {
      pending = false;
      render();
    }
  }
  if (setMode) {
    document.addEventListener('mosaix-view', showSelectedRun);
    document.addEventListener('mosaix-set-run', ({detail: run}) => {
      const next = run ? JSON.stringify([run.run_id, run.run_number]) : undefined;
      if (next !== runKey) {
        runKey = next;
        pending = true;
        showSelectedRun();
      }
    });
  }
  pollAlignment(setMode && !window.mosaixArchive ? '/fits.json?selection=1' : '/fits.json', panel, 'Fit', next => {
    data = next;
    pending = false;
    render();
  });
}
