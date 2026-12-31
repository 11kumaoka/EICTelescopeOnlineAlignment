'use strict';

// Project the fitted direction and the measured cluster centroids independently.
const eventColor = i => ['#df520e','#008575','#8737ad','#ad2758'][i%4];
function drawEvent(svg, planes, event, axis = 2) {
  svg.replaceChildren();
  const vertical = axis === 2 ? 'Z' : 'Y';
  const bounds = plane => axis === 2 ? plane.spans : plane.ySpans;
  svg.setAttribute('aria-label', 'Event display in global X and '+vertical);
  function shape(tag, attrs, text, parent = svg) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (text !== undefined) node.textContent = text;
    parent.append(node);
    return node;
  }
  const line = (x1,y1,x2,y2,stroke,width=1) =>
    shape('line', {x1,y1,x2,y2,stroke,'stroke-width':width});
  const label = (x,y,text,cls='') => shape('text', {x,y,class:cls}, text);
  const xs = planes.map(p => p.x);
  const pad = (Math.max(...xs) - Math.min(...xs)) * .05;
  const left = Math.min(...xs) - pad, right = Math.max(...xs) + pad;
  const height = Math.ceil(Math.max(...planes.flatMap(p => bounds(p).flat().map(Math.abs))));
  const X = x => 90 + (x - left) * 1188 / (right - left);
  const V = v => 286 - v * 220 / height;
  for (let i = -5; i <= 5; ++i) {
    const z = i * height / 5;
    line(90,V(z),1278,V(z),i ? '#e2eaf0' : '#92a9bc');
    label(62,V(z)+5,+z.toFixed(2));
  }
  for (let i = 0; i <= 11; ++i) {
    const x = left + i * (right - left) / 11;
    line(X(x),66,X(x),506,'#e9eff3');
    label(X(x),528,+x.toFixed(1));
  }
  label(684,558,'Beam axis · Global X [mm]','strong');
  shape('text', {transform:'translate(22 286) rotate(-90)',class:'strong'}, 'Vertical · Global '+vertical+' [mm]');
  planes.forEach((plane, layer) => {
    const x = plane.x;
    label(X(x),28,layerLabel(layer),'strong');
    label(X(x),49,x.toFixed(2)+' mm');
    for (const [lo,hi] of bounds(plane)) line(X(x),V(lo),X(x),V(hi),'#b7cedf',9);
  });
  const defs = shape('defs', {});
  const clip = shape('clipPath', {id:'event-frame-'+axis}, undefined, defs);
  shape('rect', {x:90,y:66,width:1188,height:440}, undefined, clip);
  const points = shape('g', {'clip-path':'url(#event-frame-'+axis+')'});
  function describe(node, title, pos) {
    shape('title', {}, title+' · X, Y, Z [mm]  '+pos.map(v=>v.toFixed(4)).join(', '), node);
  }
  function dot(pos, r, stroke, fill, title) {
    const circle = shape('circle', {cx:X(pos[0]),cy:V(pos[axis]),r,stroke,fill}, undefined, points);
    describe(circle, title, pos);
  }
  function marker(c, excluded, title) {
    const x = X(c.position[0]), y = V(c.position[axis]), r = excluded ? 8 : 6;
    const node = shape('rect', {x:x-r,y:y-r,width:2*r,height:2*r,fill:'none',
      stroke:excluded?'#ac1663':'#47596f','stroke-width':excluded?2.4:1.5,
      transform:'rotate('+(excluded?45:0)+' '+x+' '+y+')'}, undefined, points);
    describe(node, title+' · L'+c.layer+' · Cluster '+c.index, c.position);
  }
  event.tracks.forEach(({position,momentum}, i) => {
    const x=position[0], v=position[axis], px=momentum[0], pv=momentum[axis];
    const scale = Math.max(Math.abs(px), Math.abs(pv));
    if (!scale) return;
    const dx = px / scale * (right-left+2*height), dv = pv / scale * (right-left+2*height);
    shape('line', {x1:X(x-dx),y1:V(v-dv),x2:X(x+dx),y2:V(v+dv),
                   stroke:eventColor(i),'stroke-width':2.4}, undefined, points);
  });
  event.raw.forEach((p,i) => dot(p,4.2,'white','#006bff','Raw hit '+i));
  for (const c of event.otherClusters || []) marker(c, false, 'Other cluster');
  event.tracks.forEach((track,i) => {
    for (const c of track.outlierClusters || []) marker(c, true, 'Track '+(i+1)+' · Outlier');
    for (const c of track.clusters)
      dot(c.position,9,eventColor(i),'none','Track '+(i+1)+' · Cluster '+c.index);
  });
}

