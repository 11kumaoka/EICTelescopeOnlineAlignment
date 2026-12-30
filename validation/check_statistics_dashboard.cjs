// Replay actual samples while holding the ROOT snapshot fixed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright');

const [run, measured, output] = process.argv.slice(2);
if (!output) throw Error('Expected PERIODIC_RUN MEASURED_RUN NEW_OUTPUT');
fs.mkdirSync(output);
const source = path.join(run,'snapshots');
const name = fs.readdirSync(source).find(n=>n.startsWith('statistics-'));
const lines = fs.readFileSync(path.join(source,name),'utf8').trim().split('\n');
const initial = JSON.parse(lines[0]);
// Consecutive samples may have the same count while workers are busy.
const next = lines.findIndex(line => JSON.parse(line).processed > initial.processed);
assert(next > 0, 'Expected a later sample with more processed timeframes');
const count = n => n.toLocaleString('en-US');
console.log('Initial processed TF', initial.processed);
const active = path.join(output,name);
const meta = JSON.parse(fs.readFileSync(path.join(source,'latest.json')));
for (const file of [meta.file,'latest.json'])
  fs.copyFileSync(path.join(source,file),path.join(output,file));
fs.writeFileSync(active,lines[0]+'\n'+lines[1].slice(0,10));

(async()=>{
  const browser = await chromium.launch({channel:'chrome'});
  console.log('Chrome',browser.version());
  const server = spawn('python3',['-Bu','visualization/mosaix/server.py','--port','0',
    '--snapshots',output,'--alignment-run',measured],{stdio:['ignore','pipe','inherit']});
  try {
    const [line] = await once(server.stdout,'data');
    const page = await browser.newPage({viewport:{width:1500,height:1000}});
    const errors = [];
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(line.toString().trim());
    await page.waitForSelector('#active',{state:'attached'});
    await page.selectOption('#interval','1');
    await page.click('[data-tab=statistics]');
    await page.waitForSelector('#refresh:enabled',{state:'attached'});
    assert.equal(await page.getAttribute('#active','data-view'),'statistics');
    assert.equal(await page.locator('#active .sheet').count(),0);
    const panel = page.locator('#statistics');
    const selector = panel.locator('select');
    const fields = panel.locator('dd');
    await selector.waitFor();
    assert.equal(await selector.locator('option').count(),2);
    assert.equal(await fields.first().textContent(),count(initial.received));
    assert.equal(await fields.nth(1).textContent(),count(initial.processed));
    await page.click('#toggle');
    fs.appendFileSync(active,lines.slice(1,next+1).join('\n').slice(10)+'\n');
    await page.waitForTimeout(1300);
    assert.equal(await fields.nth(1).textContent(),count(initial.processed));
    await page.click('#toggle');
    await panel.locator('dd').nth(1).getByText(count(JSON.parse(lines[next]).processed),{exact:true}).waitFor();
    fs.appendFileSync(active,lines.slice(next+1).join('\n')+'\n');
    await panel.getByText('v1',{exact:true}).waitFor();
    const five = JSON.parse(lines.at(-1)).layers[5] === null;
    assert.deepEqual(await fields.allTextContents(),five ?
      ['7,200','7,200',(492700/5246).toFixed(2)+'%','508','v1'] :
      ['7,200','7,200',(445300/5304).toFixed(2)+'%','843','v1']);
    assert.deepEqual(await panel.locator('dt').allTextContents(),
      ['Received TF', 'Processed TF', 'Alignment accepted', 'Remaining tracks', 'Geometry']);
    assert.deepEqual(await panel.locator('.version-chart > strong').allTextContents(),
      ['Timeframes', 'Received and processed TFs per second', 'Per-layer hit windows',
       'Physics event candidates & tracks', 'Geometry changes']);
    assert.equal(await panel.locator('svg').count(),5);
    assert.match(await panel.textContent(),five ? /Reconstructed 5,246/ : /Reconstructed 5,304/);
    assert.match(await panel.textContent(),five ? /Alignment 4,927/ : /Alignment 4,453/);
    await page.mouse.move(0,0);
    await page.screenshot({path:path.join(output,'statistics.png'),fullPage:true});
    const layer = panel.locator('.version-chart').filter({hasText:'Per-layer hit windows'});
    await layer.locator('button').first().click();
    if (five) assert.match(await panel.textContent(),/L5 N\/A/);
    assert.equal(await layer.locator('circle').count(),five ? 4 : 5);
    await layer.locator('button').first().click();
    await selector.selectOption({index:1});
    assert.equal(await fields.nth(1).textContent(),'1,000');
    assert.match(await panel.textContent(),/L3 N\/A/);
    assert.match(await panel.textContent(),/L5 N\/A/);
    await page.waitForTimeout(1300);
    assert.equal(await fields.nth(3).textContent(),'N/A');
    assert.equal(await page.getAttribute('#active','data-snapshot'),String(meta.snapshot_id));
    await page.click('[data-tab=tracks]');
    await page.waitForSelector('#refresh:enabled',{state:'attached'});
    assert.equal(await page.getAttribute('#active','data-view'),'tracks');
    assert(await panel.isHidden());
    assert.deepEqual(errors,[]);
    console.log('Statistics, partial lines, pause/resume, run isolation and inactive layers passed');
  } finally {
    server.kill();
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
