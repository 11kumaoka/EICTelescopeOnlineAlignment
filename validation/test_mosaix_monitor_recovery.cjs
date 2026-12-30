// Run with node --test. Exercise the actual monitoring scripts without starting ROOT or a server.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Node {
  constructor(text='', value) { this.textContent = text; this._value = value; }
  get value() { return this._value ?? this.children[this.selectedIndex]?.value ?? ''; }
  set value(value) { this._value = value; }
  children = [];
  attrs = {};
  dataset = {};
  style = {setProperty() {}};
  listeners = [];
  parts = {};
  selectedIndex = 0;
  textContent = '';
  get childElementCount() { return this.children.length; }
  get options() { return this.children; }
  querySelector(name) {
    const defaults = {'#tracking-points':'outlier','#tracking-residual':'radius','#tracking-layer':''};
    return this.parts[name] ??= new Node('',defaults[name]);
  }
  querySelectorAll() { return []; }
  closest(name) { return this.querySelector(name); }
  replaceChildren(...items) { this.children = items; }
  prepend(...items) { this.children.unshift(...items); }
  append(...items) { this.children.push(...items); }
  add(item) { this.append(item); }
  insertRow() { const row = new Node(); this.append(row); return row; }
  insertCell() { return this.insertRow(); }
  setAttribute(key, val) { this.attrs[key] = val; }
  addEventListener(_, fn) { this.listeners.push(fn); }
}

async function dashboard(archive = false, setMode = false) {
  const listeners = {};
  const root = new Node();
  const get = name => root.querySelector('#' + name);
  const plots = get('plots'), tab = new Node(), timers = new Map(), calls = [];
  plots.dataset.view = 'hits';
  get('interval').value = '2';
  const data = {
    '/latest.json':404,
    '/tracking.json':null,
    '/set_alignment.json':setMode ? 503 : {enabled:false,runs:[]},
    '/fits.json':{enabled:true, runs:[]},
    '/geometry.json':{enabled:true, runs:[]},
    '/statistics.json':[{session:'statistics-sample', samples:[{run_id:'run93',run_number:93,
      elapsed:1,received:100,processed:100,version:0,layers:[1,2,3,4,5,6]}]}],
    '/events.json':{planes:{0:[0,1].map(x=>({x,spans:[[-1,1]],ySpans:[[-1,1]]}))},
      events:[1,2].map(event=>({run:93,tf:1,event,version:0,tracks:[],clusters:0,raw:[],otherClusters:[]}))}
  };
  const context = vm.createContext({
    window:{mosaixArchive:archive,mosaixSetMode:setMode,addEventListener(){}}, AbortSignal, daqPlanes:null, Option:Node,
    JSROOT:{ObjectPainter:class {addColor(){}}},
    CustomEvent:class { constructor(type,{detail}) { this.type = type; this.detail = detail; } },
    document:{getElementById:id=>id==='set-summary' ? null : get(id),querySelector:name=>root.querySelector(name),
      addEventListener:(event,fn)=>{(listeners[event] ??= []).push(fn);},
      dispatchEvent:event=>listeners[event.type]?.forEach(fn=>fn(event)),
      querySelectorAll:()=>[tab],createElement:()=>new Node(),createElementNS:()=>new Node()},
    clearTimeout:fn=>timers.delete(fn),setTimeout(fn,ms){timers.set(fn,ms);return fn;},
    async fetch(url) {
      url = url.split('?')[0];
      calls.push(url);
      const value = data[url];
      if (value instanceof Error) throw value;
      if (typeof value === 'number') return {ok:false,status:value};
      return {ok:true,headers:{get:()=>data.state},
        text:async()=>typeof value === 'string' ? value : JSON.stringify(value)};
    }
  });
  const run = src => vm.runInContext(src,context);
  for (const file of ['alignment','set_alignment','fits','geometry','statistics','events','tracking','subtf','dashboard'])
    run(fs.readFileSync(path.join(__dirname,'../visualization/mosaix',file+'.js'),'utf8'));
  listeners.DOMContentLoaded.forEach(fn=>fn());
  await new Promise(setImmediate);
  const select = async view => {
    plots.dataset.view = view;
    await Promise.all(listeners['mosaix-view'].map(fn=>fn()));
  };
  const warnings = view => plots.children.filter(node=>node.dataset.feed === view && node.textContent)
    .map(node=>node.textContent).join(' ');
  return {get,data,run,select,warnings,timers,calls};
}

