// Verify DAQ labels against a real Plane 06 reconstruction, including the active L5.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright');

async function main() {
  const [run, output] = process.argv.slice(2);
  fs.mkdirSync(output);
  const args = ['-Bu','visualization/mosaix/server.py','--port','0',
                '--snapshots',path.join(run,'snapshots'),'--alignment-run',run,
                '--window-log',path.join(run,'builder/subtf-windows.jsonl')];
  const server = spawn('python3',args,{stdio:['ignore','pipe','inherit']});
  let browser;
  try {
    const [url] = await Promise.race([once(server.stdout,'data'),once(server,'exit').then(()=>{
      throw Error('Dashboard server failed');
    })]);
    browser = await chromium.launch({channel:'chrome'});
    const page = await browser.newPage({viewport:{width:1600,height:1000}});
    const errors = [];
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(url.toString().trim());
    await page.waitForSelector('#active',{state:'attached'});
    const ready = () => page.waitForSelector('#refresh:enabled', {state:'attached'});
    const click = async name => {
      await page.click('[data-tab="'+name+'"]');
      await ready();
      assert.equal(await page.getAttribute('#active','data-view'), name);
    };
    const shot = name => page.screenshot({path:path.join(output,name+'.png'),fullPage:true});
    const expected = ['00','01','02','06','03','04'];
    const meta = JSON.parse(fs.readFileSync(path.join(run,'snapshots/latest.json'),'utf8'));
    assert.equal(meta.entries.track_multiplicity,meta.timeframes);
    await click('correlations');
    assert.equal(await page.inputValue('#radius'),'0');
    await page.selectOption('#radius','2');
    await ready();
    if (meta.entries.corr_x_adj0_l1 !== undefined) {
      assert.equal(await page.inputValue('#pairs'),'adjacent');
      for (const radius of ['overlap','0','1','2']) {
        await page.selectOption('#radius',radius);
        await ready();
        assert.equal(await page.locator('#active .correlations').count(), 1);
        const tag = radius==='overlap' ? '' : '_w'+radius;
        assert.deepEqual(await page.locator('#active .correlations:not([hidden]) article').evaluateAll(nodes=>nodes.map(n=>n.dataset.hist)),
          ['x','y'].flatMap(a=>[0,1,2,3,4].map(i=>'corr_'+a+tag+'_adj'+i+'_l'+(i+1))));
      }
      await shot('adjacent');
      await page.selectOption('#pairs','reference');
      await ready();
      await page.waitForSelector('#active [data-hist="corr_x_w2_ref0_l3"]');
    }
    for (const [view,hist] of [['correlations','corr_x_w2_ref0_l3'],['quality','delta_time_ref0_l3'],
                               ['hits','hit_xy_l3'],['tracks','residual_x_l3']]) {
      await click(view);
      const title = page.locator('#active [data-hist="'+hist+'"] strong').first();
      await title.waitFor();
      assert.match(await title.textContent(),/P(?:lane )?06.*L3/);
      if (view==='tracks') {
        for (const key of ['tracks_per_timeframe','mean_tracks_per_timeframe']) {
          const card = page.locator('#active [data-hist="'+key+'"]');
          assert.equal(await card.locator('.count').textContent(),meta.timeframes.toLocaleString('en-US')+' entries');
          assert.match(await card.locator('svg.root_canvas').textContent(),/Parent Timeframe ID/);
        }
      }
      if (view==='hits')
        assert.deepEqual(await page.locator('#active .hits .card-head strong').allTextContents(),
                         expected.map((p,i)=>'Plane '+p+' (L'+i+')'));
      await shot(view);
    }
    await click('quality');
    await page.waitForSelector('#subtf svg');
    assert.deepEqual((await page.locator('#subtf button').allTextContents()).map(s=>s.split(' · ')[0]),
                     expected.map(p=>'P'+p));
    await shot('subtf');
    await click('alignment');
    await page.waitForSelector('#fits .fit-list button');
    await page.waitForSelector('#geometry .geometry-log tr[data-version="1"]');
    for (const id of ['#fits','#geometry','#active .alignment']) {
      const text = await page.textContent(id);
      assert.match(text,/P06 · L3/);
      assert.match(text,/P04 · L5/);
      assert.doesNotMatch(text,/P05 ·/);
    }
    await shot('alignment');
    assert.deepEqual(errors,[]);
    console.log('DAQ plane order, hits, correlations, windows, residuals, fits and geometry passed');
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
