// Usage: node validation/check_event_dashboard.cjs RUN SCREENSHOT.png
// The run must contain resolved tracks and matching child audit records.
const assert = require('node:assert/strict');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright');

async function check(run, screenshot) {
  const server = spawn('python3', ['-Bu','visualization/mosaix/server.py','--port','0',
    '--snapshots',path.join(run,'snapshots')], {stdio:['ignore','pipe','inherit']});
  let browser;
  try {
    const [line] = await once(server.stdout, 'data');
    const url = line.toString().trim();
    browser = await chromium.launch({channel:'chrome'});
    const page = await browser.newPage({viewport:{width:1400,height:1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(url);
    await page.click('#toggle');
    await page.click('[data-tab=events]');
    await page.waitForSelector('#events svg');
    const data = await (await page.request.get(url+'events.json')).json();
    const index = await (await page.request.get(url+'events.json?recent=10')).json();
    const current = data.events.findLast(e=>e.tracks.length);
    const streams = data.final?.status === 'ready' ? [[data,index],[data.final,index.final]] : [[data,index]];
    for (const [full,compact] of streams) {
      assert.equal(compact.events.length,full.events.length);
      assert.deepEqual(compact.events.slice(-10),full.events.slice(-10));
    }
    const id = e => [e.run,e.tf,e.event].join('/');
    const choice = page.locator('#events select');
    if (data.final?.status === 'ready' && data.final.events.length) {
      const rows = data.final.events;
      const first = rows.findLast(e=>e.tracks.length) ?? rows.at(-1);
      assert.equal(await choice.inputValue(),id(first));
      assert((await page.locator('.event-info').textContent()).includes(first.calibration));
      const paired = rows.findLast(e=>e.acquisitionEvent != null);
      if (paired) {
        await choice.selectOption(id(paired));
        await page.click('#event-acquisition');
        assert.equal(await choice.inputValue(),id({...paired,event:paired.acquisitionEvent}));
        await page.click('#event-final');
        await page.waitForSelector('.event-load', {state:'hidden'});
        assert.equal(await choice.inputValue(),id(paired));
        assert.equal(await page.locator('#event-y g line').count(),paired.tracks.length);
      }
      await page.click('#event-acquisition');
      await page.click('#event-track');
    }
    assert.equal(await choice.inputValue(),id(current));
    for (const axis of ['y','z']) {
      const projection = page.locator('#event-'+axis);
      assert(await projection.isVisible());
      assert.equal(await projection.locator('circle[fill="#006bff"]').count(),current.raw.length);
      assert.equal(await projection.locator('circle[fill=none]').count(),
        current.tracks.flatMap(t=>t.clusters).length);
      assert.equal(await projection.locator('g line').count(),current.tracks.length);
      assert(await page.locator('#event-d'+axis).isVisible());
    }
    await page.click('#event-xy');
    assert(await page.locator('#event-z').isHidden());
    await page.click('#event-xz');
    assert(await page.locator('#event-y').isHidden());
    await page.click('#event-both');
    assert.equal(await page.locator('#events .event-details table').count(),current.tracks.length);
    assert(await page.isHidden('#refresh'));
    await page.mouse.move(0,0);
    await page.screenshot({path:screenshot,fullPage:true});
    await page.click('#event-last');
    assert.equal(await choice.inputValue(),id(data.events.at(-1)));
    await page.click('#event-back');
    assert.equal(await choice.inputValue(),id(data.events.at(-2)));
    await page.click('#event-next');
    await page.click('#event-track');
    assert.equal(await choice.inputValue(),id(current));
    // Browse an old event while paused. Its CKF details come from the
    // snapshot that populated the selector, not a fresh copy of the tail.
    const old = index.events.find(e=>e.detail && !e.example);
    if (old) {
      await choice.selectOption(id(old));
      await page.waitForSelector('.event-load', {state:'hidden'});
      const original = data.events.find(e=>id(e)===id(old));
      assert.equal(await page.locator('#event-y circle[fill="#006bff"]').count(),original.raw.length);
      assert.equal(await page.locator('#events .event-details table').count(),original.tracks.length);
    }
    // Replay a changed tail while the user is inspecting a previous event.
    await page.click('#event-last');
    await page.click('#event-back');
    const pinned = await choice.inputValue();
    const incoming = {...data.events.at(-1), tf:data.events.at(-1).tf+1};
    const updated = {...data, events:[...data.events.slice(1), incoming]};
    await page.route('**/events.json?recent=10', route => route.fulfill({json:updated}));
    await page.click('#toggle');
    await page.waitForFunction(value => document.querySelector('#events select').lastElementChild.value === value, id(incoming));
    assert.equal(await choice.inputValue(),pinned);
    await page.click('#event-last');
    assert.equal(await choice.inputValue(),id(incoming));
    await page.click('[data-tab=hits]');
    assert(await page.isHidden('#events'));
    assert.deepEqual(errors,[]);
    console.log('Event display passed',id(current),current.raw.length,'raw hits',current.tracks.length,'tracks');
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}
check(...process.argv.slice(2)).catch(error=>{console.error(error);process.exitCode=1;});
