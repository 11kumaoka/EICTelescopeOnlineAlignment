// node validation/check_mosaix_snapshot_ui.cjs SNAPSHOT_DIR [CHECKOUT]
// Use the pinned JSROOT reader with the real UI controller and a recording
// painter. This measures ROOT decoding and plot preparation only, not SVG/layout.
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const assert = require('node:assert/strict');
const [source, checkout = path.resolve(__dirname, '..')] = process.argv.slice(2);
const JSROOT = require(path.join(path.resolve(checkout), 'external/jsroot-7.10.1/jsroot.js'));
const ui = path.resolve(checkout, 'visualization/mosaix');
const legacy = !fs.existsSync(path.join(ui, 'series.js'));
const drawn = [], requests = [], ids = new Map();
class Element {
  constructor(text, value) {this.textContent=text; this.value=value ?? '';}
  classList = {add(){}, toggle(){}};
  dataset = {};
  style = {setProperty(){}};
  children = [];
  parts = new Map();
  clientWidth = 600;
  get childElementCount(){ return this.children.length; }
  get options(){return this.children;}
  set id(value) {this.key=value; ids.set('#'+value, this);}
  get id(){return this.key;}
  append(...children){ for(const node of children) { this.children.push(node); if(typeof node==='object') node.parent=this; } }
  prepend(...children){this.children.unshift(...children);}
  add(node){this.append(node);}
  insertRow(){const n=new Element();this.append(n);return n;}
  before(){}
  replaceWith(node) {
    node.remove();
    this.parent.children[this.parent.children.indexOf(this)]=node;
    node.parent=this.parent;
  }
  remove(){
    if (this.parent) this.parent.children=this.parent.children.filter(n=>n!==this);
    if (this.key) ids.delete('#'+this.key);
  }
  replaceChildren(...children){this.children=[];this.append(...children);}
  querySelector(key){if(!this.parts.has(key)) this.parts.set(key,new Element()); return this.parts.get(key);}
  querySelectorAll(){return [];}
  setAttribute(){}
  addEventListener(){}
}
const get = key => {
  if (key === '#active') return ids.get(key);
  if (!ids.has(key)) ids.set(key,new Element());
  return ids.get(key);
};
get('#plots').dataset.view='hits';
for(const [id,value] of Object.entries({reference:'',pairs:'adjacent',radius:'0',interval:'auto', 'map-fit':'data'}))
  get('#'+id).value=value;
const document = {querySelector:get, querySelectorAll:()=>[],createElement:()=>new Element(),
  addEventListener(){},getElementById:id=>get('#'+id),dispatchEvent(){}};
