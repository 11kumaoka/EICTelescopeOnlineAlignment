// Chrome integration on Step 1 receipts and an atomic replay with a frozen ROOT snapshot.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright');

const [run, failed, output] = process.argv.slice(2);
if (!output) throw Error('Expected STEP1_RUN FAILED_RUN NEW_OUTPUT');
fs.mkdirSync(output);
const read = file => JSON.parse(fs.readFileSync(file));
const errors = [];
async function visit(browser, roots, check) {
  const args = ['-Bu', 'visualization/mosaix/server.py', '--port', '0', '--snapshots', path.join(run,'snapshots')];
  for (const root of roots) args.push('--alignment-run', root);
  const server = spawn('python3', args, {stdio:['ignore','pipe','inherit']});
  const page = await browser.newPage({viewport:{width:1500,height:1000}});
  try {
    const [url] = await once(server.stdout, 'data');
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(url.toString().trim());
    await page.click('[data-tab=alignment]');
    await page.waitForSelector('#active .alignment');
    await page.waitForSelector('#fits .fit-list button');
    await check(page);
  } finally {
    await page.close();
    server.kill();
  }
}
const capture = async (page, name) => {
  await page.mouse.move(0,0);
  await page.screenshot({path:path.join(output, name+'.png')});
};
async function real(page) {
  const runs = page.locator('[name=fit-run]');
  const select = page.locator('[name=fit-version]');
  const data = await (await page.request.get(new URL('/fits.json',page.url()).href)).json();
  assert.equal(data.runs.length,2);
  const groups = data.runs[0].versions;
  assert.deepEqual(groups.map(g=>g.rows.length),[2,4]);
  const history = page.locator('.chi2-history');
  const audit = new Map(fs.readFileSync(path.join(run, 'tracks.jsonl'), 'utf8').trim().split('\n')
    .map(line => JSON.parse(line)).map(e => [e.tfID + '/' + e.eventID, e.alignmentTracks]));
  const sets = [], means = [];
  for (const g of groups) {
    let total = 0, count = 0;
    for (const b of g.rows.filter(b => b.count === g.size)) {
      const receipt = read(path.join(run, 'mille', 'v'+g.version+'-batch-'+b.sequence+'.complete.json'));
      const sum = receipt.events.reduce((s,e) =>
        s + audit.get(e.tf_id + '/' + e.event_number)[e.track_index].chi2, 0);
      assert(Math.abs(b.chi2_sum - sum) < 1e-7);
      sets.push(sum);
      total += sum;
      count += b.count;
    }
    means.push(total / count);
  }
  assert.equal(await history.locator('[data-geometry-change]').count(), 1);
  for (const [i, values] of [means, sets].entries()) {
    const labels = await history.locator('svg').nth(i).locator('title').allTextContents();
    assert.equal(labels.length, values.length);
    values.forEach((v,j) => assert(labels[j].includes(v.toFixed(4))));
  }
  await history.screenshot({path:path.join(output, 'chi2.png')});
  await history.locator('svg').last().locator('[data-point="2"] circle').click();
  assert.equal(await page.textContent('.fit-detail code'), groups[1].rows[1].id);
  await history.locator('svg').first().locator('[data-point="0"] circle').click();
  assert.equal(await select.inputValue(), '0');
  for (const g of groups) {
    await select.selectOption(String(g.version));
    const rows = page.locator('.fit-list tr[data-status]');
    assert.equal(await rows.count(),g.rows.length);
    assert.equal(await page.locator('.fit-charts g path').count(),8*(g.rows.length-1));
    assert.equal(await page.locator('.fit-list [data-status=incomplete]').count(),1);
    await capture(page, 'fits-v'+g.version);
    await page.locator('.fit-charts g[data-batch="0"] circle').first().click();
    assert.equal(await page.textContent('.fit-detail code'),g.rows[0].id);
    for (const b of g.rows) {
      const row = rows.nth(b.sequence);
      await row.locator('button').click();
      assert.equal(await page.textContent('.fit-detail code'),b.id);
      const stem = 'v'+g.version+'-batch-'+b.sequence;
      const complete = b.count === 1000;
      const m = read(path.join(run,'mille',stem+(complete?'.complete':'.incomplete')+'.json'));
      assert.equal(m.fit_id,b.id);
      assert.equal(b.count,m.accepted_tracks);
      assert.equal(await row.locator('td').nth(2).textContent(),
        (m.batch_sequence*m.batch_size+m.accepted_tracks).toLocaleString('en-US'));
      const expected = complete ? read(path.join(run,'mailbox/jobs',stem,'result.json')).estimates : [];
      assert.equal(expected.length, b.estimates.length);
      assert.equal(await row.getAttribute('data-status'),complete?'fitted_with_warnings':'incomplete');
      assert.equal(await row.locator('td').last().textContent(),stem==='v0-batch-0'?'Applied → v1':'Not applied');
      const cells = await page.locator('.fit-detail tr').evaluateAll(trs=>trs.slice(1).map(t=>Array.from(t.cells,c=>c.textContent)));
      for (const i of [0,5]) assert.match(cells[i][0],/Fixed/);
      for (const [i,c] of cells.entries()) {
        for (const [j,p] of ['X','Y','Z','Rx','Ry','Rz'].entries()) {
          const e = expected.find(t=>t.layer===i && t.axis===p);
          if (!e) { assert.equal(c[j+1],'N/A'); continue; }
          const a = b.estimates.find(t=>t.layer===i && t.parameter===p);
          assert.equal(a.value,e.value*1000);
          assert.equal(a.error,e.error*1000);
          assert.equal(a.unit,'µm');
          assert.equal(c[j+1],a.value.toFixed(4)+' ± '+a.error.toFixed(4));
          const chart = page.locator('.fit-charts .version-chart').nth(j-1);
          assert.match(await chart.textContent(),new RegExp(((b.sequence+1)*1000).toLocaleString('en-US')));
          const point = chart.locator('g[data-batch="'+b.sequence+'"][data-series="L'+i+'"]');
          assert((await point.locator('title').textContent()).endsWith(c[j+1]));
          assert.equal(await point.locator('path').count(),1);
        }
      }
    }
  }
  await runs.selectOption({index:1});
  await select.selectOption('1');
  await page.waitForSelector('.fit-list [data-status=failed]');
  assert.equal(await page.locator('.fit-charts circle').count(),0);
  await capture(page,'failed');
  await page.click('[data-tab=tracks]');
  assert(await page.isHidden('#fits'));
  console.log('Verified 32 estimates, errors and error bars, 2 incomplete rows, applied, failed and run isolation');
}

