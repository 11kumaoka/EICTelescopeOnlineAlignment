'use strict';

// The journal can advance ahead of the ROOT snapshot. Never mix geometry versions.
function startTrackingDiagnostics() {
  const panel = $('#tracking-diagnostics');
  const card = element('article');
  card.innerHTML = `
    <div class="card-head">
      <strong>Tracking diagnostics${setMode ? ' · Acquisition' : ''}</strong>
      <label>Geometry<select id="tracking-version"></select></label>
      <div class="count"></div>
    </div>
    <div class="tracking-totals"></div>
    <details class="tracking-reasons"><summary>No-track events and alignment decisions</summary><div></div></details>
    <div class="tracking-content">
      <div class="tracking-layers">
        <table><thead><tr><th>Layer</th><th>Used</th><th>Outliers</th><th>Rate</th></tr></thead><tbody></tbody></table>
        <div class="track-note">Outliers / (used + outliers) · Resolved track associations only. Holes and unvisited layers are excluded.</div>
      </div>
      <div class="tracking-distributions">
        <div class="tracking-controls">
          <label>Layer<select id="tracking-layer"><option value="">All layers</option></select></label>
          <label>Points<select id="tracking-points">
            <option value="outlier">Outliers</option><option value="used">Used in fit</option>
          </select></label>
          ${setMode ? '' : `<label>Residual<select id="tracking-residual">
            <option value="radius">√(ΔY² + ΔZ²)</option><option value="dy">ΔY</option><option value="dz">ΔZ</option>
          </select></label>`}
        </div>
        <div class="tracking-charts"></div>
      </div>
    </div>
    <div class="track-note tracking-foot"></div>`;
  const find = key=>card.querySelector(key);
  const version = find('#tracking-version'), layer = find('#tracking-layer');
  const kind = find('#tracking-points'), residual = find('#tracking-residual');
  const group = find('tbody'), charts = find('.tracking-charts');
  let data;
  const sum = a=>a.reduce((s,n)=>s+n,0);
  const percent = (a,b)=>b ? (100*a/b).toFixed(1)+'%' : '—';
  const layerCount = typeof sensorBounds === 'undefined' ? 6 : sensorBounds.length;
  for (let i=0;i<layerCount;i++) layer.add(new Option(layerLabel(i),String(i)));

  function distribution(layers, metric, title) {
    const edges = data.edges[metric], counts = Array(edges.length+1).fill(0);
    for (const row of layers) row[kind.value][metric].forEach((n,i)=>counts[i]+=n);
    const total = sum(counts), max = Math.max(...counts);
    const chart = element('div',undefined,'tracking-chart');
    chart.append(element('b',title+' · '+format(total)+' points'));
    if (!total) {
      chart.append(element('span','No recorded values','track-note'));
      return chart;
    }
    counts.forEach((n,i)=>{
      const name = !i ? '< '+edges[0] : i===edges.length ? '≥ '+edges.at(-1) :
        edges[i-1]+' … '+edges[i];
      const row = element('div',undefined,'tracking-bin'), bar = element('span');
      bar.style.width = (100*n/max)+'%';
      row.title = name+' · '+format(n)+' ('+percent(n,total)+')';
      row.append(element('span',name),bar,element('b',format(n)));
      chart.append(row);
    });
    return chart;
  }
  function draw() {
    const current = data.versions[version.value];
    const selected = layer.value === '' ? current.layers : [current.layers[Number(layer.value)]];
    charts.dataset.points = kind.value;
    charts.replaceChildren(distribution(selected,'chi2','Cluster χ²'));
    if (!setMode) {
      const title = {radius:'Distance',dy:'ΔY',dz:'ΔZ'}[residual.value];
      charts.append(distribution(selected,residual.value,title+' [µm]'));
    }
    group.replaceChildren();
    current.layers.forEach(({used,outlier},i)=>{
      const tr = element('tr');
      const select = element('button',layerLabel(i));
      select.setAttribute('aria-pressed',String(i)===layer.value);
      select.onclick = ()=>{ layer.value = String(i)===layer.value ? '' : String(i); draw(); };
      const first = element('td');
      first.append(select);
      tr.append(first, element('td',format(used.n)), element('td',format(outlier.n)),
        element('td',current.missingIds ? '—' : percent(outlier.n,outlier.n+used.n)));
      group.append(tr);
    });
    find('.count').textContent = 'Joined journals · '+format(current.events)+' events · '+format(current.tracks)+' tracks'+
      (data.pending ? ' · '+format(data.pending)+' waiting for matches' : '')+(data.unread?' · Catching up':'');
    find('.tracking-totals').replaceChildren(...[
      ['No resolved track',sum(Object.values(current.noTrack))],
      ['Tracks with outliers',current.withOutliers],
      ['Alignment accepted',current.decisions.accepted || 0],
      ['Accepted with outliers',current.acceptedWithOutliers]
    ].map(([label,value])=>element('span',label+' · '+format(value))));
    const reasons = find('.tracking-reasons div');
    reasons.replaceChildren();
    for (const [title,items] of [['No track · events',current.noTrack],
      ['Failed events · CKF attempts',current.attempts],['Alignment · tracks',current.decisions]]) {
      if (!Object.keys(items).length) continue;
      const row = element('div'); row.append(element('b',title));
      for (const [code,n] of Object.entries(items)) row.append(element('span',eventReason(code)+' · '+format(n)));
      reasons.append(row);
    }
    find('.tracking-foot').textContent = (current.missingIds ?
      format(current.missingIds)+' outlier IDs missing. Rates unavailable. ' : '')+
      (setMode ? '' : 'ΔY / ΔZ = measured cluster minus displayed line. ')+
      'The CKF χ² uses the prediction before updating. Bins include the lower bound only. Journal counts can lead the ROOT snapshot.';
  }
  function update(result) {
    const versions = Object.keys(result?.versions || {}).sort((a,b)=>Number(a)-Number(b));
    if (!versions.length) {
      panel.replaceChildren();
      return;
    }
    data = result;
    const previous = version.value;
    version.replaceChildren(new Option('Latest · v'+versions.at(-1),versions.at(-1)),
      ...versions.map(v=>new Option('v'+v,v)));
    if (versions.includes(previous) && card.dataset.pinned==='yes') version.selectedIndex=versions.indexOf(previous)+1;
    else version.selectedIndex=0;
    draw();
    if (!card.isConnected) panel.replaceChildren(card);
  }
  version.onchange = ()=>{card.dataset.pinned = version.selectedIndex ? 'yes' : 'no'; draw();};
  layer.onchange = kind.onchange = draw;
  if (!setMode) residual.onchange = draw;
  pollAlignment(window.mosaixArchive ? '/tracking.json' : '/tracking.json?incremental=1',panel,'Tracking diagnostics',update,'tracks',true);
}