let meta;
const context = vm.createContext({
  window:{mosaixSetMode:true,addEventListener(){}}, document, Option:Element,
  console, clearTimeout, setTimeout, daqPlanes:null, sensorBounds:Array(6).fill([[-30,30],[-30,30]]),
  JSROOT:{...JSROOT, cleanup(){}, async draw(node,hist){
    drawn.push(hist);
    return {getFramePainter:()=>({async zoom(){}}),getG:()=>null};
  }}
});
const run = text=>vm.runInContext(text,context);
for (const script of ['alignment','correlations',...(legacy?[]:['series']),'dashboard']) {
  const code=fs.readFileSync(path.join(ui,script+'.js'),'utf8');
  run(script==='dashboard' ? code.slice(0,code.lastIndexOf('\nrefresh();')) : code);
}
context.readFile=async name=>{
  requests.push(name);
  if (name==='latest.json') return meta;
  const data=fs.readFileSync(path.join(source,name));
  return data.buffer.slice(data.byteOffset,data.byteOffset+data.byteLength);
};
run('fetchData=readFile; paused=true;');
async function display(view, action, target) {
  get('#plots').dataset.view=view;
  drawn.length=0;
  const before=process.cpuUsage(), start=performance.now();
  const result=await run('load('+[action,target,0].map(v=>JSON.stringify(v)??'undefined').join(',')+')');
  const ms=performance.now()-start, cpu=process.cpuUsage(before);
  if (!target) run('current=sharedSnapshot.meta');
  assert.equal(result.snapshot_id, get('#active').dataset.snapshot);
  return {ms,cpu:(cpu.user+cpu.system)/1000,plots:drawn.length,
    bins:drawn.reduce((n,h)=>n+(h.fArray?.byteLength||0),0)};
}
(async()=>{
  const files=fs.readdirSync(source).filter(f=>/^snapshot_\d+\.root$/.test(f)).sort();
  assert(files.length);
  const index=async f=>JSON.parse((await (await JSROOT.openFile(await context.readFile(f))).readObject('snapshot_metadata')).fString);
  const first=await index(files[0]), last=await index(files.at(-1));
  meta=last;
  const values=[];
  for(let n=0;n<6;n++) {
    if (!legacy) run('displayedMaps.clear()');
    run('current=sharedSnapshot=undefined');
    values.push(await display('hits'));
  }
  const median=k=>values.slice(1).map(x=>x[k]).sort((a,b)=>a-b)[2];
  console.log({legacy,tf:meta.timeframes,plots:median('plots'),arrayBytes:median('bins'),
    medianPrepMs:median('ms'),medianCpuMs:median('cpu')});
  if (legacy) return;
  assert.equal(drawn.length,6);
  const initial=drawn.map(h=>h.fEntries);
  assert.equal((await display('hits','view')).plots,0); // unchanged maps keep painters
  const count=requests.length;
  assert.equal((await display('hits')).plots,0);
  assert.equal(requests.length,count+1); // index only
  for (const view of ['events','alignment','statistics']) assert.equal((await display(view,'view')).plots,0);
  assert.equal(requests.length,count+1);
  await display('tracks','view');
  for (const graph of drawn.filter(h=>h._typename==='TGraph')) {
    assert(graph.fNpoints<=1204);
    assert.equal(graph.fNpoints,graph.fX.length);
    assert.equal(graph.fX.length,graph.fY.length);
  }
  await display('quality','view');
  assert(drawn.some(h=>h.fName==='delta_time_ref0_l1'));
  meta=first;
  await display('hits','reset');
  assert(drawn.every(h=>h.fEntries===0));
  meta=last;
  await display('hits',undefined,'hits');
  assert.deepEqual(drawn.map(h=>h.fEntries),initial.map((n,i)=>n-first.entries['hit_xy_l'+i]));
  assert.equal((await display('correlations','view')).plots,10);
  assert(drawn.every(h=>h.fEntries===0));
  await display('correlations',undefined,'correlations');
  const pinned=requests.length;
  for (const pairs of ['adjacent','reference']) for(const radius of ['overlap','0','1','2']) {
    get('#pairs').value=pairs; get('#radius').value=radius;
    for (const ref of pairs==='adjacent' ? [0] : [0,1,2,3,4,5]) {
      get('#reference').value=String(ref);
      await display('correlations','reference');
      const visible=run('Array.from(displayedMaps.values(), item => item.hist)');
      assert.equal(visible.length,10);
      for (const h of visible) {
        assert.equal(h.fEntries,last.entries[h.fName]-first.entries[h.fName]);
        assert.equal(h.fArray.reduce((a,b)=>a+b,0),h.fEntries);
      }
    }
  }
  assert.equal(requests.length,pinned);
  await display('hits','cumulative');
  assert.deepEqual(drawn.map(h=>h.fEntries),initial);
  const saved=get('#active');
  meta={...last,snapshot_id:9999999,file:'snapshot_9999999.root'};
  await assert.rejects(display('hits',undefined,'hits'));
  assert.equal(get('#active'),saved);
  console.log('PASS: 7 views, 28 correlation selections, pinned manual snapshots, reset, full counts & last-good display');
})().catch(e=>{console.error(e);process.exitCode=1;});
