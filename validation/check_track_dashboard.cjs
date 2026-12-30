// Run at the repository root with Chrome, Playwright and the fixed EIC Docker image.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {setTimeout: wait} = require('node:timers/promises');
const {chromium} = require('playwright');

const [existing, legacy, build, provider, output] = process.argv.slice(2);
if (!output) throw Error('Expected STEP3A_CHECK HIT_SNAPSHOTS BUILD PROVIDER NEW_OUTPUT');
fs.mkdirSync(output);
const live = path.join(output, 'live');
const read = name => JSON.parse(fs.readFileSync(name, 'utf8'));
const errors = [];
const snap = (page, name) => page.screenshot({path: path.join(output, name + '.png'), fullPage: true});

async function visit(browser, directory, test) {
  const server = spawn('python3', ['-Bu', 'visualization/mosaix/server.py', '--port', '0',
    '--snapshots', directory], {stdio: ['ignore', 'pipe', 'inherit']});
  const page = await browser.newPage({viewport: {width: 1680, height: 1120}});
  try {
    const [line] = await once(server.stdout, 'data');
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(line.toString().trim());
    await page.click('[data-tab=tracks]');
    await page.waitForSelector('#refresh:enabled', {state:'attached'});
    await test(page);
  } finally {
    await page.close();
    server.kill();
  }
}

async function verify(page, directory, name) {
  const meta = read(path.join(directory, 'latest.json'));
  const expected = read(path.join(live, name + '.json'));
  await page.waitForSelector('#active[data-view=tracks][data-snapshot="' + meta.snapshot_id + '"]');
  await page.waitForSelector('#refresh:enabled', {state:'attached'});
  assert(await page.isHidden('#notice'));
  const measured = name === 'measured';
  const fields = await page.locator('#active .tracks dd').allTextContents();
  assert.deepEqual(fields, measured ? ['13','0','N/A','0','0'] :
    ['192','168',expected.track_chi2_ndf[0],'917','917']);
  const extra = meta.mean_tracks_window ? 3 : 0;
  const hidden = ['layer_quality', 'raw_hits_per_tf'].filter(k => k in meta.entries);
  const raw = Object.keys(meta.entries).filter(k => k.startsWith('raw_hits_per_tf_l'));
  hidden.push(...raw, ...Object.keys(meta.entries).filter(k => k.includes('_pair') || k.startsWith('delta_window_')));
  assert.equal(await page.locator('#active article').count(), 17 + extra);
  if (extra) {
    for (const key of ['tracks_per_timeframe', 'mean_tracks_per_timeframe']) {
      const card = page.locator('#active [data-hist="' + key + '"]');
      assert.equal(await card.locator('.count').textContent(), meta.timeframes.toLocaleString('en-US') + ' entries');
      assert.match(await card.locator('svg.root_canvas').textContent(), /Parent Timeframe ID/);
    }
  }
  assert.equal(await page.locator('#active .tracks article').count(), 17 + extra);
  // Verify all the original histograms by visiting their owning views.
  const remaining = new Set(Object.keys(meta.entries).filter(key => !hidden.includes(key)));
  async function verifyVisible() {
    for (const card of await page.locator('#active article').all()) {
      const key = await card.getAttribute('data-hist');
      if (key === 'raw_hits_by_layer' || key.endsWith('_per_timeframe')) continue;
      assert(remaining.delete(key), 'Unexpected or duplicate histogram: ' + key);
      const count = meta.entries[key];
      if (key === 'timeframes') {
        assert.equal(await card.locator('.tf-quality-count strong').first().textContent(), meta.timeframes.toLocaleString('en-US'));
        continue;
      }
      if (key === 'pixel_mask_counts') {
        assert.match(await card.locator('.count').textContent(), /before · .* masked · .* after/);
        continue;
      }
      const label = await card.locator('.count').textContent();
      if (measured && /_l[35]$|_adj[35]_/.test(key)) {
        assert.equal(label, 'Inactive');
        continue;
      }
      assert.equal(Number(label.split(' ')[0].replaceAll(',', '')), count, key);
      assert(await card.locator('.plot svg path').count(), key);
      if (!key.startsWith('residual_')) continue;
      const [mean, sigma] = expected[key] ?? ['N/A', 'N/A'];
      assert.deepEqual(await card.locator('.moments span').allTextContents(), ['Mean ' + mean, 'σ ' + sigma]);
      assert.equal(await card.locator('.empty').count(), count ? 0 : 1);
    }
  }
  const ready = () => page.waitForSelector('#refresh:enabled', {state:'attached'});
  async function tab(view) {
    await page.click('[data-tab=' + view + ']');
    await ready();
    assert.equal(await page.getAttribute('#active','data-view'), view);
    assert.equal(await page.getAttribute('#active','data-snapshot'), String(meta.snapshot_id));
  }
  await verifyVisible();
  await tab('hits');
  await verifyVisible();
  await tab('quality');
  assert.equal(await page.locator('#active .raw-overlay .plot svg.root_canvas').count(), Number(raw.length > 0));
  await verifyVisible();
  await tab('correlations');
  const adjacent = 'corr_x_adj0_l1' in meta.entries;
  const windows = Object.keys(meta.entries).some(k => k.startsWith('delta_time_'));
  for (const mode of adjacent ? ['adjacent', 'reference'] : ['reference']) {
    if (adjacent) { await page.selectOption('#pairs',mode); await ready(); }
    for (const radius of windows ? ['overlap','0','1','2'] : ['overlap']) {
      if (windows) { await page.selectOption('#radius',radius); await ready(); }
      assert.equal(await page.locator('#active .correlations article').count(),10);
      await verifyVisible();
    }
  }
  assert.deepEqual([...remaining], []);
  await tab('tracks');
  await page.mouse.move(0, 0);
  await snap(page, name);
  console.log(name, 'all counts and unbinned statistics verified', fields);
}