const eventReasons = {
  accepted:'Accepted', outlier:'Excluded · Outlier', missingEndpoint:'Excluded · Missing endpoint',
  measurementCount:'Excluded · Measurement count', duplicateLayer:'Excluded · Duplicate layer',
  invalidState:'Excluded · Invalid state', nonFiniteDerivative:'Excluded · Non-finite derivative',
  ambiguity:'No track survived ambiguity resolution', noSeed:'No seed formed',
  ckf:'Seeds found, no CKF output', seedOrCkf:'No CKF output · Seed information unavailable',
  unknown:'No resolved track · Stage unavailable', unavailable:'Not recorded',
  finderError:'Track finding failed', noCandidate:'No candidate', noMeasurement:'No usable measurement',
  tooFewMeasurements:'Too few measurements', smoothingFailed:'Smoothing failed',
  extrapolationFailed:'Extrapolation failed', duplicate:'Duplicate',
  missingSeedHit:'Not all seed hits were used'
};

function eventReason(key) {
  return Object.hasOwn(eventReasons, key) ? eventReasons[key] : (key || 'Not recorded');
}

function clusterRows(track) {
  const entries = (clusters, values, outlier) => (clusters || []).map((c,i)=>
    ({...c, chi2:values?.[i], outlier}));
  return [...entries(track.clusters,track.measurementChi2,false),
          ...entries(track.outlierClusters,track.outlierChi2,true)].sort((a,b)=>a.layer-b.layer);
}

function residualPlot(svg, tracks, axis, limit) {
  svg.replaceChildren();
  const shape = (tag, attrs, text, parent=svg) => {
    const n = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k,v] of Object.entries(attrs)) n.setAttribute(k,v);
    if (text !== undefined) n.textContent = text;
    parent.append(n);
    return n;
  };
  const count = typeof sensorBounds === 'undefined' ? 6 : sensorBounds.length;
  const X = layer=>90+layer*500/(count-1), Y = v=>100-66*Math.max(-1,Math.min(1,v/limit));
  const label = 'Δ'+(axis ? 'Z' : 'Y')+' [µm]';
  svg.setAttribute('aria-label',label+' by layer, range ±'+limit);
  shape('text',{x:74,y:19,class:'strong'},label);
  for (const value of [limit,0,-limit]) {
    shape('line',{x1:62,y1:Y(value),x2:615,y2:Y(value),stroke:value?'#e1e8ef':'#869eb0'});
    shape('text',{x:31,y:Y(value)+5},value);
  }
  for (let l=0;l<count;++l) shape('text',{x:X(l),y:190},'L'+l);
  tracks.forEach((track,i)=>{
    for (const row of clusterRows(track)) {
      const d = row.residualUm?.[axis];
      if (!Number.isFinite(d)) continue;
      const x = X(row.layer)+Math.min(11,60/tracks.length)*(i-(tracks.length-1)/2);
      const y = Y(d), stroke = row.outlier ? '#ac1663' : eventColor(i);
      shape('line',{x1:x,x2:x,y1:Y(0),y2:y,stroke,'stroke-width':1.5});
      const node = Math.abs(d)>limit ?
        shape('path',{d:'M'+x+' '+y+'l-6 '+Math.sign(d)*9+'h12Z',fill:stroke}) :
        row.outlier ? shape('rect',{x:x-5,y:y-5,width:10,height:10,fill:'#fff0f6',stroke,
          'stroke-width':2,transform:'rotate(45 '+x+' '+y+')'}) :
          shape('circle',{cx:x,cy:y,r:5,stroke,fill:'white'});
      shape('title',{},'Track '+(i+1)+' · Cluster #'+row.index+' · '+label+' '+d.toFixed(2),node);
    }
  });
}

