// Exercise the actual Run Control form logic without starting a receiver or a browser.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const web = path.join(__dirname, "../calibration/mosaix_web");
const read = file => fs.readFileSync(path.join(web, file), "utf8");
const html = read("index.html");
const fields = Object.fromEntries([...html.matchAll(/<(?:input|select) name="(\w+)"/g)]
  .map(m => [m[1], {value:"", checked:false}]));
const boxes = Array.from({length:6}, (_,i)=>({value:i, checked:true, parentNode:{lastChild:{}}}));
fields.reference.options = boxes.map(()=>({}));
fields.reference.selectedOptions = [fields.reference.options[0]];
const nodes = {
  configure:{elements:fields}, layers:{querySelectorAll:()=>boxes},
  planes:{replaceChildren(){},append(){}}, checks:{querySelectorAll:()=>[],replaceChildren(){}}
};
const element = id => nodes[id] ??= {dataset:{},replaceChildren(...items){this.items=items;}};
const context = vm.createContext({
  document:{getElementById:element, querySelector:()=>({}), createElement:()=>({}),
    createElementNS:()=>({setAttribute(){}})},
  // Hold the startup fetch pending. The test supplies options directly below.
  fetch:()=>new Promise(()=>{})
});
vm.runInContext(read("app.js"),context);
context.defaults = JSON.parse(read("../config/mosaix_run_example.json"));
vm.runInContext('options={defaults,daq_planes:{run93:[1,0,2,6,3,4], moved:[1,0,6,2,3,4]}}',context);
function configure(geometry,mode) {
  assert.ok(html.includes('value="'+mode+'"'));
  fields.geometry.value = geometry;
  fields.plane06Mode.value = mode;
  context.detector();
  return JSON.parse(JSON.stringify(context.config()));
}
for (const key of ["event_identification","window","online","alignment_mode","fixed_layers","fit_only"])
  assert.ok(!(key in fields));
const any5 = configure("run93","any5");
assert.equal(nodes["plane06-control"].hidden,false);
assert.equal(fields.reference.options[0].text,"P01 · L0");
assert.equal(any5.alignment.min_layers,5);
assert.equal(any5.unfolder.event_identification,"time");
assert.equal(any5.unfolder.search_window_range,context.defaults.unfolder.search_window_range);
assert.equal(any5.tracking.recovery,"0");
assert.ok(!("require_endpoints" in any5.alignment));
assert.ok(!("builder_acquisition" in any5.monitoring));
fields.recovery.checked = fields.builder_acquisition.checked = true;
fields.batch.value = "100";
const endpoints = configure("run93","endpoints");
assert.deepEqual(endpoints.alignment, {
  accepted_tracks_per_batch:100,diagnostics:false,min_layers:5,require_endpoints:true
});
assert.equal(endpoints.tracking.recovery,"1");
assert.equal(endpoints.monitoring.builder_acquisition,true);
assert.ok(!("layers" in endpoints.tracking));
fields.recovery.checked = fields.builder_acquisition.checked = false;
for (const [name,used] of [["run93",[0,1,2,4,5]],["moved",[0,1,3,4,5]]]) {
  const excluded = configure(name,"exclude");
  assert.deepEqual(excluded.tracking.layers,used);
  assert.deepEqual(excluded.active_layers,[0,1,2,3,4,5]);
  assert.equal(fields.hits.max,5);
  for (const k of ["min_layers","require_endpoints","fit_only"]) assert.ok(!(k in excluded.alignment));
}
const all6 = configure("run93","all6");
assert.ok(!("min_layers" in all6.alignment) && !("layers" in all6.tracking));
assert.equal(fields.hits.max,6);
assert.deepEqual(configure("unmapped","endpoints").alignment,all6.alignment);
assert.equal(nodes["plane06-control"].hidden,true);
for (const status of ["running","no_complete_batches","fitted","fitted_with_warnings","failed",null]) {
  const batches = status==="no_complete_batches" ? 0 : 2;
  context.render({state:{alignment_fit:status && {status,batches}}, actions:{}, progress:{}, verification:{}, rechecks:[]});
  const values = nodes.results.items.map(node=>node.textContent);
  assert.equal(values.includes("Pede fit"),!!status);
  if (status) assert.deepEqual(values.slice(-4),["Pede fit",status,"Pede 完全バッチ数",batches]);
}
console.log("MOSAIX web configuration and fit status passed");

// Check the dashboard's explanation and axes for a fixed-geometry run.
const fits = vm.createContext({element:()=>({nodes:[],append(...nodes){this.nodes.push(...nodes);}}),
  layerColors:["teal"], format:n=>n.toLocaleString("en-US"), decimal:String,
  versionChart:(title,lines)=>lines[0].points});
vm.runInContext(read("../../visualization/mosaix/fits.js"),fits);
const charts = (size, rows)=>fits.chi2History({versions:[{version:0,size,rows}]},()=>{}).nodes;
for (const status of ["collecting","incomplete"]) {
  const [caption,means,totals] = charts(1000,[{count:96,status}]);
  assert.match(caption.textContent,/96 \/ 1,000 alignment tracks/);
  assert.equal(means.length + totals.length,0);
  assert.equal(caption.textContent.includes("run end"),status==="incomplete");
}
for (const status of ["pending","fitting","failed"]) {
  const [caption] = charts(100,[{count:100,status}]);
  assert.match(caption.textContent,/No fitted sets yet/);
}
const [,means,totals] = charts(100,[{count:100,status:"fitted",chi2_sum:250},
  {count:100,status:"fitted_with_warnings",chi2_sum:350},{count:2,status:"incomplete"}]);
assert.equal(means.length,1);
assert.equal(means[0].y,3);
assert.equal(totals.length,2);
assert.equal(totals[1].y,350);
console.log("MOSAIX alignment dashboard batch status and chi-square plots passed");
