const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const source = fs.readFileSync(require.resolve('../visualization/mosaix/series.js'),'utf8');
test('TF preview retains extrema, order, sparse IDs, endpoints and full data',async()=>{
  const {trackEnvelope,previewGraph}=vm.runInNewContext(source+';({trackEnvelope,previewGraph})',{window:{mosaixArchive:true}});
  const x=Float64Array.from({length:100000},(_,i)=>i*3);
  const y=Float64Array.from(x,()=>5);
  y[501]=150; y[543]=0; y[77001]=0; y[77031]=22;
  const orig={fX:x,fY:y,fNpoints:x.length};
  const graph=await previewGraph(orig,500);
  assert.equal(orig.fNpoints,100000);
  assert(graph.fNpoints<=1004);
  assert.equal(graph.fX[0],0);
  assert.equal(graph.fX.at(-1),x.at(-1));
  for (const i of [501,543,77001,77031]) assert.equal(graph.fY[graph.fX.indexOf(x[i])], y[i]);
  assert(graph.fX.every((n,i)=>!i || n>graph.fX[i-1]));
  assert.equal(trackEnvelope(x,y,50000).x,x);
});
test('worker computes the same summary, even when the first extreme is the high one',()=>{
  class WorkerGlobalScope {}
  const self=new WorkerGlobalScope();
  let preview;
  self.postMessage=v=>{preview=v;};
  vm.runInNewContext(source,{self,WorkerGlobalScope});
  self.onmessage({data:{x:[1,2,3,4,5,6,7],y:[3,7,0,2,4,5,3],width:1}});
  assert.deepEqual([...preview.x],[1,2,3,7]);
  assert.deepEqual([...preview.y],[3,7,0,3]);
});
