'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

class Node {
  constructor(name) { this.name = name; }
  attrs = {};
  children = [];
  style = {};
  dataset = {};
  setAttribute(k,v) { this.attrs[k] = v; }
  append(...nodes) { this.children.push(...nodes); }
  replaceWith(node) { this.replacement = node; }
  text() { return this.children.map(n => n.textContent ?? n.text()).join(' '); }
}

class Canvas extends Node {
  patches = [];
  getContext() { return this; }
  getBoundingClientRect() { return {left:10,top:10,width:120,height:60}; }
  createImageData(w,h) { return {data:new Uint8ClampedArray(w*h*4)}; }
  putImageData(image) { this.pixels = image.data; }
  fillRect(i,j,w,h) {
    assert.equal(w*h,1);
    this.patches.push([i,j]);
    const values = this.fillStyle.match(/\d+/g).map(Number);
    this.pixels.set([...values,255],(i+j*this.width)*4);
  }
  clearRect(i,j,w,h) {
    assert.equal(w*h,1);
    this.patches.push([i,j]);
    this.pixels.set([0,0,0,0],(i+j*this.width)*4);
  }
}

const source = fs.readFileSync(require.resolve('../visualization/mosaix/canvas_maps.js'),'utf8');
const document = {
  createElement:tag => tag === 'canvas' ? new Canvas(tag) : new Node(tag),
  createElementNS:(_,tag) => new Node(tag)
};
const prepare = vm.runInNewContext(source+';prepareCanvasMap',{document});
const settings = {name:'hit_xy_l0',title:'Layer 0',zoom:[-2,2,-1,1],option:'COLZ LOGZ'};

function data(values) {
  const bins = new Float64Array(24);
  for (let j=0; j<2; ++j) bins.set(values.slice(j*4,(j+1)*4),7+6*j);
  return {fXaxis:{fXmin:-2,fXmax:2,fNbins:4,fTitle:'Monitoring X [mm]'},
          fYaxis:{fXmin:-1,fXmax:1,fNbins:2,fTitle:'Monitoring Y [mm]'},
          fEntries:values.reduce((a,b)=>a+b), fArray:bins};
}

test('canvas preserves every bin, ROOT orientation, blank gaps, cropped axes and exact hover counts',()=>{
  const h = data([12,0,1,1001, 0,4,2,0]);
  h.fArray[0] = 1e6; // Flow bin should never appear inside the active drawing area.
  const plot = new Node('div');
  prepare(plot,h,{...settings,zoom:[-1,2,-1,1]}).commit();
  const canvas = plot.children[0], tip = plot.children.at(-1);
  assert.equal(canvas.width,3);
  assert.equal(canvas.height,2);
  assert.deepEqual([...canvas.pixels.filter((v,i)=>i%4===3)],[255,255,0, 0,255,255]);
  canvas.onpointermove({clientX:12,clientY:11});
  assert.equal(tip.hidden,false);
  assert.match(tip.textContent,/Bin \(2, 2\) · \(-0.5, 0.5\) mm · 4 entries/);
  canvas.onpointermove({clientX:129,clientY:69});
  assert.match(tip.textContent,/1001 entries/);
  canvas.onpointerleave();
  assert.equal(tip.hidden,true);
  assert.match(plot.text(),/Monitoring X \[mm\]/);
});

test('only changed cells commit, a cancelled refresh leaves the old canvas and tooltip intact',()=>{
  const plot = new Node('div');
  prepare(plot,data([0,2,0,0, 0,12,1,0]),settings).commit();
  const canvas = plot.children[0];
  const placeholder = new Node('div');
  const next = data([0,0,0,0, 5,13,1,0]);
  const staged = prepare(placeholder,next,settings,plot);
  assert.equal(staged.plot,plot);
  assert.equal(placeholder.replacement,undefined);
  assert.deepEqual(canvas.patches,[]);
  canvas.onpointermove({clientX:42,clientY:14});
  assert.match(plot.children.at(-1).textContent,/12 entries/);
  staged.commit();
  assert.equal(placeholder.replacement,plot);
  assert.deepEqual(canvas.patches,[[0,0],[1,0],[1,1]]);
  canvas.onpointermove({clientX:42,clientY:14});
  assert.match(plot.children.at(-1).textContent,/13 entries/);
  const fresh = prepare(new Node('div'),next,settings);
  assert.deepEqual(canvas.pixels,fresh.plot.children[0].pixels);
  prepare(new Node('div'),next,settings,plot).commit();
  assert.equal(canvas.patches.length,3);
});

test('axis ranges, orientation and color limits cannot reuse a stale canvas',()=>{
  const plot = new Node('div');
  const input = data([1,0,0,0, 0,19,1,0]);
  prepare(plot,input,settings).commit();
  assert.match(plot.text(),/0\.5 20/);
  for (const update of [{reverse:true},{zoom:[0,2,0,1]},{option:'COLZ'}])
    assert.notEqual(prepare(new Node('div'),input,{...settings,...update},plot).plot,plot);
  const above = data([1,0,0,0, 0,21,1,0]);
  const changed = prepare(new Node('div'),above,settings,plot);
  assert.notEqual(changed.plot,plot);
  assert.match(changed.plot.text(),/0\.5 50/);
  const zeros = data(new Array(8).fill(0));
  const blank = prepare(new Node('div'),zeros,{...settings,option:'COLZ'});
  assert(!blank.plot.children[0].pixels.some(Boolean));
});

test('JSROOT fallback if 2D canvas is unavailable or map uses variable bin widths',()=>{
  const plot = new Node('div'), h = data([1,2,0,1, 3,2,1,0]);
  const fallback = vm.runInNewContext(source+';prepareCanvasMap',{document:{createElement:tag=>new Node(tag)}});
  assert.equal(fallback(plot,h,settings),null);
  h.fXaxis.fXbins = [-2,-.5,0,1,2];
  assert.equal(prepare(plot,h,settings),null);
  assert.equal(plot.children.length,0);
});
