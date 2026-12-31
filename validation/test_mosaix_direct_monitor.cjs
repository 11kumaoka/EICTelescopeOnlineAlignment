const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('live and saved direct input clearly identify unavailable builder data without polling', async () => {
  for (const mosaixArchive of [false, true]) {
    const panel = {replaceChildren(...nodes) { this.children = nodes; this.childElementCount = nodes.length; }};
    let polls = 0;
    const context = vm.createContext({
      window: {mosaixDirectMxtf:true, mosaixArchive}, monitorRead() { ++polls; },
      monitorStatus: () => error => assert.ok(!error),
      document: {getElementById: () => panel, createElement: () => ({append(...nodes) { this.children = nodes; }})}
    });
    const script = fs.readFileSync(path.join(__dirname, '../visualization/mosaix/subtf.js'), 'utf8');
    const update = vm.runInContext(script + '\nupdateSubTF', context);
    await update({run_id:'test'});
    const [head] = panel.children;
    assert.equal(panel.children.length, 1);
    assert.equal(head.children[0].textContent, 'Direct MXTF input');
    assert.match(head.children[1].textContent, /acquisition timestamps/);
    await update({run_id:'test'});
    assert.equal(panel.children[0], head);
    assert.equal(polls, 0);
  }
});
