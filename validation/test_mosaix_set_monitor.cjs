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
  style = {};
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
function panel(offline, notify) {
  const root = new Node('section');
  const document = {dispatchEvent:notify, createElement:tag => new Node(tag), createElementNS:(_, tag) => new Node(tag),
    getElementById:id => id === 'set-alignment' ? root : (offline ? source : null),
    addEventListener(name, fn) { assert.equal(name, 'DOMContentLoaded'); fn(); }};
  class CustomEvent { constructor(type, {detail}) { Object.assign(this, {type,detail}); } }
  root.renderResiduals = vm.runInNewContext(source.script + '\nrenderStableResiduals', {document, CustomEvent, Option:Node, pollAlignment(url, target, label, fn) {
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
  assert.match(root.text(), /No verified final residual histograms available/);
  assert.doesNotMatch(root.table('Iterations').text(), /RMS/);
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
  const layer = root.all().find(n => n.tag === 'select' && n['aria-label'] === 'Layer');
  layer.selectedIndex = 4;
  layer.onchange();
  const history = root.table('Stable geometry history').text();
  assert.match(history, /410.000000.*0.4.*example-2/);
  assert.doesNotMatch(history, /#1/);
});

test('accepted parent TFs and full-track TFs are distinct and old reports still render', () => {
  const root = panel(false);
  const feed = JSON.parse(source.textContent);
  const step = feed.runs[0].sets.at(-1).history[0];
  step.residual_um = 12345.67;
  step.quality = {parent_tfs:100, common_tfs:2};
  root.update(feed);
  assert.doesNotMatch(root.text(), /RMS|12345\.67/);
  assert.match(root.text(), /Accepted parent TFs 100 · TFs with all tracking layers 2/);
  delete step.quality.parent_tfs;
  root.update(feed);
  assert.match(root.text(), /TFs with all tracking layers 2/);
  assert.doesNotMatch(root.text(), /Accepted parent TFs/);
  feed.runs[0].sets = feed.runs[0].sets.filter(s => s.status !== 'STABLE');
  root.update(feed);
  assert.match(root.text(), /0 \/ 1 stable/);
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

function graph(root, name) {
  const svg = root.all().find(n => n.tag === 'svg' && n['aria-label'] === name + ' by track set');
  assert.ok(svg, name);
  return svg.all().filter(n => n.tag === 'circle');
}

function select(root, name, i) {
  const field = root.all().find(n => n.tag === 'select' && n['aria-label'] === name);
  assert.ok(field, name);
  field.selectedIndex = i;
  field.onchange();
}

test('legacy report plots only the available mean ratios and limited moves, never rejected zeros', () => {
  const root = panel(true);
  assert.equal(root.all().filter(n => n.tag === 'svg').length, 7);
  assert.match(root.text(), /Mean χ² unavailable/);
  assert.equal(graph(root, 'Mean χ²/NDF').length, 4);
  assert.equal(graph(root, 'ΔX (µm)').length, 0);
  assert.equal(graph(root, 'ΔY (µm)').length, 6);
  assert.equal(graph(root, 'ΔZ (µm)').length, 6);
  assert.equal(graph(root, 'ΔRx (mrad)').length, 0);
  assert.ok(graph(root, 'ΔY (µm)').every(p => p['data-set'] === 0 && p['data-iteration'] === 1));
});

test('changing physical layouts redraws all layer corrections and resets a missing selection', () => {
  const root = panel(false);
  for (const n of [7, 4, 5, 6]) {
    const feed = JSON.parse(source.textContent), run = feed.runs[0];
    run.layer_count = n;
    const resize = rows => Array.from({length:n}, (_, i) => rows[i] ?? rows[0]);
    for (const set of run.sets) {
      if (set.positions) set.positions = resize(set.positions);
      for (const step of set.history) {
        if (step.delta) step.delta = resize(step.delta);
      }
    }
    root.update(feed);
    assert.equal(graph(root, 'ΔY (µm)').length, n);
    const field = root.all().find(el => el.tag === 'select' && el['aria-label'] === 'Layer');
    assert.equal(field.childElementCount, n);
    if (n === 4) assert.equal(field.selectedIndex, 0);
    select(root, 'Layer', n - 1);
    assert.match(root.table('Stable geometry history').text(), /example-2/);
  }
});

test('track set scatter shows raw, normalized or layer means, iterations, stable and provisional results', () => {
  const root = panel(false), feed = JSON.parse(source.textContent), run = feed.runs[0];
  const [a,b] = run.sets;
  b.candidate_iteration = 1;
  b.positions = a.positions;
  b.history[0].quality = {geometry_converged:true, downweighted_tracks:14, common_tfs:90};
  for (const row of run.sets) for (const step of row.history) {
    step.mean_chi2 = step.iteration === 1 ? 20 : 12;
    step.layer_chi2 = [1,2,3,4,null,6];
    step.proposal = Array.from({length:6}, (_, i) => [0.3, -0.05 * i, .002, .001, -.002, null]);
  }
  root.update(feed);
  const mean = graph(root, 'Mean χ² per track');
  assert.equal(mean.length, 4);
  assert.equal(mean[0].cx, mean[1].cx);
  assert.equal(mean[0].fill, 'none');
  assert.equal(mean[1].fill, '#0959ec');
  assert.equal(mean[2].fill, 'none');
  assert.equal(mean[3].fill, '#0959ec');
  assert.match(mean[0].text(), /v1 · Mean χ² per track 20/);
  mean[0].onclick();
  assert.match(root.table('Fit corrections').text(), /L0 — 0 \/ 1 2 \/ 2/);
  assert.match(root.table('Geometry step after limits').text(), /L0 .*12 -25/);
  assert.equal(graph(root, 'ΔX (µm)').length, 12);
  assert.equal(graph(root, 'ΔRz (mrad)').length, 0);
  assert.match(graph(root, 'ΔRy (mrad)')[0].text(), /ΔRy \(mrad\) -2/);
  const ys = graph(root, 'ΔY (µm)');
  assert.ok(ys.every(n => parseFloat(n.cy) >= 50));
  assert.equal(new Set(ys.map(p => p.stroke)).size, 6);
  select(root, 'Iteration', 1);
  assert.equal(graph(root, 'ΔX (µm)').length, 6);
  select(root, 'Metric', 2);
  assert.match(graph(root, 'L0 · Mean hit χ²')[0].text(), /Mean hit χ² 1/);
  select(root, 'Metric', 1);
  graph(root, 'Mean χ²/NDF')[2].onclick();
  assert.match(root.table('Track sets').text(), /NOT CONVERGED · Provisional v1/);
  assert.match(root.text(), /Saved provisional geometry · v1 · Not inherited/);
  assert.match(root.table('Provisional geometry').text(), /410.000000.*0.4/);
  assert.equal(root.table('Stable geometry'), undefined);
  assert.doesNotMatch(root.table('Stable geometry history').text(), /#1/);
  assert.match(root.text(), /Geometry within tolerance · Quality not approved · Downweighted tracks 14/);
  delete a.history[1].mean_chi2;
  const other = panel(false);
  other.update(feed);
  assert.equal(graph(other, 'Mean χ²/NDF').length, 4);
  select(other, 'Metric', 0);
  assert.equal(graph(other, 'Mean χ² per track').length, 3);
});

test('geometry convergence stays provisional until replay approval, with separate NDF totals', () => {
  const root = panel(false), feed = JSON.parse(source.textContent), run = feed.runs[0];
  const set = run.sets[0], step = set.history.at(-1);
  run.sets = [set];
  run.state = 'RUNNING';
  run.chi2_diagnostic_only = true;
  set.status = 'ITERATING';
  delete set.calibration_id;
  step.stage = 2;
  step.acts_ndf_sum = 1176;
  step.quality = {geometry_converged:true, common_tfs:98, mille_ndf_sum:784, chi2_ndf:301.5,
    cv_rms_gain_um:-0.3, cv_rms_se_um:0.1, sigma_scale:8.2, pede_status:'1', warning:'bad measurements'};
  root.update(feed);
  assert.match(root.table('Track sets').text(), /ITERATING/);
  assert.match(root.text(), /Alignment χ² is diagnostic only · CKF cut unchanged/);
  assert.match(root.text(), /ACTS \(reported\) 1,176 · Mille \(local fit\) 784/);
  assert.match(root.text(), /Mille χ²\/NDF 301.5/);
  assert.match(root.text(), /Held-out RMS gain -0.3 ± 0.1 µm/);
  assert.match(root.text(), /Pede status 1 · bad measurements · Solver error scale ×8.2/);
  assert.doesNotMatch(root.text(), /Trial only|Validation gain/);
  set.status = 'GEOMETRY_CONVERGED';
  root.update(feed);
  assert.match(root.table('Iterations').text(), /X Y Z Rx .*GEOMETRY CONVERGED/);
  assert.doesNotMatch(root.table('Iterations').text(), /STABLE/);
  assert.match(root.text(), /Awaiting final verification/);
  const marker = () => graph(root, 'Mean χ²/NDF').at(-1);
  assert.equal(marker().fill, 'none');
  assert.match(marker().text(), /geometry converged/);
  set.calibration_id = 'saved';
  set.candidate_iteration = 2;
  step.status = 'geometry_converged';
  root.update(feed);
  assert.match(root.table('Track sets').text(), /GEOMETRY CONVERGED · Provisional v2/);
  assert.match(root.text(), /Not approved for later sets/);
  assert.ok(root.table('Provisional geometry'));
  assert.equal(root.table('Stable geometry history'), undefined);
  assert.equal(marker().fill, 'none');
  step.status = 'stable';
  set.status = 'STABLE';
  delete set.candidate_iteration;
  root.update(feed);
  assert.match(root.table('Iterations').text(), /STABLE/);
  assert.ok(root.table('Stable geometry history'));
  assert.equal(marker().fill, '#0959ec');
  delete run.chi2_diagnostic_only;
  root.update(feed);
  assert.match(root.text(), /Trial only · Error scale ×8.2/);
  assert.doesNotMatch(root.text(), /diagnostic only/);
});

test('residuals merge only verified final replays and clear on a run switch', () => {
  const messages = [], tracks = new Node('section');
  let render;
  const root = panel(false, ev => {
    messages.push(ev);
    if (ev.type === 'mosaix-set-run') render(tracks, ev.detail);
  });
  render = root.renderResiduals;
  const feed = JSON.parse(source.textContent), run = feed.runs[0];
  const [a, provisional, b] = run.sets;
  function hist(value, n) {
    const bins = Array(402).fill(0);
    bins[Math.min(401,Math.max(0,Math.floor((value + 100) * 2) + 1))] = n;
    return {count:n, sum:n*value, sum_squares:n*value**2, bins};
  }
  function residuals(v, n) {
    return {x:Array.from({length:6}, (_,i) => hist(v+i,n)),
            y:Array.from({length:6}, (_,i) => hist(-v-i,n))};
  }
  run.chi2_diagnostic_only = true;
  a.stable_residuals = residuals(1, 3);
  b.stable_residuals = residuals(5, 1);
  a.stable_residuals.x[5] = hist(-101, 3);
  b.stable_residuals.x[5] = hist(100, 1);
  provisional.status = 'GEOMETRY_CONVERGED';
  provisional.stable_residuals = residuals(60, 800);
  provisional.calibration_id = 'held';
  run.sets.push({...a,set_id:3,calibration_id:'',stable_residuals:residuals(55, 900)},
    {...a,set_id:4,calibration_id:'bad',stable_residuals:{x:[],y:[]}});
  feed.runs.push({...run,run_id:'Other',run_number:94,state:'RUNNING',sets:[provisional]});
  root.update(feed);
  assert.equal(messages.at(-1).type, 'mosaix-set-run');
  assert.equal(messages.at(-1).detail, run);
  assert.doesNotMatch(root.table('Iterations').text(), /RMS/);
  assert.doesNotMatch(root.text(), /Stable residuals/);
  const cards = () => tracks.all().filter(n => n.className === 'set-residual-plot');
  assert.equal(cards().length, 12);
  assert.match(cards()[0].text(), /L0 · Global Y .*4 entries Mean 2.000 · σ 1.732/);
  assert.match(cards()[6].text(), /L0 · Global Z .*4 entries Mean -2.000 · σ 1.732/);
  assert.equal(cards()[0].all().find(n => n.tag === 'path').d, 'M202 0v3h1V0ZM210 0v1h1V0Z');
  assert.match(cards()[5].text(), /Underflow 3 · Overflow 1/);
  assert.ok(!cards()[5].all().some(n => n.tag === 'path'));
  select(root,'Run',1);
  assert.equal(messages.at(-1).detail, feed.runs[1]);
  assert.equal(cards().length, 0);
  assert.match(tracks.text(), /Waiting for the first stable set/);
  root.update({enabled:false,runs:[]});
  assert.equal(messages.at(-1).detail,null);
});

test('set fits show local iterations and one ACTS sum per set, including stable starts from an earlier set', () => {
  const root = panel(false), feed = JSON.parse(source.textContent);
  const sets = feed.runs[0].sets;
  const [a,b,c] = sets;
  a.history[0].mean_chi2 = 18;
  a.history[1].mean_chi2 = 4;
  b.history[0].mean_chi2 = 8;
  c.history[0].mean_chi2 = 3;
  c.history[0].tracks = 50;
  sets.push({set_id:3, status:'INCOMPLETE', selected:13, history:[]});
  root.update(feed);
  assert.match(root.table('Track sets').text(), /Start \(v0\).*Set #0/);
  const trace = () => root.table('Mean χ² per track by alignment iteration').all().filter(n => n.tag === 'circle');
  assert.equal(trace().length, 2);
  assert.notEqual(trace()[0].cx, trace()[1].cx);
  assert.equal(trace()[1].fill, '#0959ec');
  const sum = graph(root, 'Total χ² per track set');
  assert.equal(sum.length, 3);
  assert.match(sum[0].text(), /392 · Stable/);
  assert.equal(sum[1].fill, 'none');
  assert.match(sum[2].text(), /150 · Stable/);
  sum[2].onclick();
  assert.match(root.text(), /Set #2/);
  assert.equal(trace().length, 1);
  select(root, 'Fit set', 0);
  assert.equal(trace().length, 2);
  trace()[0].onclick();
  assert.match(root.text(), /Iteration #1 · Geometry step/);
});

test('displacement plots use the run origin while the detailed fit stays incremental', () => {
  const root = panel(false), feed = JSON.parse(source.textContent);
  const [first, other] = feed.runs[0].sets;
  for (const [i, s] of first.history.entries()) {
    s.stage = 2;
    s.proposal = Array(6).fill([.068, 0, 0, .001, null, null]);
    s.run_proposal = Array(6).fill([i ? -7.471 : -7.539, 0, 0, -.007, null, null]);
  }
  other.history[0].proposal = first.history[0].proposal;
  other.history[0].stage = 2;
  root.update(feed);
  assert.match(root.text(), /Zero = each layer at run start/);
  const xs = graph(root, 'ΔX (µm)');
  assert.equal(xs.length, 6);
  assert.match(xs[0].text(), /ΔX \(µm\) -7471/);
  assert.equal(graph(root, 'ΔRy (mrad)').length, 0);
  assert.match(graph(root, 'ΔRx (mrad)')[0].text(), /-7/);
  xs[0].onclick();
  assert.match(root.table('Fit corrections').text(), /L0 68 \/ 2/);
  select(root, 'Iteration', 1);
  assert.match(graph(root, 'ΔX (µm)')[0].text(), /-7539/);
});