async function replay(browser) {
  const root = path.join(output,'live');
  const copy = (name, patch) => {
    const file = path.join(root,name);
    fs.mkdirSync(path.dirname(file),{recursive:true});
    const source = path.join(run,name);
    if (patch) fs.writeFileSync(file+'.tmp',JSON.stringify({...read(source), ...patch}));
    else fs.copyFileSync(source,file+'.tmp');
    fs.renameSync(file+'.tmp',file);
  };
  for (const file of ['mailbox/v0.json','mille/surfaces.json','mille/v0.surfaces.json']) copy(file);
  copy('mille/v0.stats.json',{batch_sequence:0,batch_tracks:432,accepted_tracks:432,resolved_tracks:436,rejected:{outlier:4},eos:false});
  await visit(browser,[root],async page=>{
    await page.selectOption('#interval','1');
    const snapshot = await page.getAttribute('#active','data-snapshot');
    const state = async status => {
      await page.waitForSelector('.fit-list [data-status='+status+']');
      assert.equal(await page.getAttribute('#active','data-snapshot'),snapshot);
      console.log(status, 'at snapshot',snapshot);
    };
    await state('collecting');
    assert.match(await page.textContent('.fit-selection'), /432 \/ 436 tracks accepted/);
    assert.match(await page.textContent('.fit-selection'), /Outlier 4/);
    const id = await page.textContent('.fit-detail code');
    copy('mille/v0-batch-0.complete.json');
    copy('mille/v0.stats.json',{batch_sequence:1,batch_tracks:0,accepted_tracks:1000,resolved_tracks:1004,rejected:{outlier:4},eos:true});
    await state('pending');
    assert.equal(await page.textContent('.fit-detail code'),id);
    const result = 'mailbox/jobs/v0-batch-0/result.json';
    copy(result,{status:'running',estimates:[]});
    await state('fitting');
    assert.equal(await page.locator('#fits circle').count(),0);
    const estimates = read(path.join(run,result)).estimates;
    for (let i=1;i<5;i++) estimates.push({layer:i,axis:'Rx',unit:'rad',value:i*0.0001,error:0.00002});
    copy(result,{status:'fitted',estimates});
    await state('fitted');
    assert.equal(await page.locator('.fit-charts g path').count(),12);
    assert.match(await page.textContent('.fit-charts'),/Rotation Rx \(mrad\)/);
    assert.match(await page.textContent('.fit-detail'),/0.4000 ± 0.0200/);
    await capture(page,'synthetic-rx');
    copy(result);
    await state('fitted_with_warnings');
    assert.equal(await page.locator('.chi2-history circle').count(),0);
    copy('tracks.jsonl');
    await page.waitForSelector('.chi2-history circle');
    assert.equal(await page.locator('.chi2-history circle').count(),2);
    assert.match(await page.textContent('.fit-list'),/Not applied/);
    copy('mailbox/v1.json');
    await page.waitForFunction(()=>document.querySelector('.fit-list').textContent.includes('Applied → v1'));
    assert.equal(await page.getAttribute('#active','data-snapshot'),snapshot);
    copy(result,{snapshot_sha256:'stale'});
    const url = new URL('/fits.json',page.url()).href;
    assert.equal((await page.request.get(url)).status(),503);
    copy(result);
    assert.equal((await page.request.get(url)).status(),200);
  });
}

(async()=>{
  const browser = await chromium.launch({channel:'chrome'});
  try {
    console.log('Chrome',browser.version());
    await visit(browser,[run,failed],real);
    await replay(browser);
    assert.deepEqual(errors,[]);
    console.log('Fit monitoring passed');
  } finally { await browser.close(); }
})().catch(e=>{ console.error(e); process.exitCode=1; });
