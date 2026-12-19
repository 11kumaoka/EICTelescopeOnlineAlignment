"""Generate a self-contained local occupancy viewer from measured audit products."""
import argparse
import csv
import json
from pathlib import Path


def render(root):
    layers = json.loads((root/'occupancy.json').read_text())
    for row in layers:
        with (root/f"pixels{row['layer']}.csv").open() as src:
            reader = csv.reader(src)
            next(reader)
            cells = [list(map(int,r)) for r in reader]
        if sum(r[4] for r in cells)!=row['hits'] or sum(r[5] for r in cells)!=row['mask']:
            raise ValueError('Occupancy total mismatch')
        row['pixels'] = cells
    with (root/'occupancy.html').open('x') as dst:
        dst.write(PAGE.replace('/*DATA*/',json.dumps(layers,separators=(',',':'))))


PAGE = """<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MOSAIX • Pixel Occupancy</title>
<style>
body{margin:3% auto;max-width:1020px;padding:0 16px;font:16px system-ui;color:#16293d;background:#f5f8fb}
section{background:white;border:1px solid #d4dfe8;border-radius:14px;padding:20px;margin:16px 0}
button{font:inherit;border:1px solid #c8d4df;padding:6px 14px;border-radius:6px;background:white}
button[aria-pressed=true]{background:#153d62;color:white}canvas,svg{display:block;width:100%;height:auto}
small{color:#476075}h1{font-size:26px}h2{font-size:18px}#readout{min-height:28px}
</style>
<small>20261217_193254　/　39 s　/　50 µs per window</small>
<h1>MOSAIX 実測 Pixel Occupancy</h1>
<nav id="layers"></nav>
<section><h2 id="counts"></h2>
<label><input type="checkbox" id="mask"> Hot Pixel候補を除外</label>
<p><small>GTA 0〜11を番号順に表示。実装上の物理配置は未確認。明るいほど高頻度、赤は除外候補。</small></p>
<canvas id="pixels" width="960" height="928"></canvas><p id="readout">画素を指すとアドレスと観測窓数を表示します。</p></section>
<section><h2>1秒ごとの全Hit数と除外後のHit数</h2>
<small>青は除外前、緑は除外後。縦軸は層ごとの線形目盛。</small>
<svg viewBox="0 0 960 230" id="chart"></svg></section>
<script>
const data=/*DATA*/,get=id=>document.getElementById(id),ctx=get('pixels').getContext('2d');
let current=0,index=new Map();
function draw(i){
 current=i;const d=data[i];index.clear();
 Array.from(get('layers').children).forEach((b,j)=>b.setAttribute('aria-pressed',j===i));
 get('counts').textContent='L'+i+'　'+d.hits.toLocaleString()+' Hit　/　除外候補 '+d.mask.toLocaleString()+' 画素　/　残存 '+d.retained.toLocaleString()+' Hit';
 ctx.fillStyle='#fff';ctx.fillRect(0,0,960,928);
 for(let t=0;t<12;t++){
 let x=t%6*160,y=Math.floor(t/6)*464;
 ctx.fillStyle='#153d62';ctx.font='14px system-ui';ctx.fillText('GTA '+t,x,15+y);
 ctx.fillStyle=d.active.includes(t)?'#091c34':'#abbac7';ctx.fillRect(x,y+18,156,444)}
 for(const p of d.pixels){
 let [t,c,r,n,h,m]=p,x=t%6*160+c,y=Math.floor(t/6)*464+18+r;
 index.set(x+960*y,p);if(m&&get('mask').checked)continue;
 ctx.fillStyle=m?'#ff5847':'hsl(173 78% '+Math.min(95,37+Math.log2(h)*8)+'%)';ctx.fillRect(x,y,1,1)}
 let max=Math.max(...d.timeline.map(x=>x.hits)),s='';
 for(let j=0;j<=4;j++){let y=200-j*45;s+='<path stroke="#dde6ee" d="M70 '+y+'h870"/><text x="0" y="'+y+'">'+Math.round(max*j/4)+'</text>'}
 for(const [key,color] of [['hits','#155888'],['retained','#008570']]){
 s+='<polyline fill="none" stroke="'+color+'" stroke-width="3" points="'+d.timeline.map((r,j)=>(70+j*22.8)+','+(200-r[key]*180/max)).join(' ')+'"/>'}
 for(let j=0;j<39;j+=5)s+='<text y="224" x="'+(70+j*22.8)+'">'+j+' s</text>';
 get('chart').innerHTML=s;
}
data.forEach((d,i)=>{let b=document.createElement('button');b.textContent='L'+i;b.onclick=()=>draw(i);get('layers').append(b)});
get('mask').onchange=()=>draw(current);
get('pixels').onpointermove=e=>{let r=e.target.getBoundingClientRect(),x=Math.floor((e.clientX-r.left)*960/r.width),y=Math.floor((e.clientY-r.top)*928/r.height),p=index.get(x+960*y);
get('readout').textContent=p?'GTA '+p[0]+'　列 '+p[1]+'　行 '+p[2]+'　観測 '+p[4]+' 窓　うち先頭5秒 '+p[3]+' 窓'+(p[5]?'　除外候補':''):'—'};
draw(0);
</script></html>"""


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    render(parser.parse_args().root)
