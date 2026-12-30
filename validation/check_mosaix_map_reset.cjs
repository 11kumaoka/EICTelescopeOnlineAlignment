// Usage: node validation/check_mosaix_map_reset.cjs SNAPSHOTS [SCREENSHOT.png]
// Uses two saved ROOT snapshots without modifying their published index.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright');

async function main() {
  const [directory, screenshot] = process.argv.slice(2);
  const files = fs.readdirSync(directory).filter(f => /^snapshot_\d+\.root$/.test(f)).sort();
  assert(files.length >= 2);
  const server = spawn('python3', ['-Bu', 'visualization/mosaix/server.py', '--port', '0',
    '--snapshots', directory], {stdio:['ignore','pipe','inherit']});
  let browser;
  try {
    const [line] = await Promise.race([once(server.stdout,'data'),once(server,'exit').then(() => {
      throw Error('Server did not start');
    })]);
    browser = await chromium.launch({channel:'chrome'});
    const page = await browser.newPage({viewport:{width:1600,height:1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    let index;
    await page.route('**/latest.json', route => route.fulfill(index ? {json:index} : {status:404}));
    await page.goto(line.toString().trim());
    await page.click('#toggle');
    const [first,last] = await page.evaluate(async names => Promise.all(names.map(async name => {
      const file = await JSROOT.openFile(await (await fetch('/'+name)).arrayBuffer());
      return JSON.parse((await file.readObject('snapshot_metadata')).fString);
    })), [files[0],files.at(-1)]);
    assert(last.timeframes > first.timeframes, 'Need snapshots with different TF counts');
    const click = async selector => {
      await page.click(selector);
      await page.waitForSelector('#refresh:enabled');
      assert(await page.isHidden('#notice'), await page.textContent('#notice'));
    };
    async function verify(start) {
      await page.waitForSelector('#refresh:enabled');
      const counts = await page.locator('#active article[data-hist]').evaluateAll(nodes =>
        Object.fromEntries(nodes.map(node => [node.dataset.hist,node.querySelector('.count')?.textContent])));
      assert.equal(Object.keys(counts).length, await page.getAttribute('#plots','data-view') === 'hits' ? 6 : 10);
      for (const name of Object.keys(counts)) {
        const value = index.entries[name];
        if (!/^(hit_xy_|corr_)/.test(name) || name.includes('_pair') || counts[name] === 'Inactive') continue;
        const delta = start && /^(hit_xy_|corr_)/.test(name) ? start.entries[name] : 0;
        assert.equal(Number(counts[name]?.split(' ')[0].replaceAll(',','')),value-delta,name);
      }
      assert.equal(await page.isVisible('#map-range'),!!start);
      assert.equal(await page.textContent('#mode'),'Paused');
      assert.equal(await page.locator('#summary dd').nth(3).textContent(),index.timeframes.toLocaleString('en-US'));
      console.log(index.snapshot_id, start ? await page.textContent('#map-range span') : 'cumulative');
    }
    index = first;
    await click('#toggle');
    await click('#toggle');
    await verify();
    await click('#reset-maps');
    await verify(first);
    index = last;
    await click('#refresh');
    await click('[data-tab=correlations]');
    assert.equal(await page.locator('#active .correlations').first().getAttribute('data-snapshot'), String(first.snapshot_id));
    await click('#refresh');
    await verify(first);
    await page.click('[data-tab=hits]');
    await verify(first);
    if (screenshot) await page.screenshot({path:screenshot});
    await click('#reset-maps');
    if (Object.keys(last.entries).some(key => key.includes('_pair'))) {
      await click('[data-tab=correlations]');
      await page.selectOption('#pairs','reference');
      await page.waitForSelector('#refresh:enabled');
      for (const layer of [0,1,2,3,4,5]) {
        if (!(last.active_layer_mask & (1 << layer))) continue;
        await page.selectOption('#reference',String(layer));
        await page.waitForSelector('#refresh:enabled');
        assert(await page.isHidden('#notice'), await page.textContent('#notice'));
        const sheet = page.locator('#active .correlations:not([hidden])');
        assert.equal(await sheet.getAttribute('data-snapshot'),String(last.snapshot_id));
        assert.equal(await sheet.locator('.count').count(),10);
        for (const value of await sheet.locator('.count').allTextContents())
          assert(['Inactive','0 entries'].includes(value), value);
      }
      await page.selectOption('#reference',String(last.reference_layer));
      await page.waitForSelector('#refresh:enabled');
      await page.selectOption('#pairs','adjacent');
      await page.click('[data-tab=hits]');
    }
    await verify(last);
    await click('#cumulative');
    await verify();
    // Resume polling with a baseline. The next publication must remain a delta.
    index = first;
    await click('#reset-maps');
    await page.selectOption('#interval','1');
    await click('#toggle');
    index = last;
    await page.waitForSelector('#active[data-snapshot="' + last.snapshot_id + '"]', {state:'attached'});
    await page.click('#toggle');
    await verify(first);
    assert.deepEqual(errors,[]);
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}
main().catch(err => { console.error(err); process.exitCode = 1; });