test('background pages suspend polling, including the set feed shared across tabs', async () => {
  const {run, select, calls} = await dashboard(false, true);
  assert.deepEqual(calls, ['/latest.json']);
  await select('statistics');
  assert.deepEqual(calls.slice(1).sort(), ['/set_alignment.json','/statistics.json']);
  run('document.hidden = true');
  const count = calls.length;
  for (const name of ['alignment', 'events', 'tracks', 'statistics']) await select(name);
  await run('refresh()');
  assert.equal(calls.length, count);
  run('document.hidden = false');
  await select('events');
  assert.deepEqual(calls.slice(count), ['/events.json']);
});

test('hidden tabs stay idle, visited tabs retain results on disconnect and clear stale warnings on identical recovery',async()=>{
  const {get,data,select,warnings,timers} = await dashboard();
  assert.equal([...timers.values()].filter(t=>t===30000).length,0);
  for (const [view,feeds] of [['events',['events']],['alignment',['fits','geometry']],['statistics',['statistics']]]) {
    await select(view);
    const previous = feeds.map(feed=>get(feed).children[0]);
    assert.ok(previous.every(Boolean));
    const original = {...data};
    for (const feed of feeds) data['/'+feed+'.json'] = new TypeError('Failed to fetch');
    await select(view);
    assert.equal(warnings(view).match(/Offline/g)?.length,feeds.length);
    assert.match(warnings(view),/Stale data/);
    for (const [i,feed] of feeds.entries()) assert.equal(get(feed).children[0],previous[i]);
    Object.assign(data,original);
    await select(view);
    assert.equal(warnings(view),'');
    for (const [i,feed] of feeds.entries()) assert.equal(get(feed).children[0],previous[i]);
  }
});

test('HTTP and invalid payloads differ from an offline server and never erase the last event',async()=>{
  const {get,data,select,warnings} = await dashboard();
  await select('events');
  const events = data['/events.json'], card = get('events').children[0];
  card.querySelector('#event-back').onclick();
  for (const [value,re] of [[503,/HTTP 503/],['{',/Invalid/],[{},/Invalid/],[{events:[{}]},/Invalid/]]) {
    data['/events.json'] = value;
    await select('events');
    assert.match(warnings('events'),re);
    assert.doesNotMatch(warnings('events'),/Offline/);
    assert.equal(get('events').children[0],card);
  }
  data['/events.json'] = {...events,events:[...events.events,{...events.events[1],event:3}]};
  await select('events');
  assert.equal(warnings('events'),'');
  assert.equal(card.querySelector('select').options.length,3);
  assert.equal(card.querySelector('select').selectedIndex,0);
});

test('SubTF retains only matching run and mask data, even as run counts increase',async()=>{
  const {get,data,run,warnings} = await dashboard();
  const update = count=>run('updateSubTF({run_id:"a",run_numbers:{93:'+count+'}})');
  const sidecar = {run_id:'a',run_number:93,active_layer_mask:63,timeframes:1,
    history:[[1,[1,1,1,1,1,1]]],distribution:Array(6).fill([[1,1]]),unknown:Array(6).fill(0)};
  data['/subtf.json'] = sidecar;
  await update(1);
  const panel = get('subtf'), chart = panel.children[2];
  assert.ok(chart);
  data['/subtf.json'] = new TypeError();
  await update(2);
  assert.equal(panel.children[2],chart);
  assert.match(warnings('quality'),/Stale data/);
  data['/subtf.json'] = sidecar;
  await update(3);
  assert.equal(warnings('quality'),'');
  data['/subtf.json'] = 503;
  await run('updateSubTF({run_id:"b",run_numbers:{94:1}})');
  assert.match(panel.children[0].children[1].textContent,/Unknown/);
  assert.doesNotMatch(warnings('quality'),/Stale data/);
});

