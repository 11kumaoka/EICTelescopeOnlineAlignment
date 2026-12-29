const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../visualization/mosaix/statistics.js'), 'utf8');
const totals = vm.runInNewContext(source + '\ntrackSetStatistics');

test('Statistics counts re-tracked corrections and only the final STABLE tracks', () => {
  const update = {status:'update', resolved:100, tracks:50};
  const stable = {status:'stable', resolved:150, tracks:80};
  const rows = totals([
    {set_id:0, status:'ITERATING', history:[update, update]},
    {set_id:1, status:'STABLE', history:[update, stable]},
    {set_id:2, status:'GEOMETRY_CONVERGED', history:[stable]},
    {set_id:3, status:'STABLE', history:[stable]},
    {set_id:4, status:'INCOMPLETE', history:[]}
  ]);
  assert.deepEqual(rows.map(r => [r.set_id, r.updates, r.stable, r.resolved, r.accepted]), [
    [0, 1, 0, null, null], [1, 2, 1, 150, 80], [2, 2, 1, 150, 80],
    [3, 2, 2, 300, 160], [4, 2, 2, 300, 160]
  ]);
});
