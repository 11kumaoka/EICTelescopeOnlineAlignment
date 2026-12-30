'use strict';

// A bin is one pixel in the backing bitmap. Axis labels and the color key stay
// vector graphics. The original TH2 (including flow bins) is used for Expand.
const prepareCanvasMap = (() => {
  const painters = new WeakMap();
  const stops = [ // ROOT Bird, palette 57
    [53,42,135], [15,92,221], [20,129,214], [6,164,202], [46,183,164],
    [135,191,119], [209,187,89], [254,200,50], [249,251,14]
  ];
  const palette = Array.from({length:256}, (_, i) => {
    const x = i * 8 / 255, n = Math.min(7, Math.floor(x));
    return stops[n].map((v, k) => Math.round(v + (x-n)*(stops[n+1][k]-v)));
  });
  const colors = palette.map(c => 'rgb(' + c.join(',') + ')');
  const frame = {left:18, top:6, width:64, height:76};

  function axis(a, lo, hi) {
    const step = (a.fXmax - a.fXmin) / a.fNbins;
    if (!(step > 0) || !Number.isFinite(step) || a.fXbins?.length) return null;
    // Round outwards to whole bins, ignoring roundoff at an exact bin edge.
    const first = Math.max(0, Math.floor((lo - a.fXmin) / step + 1e-9));
    const end = Math.min(a.fNbins, Math.ceil((hi - a.fXmin) / step - 1e-9));
    if (!(first < end)) return null;
    return {first, length:end-first, low:a.fXmin + first*step, step, title:a.fTitle || ''};
  }

  // Keep the same legend between nearby publications. Individual peak counts
  // are still reported exactly, and a new maximum never saturates the scale.
  function ceiling(n) {
    const unit = 10 ** Math.floor(Math.log10(n));
    return unit * [1, 2, 5, 10].find(k => k*unit >= n);
  }

  function ticks(a, render) {
    const span = a.step*a.length;
    const gap = ceiling(span / 4);
    const start = Math.ceil(a.low/gap);
    for (let i = 0; i <= 4; ++i) {
      const value = (start+i)*gap;
      if (value > a.low+span+gap*1e-9) break;
      render((value - a.low)/span, Number(value.toPrecision(6)));
    }
  }

  function axes(x, y, log, limit) {
    const {left, top, width, height} = frame;
    function node(tag, attrs) {
      const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [name, value] of Object.entries(attrs)) el.setAttribute(name, value);
      return el;
    }
    const svg = node('svg', {width:'100%', height:'100%', fill:'#263c52', 'font-size':10, 'aria-hidden':true});
    svg.style.cssText = 'position:absolute;inset:0;pointer-events:none';
    function label(px, py, value, anchor = 'middle') {
      const text = node('text', {x:px+'%', y:py+'%', 'text-anchor':anchor, 'dominant-baseline':'middle'});
      text.textContent = String(value);
      svg.append(text);
      return text;
    }
    let path = 'M'+left+' '+top+'h'+width+'v'+height+'h-'+width+'z';
    ticks(x, (f, v) => {
      const px = left+width*f;
      path += 'M'+px+' '+(top+height)+'v1.5';
      label(px, 87, v);
    });
    ticks(y, (f, v) => {
      const py = top+height*(1-f);
      path += 'M'+left+' '+py+'h-1';
      label(left-1.8, py, v, 'end');
    });
    const lines = node('svg', {width:'100%', height:'100%', viewBox:'0 0 100 100', preserveAspectRatio:'none'});
    lines.append(node('path', {d:path, stroke:'#42566b', fill:'none', 'vector-effect':'non-scaling-stroke'}));
    svg.append(lines);
    label(50, 96, x.title).setAttribute('font-size', 11);
    const title = label(3, 44, y.title);
    title.setAttribute('font-size', 11);
    title.style.cssText = 'transform-box:fill-box;transform-origin:center;transform:rotate(-90deg)';
    const zLabel = (f, v) => label(87, top+height*(1-f), v, 'start');
    zLabel(0, log ? 0.5 : 0);
    zLabel(1, limit);
    if (log) {
      for (let v = 1; v < limit; v *= 10) {
        const f = Math.log(v*2) / Math.log(limit*2);
        if (f > .09 && f < .91) zLabel(f, v);
      }
    } else if (limit > 1) {
      const middle = Math.floor(limit/2);
      zLabel(middle/limit, middle);
    }
    const key = document.createElement('div');
    const gradient = stops.map(c => 'rgb('+c.join(',')+')').join(',');
    key.style.cssText = 'position:absolute;top:6%;height:76%;left:84%;width:2%;background:linear-gradient(to top,'+gradient+')';
    return [svg, key];
  }

  function installHover(canvas, state) {
    const tip = document.createElement('div');
    tip.style.cssText = 'position:absolute;left:3%;right:3%;padding:4px;background:#102942ed;color:white;' +
      'font:11px system-ui;text-align:center;border-radius:4px;pointer-events:none';
    tip.hidden = true;
    canvas.onpointerleave = () => { tip.hidden = true; };
    canvas.onpointermove = event => {
      const rect = canvas.getBoundingClientRect();
      const {x, y, hist} = state;
      const i = Math.floor((event.clientX-rect.left)*x.length/rect.width);
      const j = y.length-1-Math.floor((event.clientY-rect.top)*y.length/rect.height);
      if (!(i >= 0 && i < x.length && j >= 0 && j < y.length)) { tip.hidden = true; return; }
      const count = hist.fArray[(y.first+j+1)*(hist.fXaxis.fNbins+2)+x.first+i+1];
      const center = (axis, k) => Number((axis.low+(k+.5)*axis.step).toPrecision(7));
      tip.textContent = 'Bin ('+(x.first+i+1)+', '+(y.first+j+1)+') · ('+center(x,i)+', '+center(y,j)+') mm · '+count+' entries';
      tip.style.top = j > y.length/2 ? '70%' : '8%';
      tip.hidden = false;
    };
    return tip;
  }

  function paint(state, hist) {
    const {x, y, ctx, log, limit} = state;
    const old = state.hist?.fArray, bins = hist.fArray, stride = hist.fXaxis.fNbins+2;
    const factor = 255 / (log ? Math.log(limit*2) : limit);
    const image = old ? null : ctx.createImageData(x.length, y.length);
    for (let row = 0; row < y.length; ++row) {
      let index = (y.first+y.length-row)*stride + x.first + 1;
      for (let col = 0; col < x.length; ++col, ++index) {
        const value = bins[index];
        if (value === (old ? old[index] : 0)) continue;
        if (!value) {
          ctx.clearRect(col, row, 1, 1);
          continue;
        }
        const shade = Math.max(0, Math.min(255, Math.round((log ? Math.log(value*2) : value)*factor)));
        if (old) {
          ctx.fillStyle = colors[shade];
          ctx.fillRect(col, row, 1, 1);
        } else {
          const off = (row*x.length+col)*4;
          image.data.set(palette[shade], off);
          image.data[off+3] = 255;
        }
      }
    }
    if (image) ctx.putImageData(image, 0, 0);
    state.hist = hist;
  }

  return function prepare(plot, hist, spec, previous) {
    if (!spec.zoom || !['COLZ', 'COLZ LOGZ'].includes(spec.option) || !hist.fArray ||
        hist.fArray.length !== (hist.fXaxis.fNbins+2)*(hist.fYaxis.fNbins+2)) return null;
    const x = axis(hist.fXaxis, spec.zoom[0], spec.zoom[1]);
    const y = axis(hist.fYaxis, spec.zoom[2], spec.zoom[3]);
    if (!x || !y) return null;
    const log = spec.option.endsWith('LOGZ');
    const peak = spec.peak ?? hist.fArray.reduce((a,b) => Math.max(a,b), 0);
    if (!Number.isFinite(peak)) return null;
    const limit = log ? ceiling(Math.max(1, peak)) : Math.max(1, peak);
    const key = JSON.stringify([spec.name, spec.reverse, hist.fXaxis.fNbins, hist.fYaxis.fNbins, x,y,log,limit]);
    const label = spec.title+' · '+x.title+' × '+y.title+' · '+hist.fEntries+' entries';
    const old = painters.get(previous);
    if (old?.key === key) {
      // Never change a visible canvas until *every* card in the next view is valid.
      return {plot:previous, commit() {
        old.tip.hidden = true;
        old.canvas.setAttribute('aria-label', label);
        paint(old, hist);
        plot.replaceWith(previous);
      }};
    }

    const canvas = document.createElement('canvas');
    canvas.width = x.length;
    canvas.height = y.length;
    let ctx;
    try { ctx = canvas.getContext?.('2d'); } catch { return null; }
    if (!ctx?.createImageData) return null;
    canvas.className = 'map-bins';
    canvas.setAttribute('role','img');
    canvas.setAttribute('aria-label', label);
    Object.assign(canvas.style, {position:'absolute', left:frame.left+'%', top:frame.top+'%',
      width:frame.width+'%', height:frame.height+'%', imageRendering:'pixelated', cursor:'crosshair'});
    const state = {x,y,log,limit,ctx,canvas,key};
    paint(state, hist);
    state.tip = installHover(canvas, state);
    plot.dataset.canvasMap = 'true';
    plot.style.position = 'relative';
    plot.append(canvas, ...axes(x,y,log,limit), state.tip);
    painters.set(plot, state);
    return {plot, commit() {}};
  };
})();
