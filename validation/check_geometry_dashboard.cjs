// Chrome tests on read-only run directories, including a live mailbox without any Fit jobs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright');

const [run, rollback, repeat, output] = process.argv.slice(2);
if (!output) throw Error('Expected STEP1_RUN ROLLBACK_RUN YZRX_REPEAT NEW_OUTPUT');
fs.mkdirSync(output);
const live = path.join(output,'live');
function publish(name, change) {
  const file = path.join(live,name);
  fs.mkdirSync(path.dirname(file),{recursive:true});
  const doc = JSON.parse(fs.readFileSync(path.join(rollback,name)));
  if (change) change(doc);
  fs.writeFileSync(file+'.tmp',JSON.stringify(doc));
  fs.renameSync(file+'.tmp',file);
}
const state = v => publish('mailbox/v'+v+'.json', d=>{d.run_id='live';});
const surface = v => publish('mille/v'+v+'.surfaces.json');
const errors = [];
async function check(page) {
  await page.click('[data-tab=alignment]');
  await page.waitForSelector('#active .alignment');
  await page.selectOption('#interval','1');
  const panel = page.locator('#geometry');
  const select = panel.locator('[name=geometry-run]');
  const field = (kind, axis) => panel.locator('[data-metric="'+kind+'-'+axis+'"]');
  const rows = panel.locator('.geometry-log tr[data-version]');
  const table = panel.locator('.geometry-detail');
  const capture = async name => {
    await page.mouse.move(0,0);
    await panel.screenshot({path:path.join(output,name+'.png')});
  };
  await select.waitFor();
  assert.equal(await rows.count(),2);
  assert.equal(await field('applied','Y').locator('circle').count(),6);
  assert.equal(await field('cumulative','Y').locator('circle').count(),12);
  assert.match(await table.textContent(),/-1.664900/);
  await capture('translation');
  await select.selectOption({index:1});
  assert.equal(await rows.count(),4);
  assert.match(await table.textContent(),/v2 → restore v1 as v3/);
  assert.match(await table.textContent(),/72 tiles matched/);
  assert.equal(await panel.locator('[data-rollback="3"]').count(),6);
  const layer2 = table.locator('tr').nth(4).locator('td');
  assert.deepEqual(await layer2.allTextContents().then(t=>[t[1],t[4],t[7]]),
    ['9.287300','-6.000000','3.287300']);
  await capture('rollback');
  await field('cumulative','Y').locator('[data-version="2"][data-series=L2] circle').click();
  assert.match(await table.textContent(),/v2 · Layer/);
  assert.equal(await layer2.nth(4).textContent(),'6.000000');
  await select.selectOption({index:2});
  assert.equal(await rows.count(),3);
  assert.match(await table.textContent(),/0.089652/);
  assert.equal(await field('applied','Rx').locator('circle').count(),12);
  await capture('repeat');
  await panel.locator('[name=geometry-axes]').selectOption('Rotation');
  await panel.locator('[name=geometry-layer]').selectOption('1');
  assert.equal(await field('cumulative','Rz').locator('circle').count(),3);
  assert.equal(await field('applied','Rx').locator('circle').count(),2);
  await panel.locator('[name=geometry-axes]').selectOption('Translation');
  assert.equal(await field('cumulative','X').locator('circle').count(),3);

  const snapshot = await page.getAttribute('#active','data-snapshot');
  await select.selectOption({index:3});
  await panel.locator('[name=geometry-layer]').selectOption('all');
  assert.equal(await rows.count(),1);
  for (const v of [1,2,3]) {
    state(v);
    await panel.locator('.geometry-log tr[data-version="'+v+'"]').waitFor();
    assert.equal(await field('applied','Y').locator('[data-version="'+v+'"]').count(),0);
    assert.equal(await layer2.nth(5).textContent(),'N/A');
    surface(v);
    await field('applied','Y').locator('[data-version="'+v+'"]').first().waitFor();
    assert.equal(await page.getAttribute('#active','data-snapshot'),snapshot);
  }
  assert.equal(await layer2.nth(5).textContent(),'-6.000000');
  assert.equal(await select.inputValue(),JSON.stringify(['live',42]));
  await page.click('[data-tab=tracks]');
  assert(await panel.isHidden());
  console.log('Applied, cumulative, rollback, YZRx, missing surfaces and live updates passed at snapshot',snapshot);
}

(async()=>{
  state(0);
  surface(0);
  const browser = await chromium.launch({channel:'chrome'});
  console.log('Chrome',browser.version());
  const args = ['-Bu','visualization/mosaix/server.py','--port','0','--snapshots',path.join(run,'snapshots')];
  for (const root of [run,rollback,repeat,live]) args.push('--alignment-run',root);
  const server = spawn('python3',args,{stdio:['ignore','pipe','inherit']});
  try {
    const [line] = await once(server.stdout,'data');
    const page = await browser.newPage({viewport:{width:1540,height:1100}});
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(line.toString().trim());
    await check(page);
    assert.deepEqual(errors,[]);
  } finally {
    server.kill();
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
