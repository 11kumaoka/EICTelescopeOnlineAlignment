// No browser, acquisition, network or ROOT required.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Element {
  children = [];
  dataset = {};
  querySelectorAll() { return []; }
  setAttribute(k, v) { this[k] = v; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  all() { return [this, ...this.children.flatMap(child => child.all())]; }
  text() { return this.all().map(el => el.textContent).join(' '); }
}

function dashboard(standalone = false) {
  const requests = [], panel = new Element();
  const context = vm.createContext({
    document: {createElement: () => new Element(), getElementById() {}, addEventListener() {},
      createElementNS: (_, tag) => Object.assign(new Element(), {tag})},
    pollAlignment: (url, target, label, render) => requests.push({url, render})
  });
  const script = fs.readFileSync(path.join(__dirname, '../visualization/mosaix/set_alignment.js'), 'utf8');
  vm.runInContext(script, context);
  return {panel, requests, update:context.setAlignmentView(panel, standalone)};
}

const run = {run_id:'test', sets:[], state:'RUNNING'};
const backlog = {run_id:'test', retention:'segmented', jobs:2, active_sets:2, queued_sets:3,
  pending_tf:91400, acquired_tf:91450, finalized_tf:50, contiguous_tf:0, forming_tracks:68, target_tracks:100,
  peak_queued_sets:4, oldest_wait_s:65, buffered_bytes:2**20, released_bytes:2**30, free_bytes:null,
  history:[0, 2, 5].map(t => ({elapsed_s:t, queued_sets:t, active_sets:2, pending_tf:t*10, buffered_bytes:t}))};

test('backlog refresh does not redraw alignment plots or follow another run', () => {
  const {panel, update, requests} = dashboard();
  update({enabled:true, live_backlog:true, runs:[run]});
  const summary = panel.children[1];
  const [{url, render}] = requests;
  assert.equal(url, '/set_alignment.json?backlog=1');
  render({runs:[backlog]});
  assert.match(panel.text(), /Queued sets 3 Oldest wait 1 min 5 s/);
  assert.match(panel.text(), /Active sets 2 \/ 2/);
  assert.match(panel.text(), /Pending TF 91,400/);
  assert.match(panel.text(), /Finalized from start · 0 TF/);
  assert.match(panel.text(), /68 \/ 100 tracks/);
  assert.match(panel.text(), /1 GiB released/);
  assert.match(panel.text(), /Disk free · —/);
  const paths = panel.all().filter(el => el.tag === 'path');
  assert.equal(paths.length, 4);
  assert.match(paths[0].d, /H104.0V.*H260.0V/);
  render({runs:[{...backlog, queued_sets:0, oldest_wait_s:null}]});
  assert.match(panel.text(), /Queued sets 0 Oldest wait —/);
  assert.equal(summary, panel.children[1]);
  update({enabled:true, live_backlog:true, runs:[{...run, run_id:'other'}]});
  assert.equal(requests.length, 1);
  assert.doesNotMatch(panel.text(), /Queued sets/);
});

test('standalone and archived reports render the final sample without polling', () => {
  for (const standalone of [false,true]) {
    const {panel, update, requests} = dashboard(standalone);
    update({enabled:true, runs:[{...run, backlog:{...backlog, retention:'retained', history:[]}}]});
    assert.equal(requests.length, 0);
    assert.match(panel.text(), /MXTF input retained/);
    assert.doesNotMatch(panel.text(), /NaN|undefined/);
    update({enabled:true, runs:[run]});
    assert.doesNotMatch(panel.text(), /Queued sets/);
  }
});
