// Capture the actual local JSROOT dashboard, including automatic updates before EOS.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

async function capture(page, directory, url, live) {
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(url);
  await page.selectOption('#interval', '1');
  const ready = () => page.waitForSelector('#refresh:enabled', {state:'attached'});
  const tab = async name => {
    await page.click('[data-tab=' + name + ']');
    await ready();
  };
  const output = path.join(directory, live ? 'browser' : 'final-browser');
  fs.mkdirSync(output);
  let previous = 0;
  async function checkpoint(minimum, name) {
    await page.waitForFunction(n => {
      const tf = document.querySelectorAll('#summary dd')[3]?.textContent;
      return tf && Number(tf.replaceAll(',', '')) >= n && !document.querySelector('#refresh').disabled;
    }, minimum, {timeout: 180000});
    const status = await page.locator('#summary dd').allTextContents();
    const id = Number(status[2].slice(1));
    const count = Number(status[3].replaceAll(',', ''));
    assert(id > previous && count >= minimum);
    previous = id;
    assert.equal(status[5], 'Layer 0');
    assert.equal(status[7], 'L3, L5');
    assert.equal(await page.getAttribute('#active','data-view'), 'hits');
    assert.equal(await page.locator('#active .inactive').count(), 2);
    assert.equal(await page.locator('#active .correlations').count(), 0);
    assert(await page.isHidden('#notice'));
    if (minimum < 1000) {
      assert(count < 1000 && !fs.existsSync(path.join(directory, 'receiver/eos.json')));
      await screenshot(name);
    } else {
      assert.equal(status[4], '16,630');
    }
    console.log(JSON.stringify({id, count, hits: status[4], name}));
    return count;
  }
  async function screenshot(name) {
    await page.mouse.move(0, 0);
    await page.screenshot({path: path.join(output, name + '.png'), fullPage: true});
  }
  await tab('hits');
  if (live) {
    const first = await checkpoint(100, 'live-1');
    const second = await checkpoint(Math.max(first + 1, 400), 'live-2');
    await checkpoint(Math.max(second + 1, 700), 'live-3');
  }
  await checkpoint(1000, 'final');
  const meta = JSON.parse(fs.readFileSync(path.join(directory, 'snapshots/latest.json')));
  await tab('correlations');
  assert.equal(await page.inputValue('#radius'), '0');
  if (await page.isVisible('#pairs')) {
    await page.selectOption('#pairs', 'reference');
    await ready();
  }
  for (const radius of ['2', '1', '0']) {
    await page.selectOption('#radius', radius);
    await ready();
    assert.equal(await page.locator('#active .correlations').count(), 1);
    assert.equal(await page.locator('#active .inactive').count(), 4);
    const sheet = page.locator('#active .correlations:visible');
    assert.equal(await sheet.getAttribute('data-radius'), radius);
    for (const card of await sheet.locator('article:not(.inactive)').all()) {
      const key = await card.getAttribute('data-hist');
      assert(key.includes('_w' + radius + '_'));
      assert.equal(await card.locator('.count').textContent(), meta.entries[key].toLocaleString('en-US') + ' entries');
    }
    await screenshot('radius-' + radius);
  }
  await tab('quality');
  assert.equal(await page.locator('#active .windows .inactive').count(), 2);
  assert.equal(await page.locator('#active .windows .plot:has(svg path)').count(), 3);
  await screenshot('windows');
  const expected = [6340, 745, 7480, null, 2065, null];
  const pairs = [null, 665, 4164, null, 1352, null];
  for (const view of ['hits', 'correlations', 'quality']) {
    await tab(view);
    const cards = page.locator('#active .' + view + ':not([hidden]) article');
    for (const card of await cards.all()) {
      const hist = await card.getAttribute('data-hist');
      if (hist === 'timeframes') {
        assert.equal(await card.locator('.tf-quality-count strong').first().textContent(), '1,000');
        continue;
      }
      if (view !== 'quality') {
        const count = (view === 'hits' ? expected : pairs)[Number(hist.slice(-1))];
        const value = await card.locator('.count').innerText();
        if (count === null) {
          assert.equal(value, 'Inactive');
          continue;
        }
        assert.equal(Number(value.split(' ')[0].replaceAll(',', '')), count);
      }
      assert(await card.locator('.plot svg path').count() > 0);
      if (view !== 'quality') {
        await card.locator('button').click();
        await page.locator('#detail svg path').first().waitFor({state: 'attached'});
        await page.mouse.move(0, 0);
        await page.locator('dialog').screenshot({path: path.join(output, hist + '.png')});
        await page.click('#close');
      }
    }
    await screenshot(view);
  }
  assert.deepEqual(errors, []);
}

(async () => {
  const [directory, url = 'http://127.0.0.1:8080/', mode = 'live'] = process.argv.slice(2);
  assert.equal(new URL(url).hostname, '127.0.0.1');
  const browser = await chromium.launch({channel: 'chrome'});
  try {
    const page = await browser.newPage({viewport: {width: 1920, height: 1200}});
    await capture(page, directory, url, mode === 'live');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
