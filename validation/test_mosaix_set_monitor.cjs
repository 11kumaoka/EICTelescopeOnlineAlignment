// Exercise the exported page and the live panel with the same synthetic fixture and no network.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Node {
  constructor(tag) { this.tag = tag; }
  children = [];
  dataset = {};
  textContent = '';
  querySelectorAll() { return []; }
  setAttribute(key, value) { this[key] = value; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  add(option) { this.append(option); }
  get childElementCount() { return this.children.length; }
  all() { return [this, ...this.children.flatMap(n => n.all())]; }
  text() { return this.all().map(n => n.textContent).join(' '); }
  table(name) { return this.all().find(n => n['aria-label'] === name); }
  click(label) { this.all().find(n => n.tag === 'button' && n.textContent === label).onclick(); }
}

function report() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'set-monitor-'));
  const file = path.join(tmp, 'demo.html');
  try {
    execFileSync('python3', ['-B', '-m', 'validation.test_mosaix_set_monitor', '--demo', file],
      {cwd:path.join(__dirname, '..')});
    const html = fs.readFileSync(file, 'utf8');
    return {script:html.match(/<script>([\s\S]*?)<\/script>/)[1],
      textContent:html.match(/id="set-summary">(.*?)<\/script>/)[1]};
  } finally { fs.rmSync(tmp, {recursive:true, force:true}); }
}

const source = report();
function panel(offline) {
  const root = new Node('section');
  const document = {createElement:tag => new Node(tag),
    getElementById:id => id === 'set-alignment' ? root : (offline ? source : null),
    addEventListener(name, fn) { assert.equal(name, 'DOMContentLoaded'); fn(); }};
  vm.runInNewContext(source.script, {document, Option:Node, pollAlignment(url, target, label, fn) {
    assert.ok(!offline);
    assert.equal(url, '/set_alignment.json');
    assert.equal(root, target);
    root.update = fn;
  }});
  return root;
}

test('saved report selects iterations, rejection reasons and stable calibrations with units', () => {
  const root = panel(true);
  assert.match(root.text(), /2 \/ 3 stable/);
  assert.match(root.text(), /Peak 3 MiB/);
  assert.match(root.text(), /Outlier 11 · Non-finite derivative 3/);
  assert.match(root.text(), /Initial selection 100/);
  assert.match(root.text(), /Initial · example-0/);
  root.table('Track sets').click('#1');
  assert.match(root.text(), /Insufficient validation gain/);
  assert.equal(root.table('Stable geometry'), undefined);
  root.table('Track sets').click('#0');
  root.table('Iterations').click('#1');
  assert.match(root.table('Fit corrections').text(), /L0 — 12 \/ 1 -25 \/ 2 —/);
  const layer = root.all().find(n => n.tag === 'select');
  layer.selectedIndex = 4;
  layer.onchange();
  const history = root.table('Stable geometry history').text();
  assert.match(history, /410.000000.*0.4.*example-2/);
  assert.doesNotMatch(history, /#1/);
});

test('accepted parent TFs and six-layer TFs are distinct and old reports still render', () => {
  const root = panel(false);
  const feed = JSON.parse(source.textContent);
  const step = feed.runs[0].sets.at(-1).history[0];
  step.quality = {parent_tfs:100, common_tfs:2};
  root.update(feed);
  assert.match(root.text(), /Accepted parent TFs 100 · Six-layer TFs 2/);
  delete step.quality.parent_tfs;
  root.update(feed);
  assert.match(root.text(), /Six-layer TFs 2/);
  assert.doesNotMatch(root.text(), /Accepted parent TFs/);
});

test('live feed hides on older runs and pins a set across progress updates', () => {
  const root = panel(false);
  root.update({enabled:false, runs:[]});
  assert.equal(root.hidden, true);
  const feed = JSON.parse(source.textContent), run = feed.runs[0];
  root.update(feed);
  assert.equal(root.hidden, false);
  root.table('Track sets').click('#1');
  run.sets.push({set_id:3, status:'QUEUED', history:[]});
  root.update(feed);
  assert.match(root.text(), /Set #1/);
  root.click('Follow latest');
  assert.match(root.text(), /Set #3/);
  assert.match(root.text(), /No iterations recorded/);
  run.sets = [];
  run.state = 'RUNNING';
  root.update(feed);
  assert.match(root.text(), /Waiting for the first track set/);
});

test('long runs page backwards and retain the selected set when another arrives', () => {
  const root = panel(false), feed = JSON.parse(source.textContent), run = feed.runs[0];
  run.sets = Array.from({length:105}, (_, i) => ({set_id:i, status:'QUEUED', history:[]}));
  root.update(feed);
  assert.equal(root.table('Track sets').childElementCount, 51);
  root.click('Older');
  assert.match(root.text(), /Set #54/);
  run.sets.push({set_id:105, status:'QUEUED', history:[]});
  root.update(feed);
  assert.match(root.text(), /Set #54/);
  root.click('Newer');
  assert.match(root.text(), /Set #105/);
});
