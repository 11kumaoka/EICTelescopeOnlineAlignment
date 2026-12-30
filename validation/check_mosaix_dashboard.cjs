// Run from the repository root. The browser and servers use isolated local data.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { setTimeout: wait } = require('node:timers/promises');
const { chromium } = require('playwright');

const [existing, build, output] = process.argv.slice(2);
if (!output) throw Error('Expected EXISTING_SNAPSHOT_DIR BUILD_DIR NEW_OUTPUT_DIR');
fs.mkdirSync(output);
const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const errors = [];

async function withServer(browser, directory, test) {
  const server = spawn('python3', ['-Bu', 'visualization/mosaix/server.py',
    '--port', '0', '--snapshots', directory], {stdio: ['ignore', 'pipe', 'inherit']});
  const page = await browser.newPage({viewport: {width: 1520, height: 960}});
  try {
    const [line] = await once(server.stdout, 'data');
    const url = line.toString().trim();
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      if (route.request().url().startsWith(url)) return route.continue();
      errors.push(route.request().url());
      return route.abort();
    });
    await page.goto(url);
    await test(page, url);
  } finally {
    await page.close();
    server.kill();
  }
}

async function verify(page, meta, screenshot = '') {
  await page.waitForSelector('#active[data-snapshot="' + meta.snapshot_id + '"]');
  const status = await page.locator('dd').allTextContents();
  const total = Object.entries(meta.entries).reduce((v, [key, n]) => v + (key.startsWith('hit_xy_') ? n : 0), 0);
  assert.deepEqual(status.slice(0, 6), [meta.run_id, Object.keys(meta.run_numbers).join(', '),
    '#' + meta.snapshot_id, meta.timeframes.toLocaleString('en-US'), total.toLocaleString('en-US'),
    'Layer ' + meta.reference_layer]);
  const counts = {};
  const ready = () => page.waitForSelector('#refresh:enabled', {state:'attached'});
  async function visit(view) {
    await page.click('[data-tab=' + view + ']');
    await ready();
    assert.equal(await page.getAttribute('#active','data-view'), view);
  }
  async function record() {
    await ready();
    Object.assign(counts, await page.locator('#active article').evaluateAll(cards =>
      Object.fromEntries(cards.filter(c => c.querySelector('.count') && !c.classList.contains('inactive')).map(c =>
        [c.dataset.hist, Number(c.querySelector('.count').textContent.split(' ')[0].replaceAll(',', ''))]))));
  }
  await visit('hits');
  await record();
  await visit('correlations');
  for (const pairs of (await page.isVisible('#pairs')) ? ['reference','adjacent'] : ['reference']) {
    if (await page.isVisible('#pairs')) await page.selectOption('#pairs', pairs);
    await ready();
    for (const radius of (await page.isVisible('#radius')) ? ['overlap','0','1','2'] : ['overlap']) {
      if (await page.isVisible('#radius')) await page.selectOption('#radius', radius);
      await record();
      assert.equal(await page.locator('#active article').count(), 10);
    }
  }
  if (await page.isVisible('#radius')) await page.selectOption('#radius','0');
  await ready();
  await visit('quality');
  await record();
  const {pixel_mask_counts, timeframes, layer_quality, raw_hits_per_tf, ...entries} = meta.entries;
  assert.equal(await page.locator('#active [data-hist=layer_quality]').count(), 0);
  assert.equal(await page.locator('#active [data-hist=raw_hits_per_tf]').count(), 0);
  const labels = await page.locator('#active .tf-quality-count span').allTextContents();
  assert.deepEqual(labels, raw_hits_per_tf === undefined ? ['Total','Empty'] : ['Total','Empty','Accepted','Rejected']);
  assert.equal(await page.locator('#active .tf-quality-count strong').first().textContent(), meta.timeframes.toLocaleString('en-US'));
  const raw = Object.keys(entries).filter(k => k.startsWith('raw_hits_per_tf_l'));
  const quality = Number(raw.length > 0);
  if (quality) {
    const card = page.locator('#active .raw-overlay');
    assert.equal(await card.locator('svg.root_canvas').count(), 1);
    assert.match(await card.locator('.scale').textContent(), /Log X \/ Log Y/);
    for (const name of raw) {
      const layer = Number(name.at(-1));
      const key = card.locator('.raw-legend button[data-layer="' + layer + '"]');
      if ((meta.active_layer_mask ?? 63) & (1 << layer)) {
        assert.match(await key.textContent(), /[\d,]+ TF with 0 hits/);
        assert.equal(await card.locator('svg [objname="' + name + '"]').count(), 1);
      } else assert.equal(await key.count(), 0);
      delete entries[name];
    }
    entries.raw_hits_by_layer = meta.timeframes;
  }
  if (pixel_mask_counts !== undefined) {
    const text = await page.locator('#active [data-hist=pixel_mask_counts] .count').textContent();
    assert.match(text, /before · 0 masked · .* after/);
    delete counts.pixel_mask_counts;
  }
  for (const name of Object.keys(entries)) {
    if (name.startsWith('delta_window_') || name.includes('_pair')) delete entries[name];
  }
  assert.deepEqual(counts, entries);
  const adjacent = Object.hasOwn(counts, 'corr_x_adj0_l1');
  const windows = Object.keys(counts).some(k => k.startsWith('delta_time_'));
  assert.equal(Object.keys(counts).length, quality + 16 + (windows ? 35 : 0) + (adjacent ? (windows ? 40 : 10) : 0));
  for (const [view, size] of [['correlations', 10], ['hits', 6], ['quality', quality + Number(pixel_mask_counts !== undefined)]]) {
    await visit(view);
    assert.equal(await page.isVisible('#refresh'), view !== 'quality');
    assert.equal(await page.isVisible('#radius'), windows && view === 'correlations');
    assert.equal(await page.isVisible('#pairs'), adjacent && view === 'correlations');
    assert.equal(await page.locator('#active .windows .plot:visible').count(), windows && view === 'quality' ? 5 : 0);
    const plots = page.locator('#active .' + view + ':not([hidden]) .plot');
    assert.equal(await plots.count(), size);
    const positions = await plots.evaluateAll(nodes => nodes.map(n => {
      if (!n.querySelector('svg path') || n.clientHeight < 100) throw Error('Missing JSROOT plot');
      return Math.round(n.getBoundingClientRect().top);
    }));
    if (view !== 'quality') assert.equal(new Set(positions).size, 2);
    if (view === 'quality') {
      for (const name of ['layer_quality', 'raw_hits_per_tf']) {
        if (!Object.hasOwn(meta.entries, name)) continue;
        await page.click('[data-diagnostic=' + name + ']');
        await page.waitForSelector('#detail svg.root_canvas');
        assert((await page.textContent('dialog strong')).includes(name));
        await page.click('#close');
      }
    }
    if (screenshot) {
      await page.mouse.move(0, 0);
      await page.screenshot({path: path.join(output, screenshot + '-' + view + '.png')});
    }
  }
  await visit('correlations');
  console.log('Verified JSROOT plots and entries, reference', meta.reference_layer,
    'snapshot', meta.snapshot_id, 'TF', meta.timeframes, 'hits', total);
}

