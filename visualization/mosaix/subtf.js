'use strict';

// This journal has a different clock from the ROOT snapshot. Never align by hit order.
const updateSubTF = (() => {
  const panel = document.getElementById('subtf');
  const colors = ['#1260bd','#dc6020','#088368','#8b49b7','#c23364','#537619','#225e8c'].slice(0, typeof sensorBounds === 'undefined' ? 6 : sensorBounds.length);
  const hidden = new Set();
  let previous, status, etag, last, available;
  const dom = (tag, text) => {
    const el = document.createElement(tag);
    el.textContent = text;
    return el;
  };
  function shape(svg, name, attrs, text) {
    const el = document.createElementNS('http://www.w3.org/2000/svg', name);
    for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
    if (text !== undefined) el.textContent = text;
    svg.append(el);
    return el;
  }
  const ticks = (lo, hi) => {
    const step = Math.max(1, Math.ceil((hi - lo) / 5));
    const result = [];
    for (let v = lo; v <= hi; v += step) result.push(v);
    return result;
  };
  function chart(data, active, history) {
    const title = history ? 'Window Count History' : 'Window Count Distribution';
    const card = dom('article', '');
    card.append(dom('h3', title));
    const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 640 300');
    svg.setAttribute('role','img');
    svg.setAttribute('aria-label',title);
    card.append(svg);
    let lo = Infinity, hi = -Infinity, max = 1;
    const lines = active.map(i => {
      const points = history ? data.history.map(([tf, v]) => [tf, v[i]]) : data.distribution[i];
      for (const [x,y] of points) {
        lo = Math.min(lo, x); hi = Math.max(hi, x);
        if (y !== null) max = Math.max(max, y);
      }
      return {i,points};
    });
    if (!Number.isFinite(lo)) {
      shape(svg,'text',{x:320,y:142},'Unknown');
      return card;
    }
    const X = v => 78 + 535 * ((v-lo) / (hi-lo || 1) + (lo === hi ? .5 : 0));
    const Y = v => 244 - 220 * v / max;
    for (const v of ticks(0,max)) {
      shape(svg,'line',{x1:69,x2:621,y1:Y(v),y2:Y(v),stroke:'#d8e2ec'});
      shape(svg,'text',{x:61,y:Y(v)+4,'text-anchor':'end'},v);
    }
    for (const v of ticks(lo,hi)) shape(svg,'text',{x:X(v),y:264},v);
    shape(svg,'text',{x:345,y:290,class:'caption'},history?'Timeframe ID':'Number of Windows per Sub-Timeframe');
    shape(svg,'text',{transform:'translate(16 135) rotate(-90)',class:'caption'},history?'Number of Windows':'Number of Timeframes');
    const visible = lines.filter(line=>!hidden.has(line.i));
    for (const {i,points} of visible) {
      const g = shape(svg,'g',{'data-layer':i,stroke:colors[i],fill:'none'});
      let path = '', start = true;
      for (const [x,y] of points) {
        if (y === null) { start = true; continue; }
        if (history) {
          path += (start?'M':'L') + X(x) + ',' + Y(y);
          start = false;
        } else {
          path += 'M'+X(x)+','+Y(0)+'V'+Y(y);
        }
      }
      // Nested strokes keep identical layer counts visible. No numeric jitter.
      shape(g,'path',{d:path,'stroke-width':1.8+(colors.length-1-i)*(history ? .95 : 2.15),opacity:.88});
      if (!history || points.length < 60) {
        for (const [x,y] of points) if (y !== null)
          shape(g,'circle',{cx:X(x),cy:Y(y),r:2+(colors.length-1-i)*.9,fill:colors[i]});
      }
    }
    const readout = dom('p','');
    card.append(readout);
    function show(x) {
      const values = visible.map(({i,points}) => {
        const point = points.find(p=>p[0] === x);
        return layerLabel(i)+' '+(point ? point[1] ?? 'Unknown' : data.distribution[i].length ? 0 : 'Unknown');
      });
      readout.textContent = (history?'TF ':'Windows ')+x+'   ·   '+values.join('   /   ');
    }
    show(hi);
    svg.onpointermove = event => {
      const px = new DOMPoint(event.clientX,event.clientY).matrixTransform(svg.getScreenCTM().inverse()).x;
      show(Math.max(lo, Math.min(hi, Math.round(lo+(hi-lo)*(px-78)/535))));
    };
    return card;
  }

  function display(meta, data) {
    const mask = meta?.active_layer_mask ?? 63;
    const active = colors.map((_,i)=>i).filter(i=>mask & (1<<i));
    const head = dom('div','');
    head.className = 'subtf-head';
    head.append(dom('h2','Integration windows'));
    head.append(dom('span',data ? 'TF Builder · '+data.mode+' · '+data.timeframes.toLocaleString('en-US')+
      ' TF · History · last '+data.history.length : 'Unknown · No matching TF Builder window log'));
    const legend = dom('div','');
    legend.className = 'subtf-legend';
    for (const [i,color] of colors.entries()) {
      const inactive = !(mask & (1<<i));
      const last = data?.history.at(-1)[1][i];
      const state = inactive ? 'Inactive' : last ?? 'Unknown';
      const unknown = !inactive && data?.unknown[i];
      const button = dom('button',layerLabel(i)+' · '+state+(unknown ? ' ('+unknown+' Unknown)' : ''));
      button.disabled = inactive || !data;
      button.setAttribute('aria-pressed', String(!inactive && !hidden.has(i)));
      button.style.setProperty('--layer',inactive ? '#8896a5' : color);
      button.onclick = () => {
        if (hidden.has(i)) hidden.delete(i); else hidden.add(i);
        display(meta,data);
      };
      legend.append(button);
    }
    const cards = [];
    if (data) cards.push(chart(data,active,false),chart(data,active,true));
    else for (const name of ['Window Count Distribution','Window Count History']) {
      const card = dom('article','');
      card.append(dom('h3',name),dom('p','Unknown'));
      cards.push(card);
    }
    panel.replaceChildren(head,legend,...cards);
  }
  return async (meta, offline) => {
    status ??= monitorStatus('Integration windows', 'quality');
    if (offline) return status(offline);
    const runs = Object.keys(meta?.run_numbers ?? {}).sort();
    const key = JSON.stringify([meta?.run_id,runs,meta?.active_layer_mask]);
    if (key !== previous) {
      hidden.clear();
      previous = key;
      etag = last = undefined;
      status(null, false);
      panel.replaceChildren();
    }
    if (!meta) return;
    if (window.mosaixDirectMxtf) {
      if (!panel.childElementCount) {
        const head = dom('div', '');
        head.className = 'subtf-head';
        head.append(dom('h2', 'Direct MXTF input'),
          dom('span', 'Relative windows are available for correlations. The input does not include TF Builder spans or acquisition timestamps.'));
        panel.replaceChildren(head);
      }
      return status(null, false);
    }
    try {
      if (last !== undefined && (window.mosaixArchive || paused)) return;
      const {body, headers, unchanged} = await monitorRead('/subtf.json', false, 5000, etag);
      if (unchanged || last === body) return status(null, available);
      const data = JSON.parse(body);
      const match = data && meta.run_id && data.run_id === meta.run_id &&
        data.active_layer_mask === (meta.active_layer_mask ?? 63) &&
        runs.length === 1 && Object.hasOwn(meta.run_numbers,data.run_number);
      display(meta,match ? data : null);
      etag = headers?.get?.('ETag');
      last = body;
      available = !!match;
      status(null, available);
    } catch (error) {
      if (!panel.childElementCount) display(meta,null);
      status(error);
    }
  };
})();
