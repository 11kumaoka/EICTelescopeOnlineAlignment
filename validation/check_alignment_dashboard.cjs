// Chrome checks of real and synthetic snapshots served by the production server.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {setTimeout: wait} = require('node:timers/promises');
const {chromium} = require('playwright');

const [step3a, step3b, legacy, fixtures, output, ...online] = process.argv.slice(2);
if (!output) throw Error('Expected STEP3A_CHECK STEP3B_SNAPSHOTS HIT_SNAPSHOTS FIXTURES NEW_OUTPUT');
fs.mkdirSync(output);
const read = dir => JSON.parse(fs.readFileSync(path.join(dir, 'latest.json')));
const errors = [];
const capture = async (page, name) => {
  await page.mouse.move(0, 0);
  await page.screenshot({path:path.join(output, name + '.png'), fullPage:true});
};

async function visit(browser, directory, test) {
  const server = spawn('python3', ['-Bu', 'visualization/mosaix/server.py', '--port', '0',
    '--snapshots', directory], {stdio:['ignore','pipe','inherit']});
  const page = await browser.newPage({viewport:{width:1580, height:1100}});
  try {
    const [line] = await once(server.stdout, 'data');
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(line.toString().trim());
    await page.click('[data-tab=alignment]');
    await page.waitForSelector('#refresh:enabled',{state:'attached'});
    await page.waitForSelector('#active .alignment');
    await test(page);
    assert(await page.isHidden('#notice'));
  } finally {
    await page.close();
    server.kill();
  }
}

function stats({count:n, sum, sum_squares:sq}) {
  if (!n) return ['0', 'N/A', 'N/A'];
  const mean = sum/n;
  const delta = Math.max(0, sq - sum*mean);
  const se = n > 1 ? Math.sqrt(delta / (n*(n-1))).toFixed(4) : 'N/A';
  return [n.toLocaleString('en-US'), mean.toFixed(4) + ' ± ' + se, Math.sqrt(delta/n).toFixed(4)];
}

const select = (page, name, value) => page.selectOption('#active select[name=' + name + ']', value);
const heading = page => page.locator('#active .align-heading span').allTextContents();
const cells = page => page.locator('#active .align-detail tr').evaluateAll(rows =>
  rows.slice(1).map(row => Array.from(row.cells, c => c.textContent)));
const points = (page, version) => page.locator('#active .version-chart g[data-version="' + version + '"]');
async function real(page, directory, name, integrated=false) {
  const run = read(directory).track_summary['42'];
  assert.equal(await page.inputValue('#active select[name=version]'), '0');
  assert.equal(await page.locator('#active .version-chart svg').count(), 6);
  if (integrated) {
    assert(Object.keys(run).length >= 2);
    const {entries, mean_tracks_window} = read(directory);
    const quality = Number('raw_hits_per_tf_l0' in entries) + Number('pixel_mask_counts' in entries);
    for (const [tab, count] of Object.entries({correlations:10, hits:6, quality, tracks:17 + (mean_tracks_window ? 3 : 0)})) {
      await page.click('[data-tab='+tab+']');
      await page.waitForSelector('#refresh:enabled',{state:'attached'});
      assert.equal(await page.getAttribute('#active','data-view'),tab);
      assert.equal(await page.locator('#active .alignment').count(),0);
      const plots = page.locator('#active .sheet.'+tab+' .plot :is(svg.root_canvas,canvas.map-bins):visible');
      if (count) await plots.first().waitFor();
      assert.equal(await plots.count(), count);
      await capture(page, name+'-'+tab);
    }
    await page.click('[data-tab=alignment]');
    await page.waitForSelector('#refresh:enabled',{state:'attached'});
    assert.equal(await page.getAttribute('#active','data-view'),'alignment');
  }
  for (const key of integrated ? Object.keys(run) : ['0','1']) {
    await select(page,'version',key);
    const g = run[key];
    if (!integrated) assert.equal(g.tracks, key === '0' ? 3 : 165);
    const ratio = stats(g.chi2_ndf);
    assert.deepEqual(await heading(page), ['Resolved tracks ' + g.tracks.toLocaleString('en-US'),
      'Mean χ²/NDF ' + ratio[1] + ' · n = ' + ratio[0]]);
    assert.deepEqual(await cells(page), g.residual_x_um.map((x,i) =>
      ['L' + i, ...stats(x), ...stats(g.residual_y_um[i])]));
    assert.equal(await points(page,key).count(),26);
    assert.equal(await points(page,key).locator('path').count(),13);
    console.log(name, key, await heading(page), '12 layer statistics and 13 error bars verified');
    await capture(page, name + '-v' + key);
  }
  await select(page,'layer','0');
  assert.equal(await points(page,'0').count(),6);
  await points(page,'0').first().locator('circle').click();
  assert.equal(await page.inputValue('#active select[name=version]'), '0');
}

