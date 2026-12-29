'use strict';

// Shared by the live Alignment tab, the dashboard archive and the small stand-alone report.
function setAlignmentView(panel, standalone) {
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
    const n = Math.min(3, Math.floor(Math.log2(Math.max(1, v)) / 10));
    return decimal(v / 1024 ** n) + [' B', ' KiB', ' MiB', ' GiB'][n];
  };
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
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
    return table('Fit corrections', ['Layer', ...headers], step.delta.map((row, layer) => ({
      cells: ['L' + layer, ...row.map((v, axis) => !free.includes(axes[axis]) || v == null ? missing :
        scaled(v) + ' / ' + scaled(step.errors?.[layer]?.[axis]))]
    })));
  }

  // Follow the latest set until the operator selects one. Keep that selection across polls.
  let selectedRun, pinned, iterationIndex, layer = 0;
  return feed => {
    if (!feed.enabled || !feed.runs.length) {
      panel.hidden = true;
      panel.replaceChildren();
      return;
    }
    const selectSet = id => { pinned = id; iterationIndex = undefined; display(); };
    function display() {
      const run = feed.runs.find(r => r.run_id === selectedRun) ?? feed.runs[0];
      if (run.run_id !== selectedRun) {
        selectedRun = run.run_id;
        pinned = iterationIndex = undefined;
      }
      const sets = run.sets.slice().reverse();
      const stable = sets.filter(s => s.status === 'STABLE');
      const active = sets.find(s => s.set_id === pinned) ?? sets[0];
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
      if (sets.length) summary.append(button('Follow latest', () => selectSet(undefined), pinned == null));
      const parts = [title, summary];
      if (run.reason) parts.push(node('p', run.reason, 'set-reason'));
      if (active) {
        const id = active.set_id;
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
        lists.append(setTable('Track sets', ['Set', 'TF range', 'Tracks', 'Steps', 'Status'], sets, s => [
          count(s.first_tf) + ' – ' + count(s.last_tf), count(s.tracks), count(s.history.length), badge(s.status)
        ]));
        const selected = node('div', null, 'set-detail');
        const info = node('div', null, 'set-line');
        info.append(node('strong', 'Set #' + id), badge(active.status));
        if (active.selected != null) info.append(node('span', 'Initial selection ' + count(active.selected)));
        if (active.close_reason) info.append(node('span', boundaries[active.close_reason] ?? active.close_reason));
        if (active.reason) info.append(node('span', active.reason, 'set-reason'));
        selected.append(info, node('code', 'Initial · ' + (active.initial_id || missing)),
          node('code', 'Calibration · ' + (active.calibration_id || missing)));
        if (step) {
          selected.append(table('Iterations', ['Iteration', 'Free axes', 'CKF cut', 'Accepted / resolved',
            'Mean χ²/NDF', 'RMS (µm)', 'Fit'], history.map((s, i) => ({
            selected:s === step,
            cells:[button('#' + (s.iteration ?? missing), () => { pinned = id; iterationIndex = i; display(); }, s === step),
              stages[s.stage], decimal(s.cut), count(s.tracks) + ' / ' + count(s.resolved),
              decimal(s.chi2_ndf), decimal(s.residual_um), badge(s.status)]
          }))));
          selected.append(node('small', 'ACTS · Accepted tracks only · RMS of smoothed residuals in both local coordinates.'));
          if (step.quality) {
            const q = step.quality;
            selected.append(node('small', 'Mille χ²/NDF ' + decimal(q.chi2_ndf) +
              (q.parent_tfs == null ? '' : ' · Accepted parent TFs ' + count(q.parent_tfs)) +
              ' · Six-layer TFs ' + count(q.common_tfs) + ' · Rank ' + count(q.rank) +
              ' · Validation gain ' + decimal(q.cv_gain) + ' ± ' + decimal(q.cv_gain_se)));
            selected.append(node('small', 'Pede status ' + (q.pede_status ?? 'unavailable') +
              (q.warning ? ' · ' + q.warning : '') +
              (q.sigma_scale > 1 ? ' · Trial only · Error scale ×' + decimal(q.sigma_scale) : '')));
          }
          const rejected = Object.entries(step.decisions ?? {}).filter(([, n]) => n > 0)
            .map(([name, n]) => reasons[name] + ' ' + count(n));
          if (rejected.length) selected.append(node('small', 'Excluded · ' + rejected.join(' · ')));
          if (step.reason && step.reason !== active.reason)
            selected.append(node('p', 'Iteration #' + step.iteration + ' · ' + step.reason, 'set-reason'));
        } else selected.append(node('p', 'No iterations recorded.'));
        lists.append(selected);
        parts.push(lists);
        const details = node('div', null, 'set-pair');
        if (step?.delta) {
          const fit = node('div', null, 'set-detail');
          fit.append(node('strong', 'Iteration #' + step.iteration + ' · Geometry step / fit uncertainty'),
            corrections(step));
          details.append(fit);
        }
        if (active.status === 'STABLE' && active.positions) {
          const geometry = node('div', null, 'set-detail');
          geometry.append(node('strong', 'Set #' + id + ' · Stable positions and rotation corrections'),
            table('Stable geometry', ['Layer', ...poseHeaders], active.positions.map((row, i) =>
              ({cells:['L' + i, ...pose(row)]}))));
          details.append(geometry);
        }
        if (details.childElementCount) parts.push(details);
        if (stable.length) {
          const historyTitle = node('div', null, 'set-line');
          historyTitle.append(node('strong', 'Stable geometry history'),
            choice('Layer', ['L0','L1','L2','L3','L4','L5'], layer, i => { layer = i; display(); }));
          parts.push(historyTitle, setTable('Stable geometry history', ['Set', ...poseHeaders, 'Calibration ID'],
            stable, s => [...pose(s.positions?.[layer] ?? Array(6).fill(null)), node('code', s.calibration_id || missing)]));
        }
      } else parts.push(node('p', run.state === 'RUNNING' ? 'Waiting for the first track set.' : 'No track sets recorded.'));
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
