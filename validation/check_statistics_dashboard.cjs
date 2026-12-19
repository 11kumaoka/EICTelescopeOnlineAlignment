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
    const panel = page.locator('#statistics');
    const selector = panel.locator('select');
    const fields = panel.locator('dd');
    await selector.waitFor();
    assert.equal(await selector.locator('option').count(),2);
    assert.equal(await fields.first().textContent(),String(JSON.parse(lines[0]).received));
    await page.click('#toggle');
    fs.appendFileSync(active,lines[1].slice(10)+'\n');
    await page.waitForTimeout(1300);
    assert.equal(await fields.nth(1).textContent(),'0');
    await page.click('#toggle');
    await panel.locator('dd').nth(1).getByText(String(JSON.parse(lines[1]).processed),{exact:true}).waitFor();
    fs.appendFileSync(active,lines.slice(2).join('\n')+'\n');
    await panel.getByText('v1',{exact:true}).waitFor();
    assert.deepEqual(await fields.allTextContents(),['7,200','7,200','5,820','5,672',
      (445300/5304).toFixed(2)+'%','843','v1']);
    assert.equal(await panel.locator('svg').count(),6);
    assert.match(await panel.textContent(),/Reconstructed 5,304/);
    assert.match(await panel.textContent(),/Alignment 4,453/);
    await page.mouse.move(0,0);
    await page.screenshot({path:path.join(output,'statistics.png'),fullPage:true});
    const layer = panel.locator('.version-chart').nth(3);
    await layer.locator('button').first().click();
    assert.equal(await layer.locator('circle').count(),5);
    await layer.locator('button').first().click();
    await selector.selectOption({index:1});
    assert.equal(await fields.nth(2).textContent(),'9,970');
    assert.match(await panel.textContent(),/L3 N\/A/);
    assert.match(await panel.textContent(),/L5 N\/A/);
    await page.waitForTimeout(1300);
    assert.equal(await fields.nth(5).textContent(),'N/A');
    assert.equal(await page.getAttribute('#active','data-snapshot'),String(meta.snapshot_id));
    await page.click('[data-tab=tracks]');
    assert(await panel.isHidden());
    assert.deepEqual(errors,[]);
    console.log('Statistics, partial lines, pause/resume, run isolation and inactive layers passed');
  } finally {
    server.kill();
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