test('failed-run state and interrupted selection are explicit, masks are protected',async()=>{
  const {get,run,data} = await dashboard();
  data['/latest.json'] = {};
  data.state = 'failed';
  await run("fetchData('latest.json',true)");
  assert.match(get('run-state').textContent,/Replay failed/);
  assert.equal(run('canApplyMask({live:true})'),false);
  const warning = run("fitSummary({}, {version:0,selection_warning:{code:'interrupted_selection',unaccounted_tracks:3}})");
  assert.match(warning.children[0].textContent,/3 unaccounted tracks/);
  data.state = 'running';
  await run("fetchData('latest.json',true)");
  assert.equal(get('run-state').hidden,true);
  assert.equal(run('canApplyMask({live:true})'),true);
});

test('acquisition and track-set status are separate after readout closes',async()=>{
  const {get,run} = await dashboard(false,true);
  for (const [state,text] of [['aligning',/Alignment in progress/],
      ['alignment-failed',/Alignment failed/],['alignment-unavailable',/status unavailable/],
      ['completed',/completed/],['stopped',/stopped/]]) {
    run(`updateRunState('${state}')`);
    assert.match(get('run-state').textContent,text);
    assert.equal(run('canApplyMask({live:true})'),false);
  }
  run("updateRunState(null)");
  assert.equal(run('canApplyMask({live:true})'),true);
});

test('archive loads each feed on demand once, with no live polling or mask changes',async()=>{
  const {get,run,select,calls,timers} = await dashboard(true);
  assert.equal(get('toggle').hidden,true);
  assert.equal(run('views.tracks().filter(item=>item.residual).length'),12);
  assert.equal(run('canApplyMask({live:true})'),false);
  assert.deepEqual(calls,['/latest.json']);
  for (const view of ['events','alignment','statistics','tracks','events','alignment']) await select(view);
  assert.deepEqual(calls,['/latest.json','/events.json','/fits.json','/geometry.json','/set_alignment.json','/statistics.json','/tracking.json']);
  assert.equal(timers.size,0);
});

const textOf = node => [node.textContent, ...node.children.map(textOf)].join(' ');

test('dual event views and zoom keep one event, with predicted and displayed residuals distinct',async()=>{
  const {get,data,select,warnings} = await dashboard();
  const panel = get('events'), first = data['/events.json'].events[0];
  first.tileRetrySeeds=1;
  first.tracks.push({position:[0,0,0],momentum:[1,0,0],seed:1,direction:'backward',tileRetry:true,
    chi2:1,ndf:2,alignment:'accepted',measurementChi2:[1],outlierChi2:[20],
    clusters:[{index:2,layer:0,position:[0,0,0],residualUm:[0,0]}],outlierCount:1,
    outlierClusters:[{index:4,layer:1,position:[1,-.0906,.03],residualUm:[-90.6,30]}]});
  first.attempts=[{seed:1,direction:'backward',status:'accepted',tileRetry:true,measurements:1,outliers:1,
    nonSourceStates:[{traversal:0,hole:true,insideBounds:false,surfaceId:'9987'}],
    states:[{traversal:1,insideBounds:true,predictedLocalMM:[1,2],innovationCovarianceMM2:[[.0004,0],[0,.0001]],measurement:4,cluster:4,outlier:true,chi2:20,residualMM:[.078,.05],sigmaMM:[.02,.01]}]}];
  first.clusters=2;
  const other=data['/events.json'].events[1];
  Object.assign(other,{stage:'ckf',seedCount:2,ckfCount:0,attempts:[{seed:0,direction:'forward',
    status:'tooFewMeasurements',measurements:2,outliers:2}]});
  await select('events');
  assert.equal(warnings('events'),'');
  const part = k=>panel.children[0].querySelector(k);
  assert.match(textOf(part('.event-details')),/Alignment · Accepted/);
  assert.match(textOf(part('.event-info')),/Tile retry · 1 seed/);
  assert.equal(textOf(part('.event-details')).match(/Tile retry/g).length,2);
  assert.match(textOf(part('.event-details')),/Δ\(78.0, 50.0\) σ\(20.0, 10.0\)/);
  assert.match(textOf(part('.event-details')),/Hole · Outside tile.*Inside tile/);
  assert.match(textOf(part('.event-details')),/-90.6/);
  assert.match(part('#event-y').attrs['aria-label'],/X and Y/);
  assert.match(part('#event-z').attrs['aria-label'],/X and Z/);
  assert.match(part('#event-dy').attrs['aria-label'],/±100/);
  part('.event-zoom button').onclick();
  assert.match(part('#event-dy').attrs['aria-label'],/±25/);
  part('#event-xz').onclick();
  assert.equal(part('#event-y').attrs.style,'display:none');
  part('#event-both').onclick();
  assert.equal(part('#event-y').attrs.style,'');
  part('#event-next').onclick();
  assert.equal(part('.event-zoom').hidden,true);
  assert.match(textOf(part('.event-details')),/Too few measurements/);
  assert.match(textOf(part('.event-info')),/Seeds 2 → CKF tracks 0/);
  assert.doesNotMatch(textOf(part('.event-info')),/Tile retry/);
});