function showTrackDetails(panel, event, cutoff) {
  panel.replaceChildren();
  if (!event.tracks.length)
    panel.append(element('b',eventReason(event.stage || 'unknown'),'event-excluded'));
  for (const [i,track] of event.tracks.entries()) {
    const title = element('div',undefined,'event-track-detail');
    const name = element('b','Track '+(i+1)+(track.seed == null ? '' : ' · Seed #'+track.seed)+
      (track.direction ? ' · '+track.direction : '')+(track.tileRetry ? ' · Tile retry' : ''));
    name.style.color = eventColor(i);
    title.append(name, element('span','χ² / NDF = '+track.chi2.toFixed(2)+' / '+track.ndf),
      element('span','Alignment · '+eventReason(track.alignment),track.alignment === 'accepted' ? 'event-accepted':''));
    if (Number.isFinite(cutoff)) title.append(element('span','Per-cluster χ² < '+cutoff));
    panel.append(title);
    const table = element('table'), head = element('tr');
    for (const key of ['Layer','Cluster','Tile','Window','Fit','Y [mm]','Z [mm]','ΔY [µm]','ΔZ [µm]','CKF χ²'])
      head.append(element('th', key));
    table.append(head);
    const number = (v,d=2)=>Number.isFinite(v) ? v.toFixed(d) : '—';
    for (const c of clusterRows(track)) {
      const row = element('tr',undefined,c.outlier ? 'event-excluded' : '');
      for (const value of [layerLabel(c.layer),'#'+c.index,c.tile ?? '—',c.window ?? '—',c.outlier?'Outlier':'Used',
        number(c.position[1],4),number(c.position[2],4),number(c.residualUm?.[0],1),number(c.residualUm?.[1],1),number(c.chi2)])
        row.append(element('td',value));
      table.append(row);
    }
    panel.append(table);
  }
  if (event.attempts?.length) {
    const details = element('details');
    details.open = !event.tracks.length;
    const clusters = [...event.otherClusters, ...event.tracks.flatMap(clusterRows)];
    const lookup = new Map(clusters.map(c=>[c.index,c.layer]));
    details.append(element('summary','CKF attempts ('+event.attempts.length+') · Local prediction residuals and σ in µm · Before ambiguity resolution'));
    function appendAttempt(a) {
      const item = element('div',undefined,'event-track-detail');
      item.append(element('b','Seed #'+a.seed+' · '+a.direction+(a.tileRetry?' · Tile retry':'')),element('span',eventReason(a.status)),
        element('span',a.measurements+' used · '+a.outliers+' outliers'));
      if (a.error) item.append(element('span',a.error));
      const visits = [...(a.states || []), ...(a.nonSourceStates || [])];
      visits.sort((s,t)=>(s.traversal??0)-(t.traversal??0));
      for (const s of visits) {
        const chi = Number.isFinite(s.chi2) ? s.chi2.toFixed(2) : '—';
        const point = lookup.has(s.cluster) ? 'L'+lookup.get(s.cluster)+' #'+s.cluster : 'Measurement #'+s.measurement;
        const pair = a=>a.map(v=>Number.isFinite(v) ? (v*1000).toFixed(1) : '—').join(', ');
        const dr = s.residualMM ? ' Δ('+pair(s.residualMM)+')' : '';
        const sigma = s.sigmaMM ? ' σ('+pair(s.sigmaMM)+')' : '';
        const bounds = typeof s.insideBounds==='boolean' ? (s.insideBounds?' · Inside tile':' · Outside tile') : '';
        const title = s.measurement==null ? (s.hole?'Hole':'No measurement') :
          point+(s.outlier?' Outlier':'')+' χ² '+chi+dr+sigma;
        const row = element('span',title+bounds,s.outlier?'event-excluded':'');
        const extra = [];
        if (s.surfaceId) extra.push('Surface '+s.surfaceId);
        if (s.predictedLocalMM) extra.push('Predicted local ('+pair(s.predictedLocalMM)+') µm');
        if (s.innovationCovarianceMM2) extra.push('Covariance (µm²) '+
          s.innovationCovarianceMM2.map(v=>'['+v.map(x=>(1e6*x).toFixed(2)).join(', ')+']').join(' '));
        if (extra.length) row.title = extra.join(' · ');
        item.append(row);
      }
      details.append(item);
    }
    panel.append(details);
    // A single busy event may have hundreds of CKF attempts. Leave long
    // collapsed histories alone and build them in small batches when opened.
    const batch = 20;
    if (event.attempts.length <= batch) event.attempts.forEach(appendAttempt);
    else {
      let cursor = 0, scheduled = false;
      function schedule() {
        if (!details.open || scheduled || cursor >= event.attempts.length) return;
        scheduled = true;
        requestAnimationFrame(() => {
          scheduled = false;
          if (!details.isConnected || !details.open) return;
          const end = Math.min(cursor + batch, event.attempts.length);
          while (cursor < end) appendAttempt(event.attempts[cursor++]);
          schedule();
        });
      }
      details.ontoggle = schedule;
      schedule();
    }
  }
}

