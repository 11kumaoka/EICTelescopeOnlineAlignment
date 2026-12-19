// Host integration test. Only the test harness drives Docker and the external Sender.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn, spawnSync} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright');
const [container, port, out, stopFixtures] = process.argv.slice(2);
if (!stopFixtures || !/^\d+$/.test(port)) throw Error('Expected CONTAINER PORT NEW_OUTPUT STOP_FIXTURES');
fs.mkdirSync(out);
const root = '/work/' + out;
const url = 'http://127.0.0.1:' + port;
const docker = ['exec','-i',container,'bash','-lc','cd /work; exec "$@"','test'];
const python = ['python3','-B','-m','calibration.mosaix_run_control'];
function run(args, input='', expected=0) {
  const proc = spawnSync('docker',[...docker,...args],{input,encoding:'utf8',timeout:150000});
  assert.equal(proc.status,expected,proc.stderr);
  return proc.stdout;
}
function cli(...args) { return JSON.parse(run([...python,...args])); }
function send(id,n,layers,eos) {
  const source = layers===4 ? 'result/step1a/frames.jsonl' : 'result/e2e/small/built/frames.jsonl';
  const frames = fs.readFileSync(source,'utf8').trim().split('\n').filter(x=>!x.startsWith('EOS')).map(x=>JSON.parse(x));
  if (layers===5) for (const tf of frames) {
    tf.hits = tf.hits.filter(h=>h[0]!==5);
    tf.active_layer_mask = 31;
  }
  run(['build/step1/streaming_zeromq/MosaixMxtfSender','tcp://127.0.0.1:'+n,'73',root+'/'+id+'.acks'],
    frames.map(f=>JSON.stringify(f)+'\n').join('')+(eos?'EOS '+frames.length+'\n':''),eos?0:1);
  return frames.length;
}
let service;
async function startServer() {
  const code = 'import subprocess,sys; p=subprocess.Popen(sys.argv[1:]); sys.stdin.readline(); p.terminate(); p.wait()';
  service = spawn('docker',[...docker,'python3','-B','-c',code,'python3','-Bu','-m','calibration.mosaix_run_api',
    '--docker-published','--port',port,'--output',root,'--output','/work/'+stopFixtures],
    {stdio:['pipe','pipe','inherit']});
  await Promise.race([once(service.stdout,'data'),once(service,'exit').then(()=>{throw Error('Web server exited');})]);
}
async function shutdown() {
  if (service && service.exitCode===null) {
    const closed = once(service,'exit');
    service.stdin.end(); await closed;
  }
}
async function main() {
  const browser = await chromium.launch({channel:'chrome',headless:true});
  console.log('Google Chrome',browser.version());
  let page = await browser.newPage({viewport:{width:1440,height:950}});
  const errors=[];
  page.on('pageerror',err=>{console.error(err);errors.push(err.message);});
  const shot = name=>page.screenshot({path:path.join(out,name+'.png'),fullPage:true});
  const state = async value=>{
    await page.waitForSelector('#badge[data-status="'+value+'"]',{timeout:180000});
  };
  const click = id=>page.locator('#'+id).click({timeout:12000});
  try {
    await startServer();
    await page.goto(url);
    await page.waitForSelector('#configure');
    await shot('configure');
    let fiveSelected;
    for (const [number,layers,mode] of [[401,6,'gui'],[402,5,'cli-stop'],[403,4,'cli-start'],[404,6,'eos']]) {
      const endpoint=21000+number;
      console.log('Testing',number,mode);
      await click('new');
      await page.fill('[name=run_number]',String(number));
      await page.fill('[name=endpoint]','tcp://127.0.0.1:'+endpoint);
      await page.fill('[name=batch]','5');
      for(let i=0;i<6;i++) {
        await page.locator('#layers input').nth(i).setChecked(layers===4 ? [0,1,2,4].includes(i) : i<layers);
      }
      if(layers===5) await shot('five');
      await click('save');
      await state('configured');
      const id=await page.textContent('#rid');
      assert.equal(cli('status',root,id).manifest.config.active_layers.length,layers);
      assert.ok(await page.isDisabled('#stop'));
      if (mode==='cli-start') cli('start',root,id,'--detach');
      else await click('start');
      await state('running');
      assert.ok(await page.isDisabled('#start'));
      if(mode==='gui') {
        assert.equal((await page.request.post(url+'/api/0/runs/'+id+'/start',{headers:{'X-Mosaix':'1'},data:{}})).status(),409);
        await page.reload();
        await state('running');
        await page.close();
        await shutdown();
        assert.equal(cli('status',root,id).state,'running');
        await startServer();
        page = await browser.newPage({viewport:{width:1440,height:950}});
        page.on('pageerror',err=>errors.push(err.message));
        await page.goto(url);
        await page.click('nav [data-run="'+id+'"]');
        await state('running');
      }
      const count = send(id,endpoint,layers,mode==='eos');
      if (mode==='cli-stop') assert.ok(cli('stop',root,id).accepted);
      else if(mode!=='eos') {
        await click('stop');
        await shot('confirm-'+number);
        await click('cancel');
        assert.equal(cli('status',root,id).state,'running');
        await click('stop');
        const accepted=page.waitForResponse(r=>r.url().endsWith('/stop'));
        await click('submitStop');
        assert.equal((await accepted).status(),202);
        assert.ok(cli('stop',root,id).duplicate);
      }
      await state('completed');
      const result=JSON.parse(fs.readFileSync(path.join(out,id,'verification.json')));
      assert.equal(result.timeframes,count);
      assert.equal(result.termination_reason,mode==='eos'?'external_eos':'operator_stop');
      assert.ok(result.data_verified);
      if (layers===5) {
        fiveSelected=result.selected;
        assert.ok(fiveSelected>0);
      }
      if(mode==='gui') {
        await click('verify');
        await page.waitForSelector('#checks summary.good',{timeout:150000});
        await page.reload();
        await page.waitForSelector('#checks summary.good');
        await shot('completed');
        await click('new');
        await page.fill('[name=run_number]',String(number));
        await click('save');
        await page.waitForSelector('#error:not([hidden])');
        assert.match(await page.textContent('#error'),/reserved/);
      }
      console.log(number,id,count,result.events,result.tracks,result.termination_reason);
    }
    await page.click('nav [data-run^="run-402-"]');
    await state('completed');
    assert.equal(await page.locator('dt:text-is("Alignment 採用 Track") + dd').textContent(),String(fiveSelected));
    await shot('five-result');
    await page.selectOption('#root','1');
    await page.click('nav [data-run^="run-305-"]');
    await state('failed');
    assert.match(await page.textContent('#error'),/タイムアウト/);
    await shot('timeout');
    assert.deepEqual(errors,[]);
    console.log('PASS');
  } catch(e) {
    if (!page.isClosed()) {
      console.error((await page.locator('body').innerText()).slice(0,1100));
      await shot('failure');
    }
    throw e;
  } finally {
    await browser.close();
    await shutdown();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