async function replay(browser) {
  const dir = path.join(live, 'snapshots-4');
  await visit(browser, dir, async page => {
    const run = spawn('bash', ['environment/run.sh','python3','-Bu','-m','validation.track_dashboard_replay',
      '--build',build,'--aligned-provider',provider,'--output',live,'--existing',existing], {stdio:'inherit'});
    const ended = once(run, 'exit');
    const ack = count => fs.writeFileSync(path.join(live, 'seen-' + count), '');
    const visible = n => page.waitForFunction(value =>
      document.querySelectorAll('#active .tracks dd')[1]?.textContent === value, n, {timeout:180000});
    try {
      await page.selectOption('#interval','1');
      await visible('3');
      await page.click('#toggle');
      const first = await page.locator('#active').elementHandle();
      await snap(page, 'first');
      ack(2);
      const index = path.join(dir, 'latest.json');
      for (let i = 0; i < 400 && read(index).timeframes !== 96; i++) await wait(100);
      const last = read(index);
      assert.equal(last.timeframes, 96);
      await wait(1250);
      assert(await first.evaluate(el => el.isConnected));
      // Drop the last TH1D after the rest of the new snapshot has been staged.
      await page.evaluate(() => {
        const open = JSROOT.openFile;
        JSROOT.openFile = async (...args) => {
          JSROOT.openFile = open;
          const file = await open(...args);
          const readObject = file.readObject.bind(file);
          file.readObject = key => key === 'tracks_per_event' ? null : readObject(key);
          return file;
        };
      });
      await page.click('#toggle');
      await page.waitForSelector('#notice.error:visible');
      assert.match(await page.textContent('#notice'), /tracks_per_event/);
      assert(await first.evaluate(el => el.isConnected));
      assert.equal(await page.locator('.staging').count(), 0);
      await snap(page, 'failure');
      await visible('168');
      assert(await page.isHidden('#notice'));
      assert.equal(run.exitCode, null);
      await snap(page, 'before-eos');
      await page.click('[data-hist=residual_x_l0] button');
      await page.waitForSelector('#detail svg path');
      await snap(page, 'detail');
      const detail = page.locator('#detail');
      const box = await detail.boundingBox();
      const labels = () => detail.locator('svg text').allTextContents();
      const original = await labels();
      await page.mouse.move(box.x + box.width * .36, box.y + box.height * .3);
      await page.mouse.down();
      await page.mouse.move(box.x + box.width * .65, box.y + box.height * .75, {steps: 12});
      await page.mouse.up();
      await wait(400);
      await snap(page, 'zoom');
      assert.notDeepEqual(await labels(), original, 'Zoom did not change axis labels');
      await page.click('#close');
      console.log('Before EOS: pause, incomplete ROOT rejection, atomic recovery, resume and detail passed');
      ack(96);
      assert.equal((await ended)[0], 0);
      await page.reload();
      await page.click('[data-tab=tracks]');
      await verify(page, dir, 'live');
    } finally {
      if (run.exitCode === null) run.kill();
    }
  });
}

(async () => {
  const browser = await chromium.launch({channel:'chrome'});
  try {
    console.log('Chrome', browser.version());
    await visit(browser, legacy, async page => {
      await page.waitForSelector('#active .tracks .track-note');
      assert.match(await page.textContent('#active .tracks'), /disabled/);
      assert.equal(await page.locator('#active article').count(), 0);
      await snap(page, 'disabled');
    });
    await replay(browser);
    for (const key of ['six','measured']) {
      const dir = path.join(existing, key, 'snapshots-4');
      await visit(browser, dir, page => verify(page, dir, key));
    }
    assert.deepEqual(errors, []);
    console.log('Track dashboard passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