function startEvents() {
  const panel = $('#events');
  const card = element('article');
  card.innerHTML = `
    <div class="event-bar">
      <div class="event-source" role="group" aria-label="Reconstruction">
        <button id="event-acquisition">Acquisition</button><button id="event-final">Final</button>
      </div>
      <button id="event-back">‹ Previous</button><select aria-label="Physics event"></select>
      <button id="event-next">Next ›</button>
      <button id="event-track">Latest with track</button><button id="event-last">Latest event</button>
      <div class="event-projection" role="group" aria-label="Projection">
        <button id="event-both" aria-pressed="true">Both</button>
        <button id="event-xy" aria-pressed="false">X–Y</button>
        <button id="event-xz" aria-pressed="false">X–Z</button>
      </div>
      <strong></strong>
    </div>
    <div class="event-load" role="status" hidden></div>
    <div class="event-empty" role="status" hidden></div>
    <div class="event-report">
    <div class="event-key">
      <span>Active sensor</span><span>Raw hit</span><span>Track</span><span>Cluster used in fit</span>
      <span>Outlier</span><span>Other cluster</span>
      <b>Beam direction +X →</b>
    </div>
    <div class="event-planes">
      <svg id="event-y" viewBox="0 0 1320 570" role="img"></svg>
      <svg id="event-z" viewBox="0 0 1320 570" role="img"></svg>
    </div>
    <div class="event-info"></div>
    <div class="event-zoom">
      <div class="event-track-detail"><b>Residual from displayed line [µm]</b>
        <button aria-label="Change residual range"></button>
        <span>Cluster minus extrapolated position · Triangles exceed range · CKF χ² uses the prediction at that layer</span>
      </div>
      <div class="event-planes"><svg id="event-dy" viewBox="0 0 640 202" role="img"></svg>
        <svg id="event-dz" viewBox="0 0 640 202" role="img"></svg></div>
    </div>
    <div class="event-details"></div>
    <div class="event-note">★ Saved example · Hover for coordinates · Sensor thickness exaggerated · Run distributions in Tracks</div>
    </div>`;
  const find = selector => card.querySelector(selector);
  const pick = find('select'), previous = find('#event-back'), next = find('#event-next');
  const tracked = find('#event-track'), latest = find('#event-last');
  const acquisition = find('#event-acquisition'), final = find('#event-final');
  const key = e => [e.run,e.tf,e.event].join('/');
  const trackCount = e => e.trackCount ?? e.tracks.length;
  const loading = find('.event-load');
  const xz = find('#event-xz'), xy = find('#event-xy'), both = find('#event-both');
  const zoom = find('.event-zoom button'), ranges = [0,25,50,100,200,500];
  let feed, data, isFinal, mode = 'track', selected, axis = 0, range = 0;
  function residuals(e) {
    const values = e.tracks.flatMap(t=>clusterRows(t).flatMap(c=>c.residualUm || []));
    find('.event-zoom').hidden = !values.length;
    if (!values.length) return;
    const max = Math.max(...values.map(Math.abs),1);
    const limit = ranges[range] || ranges.find(v=>v>=max) || Math.ceil(max/100)*100;
    zoom.textContent = (range ? '' : 'Auto ')+'±'+limit+' µm ↻';
    residualPlot(find('#event-dy'),e.tracks,0,limit);
    residualPlot(find('#event-dz'),e.tracks,1,limit);
  }
  // The newest ten entries in both streams are complete. Only the selected
  // historical event needs its large CKF diagnostic record in the browser.
  let pending, detail;
  async function loadDetail(row) {
    if (pending === row) return;
    pending = row;
    try {
      if (!/^[0-9a-f]{24}-[0-9]{1,4}$/.test(row.detail)) throw Error();
      const {body} = await monitorRead('/events.json?detail='+row.detail);
      if (data.events[pick.selectedIndex] !== row) return;
      const result = JSON.parse(body), e = result?.event;
      if (!e || result.detail !== row.detail || key(e) !== key(row) || e.version !== row.version ||
          e.acquisitionEvent !== row.acquisitionEvent || e.tracks.length !== trackCount(row)) throw Error();
      detail = result;
      show(pick.selectedIndex);
    } catch {
      if (data.events[pick.selectedIndex] !== row) return;
      detail = undefined;
      loading.textContent = 'Event details unavailable · Select again to retry or resume updates.';
      loading.hidden = false;
    } finally {
      if (pending === row) pending = undefined;
    }
  }
  function show(i) {
    const row = data.events[i];
    if (detail && detail.detail !== row?.detail) detail = undefined;
    const e = detail?.event ?? row;
    pick.selectedIndex = i;
    pick.disabled = latest.disabled = !data.events.length;
    previous.disabled = !e || i === 0;
    next.disabled = !e || i === data.events.length - 1;
    both.disabled = xy.disabled = xz.disabled = !e?.tracks;
    loading.hidden = !e?.detail;
    if (e?.detail) {
      loading.textContent = e.tracks ? 'Loading CKF diagnostics…' : 'Loading event details…';
      loadDetail(e);
    }
    tracked.setAttribute('aria-pressed', mode === 'track');
    latest.setAttribute('aria-pressed', mode === 'latest');
    const empty = find('.event-empty');
    empty.hidden = Boolean(e);
    find('.event-report').hidden = !e?.tracks;
    if (!e?.tracks) find('.event-details').replaceChildren();
    if (!e) {
      find('strong').textContent = '';
      const target = selected ? ' for TF '+selected.tf+' / Event '+selected.event : '';
      const last = data.events.at(-1);
      const waiting = isFinal && (feed.final?.status === 'pending' ||
        (last && selected && last.run === selected.run && last.tf < selected.tf));
      const unavailable = isFinal && (!feed.final || feed.final.status === 'unavailable');
      empty.textContent = (unavailable ? 'Final reconstruction unavailable' :
        waiting ? 'Waiting for final reconstruction' :
        'No verified '+(isFinal?'final':'acquisition')+' match in this list')+target+'.'+
        (last ? ' Select another event or choose Latest event to browse this list.' : '');
      return;
    }
    selected = {isFinal, run:e.run, tf:e.tf, event:e.event, acquisitionEvent:e.acquisitionEvent};
    if (!e.tracks) {
      find('strong').textContent = '';
      return;
    }
    both.setAttribute('aria-pressed', axis === 0);
    xy.setAttribute('aria-pressed', axis === 1);
    xz.setAttribute('aria-pressed', axis === 2);
    const used = new Set(e.tracks.flatMap(t => t.clusters.map(c => c.index)));
    const excluded = e.tracks.reduce((n,t)=>n+(t.outlierCount||0),0);
    const missing = excluded - e.tracks.flatMap(t=>t.outlierClusters||[]).length;
    find('strong').textContent = e.raw.length+' hits · '+e.clusters+' clusters · '+
      e.tracks.length+(e.tracks.length === 1 ? ' track' : ' tracks')+' · '+used.size+' used · '+
      excluded+(excluded === 1 ? ' outlier' : ' outliers')+
      (missing ? '' : ' · '+e.otherClusters.length+' other');
    for (const [a,name] of [[1,'y'],[2,'z']]) {
      const svg = find('#event-'+name);
      svg.setAttribute('style',axis && a!==axis ? 'display:none' : '');
      if (!axis || axis===a) drawEvent(svg, data.planes[e.version], e, a);
    }
    find('.event-planes').className = 'event-planes'+(axis?' event-single':'');
    const info = find('.event-info');
    const source = isFinal ? 'Final · Set #'+e.set+' · '+e.setStatus : 'Acquisition · Geometry v'+e.version;
    info.replaceChildren(element('b','Run '+e.run+' · '+source),
      element('span','Seeds '+(e.seedCount ?? '—')+' → CKF tracks '+(e.ckfCount ?? '—')+' → Resolved '+e.tracks.length));
    if (e.tileRetrySeeds) info.append(element('span','Tile retry · '+e.tileRetrySeeds+(e.tileRetrySeeds === 1?' seed':' seeds')));
    if (isFinal) {
      if (e.acquisitionEvent == null) info.append(element('span','No verified acquisition match in this list.'));
      else if (e.acquisitionEvent !== e.event) info.append(element('span','Matched to acquisition Event '+e.acquisitionEvent));
      info.append(element('code','Applied calibration · '+e.calibration));
    }
    if (missing) info.append(element('span','Outlier IDs unavailable in this run. Other clusters may include outliers.'));
    residuals(e);
    showTrackDetails(find('.event-details'),e,data.cutoff);
  }
  function follow() {
    const index = data.events.findLastIndex(trackCount);
    tracked.disabled = index < 0;
    if (mode !== 'manual') return show(mode === 'track' && index >= 0 ? index : data.events.length-1);
    // A new geometry can split a time cluster differently. Only use the
    // acquisition ID verified from the hits when crossing between sources.
    const matches = data.events.filter(e => {
      if (e.run !== selected.run || e.tf !== selected.tf) return false;
      if (isFinal === selected.isFinal) return e.event === selected.event;
      return isFinal ? e.acquisitionEvent === selected.event : selected.acquisitionEvent === e.event;
    });
    show(matches.length === 1 ? data.events.indexOf(matches[0]) : -1);
  }
  function choose(i) {
    mode = 'manual';
    show(i);
  }
  pick.onchange = () => choose(pick.selectedIndex);
  previous.onclick = () => choose(pick.selectedIndex-1);
  next.onclick = () => choose(pick.selectedIndex+1);
  tracked.onclick = () => { mode = 'track'; follow(); };
  latest.onclick = () => { mode = 'latest'; follow(); };
  xz.onclick = () => { axis = 2; show(pick.selectedIndex); };
  both.onclick = () => { axis = 0; show(pick.selectedIndex); };
  zoom.onclick = () => {
    range = (range+1)%ranges.length;
    residuals(detail?.event ?? data.events[pick.selectedIndex]);
  };
  xy.onclick = () => { axis = 1; show(pick.selectedIndex); };
  function switchSource(value) {
    if (isFinal === value) return;
    isFinal = value;
    if (selected) mode = 'manual';
    render(feed);
  }
  acquisition.onclick = () => switchSource(false);
  final.onclick = () => switchSource(true);
  function render(result) {
    if (!result?.events.length && !result?.final?.events?.length) {
      panel.textContent = result ? 'Waiting for matching physics events and tracks…' :
        'Event display requires children.jsonl, tracks.jsonl and geometry.json in the snapshot run directory.';
      return;
    }
    feed = result;
    const ready = result.final?.status === 'ready' && result.final.events.length > 0;
    isFinal ??= ready;
    find('.event-source').hidden = !result.final && !isFinal;
    final.textContent = ready ? 'Final' : result.final?.status === 'pending' ? 'Final · Pending' : 'Final · Unavailable';
    acquisition.setAttribute('aria-pressed', !isFinal);
    final.setAttribute('aria-pressed', isFinal);
    data = isFinal ? (ready ? result.final : {events:[]}) : result;
    pick.replaceChildren(...data.events.map(e =>
      new Option((e.example ? '★ ' : '')+'TF '+e.tf+' / Event '+e.event+(trackCount(e) ? ' ●' : ''), key(e))));
    follow();
    if (!card.isConnected) panel.replaceChildren(card);
  }
  const url = window.mosaixArchive ? '/events.json' : '/events.json?recent=10';
  pollAlignment(url, panel, 'Event display', render, 'events');
}