async function checkExisting(browser) {
  const directory = path.join(output, 'fixture');
  fs.mkdirSync(directory);
  const index = path.join(directory, 'latest.json');
  const meta = read(path.join(existing, 'latest.json'));
  const root = path.join(directory, meta.file);
  fs.copyFileSync(path.join(existing, meta.file), root);
  fs.symlinkSync(path.resolve('README.md'), path.join(directory, 'snapshot_999999.root'));
  const publish = data => {
    fs.writeFileSync(index + '.tmp', JSON.stringify(data));
    fs.renameSync(index + '.tmp', index);
  };
  await withServer(browser, directory, async (page, url) => {
    await page.waitForSelector('#notice:not(.error):visible');
    await page.click('#toggle');
    assert.equal(await page.inputValue('#interval'), 'auto');
    for (const resource of ['README.md', 'server.py', '%2e%2e%2fREADME.md', 'snapshot_999999.root',
      'snapshot_000001.root.tmp', 'latest.json.tmp', 'snapshots/']) {
      assert([403, 404].includes((await page.request.get(url + resource)).status()));
    }
    publish(meta);
    assert.equal((await page.request.get(url + 'latest.json')).headers()['cache-control'], 'no-store');
    await page.click('#toggle');
    await page.waitForSelector('#active', {state: 'attached'});
    await page.click('#toggle');
    assert.equal(await page.inputValue('#radius'), '0');
    assert.equal(await page.locator('header #refresh, nav select, [data-tab=windows]').count(), 0);
    assert.equal(await page.locator('nav button').first().getAttribute('data-tab'), 'hits');
    assert.equal(await page.getAttribute('#plots', 'data-view'), 'hits');
    assert.equal(await page.inputValue('#map-fit'), 'data');
    const limits = await page.evaluate(() => {
      const axis = {fNbins: 10, fXmin: -5, fXmax: 5};
      const bins = new Float64Array(12 * 12);
      bins[0] = bins[2 * 12 + 3] = bins[5 * 12 + 7] = 1;
      const hist = {fXaxis: axis, fYaxis: axis, fArray: bins, fEntries: 3};
      return [mapZoom(hist, {layer: 0}),
              mapZoom(hist, {axis: 'x', left: 0, layer: 1}),
              mapZoom(hist, {axis: 'y', left: 0, layer: 1})];
    });
    for (const bounds of limits) assert.deepEqual(bounds, [-3.5, 2.5, -4.4, 0.4]);
    await verify(page, meta, 'existing');
    const active = await page.locator('#active').elementHandle();
    const bad = {...meta, file: 'snapshot_999998.root', snapshot_id: 999998};
    publish(bad);
    await page.click('#refresh');
    await page.waitForSelector('.error:visible');
    assert(await active.evaluate(n => n.isConnected));
    fs.writeFileSync(path.join(directory, bad.file), 'broken');
    await page.click('#refresh');
    await page.waitForFunction(() => document.querySelector('#notice').textContent.includes('Invalid ROOT'));
    assert(await active.evaluate(n => n.isConnected));
    await page.screenshot({path: path.join(output, 'failure.png')});
    // Simulate retention between fetching the index and fetching its target.
    await page.route('**/' + bad.file, route => {
      publish(meta);
      return route.fulfill({status: 404});
    }, {times: 1});
    await page.click('#refresh');
    await page.waitForSelector('#notice', {state: 'hidden'});
    await page.waitForSelector('#refresh:enabled');
    assert.equal(await page.getAttribute('#active', 'data-snapshot'), String(meta.snapshot_id));
    console.log('Waiting, restricted paths, no-store, bad ROOT, retention retry and last-good view passed');
  });
}