function finalEvents(source) {
  const planes = source.planes[0].map(p=>({...p, x:p.x+10}));
  return {status:'ready', planes:{6:planes}, events:source.events.map((e,i)=>({
    ...e, version:6, set:6, setStatus:'INCOMPLETE', calibration:'applied-from-set-5',
    event:i, acquisitionEvent:e.event, tracks:i ? [] : [{
      position:[10,0,0], momentum:[1,0,0], chi2:1, ndf:2,
      clusters:[{index:0, layer:0, position:[10,0,0], residualUm:[1,2]}]
    }]
  }))};
}

test('saved display opens Final with its own geometry, verified acquisition ID and applied calibration',async()=>{
  const {get,data,select,warnings}=await dashboard(true,true);
  const source=data['/events.json'];
  source.final=finalEvents(source);
  await select('events');
  assert.equal(warnings('events'),'');
  const part = k=>get('events').children[0].querySelector(k);
  assert.equal(part('#event-final').attrs['aria-pressed'],true);
  assert.equal(part('select').value,'93/1/0');
  assert.match(textOf(part('.event-info')),/Final · Set #6 · INCOMPLETE.*Matched to acquisition Event 1.*applied-from-set-5/);
  assert.match(textOf(part('#event-z')),/10\.00 mm/);
  assert.match(part('strong').textContent,/1 track /);
  part('#event-xy').onclick();
  part('#event-acquisition').onclick();
  assert.equal(part('select').value,'93/1/1');
  assert.match(textOf(part('.event-info')),/Acquisition · Geometry v0/);
  assert.doesNotMatch(textOf(part('#event-y')),/10\.00 mm/);
  assert.match(part('strong').textContent,/0 tracks /);
  part('#event-final').onclick();
  assert.equal(part('select').value,'93/1/0');
  assert.equal(part('#event-z').attrs.style,'display:none');
  assert.match(textOf(part('#event-y')),/10\.00 mm/);
  assert.equal(part('#event-xy').attrs['aria-pressed'],true);
});

test('live event waits for its matched final, allows browsing older sets and rejects an unverified ID',async()=>{
  const {get,data,select,warnings}=await dashboard(false,true);
  const source=data['/events.json'];
  source.final={status:'pending'};
  await select('events');
  const part = k=>get('events').children[0].querySelector(k);
  assert.equal(part('#event-acquisition').attrs['aria-pressed'],true);
  part('#event-final').onclick();
  assert.match(part('.event-empty').textContent,/Waiting for final reconstruction for TF 1 \/ Event 2/);
  assert.equal(part('.event-report').hidden,true);
  assert.equal(part('#event-last').disabled,true);
  source.final=finalEvents(source);
  source.final.events.forEach(e=>e.tf=0);
  await select('events');
  assert.equal(part('select').selectedIndex,-1);
  assert.equal(part('#event-last').disabled,false);
  assert.match(part('.event-empty').textContent,/Waiting for final reconstruction/);
  source.final=finalEvents(source);
  await select('events');
  assert.equal(part('select').value,'93/1/1');
  assert.equal(part('.event-report').hidden,false);
  part('#event-acquisition').onclick();
  assert.equal(part('select').value,'93/1/2');
  // A reused event ID on its own must never select an unrelated event.
  Object.assign(source.final.events[1],{event:2,acquisitionEvent:null});
  await select('events');
  part('#event-final').onclick();
  assert.equal(part('select').selectedIndex,-1);
  assert.match(part('.event-empty').textContent,/No verified final match/);
  assert.equal(part('.event-report').hidden,true);
  part('#event-last').onclick();
  assert.equal(part('select').value,'93/1/2');
  assert.equal(part('.event-report').hidden,false);
  part('#event-acquisition').onclick();
  assert.match(part('.event-empty').textContent,/No verified acquisition match/);
  part('#event-track').onclick();
  source.final={status:'unavailable'};
  await select('events');
  part('#event-final').onclick();
  assert.match(part('.event-empty').textContent,/Final reconstruction unavailable/);
  part('#event-acquisition').onclick();
  assert.equal(part('.event-report').hidden,false);
  assert.equal(warnings('events'),'');
});

test('tracks diagnostics separate versions, point types, stages and preserve filters',async()=>{
  const {data,get,select,warnings} = await dashboard();
  const group=get('tracking-diagnostics');
  const item={n:1,chi2:[0,1],dy:[1,0],dz:[0,1],radius:[1,0]};
  const empty={n:0,chi2:[0,0],dy:[0,0],dz:[0,0],radius:[0,0]};
  const group0={events:24,tracks:3,noTrack:{noSeed:21},attempts:{},decisions:{accepted:1},
    acceptedWithOutliers:1,withOutliers:1,layers:[{used:item,outlier:empty},{used:item,outlier:item}]};
  data['/tracking.json']={versions:{0:group0},edges:{chi2:[15],dy:[0],dz:[0],radius:[10]}};
  await select('tracks');
  assert.equal(warnings('tracks'),'');
  const card=group.children[0], part=k=>card.querySelector(k);
  assert.match(textOf(part('.tracking-charts')),/1 points/);
  assert.match(textOf(part('tbody')),/50.0%/);
  assert.match(textOf(part('.tracking-reasons div')),/No seed formed · 21/);
  part('#tracking-points').value='used';
  part('#tracking-points').onchange();
  assert.match(textOf(part('.tracking-charts')),/2 points/);
  part('#tracking-version').selectedIndex=1;
  part('#tracking-version').onchange();
  data['/tracking.json'].versions[1]={...group0,events:6};
  await select('tracks');
  assert.match(textOf(part('.count')),/24 events/);
  assert.match(textOf(part('.tracking-charts')),/2 points/);
  part('#tracking-version').selectedIndex=0;
  part('#tracking-version').onchange();
  assert.match(textOf(part('.count')),/6 events/);
});


for (const archive of [false,true]) test((archive ? 'saved' : 'live') +
    ' Tracks loads only stable residuals before Alignment has been opened',async()=>{
  const {get,run,data,select,warnings,calls} = await dashboard(archive,true);
  const panel = get('stable-track-residuals');
  assert.equal(panel.hidden,false);
  assert.equal(get('plots').dataset.setMode,'true');
  assert.equal(run('views.tracks().filter(item=>item.residual).length'),0);
  const stats = run(`trackStats({entries:{track_chi2:1,track_chi2_ndf:1,track_ndf:1,
    track_measurements:1,tracks_per_event:2}},views.tracks())`);
  assert.match(textOf(stats),/Resolved tracks 1/);
  assert.doesNotMatch(textOf(stats),/residuals/);
  const item={n:1,chi2:[0,1]};
  data['/tracking.json']={versions:{0:{events:1,tracks:1,noTrack:{},attempts:{},decisions:{},
    acceptedWithOutliers:0,withOutliers:0,layers:[{used:item,outlier:item}]}},edges:{chi2:[15]}};
  if (archive) assert.deepEqual(calls,['/latest.json']);
  else {
    await select('tracks');
    assert.match(warnings('sets'),/503/);
    assert.match(textOf(panel),/Waiting/);
  }
  const hist={count:1,sum:1,sum_squares:1,bins:Array(402).fill(0)};
  hist.bins[203]=1;
  const stable={set_id:0,status:'STABLE',history:[],calibration_id:'v-test',
    stable_residuals:{x:Array(6).fill(hist),y:Array(6).fill(hist)}};
  const candidate={...stable,set_id:1,status:'NOT_CONVERGED'};
  const feed = {enabled:true,runs:[{run_id:'r',run_number:93,state:'RUNNING',chi2_diagnostic_only:true,
    sets:[stable,candidate]}]};
  data['/set_alignment.json']=feed;
  await select('tracks');
  assert.equal(warnings('tracks')+warnings('sets'),'');
  const diagnostics=get('tracking-diagnostics').children[0];
  assert.doesNotMatch(diagnostics.innerHTML,/tracking-residual/);
  assert.match(textOf(diagnostics.querySelector('.tracking-charts')),/Cluster χ²/);
  assert.equal(diagnostics.querySelector('.tracking-charts').children.length,1);
  assert.match(textOf(panel),/1 \/ 1 stable sets/);
  assert.doesNotMatch(textOf(get('set-alignment')), /Stable residuals|Global Y/);
  assert.equal(textOf(panel).match(/1 entries/g).length,12);
  assert.match(textOf(panel),/L5 · Global Z/);
  if (archive) {
    await select('alignment');
    assert.equal(calls.filter(url=>url==='/set_alignment.json').length,1);
  } else {
    assert.ok([...get('plots').children].some(n=>n.dataset.feed==='sets'));
    data['/set_alignment.json']=new TypeError('Offline');
    await select('tracks');
    assert.match(warnings('sets'),/Stale data/);
    assert.match(textOf(panel),/1 \/ 1 stable sets/);
    data['/set_alignment.json']={enabled:false,runs:[]};
    await select('tracks');
    assert.match(textOf(panel),/Waiting/);
    assert.doesNotMatch(textOf(panel),/entries/);
  }
});

test('timed fits use actual track counts, cumulative plot coordinates and the sealed subset', async()=>{
  const {get,data,select,warnings} = await dashboard();
  const rows = [12,50,25,4].map((count,i)=>({
    id:'batch'+i, sequence:i, count, end:[12,62,87,91][i], complete:i<3,
    status:i<3?'fitted':'incomplete', close_reason:['time','count','time','end'][i],
    first_window:i*200, last_window:i*200+100,
    chi2_sum:[24,150,25,undefined][i], output:null,
    estimates:i<3?[{layer:1,parameter:'Y',unit:'µm',value:2,error:.2}]:[]
  }));
  data['/fits.json']={enabled:true,runs:[{id:'r',number:93,fixed:[],
    versions:[{version:0,size:50,max_set_windows:200,rows}]}]};
  await select('alignment');
  assert.equal(warnings('alignment'),'');
  const [controls,,history,charts,bottom]=get('fits').children;
  assert.match(textOf(controls),/up to 50 tracks or 0.01 s/);
  const points = chart => chart.children[1].children.filter(n=>n.attrs['data-point']!==undefined);
  const [,mean,total] = history.children;
  assert.match(textOf(points(mean)[0]),/2.2874.*n = 87/);
  assert.equal(points(total).length,3);
  assert.match(textOf(points(total)[0]),/24.0000.*n = 12/);
  const graph=charts.children[0].children[1];
  const batches=graph.children.filter(n=>n.attrs['data-batch']!==undefined);
  assert.equal(batches.length,3);
  assert.match(textOf(batches[2]),/87/);
  const [a,b,c]=batches.map(n=>n.children.at(-1).attrs.cx);
  assert(Math.abs((b-a)/(c-b)-2)<1e-8);
  const [list,detail]=bottom.children;
  assert.match(textOf(detail),/25 tracks in set.*Time limit.*Windows 400–500/);
  assert.deepEqual(list.children[0].children.slice(1).map(row=>row.children[2].textContent),['12','62','87','91']);
});

for (const archive of [false,true]) test((archive ? 'saved' : 'live') +
    ' Statistics opens before Alignment and keeps acquisition separate from the set fits', async()=>{
  const {data,get,select,calls,warnings} = await dashboard(archive,true);
  Object.assign(data['/statistics.json'][0].samples[0], {candidates:57343,tracks:8908,alignment:613});
  const step = {status:'stable', mean_chi2:4, tracks:81, resolved:99, iteration:1};
  const stable = {set_id:0,history:[{...step,status:'update',iteration:0},step],status:'STABLE'};
  data['/set_alignment.json']={enabled:true,runs:[{run_id:'run93',run_number:93,sets:[stable]}]};
  data['/fits.json']={enabled:true,runs:[{id:'run93',number:93,versions:[{version:0,
    selection:{accepted:2,resolved:4,rejected:{outlier:2}},
    rows:[{count:2,sequence:0,status:'pending',estimates:[]}]}]}]};
  await select('statistics');
  assert.equal(warnings('statistics')+warnings('sets'),'');
  assert.ok(calls.includes('/set_alignment.json'));
  const acquisition = get('statistics').children[2].children.find(card =>
    card.children[0].textContent === 'Physics event candidates & tracks');
  assert.match(textOf(acquisition), /Candidates 57,343.*Reconstructed 8,908.*Alignment 613.*Elapsed time \(s\)/);
  assert.match(textOf(get('statistics')),/Geometry changes.*Re-tracked updates 1.*STABLE sets 1/);
  assert.match(textOf(get('statistics')),/Resolved 99.*Alignment accepted 81/);
  await select('alignment');
  assert.equal(warnings('alignment')+warnings('sets'),'');
  assert.match(textOf(get('fits')),/Acquisition selection.*2 \/ 4 tracks accepted/);
  assert.doesNotMatch(textOf(get('fits')),/Pending|Not applied|No fitted/);
  assert.match(textOf(get('set-alignment')),/Alignment fits.*Total χ² per track set/);
  assert.ok(!calls.includes('/geometry.json'));
});

test('event detail stays pinned while paused and a late reply cannot replace the selection',async()=>{
  const {get,data,select,run,calls} = await dashboard();
  const events = data['/events.json'].events;
  const first = {...events[0], seedCount:3};
  const ref = '0123456789abcdef01234567-1';
  events[0] = {run:93,tf:1,event:1,version:0,trackCount:0,detail:ref};
  run('paused=true');
  await select('events');
  const part = key=>get('events').children[0].querySelector(key);
  const n = calls.length;
  data['/events.json'] = {detail:ref,event:first};
  part('#event-back').onclick();
  assert.equal(part('.event-report').hidden,true);
  assert.equal(part('.event-load').hidden,false);
  part('#event-next').onclick();
  await new Promise(setImmediate);
  assert.equal(part('select').value,'93/1/2');
  assert.equal(part('.event-report').hidden,false);
  assert.doesNotMatch(textOf(part('.event-info')),/Seeds 3/);
  assert.equal(calls.length,n+1);
  data['/events.json'] = null;
  part('#event-back').onclick();
  await new Promise(setImmediate);
  assert.match(part('.event-load').textContent,/unavailable/);
  assert.equal(part('.event-report').hidden,true);
  part('#event-next').onclick();
  data['/events.json'] = {detail:ref,event:first};
  part('#event-back').onclick();
  await new Promise(setImmediate);
  assert.equal(part('select').value,'93/1/1');
  assert.equal(part('.event-load').hidden,true);
  assert.equal(part('.event-report').hidden,false);
  assert.match(textOf(part('.event-info')),/Seeds 3/);
  part('#event-xy').onclick();
  assert.equal(calls.length,n+3);
});
