'use strict';

// Draw in global X–Z. The fitted direction, not a line joining the circles,
// determines the track. The circles are the measured cluster centroids.
function drawEvent(svg, planes, event) {
  svg.replaceChildren();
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
  const height = Math.ceil(Math.max(...planes.flatMap(p => p.spans.flat().map(Math.abs))));
  const X = x => 90 + (x - left) * 1188 / (right - left);
  const Z = z => 286 - z * 220 / height;
  for (let i = -5; i <= 5; ++i) {
    const z = i * height / 5;
    line(90,Z(z),1278,Z(z),i ? '#e2eaf0' : '#92a9bc');
    label(62,Z(z)+5,z);
  }
  for (let i = 0; i <= 11; ++i) {
    const x = left + i * (right - left) / 11;
    line(X(x),66,X(x),506,'#e9eff3');
    label(X(x),528,+x.toFixed(1));
  }
  label(684,558,'Beam axis · Global X [mm]','strong');
  shape('text', {transform:'translate(22 286) rotate(-90)',class:'strong'}, 'Vertical · Global Z [mm]');
  planes.forEach(({x,spans}, layer) => {
    label(X(x),28,layerLabel(layer),'strong');
    label(X(x),49,x.toFixed(2)+' mm');
    for (const [lo,hi] of spans) line(X(x),Z(lo),X(x),Z(hi),'#b7cedf',9);
  });
  const defs = shape('defs', {});
  const clip = shape('clipPath', {id:'event-frame'}, undefined, defs);
  shape('rect', {x:90,y:66,width:1188,height:440}, undefined, clip);
  const points = shape('g', {'clip-path':'url(#event-frame)'});
  function dot(pos, r, stroke, fill, title) {
    const circle = shape('circle', {cx:X(pos[0]),cy:Z(pos[2]),r,stroke,fill}, undefined, points);
    shape('title', {}, title+' · X, Y, Z [mm]  '+pos.map(v=>v.toFixed(4)).join(', '), circle);
  }
  const colors = ['#df520e','#008575','#8737ad','#ad2758'];
  const color = i => colors[i % colors.length];
  event.tracks.forEach(({position:[x,,z],momentum:[px,,pz]}, i) => {
    const scale = Math.max(Math.abs(px), Math.abs(pz));
    if (!scale) return;
    const dx = px / scale * (right-left+2*height), dz = pz / scale * (right-left+2*height);
    shape('line', {x1:X(x-dx),y1:Z(z-dz),x2:X(x+dx),y2:Z(z+dz),
                   stroke:color(i),'stroke-width':2.4}, undefined, points);
  });
  event.raw.forEach((p,i) => dot(p,4.2,'white','#006bff','Raw hit '+i));
  event.tracks.forEach((track,i) => {
    for (const c of track.clusters)
      dot(c.position,9,color(i),'none','Track '+(i+1)+' · Cluster '+c.index);
  });
}

function startEvents() {
  const panel = $('#events');
  const card = element('article');
  card.innerHTML = `
    <div class="event-bar">
      <button id="event-back">‹ Previous</button><select aria-label="Physics event"></select>
      <button id="event-next">Next ›</button>
      <button id="event-track">Latest with track</button><button id="event-last">Latest event</button>
      <strong></strong>
    </div>
    <div class="event-key">
      <span>Active sensor</span><span>Raw hit</span><span>Track</span><span>Cluster used in fit</span>
      <b>Beam direction +X →</b>
    </div>
    <svg viewBox="0 0 1320 570" role="img" aria-label="Event display in global X and Z"></svg>
    <div class="event-info"></div>
    <div class="event-note">Sensor thickness exaggerated · Hover over hits and clusters for coordinates in mm.</div>`;
  const find = selector => card.querySelector(selector);
  const pick = find('select'), previous = find('#event-back'), next = find('#event-next');
  const tracked = find('#event-track'), latest = find('#event-last');
  const key = e => [e.run,e.tf,e.event].join('/');
  let data, mode = 'track', selected;
  function show(i) {
    const e = data.events[i];
    selected = key(e);
    pick.selectedIndex = i;
    previous.disabled = i === 0;
    next.disabled = i === data.events.length - 1;
    tracked.setAttribute('aria-pressed', mode === 'track');
    latest.setAttribute('aria-pressed', mode === 'latest');
    const used = new Set(e.tracks.flatMap(t => t.clusters.map(c => c.index)));
    find('strong').textContent = e.raw.length+' hits · '+e.clusters+' clusters · '+
      e.tracks.length+(e.tracks.length === 1 ? ' track' : ' tracks')+' · '+used.size+' used';
    drawEvent(find('svg'), data.planes[e.version], e);
    const info = find('.event-info');
    info.replaceChildren(element('b','Run '+e.run+' · Geometry v'+e.version));
    if (!e.tracks.length) info.append(element('span','No resolved tracks in this event.'));
    e.tracks.forEach((t,i) => {
      const layers = t.clusters.map(c=>c.layer).sort((a,b)=>a-b).map(l=>'L'+l);
      info.append(element('span','Track '+(i+1)+' · χ² / NDF = '+t.chi2.toFixed(2)+' / '+t.ndf+
        ' · Layers used: '+layers.join(', ')));
    });
  }
  function follow() {
    const index = data.events.findLastIndex(e=>e.tracks.length);
    tracked.disabled = index < 0;
    const pinned = data.events.findIndex(e=>key(e) === selected);
    if (mode === 'manual' && pinned < 0) mode = 'track';
    show(mode === 'manual' ? pinned : mode === 'track' && index >= 0 ? index : data.events.length-1);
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
  function render(result) {
    if (!result?.events.length) {
      panel.textContent = result ? 'Waiting for matching physics events and tracks…' :
        'Event display requires children.jsonl, tracks.jsonl and geometry.json in the snapshot run directory.';
      return;
    }
    data = result;
    pick.replaceChildren(...data.events.map(e =>
      new Option('TF '+e.tf+' / Event '+e.event+(e.tracks.length ? ' ●' : ''), key(e))));
    follow();
    if (!card.isConnected) panel.replaceChildren(card);
  }
  pollAlignment('/events.json', panel, 'Event display', render, 'events', true);
}
