// node validation/check_mosaix_live_maps.cjs SNAPSHOT_DIR
// Derive the writer's patch format independently from neighbouring full ROOT
// snapshots. Exercise the Python projection and the shipped browser reader.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const {execFileSync} = require('node:child_process');
const {gzipSync} = require('node:zlib');
const JSROOT = require('../external/jsroot-7.10.1/jsroot.js');
const code = fs.readFileSync(require.resolve('../visualization/mosaix/live_maps.js'), 'utf8');
const liveMaps = vm.runInNewContext(code+';liveMaps', {JSROOT, TextDecoder});
const moments = ['fTsumw','fTsumw2','fTsumwx','fTsumwx2','fTsumwy','fTsumwy2','fTsumwxy'];
const bytes = b => b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength);
const python = `
import sys
from pathlib import Path
from visualization.mosaix.map_deltas import delta_response
sys.stdout.buffer.write(delta_response(Path(sys.argv[1]), '/'+sys.argv[2]))
`;

async function snapshots(source) {
  const files = fs.readdirSync(source).filter(f=>/^snapshot_\d+\.root$/.test(f))
    .sort((a,b)=>a.length-b.length || a.localeCompare(b));
  const inputs = [];
  for (const name of files.slice(-4).reverse()) {
    const buffer = bytes(fs.readFileSync(path.join(source,name)));
    const file = await JSROOT.openFile(buffer);
    const meta = JSON.parse((await file.readObject('snapshot_metadata')).fString);
    assert.equal(meta.file,name);
    const next = inputs[0]?.meta;
    if (next && (next.snapshot_id !== meta.snapshot_id+1 || next.run_id !== meta.run_id ||
        next.monitoring_mask?.revision !== meta.monitoring_mask?.revision ||
        next.monitoring_mask?.session !== meta.monitoring_mask?.session)) break;
    inputs.unshift({meta,bytes:buffer,file});
  }
  assert(inputs.length >= 2,'Need adjacent cumulative full snapshots from one active Run 93 mask');
  return inputs;
}

function record(old, hist) {
  assert.equal(old.fArray.length,hist.fArray.length);
  const data = Buffer.alloc(12*hist.fArray.length);
  let offset = 0;
  for (let i=0; i<hist.fArray.length; ++i) {
    const value = hist.fArray[i];
    if (value === old.fArray[i]) continue;
    assert(value >= old.fArray[i],'Map reset in source snapshots');
    offset = data.writeUInt32LE(i,offset);
    offset = data.writeDoubleLE(value,offset);
  }
  return data.subarray(0,offset);
}

function publish(tmp, meta, pairs) {
  const {snapshot_id,run_id,map_base} = meta;
  const table = {}, body = [];
  let offset = 0;
  for (const [old,hist] of pairs) {
    const block = record(old,hist);
    table[hist.fName] = [offset,block.length/12,hist.fEntries,moments.map(k=>hist[k])];
    offset += block.length;
    body.push(block);
  }
  // nlohmann::json sorts keys, whereas patch data is in histogram order.
  const maps = Object.fromEntries(Object.keys(table).sort().map(k=>[k,table[k]]));
  const header = JSON.stringify({snapshot_id,run_id,map_base,maps})+'\n';
  fs.writeFileSync(path.join(tmp,meta.file.replace('.root','.bins')),Buffer.concat([Buffer.from(header),...body]));
}

function equal(actual, expected) {
  const name = expected.fName;
  assert.equal(actual.fName,name);
  for (const key of ['fEntries',...moments]) assert.equal(actual[key],expected[key],name+' '+key);
  for (const key of ['fArray','fSumw2']) {
    assert.equal(actual[key].length,expected[key].length);
    const bad = actual[key].findIndex((v,i)=>v!==expected[key][i]);
    assert.equal(bad,-1,name+' '+key+' differs at bin '+bad);
  }
}

async function main(source,tmp) {
  const input = await snapshots(source);
  const first = input[0], last = input.at(-1);
  const base = first.meta.snapshot_id;
  const hits = Array.from({length:6},(_,i)=>'hit_xy_l'+i);
  const corr = ['corr_x_ref0_l1','corr_y_w0_adj1_l2','corr_x_w2_pair1_l3'];
  for (let i=1; i<input.length; ++i) {
    const step = input[i];
    step.meta = {...step.meta,map_base:base,file:step.meta.file.replace('snapshot_', 'live_')};
    const pairs = [];
    for (const name of [...hits,...corr]) {
      const before = await input[i-1].file.readObject(name);
      const after = await step.file.readObject(name);
      assert(before && after,'Missing Run 93 map '+name);
      pairs.push([before,after]);
    }
    publish(tmp,step.meta,pairs);
  }
  const requests = [];
  function get(url) {
    assert.match(url,/^map-delta\?/,'A cached checkpoint should suffice');
    const payload = execFileSync(process.env.MOSAIX_PYTHON || 'python3',['-B','-c',python,tmp,url],
      {cwd:path.resolve(__dirname,'..'),maxBuffer:64*1024*1024});
    const q = new URLSearchParams(url.split('?')[1]);
    requests.push({after:+q.get('after'),end:+q.get('end'),size:payload.length,gzip:gzipSync(payload,{level:1}).length});
    return bytes(payload);
  }
  let comparisons = 0;
  async function compare(target,prior,names,cache={}) {
    const reader = await liveMaps.open(target.meta,cache,prior,names,false,get);
    for (const name of names) {
      equal(await reader.readObject(name),await target.file.readObject(name));
      ++comparisons;
    }
    return {meta:target.meta,bytes:cache};
  }
  const next = await compare(input[1],first,hits);
  const hitTransfer = {...requests[0],fullROOT:input[1].bytes.byteLength};
  const final = input.length === 2 ? next : await compare(last,next,hits);
  assert.equal(requests.at(-1).after,input.length === 2 ? base : base+1);
  // Changing selection at a pinned timestamp must reconstruct from the full base.
  await compare(last,final,corr,final.bytes);
  assert.equal(requests.at(-1).after,base);
  await compare(last,first,hits);
  assert.equal(requests.at(-1).end-requests.at(-1).after,input.length-1);
  const chainTransfer = requests.at(-1);
  // A damaged response must never silently downgrade to an incomplete graph.
  await assert.rejects(liveMaps.open(last.meta,{},first,hits,false,
      url=>get(url).slice(0,-1)),/inconsistent spatial map/);

  // Explicitly exercise both corner flow bins even for runs with no overflow.
  const name = hits[0], h = await first.file.readObject(name);
  ++h.fArray[0];
  h.fArray[h.fArray.length-1] += 2;
  h.fEntries += 3;
  if (h.fSumw2.length) { ++h.fSumw2[0]; h.fSumw2[h.fArray.length-1] += 2; }
  const meta = {...input[1].meta,entries:{...input[1].meta.entries,[name]:h.fEntries}};
  publish(tmp,meta,[[await first.file.readObject(name),h]]);
  const flow = await liveMaps.open(meta,{},first,[name],false,get);
  equal(await flow.readObject(name),h);
  console.log({base,last:last.meta.snapshot_id,comparisons,hitTransfer,chainTransfer});
  console.log('PASS: full ROOT arrays, entries, all 7 moments, flow bins, selection change and truncation');
}

const tmp = fs.mkdtempSync(path.join(os.tmpdir(),'mosaix-live-'));
main(process.argv[2],tmp).catch(err=>{console.error(err);process.exitCode=1;})
  .finally(()=>fs.rmSync(tmp,{recursive:true,force:true}));
