'use strict';

function startStatistics() {
  const panel = $('#statistics');
  const select = element('select');
  const controls = element('div', undefined, 'align-controls');
  const label = element('label', 'Run');
  label.append(select);
  const status = element('strong');
  controls.append(label, status, element('span', 'RawHit windows count occupied intervals, not particles.', 'track-note'));
  const content = element('div', undefined, 'align-charts');
  const summary = element('dl');
  let runs;
  const hidden = new Set();
  const value = n => Number.isFinite(n) ? format(n) : 'N/A';

  function render() {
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
    metric('Beam-hit windows', value(last.beam));
    metric('Coincident windows', value(last.coincident));
    metric('Alignment accepted', last.tracks && last.alignment != null ?
      (100 * last.alignment / last.tracks).toFixed(2) + '%' : 'N/A');
    metric('Remaining tracks', value(last.remaining));
    metric('Geometry', 'v' + last.version);

    content.replaceChildren();
    function chart(title, series) {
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
        const values = rows.map(read);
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
      content.append(card);
      const numbers = lines.flat().filter(Number.isFinite);
      if (!numbers.length) {
        graph.append(svg('text',{x:225,y:80},lines.every(l=>!l.length) ? 'Select a series' : 'N/A'));
        return;
      }
      const max = Math.max(1, ...numbers);
      const x = t => 56 + 368 * t / last.elapsed;
      const y = n => 139 - 125 * n / max;
      const ticks = Math.min(4, Math.ceil(max));
      for (let i = 0; i <= ticks; i++) {
        const v = max * i / ticks, t = last.elapsed * i / ticks;
        graph.append(svg('path',{d:'M56 '+y(v)+'H424',stroke:'#e1e9ef'}),
          svg('text',{x:49,y:y(v)+4,'text-anchor':'end'},Number(v.toPrecision(3))),
          svg('text',{x:x(t),y:155},Number(t.toPrecision(3))));
      }
      graph.append(svg('text',{x:240,y:177},'Elapsed time (s)'));
      lines.forEach((values,i) => {
        let path = '', move = true;
        values.forEach((n,j) => {
          if (!Number.isFinite(n)) { move = true; return; }
          const at = x(rows[j].elapsed);
          path += !move && title === 'Geometry changes' ? 'H' + at + 'V' + y(n) :
            (move ? 'M' : 'L') + at + ' ' + y(n);
          move = false;
        });
        if (!path) return;
        graph.append(svg('path',{d:path,fill:'none',stroke:layerColors[i],'stroke-width':2,
          'stroke-dasharray':i % 2 ? '5 3' : 'none'}));
        if (!move) graph.append(svg('circle',{cx:424,cy:y(values.at(-1)),r:3,fill:layerColors[i]}));
      });
    }
    chart('Timeframes', [['Received',r=>r.received],['Processed',r=>r.processed]]);
    chart('Throughput · TF/s', ['Received','Processed'].map((name,k) =>
      [name, (_,i)=>rates[i][k] == null ? null : Number(rates[i][k].toFixed(1))]));
    chart('RawHit windows', [['Beam-hit',r=>r.beam],['Coincident',r=>r.coincident]]);
    chart('Per-layer hit windows', layers.map(i=>[layerLabel(i),r=>r.layers[i]]));
    chart('Physics event candidates & tracks', [['Candidates',r=>r.candidates],
      ['Reconstructed',r=>r.tracks],['Alignment',r=>r.alignment]]);
    chart('Geometry changes', [['Alignment updates',r=>r.updates],['Rollbacks',r=>r.rollbacks]]);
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
