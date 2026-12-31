'use strict';

function startGeometry() {
  const panel = $('#geometry');
  const axes = ['X', 'Y', 'Z', 'Rx', 'Ry', 'Rz'];
  const modes = {'Y · Z · Rx': [1,2,3], Translation: [0,1,2], Rotation: [3,4,5]};
  const key = run => JSON.stringify([run.id, run.number]);
  const value = n => Number.isFinite(n) ? Number(n.toFixed(6)).toFixed(6) : 'N/A';
  const version = n => n == null ? 'N/A' : 'v' + n;
  let runs, runKey, inspect, mode = 'Y · Z · Rx', layer = 'all';

  function render() {
    const run = runs.find(r => key(r) === runKey) ?? runs[0];
    if (!run) {
      panel.replaceChildren(element('div', 'Geometry history N/A · No published versions.', 'track-note'));
      return;
    }
    runKey = key(run);
    const rows = run.updates;
    const selected = rows.find(r => r.version === inspect) ?? rows.at(-1);
    const parent = rows.find(r => r.version === selected.parent);
    const rollback = rows.filter(r => r.restore != null).map(r => r.version);
    const controls = element('div', undefined, 'align-controls');
    controls.append(element('h2', 'Geometry history'));
    function select(title, name, options, current, change) {
      const field = element('label', title);
      const input = element('select');
      input.name = name;
      for (const [text, id] of options) input.add(new Option(text, id));
      input.value = current;
      input.onchange = () => { change(input.value); render(); };
      field.append(input);
      controls.append(field);
    }
    select('Run', 'geometry-run', runs.map(r => [r.id + ' · ' + r.number, key(r)]), runKey,
      id => { runKey = id; inspect = undefined; });
    select('Axes', 'geometry-axes', Object.keys(modes).map(m => [m,m]), mode, m => mode = m);
    select('Layers', 'geometry-layer', [['All', 'all'], ...layers.map(i => [layerLabel(i),i])], layer, i => layer = i);
    const visible = layers.filter(i => layer === 'all' || i === Number(layer));
    for (const i of visible) {
      const label = element('span', layerLabel(i), 'layer-key');
      label.style.color = layerColors[i];
      controls.append(label);
    }
    if (rollback.length) controls.append(element('span', 'Rollback · ' + rollback.map(version).join(', '), 'restore-key'));
    const charts = element('div', undefined, 'align-charts');
    function choose(v) { inspect = v; render(); }
    const last = rows.at(-1).version;
    const offset = Math.min(5, 300 / Math.max(1,last) / visible.length);
    for (const kind of ['applied', 'cumulative']) {
      for (const k of modes[mode]) {
        const lines = visible.map((i,j) => {
          const points = [];
          for (const row of rows) {
            const y = row[kind][i]?.[k];
            // Suppress floating point noise well below the displayed precision.
            if (Number.isFinite(y)) points.push({v:row.version, y:Math.abs(y) < 1e-10 ? 0 : y,
              offset:(j-(visible.length-1)/2)*offset});
          }
          return {label:layerLabel(i), color:layerColors[i], points};
        });
        const title = (kind === 'applied' ? 'Applied' : 'Cumulative from v0') + ' · ' +
          axes[k] + (k < 3 ? ' (µm)' : ' (mrad)');
        const card = versionChart(title, lines, last, choose, {rollback, display:value});
        card.dataset.metric = kind + '-' + axes[k];
        charts.append(card);
      }
    }

    const oldLog = panel.querySelector('.geometry-log');
    const scroll = oldLog?.scrollTop ?? 0;
    const log = element('div', undefined, 'align-detail geometry-log');
    const detail = element('div', undefined, 'align-detail geometry-detail');
    const list = element('table');
    const head = list.insertRow();
    for (const h of ['Geometry', 'Applied (UTC)', 'First sequence', 'Update', 'Batch ID'])
      head.append(element('th',h));
    for (const row of [...rows].reverse()) {
      const tr = list.insertRow();
      tr.dataset.version = row.version;
      tr.setAttribute('aria-selected', row === selected);
      tr.onclick = () => choose(row.version);
      const action = row.version === 0 ? 'Baseline' : row.restore != null ? 'Rollback to ' + version(row.restore)
        : row.batch_id ? 'MillePede' : 'Other';
      const label = row.version === 0 ? 'v0' : version(row.parent) + ' → ' + version(row.version);
      tr.insertCell().append(element('button', label));
      tr.insertCell().textContent = row.time_utc ?? 'N/A';
      tr.insertCell().textContent = row.sequence == null ? 'N/A' : format(row.sequence);
      const source = element('span', action, row.restore == null ? '' : 'restore-key');
      source.title = row.source ?? action;
      tr.insertCell().append(source);
      const id = element('code', row.batch_id?.slice(0,10) ?? 'N/A');
      id.title = row.batch_id ?? '';
      tr.insertCell().append(id);
    }
    log.append(list);
    const caption = element('div', undefined, 'align-heading');
    caption.append(element('strong', version(selected.version) + ' · Layer centres'));
    if (selected.restore != null) caption.append(element('span',
      version(selected.parent) + ' → restore ' + version(selected.restore) + ' as ' + version(selected.version), 'restore-key'));
    if (selected.restore != null) {
      const check = selected.restore_match == null ? 'Restore check N/A'
        : selected.restore_match ? (layers.length * 12) + ' tiles matched' : 'Restore mismatch';
      caption.append(element('span', check, selected.restore_match === false ? 'restore-key' : 'track-note'));
    }
    if (selected.batch_id) caption.append(element('code', selected.batch_id));
    detail.append(caption);
    const table = element('table');
    const groups = table.insertRow(), units = table.insertRow();
    const label = element('th', 'Layer');
    label.rowSpan = 2;
    groups.append(label);
    for (const name of ['Before · ' + version(selected.parent), 'Applied', 'After · ' + version(selected.version)]) {
      const cell = element('th', name);
      cell.colSpan = 3;
      groups.append(cell);
      for (const k of modes[mode]) units.append(element('th', axes[k] + (k < 3 ? ' µm' : ' mrad')));
    }
    for (const i of visible) {
      const tr = table.insertRow();
      const cell = tr.insertCell();
      cell.textContent = layerLabel(i);
      cell.style.color = layerColors[i];
      for (const group of [parent?.cumulative, selected.applied, selected.cumulative])
        for (const k of modes[mode]) tr.insertCell().textContent = value(group?.[i]?.[k]);
    }
    detail.append(table);
    const bottom = element('div', undefined, 'geometry-bottom');
    bottom.append(log, detail);
    panel.replaceChildren(controls, charts, bottom);
    if (inspect != null) log.scrollTop = scroll;
  }

  pollAlignment('/geometry.json', panel, 'Geometry', data => {
    panel.hidden = !data.enabled;
    runs = data.runs;
    render();
  });
}
