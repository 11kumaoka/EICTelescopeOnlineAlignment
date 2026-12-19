'use strict';

const fitLabels = {
  collecting: 'Collecting', pending: 'Pending', fitting: 'Fitting', fitted: 'Fitted',
  fitted_with_warnings: 'Fitted with warnings', failed: 'Failed', incomplete: 'Incomplete'
};

function startFits() {
  const panel = $('#fits');
  let last, data, timer, updating = false;
  let runKey, version, batch;
  const key = run => JSON.stringify([run.id, run.number]);

  function render() {
    panel.hidden = !data.enabled;
    if (!data.enabled) return;
    const run = data.runs.find(r => key(r) === runKey) ?? data.runs[0];
    if (!run) {
      panel.replaceChildren(element('div', 'Waiting for alignment batches…', 'track-note'));
      return;
    }
    runKey = key(run);
    const group = run.versions.find(g => g.version === version) ?? run.versions.at(-1);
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
    controls.append(element('span', 'Independent fits · ' + format(group.size) + ' tracks each · ±1σ statistical error', 'track-note'));
    const charts = element('div', undefined, 'fit-charts');
    const oldList = panel.querySelector('.fit-list');
    const scroll = oldList?.scrollTop ?? 0;
    const follow = !oldList || scroll + oldList.clientHeight >= oldList.scrollHeight - 1;
    const list = element('div', undefined, 'align-detail fit-list');
    const detail = element('div', undefined, 'align-detail fit-detail');
    const bottom = element('div', undefined, 'fit-bottom');
    bottom.append(list, detail);
    panel.replaceChildren(controls, charts, bottom, element('h2', 'Snapshot statistics'));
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
    const end = row => row.sequence * group.size + row.count;
    const listTable = table(list, ['Batch ID', 'Tracks', 'End', 'Fit status', 'Correction']);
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
    heading.append(element('strong', 'v' + group.version + ' · ' + format(end(selected)) + ' tracks'),
      element('code', selected.id));
    detail.append(heading);
    const params = table(detail, ['Layer', ...Array.from(columns, ([p, unit]) => p + ' (' + unit + ')')]);
    for (const i of layers) {
      const tr = params.insertRow();
      const cell = tr.insertCell();
      cell.textContent = 'L' + i + (run.fixed.includes(i) ? ' · Fixed' : '');
      cell.style.color = layerColors[i];
      for (const name of columns.keys()) {
        const e = find(selected, i, name);
        tr.insertCell().textContent = e ? decimal(e.value) + ' ± ' + decimal(e.error) : 'N/A';
      }
    }
    const lastComplete = rows.filter(r => r.count === group.size).at(-1)?.sequence;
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
        return {color:layerColors[i], label:'L'+i, points};
      });
      const card = versionChart((unit === 'mrad' ? 'Rotation ' : 'Translation ') + name + ' (' + unit + ')',
        lines, lastComplete, choose, false, group.size);
      for (const i of active) {
        const label = element('span', 'L' + i, 'layer-key');
        label.style.color = layerColors[i];
        card.querySelector('strong').append(label);
      }
      charts.append(card);
    }
    if (!measured.size) charts.append(element('div', 'N/A · No fitted parameters in this version.', 'track-note'));
  }

  // A worker can publish after EOS, or while JSROOT is drawing a slow snapshot.
  async function poll(event) {
    clearTimeout(timer);
    if ((paused && event?.currentTarget !== $('#refresh')) || plots.dataset.view !== 'alignment' || updating) return;
    updating = true;
    try {
      const response = await fetch('/fits.json', {cache:'no-store'});
      if (!response.ok) throw Error();
      const raw = await response.text();
      if (raw !== last) {
        data = JSON.parse(raw);
        render();
        last = raw;
      }
    } catch {
      last = undefined;
      panel.hidden = false;
      panel.replaceChildren(element('div', 'Fit data unavailable or inconsistent · Retrying…', 'track-note'));
    } finally {
      updating = false;
      if (!paused && plots.dataset.view === 'alignment')
        timer = setTimeout(poll, Number($('#interval').value) * 1000);
    }
  }
  for (const button of document.querySelectorAll('[data-tab], #toggle, #refresh'))
    button.addEventListener('click', poll);
  $('#interval').addEventListener('change', poll);
}
