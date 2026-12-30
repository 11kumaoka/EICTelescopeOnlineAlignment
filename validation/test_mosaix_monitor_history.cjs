// Run with node --test. Exercise deferred rendering and the compact live feed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Node {
  children = [];
  dataset = {};
  style = {};
  textContent = '';
  append(...items) { this.children.push(...items); }
  add(item) { this.append(item); }
  replaceChildren(...items) { this.children = items; }
  get firstElementChild() { return this.children[0]; }
  get childElementCount() { return this.children.length; }
  querySelectorAll() { return []; }
  setAttribute(name, value) { this[name] = value; }
  text() { return [this.textContent, ...this.children.map(c => c.text())].join(' '); }
}

function dashboard() {
  const plots = new Node(), panel = new Node(), listeners = {};
  const document = {
    createElement: () => new Node(), createElementNS: () => new Node(),
    getElementById: key => ({'set-alignment':panel, plots})[key],
    addEventListener: (type, fn) => (listeners[type] ??= []).push(fn),
    dispatchEvent: event => listeners[event.type]?.forEach(fn => fn(event))
  };
  const context = vm.createContext({document, Option:Node, CustomEvent:class {
    constructor(type, {detail}) { Object.assign(this, {type, detail}); }
  }});
  const source = fs.readFileSync(path.join(__dirname, '../visualization/mosaix/set_alignment.js'), 'utf8');
  vm.runInContext(source, context);
  return {plots, panel, document, update:context.setAlignmentView(panel, false), render:context.renderStableResiduals};
}

test('Tracks receives the current set without building the hidden Alignment page', () => {
  const {plots, panel, document, update} = dashboard();
  const seen = [];
  document.addEventListener('mosaix-set-run', e => seen.push(e.detail));
  plots.dataset.view = 'tracks';
  const run = {run_id:'r', run_number:93, state:'RUNNING', sets:[]};
  update({enabled:true, runs:[run]});
  assert.equal(panel.childElementCount, 0);
  assert.equal(seen[0], run);
  update({enabled:true, runs:[{...run, run_number:94}]});
  plots.dataset.view = 'alignment';
  document.hidden = true;
  document.dispatchEvent({type:'mosaix-view'});
  assert.equal(panel.childElementCount, 0);
  document.hidden = false;
  document.dispatchEvent({type:'mosaix-view'});
  assert.match(panel.text(), /Track sets · Run 94/);
  assert.doesNotMatch(panel.text(), /Run 93/);
  const old = panel.firstElementChild;
  document.dispatchEvent({type:'mosaix-view'});
  assert.equal(panel.firstElementChild, old);
});

test('aggregate residuals show the same units, totals, flow bins and availability as archived rows', () => {
  const {render} = dashboard();
  const h = {count:2, sum:0, sum_squares:20000, bins:Array(402).fill(0)};
  h.bins[0] = h.bins[401] = 1;
  const layers = {x:Array(6).fill(h), y:Array(6).fill(h)};
  const row = {status:'STABLE', calibration_id:'c'};
  const run = {run_id:'r', run_number:93, sets:[row, row, row],
    residual_summary:{ready:2, revision:'a', histograms:layers}};
  const live = new Node(), archive = new Node();
  render(live, run);
  const old = live.firstElementChild;
  render(live, {...run, state:'RUNNING'});
  assert.equal(live.firstElementChild, old);
  assert.match(live.text(), /2 \/ 3 stable sets/);
  assert.match(live.text(), /Mean 0.000 · σ 100.000/);
  assert.match(live.text(), /Underflow 1 · Overflow 1/);
  const one = side => {
    const bins = Array(402).fill(0);
    bins[side < 0 ? 0 : 401] = 1;
    const entries = Array(6).fill({count:1,sum:side*100,sum_squares:10000,bins});
    return {...row, stable_residuals:{x:entries, y:entries}};
  };
  render(archive, {...run, sets:[one(-1),one(1),row], residual_summary:undefined});
  assert.equal(archive.text(), live.text());
  render(live, {...run, residual_summary:{ready:2, revision:'b', histograms:{x:[],y:[]}}});
  assert.match(live.text(), /No verified final residual histograms/);
  render(live, {...run, run_number:94});
  assert.match(live.text(), /Run 94/);
});
