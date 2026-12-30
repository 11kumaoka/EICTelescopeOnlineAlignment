'use strict';

// Iterations belong to sets, not to the acquisition clock. Count each stable
// reconstruction once, even when multiple sets inherit the same geometry.
function trackSetStatistics(sets) {
  let updates = 0, stable = 0, resolved = 0, accepted = 0;
  return sets.map(({set_id, status, history}) => {
    // The last update may be a proposal that never reached re-tracking.
    updates += history.filter((step, i) => step.status === 'update' && i + 1 < history.length).length;
    const last = history.at(-1);
    if (status === 'STABLE' && last?.status === 'stable') {
      stable++;
      // Older summaries may lack a count. A partial sum would be misleading.
      resolved = resolved != null && last.resolved != null ? resolved + last.resolved : null;
      accepted = accepted != null && last.tracks != null ? accepted + last.tracks : null;
    }
    return {set_id, updates, stable, resolved:stable ? resolved : null, accepted:stable ? accepted : null};
  });
}

function startStatistics() {
  const panel = $('#statistics');
  const select = element('select');
  const controls = element('div', undefined, 'align-controls');
  const label = element('label', 'Run');
  label.append(select);
  const status = element('strong');
  controls.append(label, status, element('span', 'Per-layer hit windows count occupied intervals.', 'track-note'));
  const content = element('div', undefined, 'align-charts');
  const summary = element('dl');
  let runs, setRuns = [], pending = false;
  const history = new WeakMap();
  const hidden = new Set();
  const value = n => Number.isFinite(n) ? format(n) : 'N/A';

  function render() {
    pending = false;
    const rows = runs[select.selectedIndex].samples;
    const last = rows.at(-1);
    status.textContent = (last.final ? 'Final' : 'Latest sample') + ' · ' + last.elapsed.toFixed(2) + ' s';
    const rates = rows.map((r, i) => {
      const prev = rows[i-1] ?? {received:0, processed:0, elapsed:0};
      const dt = r.elapsed - prev.elapsed;
      return ['received','processed'].map(key => dt > 0 ? (r[key] - prev[key]) / dt : null);
    });
    summary.replaceChildren();
    function metric(title, text) {
      const field = element('div');
      field.append(element('dt', title), element('dd', text));
      summary.append(field);
    }
    metric('Received TF', value(last.received));
    metric('Processed TF', value(last.processed));
    metric(setMode ? 'Acquisition accepted' : 'Alignment accepted', last.tracks && last.alignment != null ?
      (100 * last.alignment / last.tracks).toFixed(2) + '%' : 'N/A');
    metric('Remaining tracks', value(last.remaining));
    metric(setMode ? 'Acquisition geometry' : 'Geometry', 'v' + last.version);

    content.replaceChildren();
    function chart(title, series, note, points = rows) {
      const bySet = points !== rows;
      const card = element('div', undefined, 'version-chart');
      const legend = element('div', undefined, 'align-heading');
      const svg = (tag, attrs, text) => {
        const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
        for (const [key, val] of Object.entries(attrs)) node.setAttribute(key,val);
        if (text !== undefined) node.textContent = text;
        return node;
      };
      const graph = svg('svg', {viewBox:'0 0 450 184', role:'img', 'aria-label':title});
      const lines = series.map(([name, read], i) => {
        const values = points.map(read);
        const id = title + '/' + name;
        const key = element('button', name + ' ' + value(values.at(-1)), 'layer-key');
        key.title = 'Toggle ' + name;
        key.setAttribute('aria-pressed', !hidden.has(id));
        key.onclick = () => {
          if (hidden.has(id)) hidden.delete(id);
          else hidden.add(id);
          render();
        };
        key.style.color = layerColors[i];
        legend.append(key);
        return hidden.has(id) ? [] : values;
      });
      card.append(element('strong', title), legend, graph);
      if (note) card.append(element('div', note, 'align-heading track-note'));
      content.append(card);
      const numbers = lines.flat().filter(Number.isFinite);
      if (!numbers.length) {
        const empty = bySet && !points.length ? 'Waiting for track sets…' :
          lines.every(l=>!l.length) ? 'Select a series' : bySet ? 'No STABLE tracks available' : 'N/A';
        graph.append(svg('text',{x:225,y:80},empty));
        return;
      }
      const max = numbers.reduce((maximum, value) => Math.max(maximum, value), 1);
      const start = bySet ? points[0].set_id : 0;
      const end = bySet ? points.at(-1).set_id : last.elapsed;
      const x = t => end > start ? 56 + 368 * (t - start) / (end - start) : 240;
      const y = n => 139 - 125 * n / max;
      const ticks = Math.min(4, Math.ceil(max));
      for (let i = 0; i <= ticks; i++) {
        const v = max * i / ticks;
        graph.append(svg('path',{d:'M56 '+y(v)+'H424',stroke:'#e1e9ef'}),
          svg('text',{x:49,y:y(v)+4,'text-anchor':'end'},Number(v.toPrecision(3))));
      }
      const divisions = bySet ? Math.min(7, points.length - 1) : ticks;
      for (let i = 0; i <= divisions; i++) {
        const t = bySet ? points[Math.round((points.length - 1) * i / (divisions || 1))].set_id : end * i / ticks;
        graph.append(svg('text',{x:x(t),y:155},bySet ? t : Number(t.toPrecision(3))));
      }
      graph.append(svg('text',{x:240,y:177},bySet ? 'Track set' : 'Elapsed time (s)'));
      lines.forEach((values,i) => {
        let path = '', move = true;
        values.forEach((n,j) => {
          if (!Number.isFinite(n)) { move = true; return; }
          const at = x(bySet ? points[j].set_id : points[j].elapsed);
          path += !move && (bySet || title === 'Geometry changes') ? 'H' + at + 'V' + y(n) :
            (move ? 'M' : 'L') + at + ' ' + y(n);
          move = false;
        });
        if (!path) return;
        graph.append(svg('path',{d:path,fill:'none',stroke:layerColors[i],'stroke-width':2,
          'stroke-dasharray':i % 2 ? '5 3' : 'none'}));
        if (!move) graph.append(svg('circle',{cx:x(end),cy:y(values.at(-1)),r:3,fill:layerColors[i]}));
      });
    }
    chart('Timeframes', [['Received',r=>r.received],['Processed',r=>r.processed]]);
    chart('Received and processed TFs per second', ['Received','Processed'].map((name,k) =>
      [name, (_,i)=>rates[i][k] == null ? null : Number(rates[i][k].toFixed(1))]));
    chart('Per-layer hit windows', layers.map(i=>[layerLabel(i),r=>r.layers[i]]));
    chart('Physics event candidates & tracks', [['Candidates',r=>r.candidates],
      ['Reconstructed',r=>r.tracks],['Alignment',r=>r.alignment]], setMode ?
      'Acquisition totals · Candidates are time-grouped events before tracking. The other counts are resolved and accepted tracks.' : '');
    if (!setMode) {
      chart('Geometry changes', [['Alignment updates',r=>r.updates],['Rollbacks',r=>r.rollbacks]]);
      return;
    }
    const run = setRuns.find(r => r.run_id === last.run_id && r.run_number === last.run_number);
    if (run && !history.has(run)) history.set(run, trackSetStatistics(run.sets));
    const totals = history.get(run) ?? [];
    chart('Geometry changes', [['Re-tracked updates',r=>r.updates],['STABLE sets',r=>r.stable]],
      'Cumulative within-set corrections followed by tracking · Acquisition updates ' + value(last.updates) +
      ' · Rollbacks ' + value(last.rollbacks), totals);
    chart('Final tracks · STABLE sets', [['Resolved',r=>r.resolved],['Alignment accepted',r=>r.accepted]],
      'Cumulative final reconstruction · Each STABLE set contributes once.', totals);
  }
  function showSetStatistics() {
    if (pending && runs?.length && !document.hidden && plots.dataset.view === 'statistics') render();
  }
  if (setMode) {
    document.addEventListener('mosaix-view', showSetStatistics);
    document.addEventListener('mosaix-set-feed', ({detail}) => {
      setRuns = detail.enabled ? detail.runs : [];
      pending = true;
      showSetStatistics();
    });
  }
  select.onchange = render;
  pollAlignment('/statistics.json', panel, 'Statistics', data => {
    runs = data;
    if (!runs.length) {
      panel.replaceChildren(element('div','Waiting for run statistics…','track-note'));
      return;
    }
    const previous = select.value;
    select.replaceChildren();
    for (const {session,samples} of runs) {
      const {run_id,run_number} = samples[0];
      select.add(new Option([run_id,run_number,session.slice(11,19)].filter(String).join(' · '),
        JSON.stringify([session,run_id,run_number])));
    }
    if ([...select.options].some(o=>o.value===previous)) select.value = previous;
    panel.replaceChildren(controls, summary, content);
    render();
  }, 'statistics');
}