async function checkLive(browser) {
  const run = path.join(output, 'live');
  const directory = path.join(run, 'snapshots');
  await withServer(browser, directory, async page => {
    const receiver = spawn('bash', ['environment/run.sh', 'python3', '-Bu', '-m',
      'validation.dashboard_replay', '--build', build, '--output', run, '--stepped'], {stdio: 'inherit'});
    const ended = once(receiver, 'exit');
    const seen = count => fs.writeFileSync(path.join(run, 'seen-' + count), '');
    const published = async count => {
      const index = path.join(directory, 'latest.json');
      for (let i = 0; i < 600; ++i) {
        if (fs.existsSync(index) && read(index).timeframes === count) return read(index);
        if (receiver.exitCode !== null) throw Error('Early EICrecon exit');
        await wait(100);
      }
      throw Error('No publication at ' + count);
    };
    try {
      await page.selectOption('#interval', '1');
      const first = await published(40);
      await verify(page, first);
      await page.click('#toggle');
      seen(40);
      const second = await published(240);
      await wait(1450);
      assert.equal(await page.getAttribute('#active', 'data-snapshot'), String(first.snapshot_id));
      // While paused, each manual update must preserve every other sheet.
      for (const view of ['correlations', 'hits', 'tracks']) {
        await page.click('[data-tab=' + view + ']');
        await page.waitForSelector('#refresh:enabled');
        assert.equal(await page.getAttribute('#active','data-snapshot'), String(first.snapshot_id));
        await page.click('#refresh');
        await page.waitForSelector('#refresh:enabled');
        assert(await page.isHidden('#notice'), await page.textContent('#notice'));
        assert.equal(await page.locator('#active .sheet:not(.' + view + ')').count(),0);
        assert.equal(await page.locator('#active .' + view).first().getAttribute('data-snapshot'), String(second.snapshot_id));
        assert.equal(await page.locator('#summary dd').nth(2).textContent(), '#' + second.snapshot_id);
      }
      for (const view of ['alignment', 'statistics', 'quality']) {
        await page.click('[data-tab=' + view + ']');
        await page.waitForSelector('#refresh:enabled', {state:'attached'});
        assert(await page.isHidden('#refresh'));
      }
      assert.equal(await page.locator('#summary dd').nth(2).textContent(), '#' + first.snapshot_id);
      await page.click('[data-tab=correlations]');
      await page.waitForSelector('#refresh:enabled');
      assert.equal(await page.textContent('#mode'), 'Paused');
      // Delay and fail the first fetch of the final file. No second poll
      // should begin while the first download is still pending.
      seen(240);
      const last = await published(480);
      let polls = 0;
      const countPoll = request => { if (request.url().endsWith('/latest.json')) ++polls; };
      page.on('request', countPoll);
      await page.route('**/' + last.file, async route => {
        await wait(1350);
        await route.fulfill({status: 503});
      }, {times: 1});
      await page.click('#toggle');
      await page.waitForSelector('#notice.error:visible');
      page.off('request', countPoll);
      assert.equal(polls, 1);
      assert.equal(await page.locator('#active .correlations').first().getAttribute('data-snapshot'), String(second.snapshot_id));
      console.log('No overlapping polls during a slow fetch, previous view retained on HTTP 503');
      assert(last.snapshot_id > second.snapshot_id && second.snapshot_id > first.snapshot_id);
      await verify(page, last, 'live');
      assert(await page.isHidden('#notice'));
      console.log('Automatic recovery to the new snapshot passed');
      await page.click('#active .correlations:not([hidden]) article:first-child button');
      await page.waitForSelector('dialog svg path');
      await page.click('#close');
      assert.equal(receiver.exitCode, null);
      seen(480);
      assert.equal((await ended)[0], 0);
      // EOS may publish another snapshot with the same TF count.
      const final = read(path.join(directory, 'latest.json'));
      assert.equal(final.timeframes, last.timeframes);
      assert(final.snapshot_id >= last.snapshot_id);
      await page.reload();
      await verify(page, final);
      console.log('Live automatic, pause, manual, resume, detail and cold reload after EOS passed');
    } finally {
      if (receiver.exitCode === null) receiver.kill();
    }
  });
}

(async () => {
  const browser = await chromium.launch({channel: process.env.BROWSER_CHANNEL || 'chrome'});
  try {
    console.log('Browser', browser.version());
    await checkExisting(browser);
    await checkLive(browser);
    assert.deepEqual(errors, []);
    console.log('All dashboard checks passed without external HTTP requests');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