async function synthetic(browser) {
  const dir = path.join(output, 'stream');
  fs.mkdirSync(dir);
  function publish(id) {
    const source = path.join(fixtures, String(id));
    const file = read(source).file;
    fs.copyFileSync(path.join(source, file), path.join(dir, file));
    fs.copyFileSync(path.join(source, 'latest.json'), path.join(dir, 'index.tmp'));
    fs.renameSync(path.join(dir, 'index.tmp'), path.join(dir, 'latest.json'));
  }
  publish(1);
  await visit(browser, dir, async page => {
    await page.selectOption('#interval','1');
    assert.deepEqual((await cells(page))[0], ['L0','2','2.0000 ± 1.0000','1.0000','2','-2.0000 ± 1.0000','1.0000']);
    assert.deepEqual((await cells(page))[5].slice(1,4), ['0','N/A','N/A']);
    await select(page,'version','1');
    assert.equal((await cells(page))[0][2], '2.0000 ± N/A');
    assert.equal(await points(page,'1').locator('path').count(),0);
    await select(page,'version','unassigned');
    assert.equal((await cells(page))[0][2], '8.0000 ± N/A');
    assert.equal(await points(page,'unassigned').count(),0);
    await select(page,'run','73');
    assert.equal((await cells(page))[0][2], '5.0000 ± 1.0000');
    await select(page,'version','1');
    assert.equal((await heading(page))[0], 'Resolved tracks 0');
    assert.equal(await points(page,'1').count(),1);
    await page.click('#toggle');
    publish(2);
    await wait(1500);
    assert.equal(await page.getAttribute('#active','data-snapshot'),'1');
    await page.click('#toggle');
    await page.waitForSelector('#active[data-snapshot="2"]');
    assert.equal(await page.inputValue('#active select[name=run]'),'73');
    assert.equal(await page.inputValue('#active select[name=version]'),'1');
    await select(page,'version','2');
    publish(3);
    await page.waitForSelector('#active[data-snapshot="3"]');
    assert.equal(await page.inputValue('#active select[name=run]'),'73');
    assert.equal(await page.inputValue('#active select[name=version]'),'2');
    assert.equal(await points(page,'3').count(),0);
    assert.equal(await points(page,'4').count(),22);
    assert.equal(await page.locator('#active .version-chart line').count(),2);
    await capture(page, 'synthetic');
    await select(page,'version','3');
    assert.equal((await heading(page))[0], 'Resolved tracks N/A');
    assert.deepEqual((await cells(page))[0].slice(1), Array(6).fill('N/A'));
    console.log('Run isolation, unassigned, n=1, zero tracks, missing layer/version, pause, resume and automatic update passed');
  });
}

(async () => {
  const browser = await chromium.launch({channel:'chrome'});
  try {
    console.log('Chrome', browser.version());
    for (const [name, dir] of [['step3a',path.join(step3a,'six/snapshots-4')], ['step3b',step3b]])
      await visit(browser, dir, page => real(page,dir,name));
    await visit(browser, path.join(step3a,'measured/snapshots-4'), async page => {
      assert.equal(await page.inputValue('#active select[name=version]'),'unassigned');
      assert.equal((await heading(page))[0], 'Resolved tracks 0');
      assert.equal((await cells(page))[3][1], 'Inactive');
      assert.equal(await page.locator('#active .version-chart g').count(),0);
      await capture(page, 'measured');
      await select(page,'version','0');
      assert.equal((await heading(page))[0], 'Resolved tracks N/A');
      console.log('Measured unassigned and absent v0 are distinct');
    });
    await visit(browser, legacy, async page => {
      assert.match(await page.textContent('#active .alignment'), /disabled/);
      assert.equal(await page.locator('#active article').count(),0);
      console.log('Legacy hit-only snapshot passed');
    });
    for (const dir of online) {
      const name = path.basename(path.dirname(dir));
      await visit(browser,dir,page => real(page,dir,name,true));
    }
    await synthetic(browser);
    assert.deepEqual(errors, []);
    console.log('Alignment dashboard passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
