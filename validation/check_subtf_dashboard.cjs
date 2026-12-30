// Real Chrome, matching Builder logs and ROOT snapshots from check_subtf_windows.
const {chromium} = require('playwright');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function main() {
  const [root, output] = process.argv.slice(2);
  fs.mkdirSync(output);
  const browser = await chromium.launch({channel:process.env.BROWSER_CHANNEL || 'chrome'});
  console.log('Chrome',browser.version());
  try {
    for (const name of ['periodic','hit5','hit6','missing','mismatch']) {
      const run = name==='missing' || name==='mismatch' ? 'hit5' : name;
      const args = ['-Bu','visualization/mosaix/server.py','--port','0','--snapshots',path.join(root,run,'snapshots')];
      if (name!=='missing') args.push('--window-log',path.join(root,name==='mismatch'?'periodic':run,'builder/subtf-windows.jsonl'));
      const server = spawn('python3',args,{stdio:['ignore','pipe','inherit']});
      const page = await browser.newPage({viewport:{width:1500,height:970}});
      const errors = [];
      page.on('pageerror',e=>errors.push(e.message));
      try {
        const [line] = await Promise.race([once(server.stdout,'data'),once(server,'exit').then(()=>{throw Error('Server exit');})]);
        await page.goto(line.toString().trim());
        await page.click('[data-tab=quality]');
        await page.waitForSelector('#refresh:enabled',{state:'attached'});
        await page.waitForSelector('#subtf article');
        assert.equal(await page.getAttribute('#active','data-view'),'quality');
        const meta = JSON.parse(fs.readFileSync(path.join(root,run,'snapshots/latest.json')));
        assert.equal(await page.locator('#active .quality article').count(),1 +
          Number('raw_hits_per_tf_l0' in meta.entries) + Number('pixel_mask_counts' in meta.entries));
        assert.deepEqual(await page.locator('#subtf h3').allTextContents(),['Window Count Distribution','Window Count History']);
        const labels = await page.locator('#subtf button').allTextContents();
        if (run==='hit5') assert.equal(labels[5],'L5 · Inactive');
        if (name==='missing' || name==='mismatch') {
          assert.equal(labels[0],'L0 · Unknown');
          assert.equal(await page.locator('#subtf svg').count(),0);
        } else {
          if (name==='hit5') assert.equal(labels[0],'L0 · 0');
          const count = run==='hit5'?5:6;
          for (const chart of await page.locator('#subtf article').all()) {
            assert.equal(await chart.locator('g[data-layer] path').count(),count);
            assert.ok(await chart.locator('path').evaluateAll(nodes=>nodes.every(n=>n.getAttribute('d').length>0)));
          }
          await page.locator('#subtf').screenshot({path:path.join(output,name+'.png')});
          await page.locator('#subtf button').first().click();
          assert.equal(await page.locator('#subtf g[data-layer="0"]').count(),0);
        }
        await page.click('[data-tab=hits]');
        await page.waitForSelector('#refresh:enabled',{state:'attached'});
        assert.ok(await page.isHidden('#subtf'));
        assert.equal(await page.locator('#active .quality, #active .windows').count(),0);
        assert.equal(await page.locator('#active .hits article').count(),6);
        assert.deepEqual(errors,[]);
        console.log(name,labels.join(', '));
      } catch(e) {
        console.error(await page.textContent('#notice'),errors);
        throw e;
      } finally { await page.close(); server.kill(); }
    }
  } finally { await browser.close(); }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
