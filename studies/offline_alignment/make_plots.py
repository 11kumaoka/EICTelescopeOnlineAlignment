#!/usr/bin/env python3
"""Make ROOT TGraphs and TTrees. Requires NumPy and uproot >= 5.6.9.
Both iterations start at zero. The final output-only replay is not another fit.
"""
import argparse, csv, json, re, math, hashlib
from collections import defaultdict
from pathlib import Path
import numpy as np
import uproot
from pede_trace import parse_trace

def read(p):
    return json.loads(p.read_bytes())

def check(ok, msg):
    if not ok:
        raise ValueError(msg)

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def q(a,prob=.50):
    return float(np.quantile(a,prob))

def graph(db,path,title,xaxis,yaxis,points,color=0):
    if not points:
        return
    check(path not in db['graphs'],'Duplicate graph '+path)
    points=sorted(points)
    check(all(math.isfinite(v) for xy in points for v in xy) and
          len({x for x,y in points})==len(points),'Bad graph '+path)
    db['graphs'][path]=dict(title=title,xaxis=xaxis,yaxis=yaxis,xy=points,color=color)

def series(db,path,title,xaxis,yaxis,group,color=0):
    """Median and empirical spread. The band is not an error on the median."""
    for name,prob in [('median',.50),('p16',.16),('p84',.84)]:
        graph(db,path+'_'+name,title+' ('+name+')',xaxis,yaxis,
              [(x,q(y,prob)) for x,y in group.items() if y],color)

def rows(db,name,data):
    if data:
        db['trees'].setdefault(name,[]).extend(data)

def capture(db,folder,i):
    root=folder/'set_alignment'
    if not root.is_dir():
        root=folder/'runs'/read(folder/'configured.json')['run_id']/'set_alignment'
    p=read(root/'progress.json')
    check(p['state']=='COMPLETED','Capture not complete')
    summary=read(folder/'summary.json')
    init=read(root/'initial.json')
    prefix=f'run{i:02d}'
    db['sources'][prefix]=dict(run=p['run_id'],capture=folder.name,config=init['settings'],
                              initial=init['calibration_id'],elapsed_s=summary['elapsed_seconds'])
    rows(db,'captures',[dict(capture=i,number=p['run_number'],elapsed_s=summary['elapsed_seconds'],
                             frames=summary['timeframes'],selected=summary['selected'],stable=summary['stable'])])
    for s in p['sets']:
        sid=s['set_id']
        c=read(root/f'set-{sid:06d}'/'calibration.json')
        check(c['history']==s['history'] and c['run_id']==p['run_id'] and
              c['status']==s['status'] and c['wire_sha256']==s['wire_sha256'],'Unmatched calibration')
        name=f'{prefix}_set{sid:02d}'
        hist=c['history']
        if not hist:
            continue
        cold=c['initial_id']==init['calibration_id']
        db['sources'][name]=dict(initial=c['initial_id'],wire=c['wire_sha256'],status=c['status'],
                                 geometry=c['geometry_hash'],axes=(c.get('fit') or {}).get('axes',[]))
        a=[]
        for k,h in enumerate(hist):
            check(k==h['iteration'],'Iteration sequence')
            a.append(dict(capture=i,set_id=sid,outer=k,cold=int(cold),stage=h['stage'],
                          acquired=s['selected'],tracks=h['tracks'],mean_chi2=h['mean_chi2'],
                          mean_chi2_ndf=h['chi2_ndf'],mille_chi2_ndf=h['metrics']['chi2_ndf'],
                          residual_um=h['residual_um'],stable=int(h['status']=='stable')))
        rows(db,'outer',a)
        for key,y in [('mean_chi2','Mean track #chi^{2}'),('mean_chi2_ndf','Mean of track #chi^{2}/ndf'),
                      ('mille_chi2_ndf','Profiled Mille #chi^{2}/local ndf'),('tracks','Accepted tracks')]:
            graph(db,'P1_iteration/'+name+'_'+key,f'Run {p["run_number"]}, set {sid}, '+('initial' if cold else 'inherited'),
                  'Outer iteration k',y,[(r['outer'],r[key]) for r in a if r[key] is not None],sid)
    return summary['elapsed_seconds']

def legacy(db,folder,i):
    """Keep earlier configurations in separate series with explicit provenance."""
    m,v=read(folder/'manifest.json'),read(folder/'verification.json')
    check(m['run_id']==v['run_id'] and v['passed'],'Unverified legacy data')
    size=m['config']['alignment']['accepted_tracks_per_batch']
    id_=f'legacy{i:02d}_N{size}'
    desc=f'Legacy run {m["config"]["run_number"]}, N={size}, v0'
    db['sources'][id_]=dict(run=m['run_id'],geometry=m['sha256']['geometry.json'],
                        mask=m['sha256']['pixel_mask.json'],tracking=m['config']['tracking'],
                        alignment=m['config']['alignment'],state=v.get('alignment_state'))
    groups=defaultdict(list)
    for f in sorted(folder.glob('mailbox/jobs/v0-batch-*/result.json')):
        r=read(f)
        log=f.parent/'millepede.log'
        trace=parse_trace(log.read_text(errors='replace'))
        check(trace and r['accepted_tracks']==size and r['run_id']==m['run_id']
              and r['binary_sha256']==sha(f.parent/'mille.dat')
              and r['receipt_sha256']==sha(folder/'mille'/f"v0-batch-{r['batch_sequence']}.complete.json")
              and r['exit_code']==0,'Incomplete archived Pede fit '+str(f))
        for pt in trace:
            groups[pt['it']].append(pt['fcn_value'])
            rows(db,'legacy_pede',[dict(legacy=i,batch=r['batch_sequence'],n=size,inner=pt['it'],fc=pt['fc'],
                      objective=pt['fcn_value'],rejects=pt['rejects'],final_ndf=pt['final_ndf'],
                      final_chi2_ndf=pt['final_chi2_ndf'],pede_status=int(r['pede_status']),
                      applied=int(r['applied']))])
        rows(db,'legacy_clock',[dict(legacy=i,batch=r['batch_sequence'],n=size,pede_s=r['pede_seconds'])])
    check(len(groups[0])==v['complete_batches'],'Incomplete archived batches')
    series(db,'P1_iteration/'+id_+'_pede',desc+' (warnings, not applied)','Inner iteration j','Pede fcn_value',groups,i)
    graph(db,'P3_time/'+id_+'_pede',desc,'Batch ID','Pede only [s]',
          [(r['batch'],r['pede_s']) for r in db['trees']['legacy_clock'] if r['legacy']==i],i)

def fixed(db,path,i,inner):
    with path.open(newline="") as source:
        data=list(csv.DictReader(source))
    for sid in sorted({int(r['set_id']) for r in data}):
        part=[r for r in data if int(r['set_id'])==sid]
        base=part[0]
        check(len({(r['n'],r['rep']) for r in part})==len(part)
              and len({(r['geometry_hash'],r['receipt_run'],r['outer_it'],r['pede_setting']) for r in part})==1,
              'Mixed fixed probes')
        tag=f'probe{i:02d}_set{sid:02d}'
        db['sources'][tag]={k:base[k] for k in ('source_run','set_id','receipt_run','geometry_hash','mille_sha256','seed','outer_it','total','pede_setting')}
        title=f'Set {sid}, fixed outer k={base["outer_it"]}'
        metrics=defaultdict(lambda:defaultdict(list))
        with_pede=int(base['pede_setting'])>0
        by_size=defaultdict(lambda:defaultdict(list))
        for r in part:
            n,rep=int(r['n']),int(r['rep'])
            if rep<0:
                continue
            entry=dict(probe=i,set_id=sid,outer=int(base['outer_it']),n=n,rep=rep,
                       parent_tfs=int(r['parent_tfs']),pede_setting=int(r['pede_setting']),
                       stable=int(r['stage_status']=='stable'))
            for k in ('acts_chi2','acts_mean_chi2_ndf','chi2_before','chi2_after','ndf_before','ndf_after',
                      'weighted_chi2_before','weighted_chi2_after','stage_ms','sigma_scale','pede_s'):
                entry[k]=float(r[k]) if r[k] else None
            entry['mean_chi2']=entry['acts_chi2']/n
            entry['linear_ratio']=entry['weighted_chi2_after']/entry['weighted_chi2_before'] if entry['weighted_chi2_before'] else None
            rows(db,'fixed_draws',[entry])
            for k in ('mean_chi2','acts_mean_chi2_ndf','linear_ratio','stage_ms','pede_s'):
                if entry[k] is not None:
                    metrics[k][n].append(entry[k])
            trace=json.loads(r['trace'])
            for pt in trace:
                v=pt['fcn_value']
                by_size[n][pt['it']].append(v)
                rows(db,'probe_pede',[dict(probe=i,set_id=sid,n=n,rep=rep,inner=pt['it'],fc=pt['fc'],
                                   objective=v,initial=trace[0]['fcn_value'],pede_status=int(r['pede_status']))])
                if pt['it']==inner and trace[0]['fcn_value']>0:
                    metrics['pede_ratio'][n].append(v/trace[0]['fcn_value'])
                    metrics['pede_raw'][n].append(v)
        for n,trace_set in by_size.items():
            series(db,'P1_iteration/'+tag+f'_inner_N{n}',title+f', N={n}',
                   'Inner iteration j','Pede fcn_value',trace_set,sid)
        for k,y in [('mean_chi2','Mean track #chi^{2}'),('acts_mean_chi2_ndf','Mean of track #chi^{2}/ndf'),
                    ('linear_ratio','Weighted F_{min}/F_{0} (direct solve only)'),
                    ('pede_raw',f'Pede fcn_value at j={inner}'),('pede_ratio',f'Pede F_{{{inner}}}/F_{{0}}')]:
            if metrics[k]:
                series(db,'P2_statistics/'+tag+'_'+k,title,'Exact accepted tracks N',y,metrics[k],sid)
        label='4-axis fit and CV, incl. Pede' if with_pede else 'Python 4-axis diagnostic and CV only'
        series(db,'P3_time/'+tag+'_ms',title,'Exact accepted tracks N',label+' [ms]',metrics['stage_ms'],sid)
        if metrics['pede_s']:
            series(db,'P3_time/'+tag+'_pede',title,'Exact accepted tracks N','Pede only [s]',metrics['pede_s'],sid)

def timed(db,folders,outer,inner):
    # Keep each trial uniquely addressable. Compare only same snapshot source, starting pose,
    # config and budget. Missing iterations stay missing, including after early stopping.
    slices=defaultdict(lambda:defaultdict(list))
    buckets=defaultdict(list)
    for i,folder in enumerate(folders):
        t=read(folder/'timing.json')
        tag=f'trial{i:03d}'
        db['sources'][tag]={k:v for k,v in t.items() if k!='steps'}
        if t['status']=='FAILED':
            continue
        iv=t['interval']
        c=read(folder/'set_alignment'/f"set-{iv['set_id']:06d}"/'calibration.json')
        check(t['run_id']==c['run_id'] and c['wire_sha256']==iv['wire_sha256'] and
              t['status']==c['status'] and len(t['steps'])==len(c['history']) and
              t['initial_id']==c['initial_id'],'Unmatched trial metadata')
        settings=read(folder/'set_alignment'/'initial.json')['settings']
        n=t['tracks_target']
        axis=len(t.get('stable_axes') or [])
        meta=(t['manifest_sha256'],t['initial_id'],iv['first_tf'],t['iterations_limit'],t['pede_limit'],
              json.dumps(settings['policy'],sort_keys=True),json.dumps(t['source_sha256'],sort_keys=True))
        for step,h in zip(t['steps'],c['history']):
            k=step['iteration']
            check(h['iteration']==k and step['geometry_hash']==h['geometry_hash'] and
                  step['tracks']==h['tracks'] and step['mean_chi2']==h['mean_chi2'],'Trial mismatch')
            rows(db,'trial_passes',[dict(trial=i,outer=k,n_selected=step['tracks'],n_target=n,
                              mean_chi2=step['mean_chi2'],mean_chi2_ndf=step['mean_chi2_ndf'],
                              fit_s=step['fit_s'],replay_s=step['replay_s'])])
            if k==outer and step['mean_chi2'] is not None:
                slices[(meta,'outer')][n].append(step['mean_chi2'])
            for ci,call in enumerate(step['pede']):
                trace=call.get('trace',[])
                if not trace:
                    continue
                stage=call['stage']
                pts=[(pt['it'],pt['fcn_value']) for pt in trace]
                graph(db,f'P1_iteration/{tag}_k{k}_call{ci}',f'{tag} k={k}, stage {stage}',
                      'Inner iteration j','Pede fcn_value',pts,ci)
                for j,v in pts:
                    rows(db,'trial_pede',[dict(trial=i,outer=k,call=ci,stage=stage,inner=j,objective=v,
                                               scale=call['sigma_scale'],n_selected=step['tracks'])])
                    if k==outer and j==inner and pts[0][1]>0:
                        slices[(meta,'inner_stage'+str(stage))][n].append(v/pts[0][1])
        graph(db,'P1_iteration/'+tag+'_outer',tag,'Outer iteration k','Mean track #chi^{2}',
              [(s['iteration'],s['mean_chi2']) for s in t['steps'] if s['mean_chi2'] is not None],i)
        rows(db,'trial_clock',[dict(trial=i,n_target=n,stable_axes=axis,outer_limit=t['iterations_limit'],
            inner_setting=t['pede_limit'],evaluations=len(t['steps']),worker_s=t['worker_s'],
            to_final_start_s=t['to_final_start_s'],final_replay_s=t['final_replay_s'])])
        if axis:
            buckets[(meta[0],meta[1],iv['wire_sha256'],meta[5],meta[6],axis)].append((i,t))
    for group,((meta,kind),g) in enumerate(slices.items()):
        title=f'k={outer}, inner setting {meta[4]}, {kind}'
        db['sources'][f'slice{group:03d}']=dict(manifest=meta[0],pose=meta[1],first_tf=meta[2],
                                              outer_limit=meta[3],inner_setting=meta[4],kind=kind)
        series(db,f'P2_statistics/slice{group:03d}_'+kind,title,'Acquisition threshold (not fit N)',
               'Mean track #chi^{2}' if kind=='outer' else f'Pede F_{{{inner}}}/F_{{0}}',g)
    for gi,(key,trials) in enumerate(buckets.items()):
        group=f'matched{gi:03d}'
        db['sources'][group]=dict(trial_ids=[i for i,t in trials],wire=key[2],stable_axes=key[-1])
        times=defaultdict(lambda:defaultdict(list))
        for trial_id,trial in trials:
            times[trial['iterations_limit']][trial['pede_limit']].append(trial['worker_s'])
        for limit,g in times.items():
            if len(g)>1:
                series(db,'P3_time/'+group+f'_kmax{limit}',f'Matched input, {key[-1]} axes, outer limit {limit}',
                       'Pede iteration setting','Set worker including final replay [s]',g,gi)
        graph(db,'P3_time/'+group,f'Matched, {key[-1]} stable axes','Trial ID (see trial_clock)',
              'Set worker including final replay [s]',[(i,t['worker_s']) for i,t in trials],gi)

def save(db,out):
    check(not out.exists(),'Output exists')
    with uproot.create(out) as f:
        f['README']=db['notes']
        f['sources']=json.dumps(db['sources'],sort_keys=True)
        dirs={d:f.mkdir(d) for d in ['P1_iteration','P2_statistics','P3_time','data']}
        for path,g in db['graphs'].items():
            folder,name=path.split('/')
            xy=np.asarray(g['xy'],dtype='float64')
            c=[601,807,418,881,633,861][g['color']%6]
            dirs[folder][name]=uproot.as_TGraph(dict(x=xy[:,0],y=xy[:,1]),title=g['title'],
                xAxisLabel=g['xaxis'],yAxisLabel=g['yaxis'],lineWidth=2,lineColor=c,markerColor=c,
                markerStyle=20+g['color']%5,markerSize=1.05,minY=-1111,maxY=-1111)
        for name,items in db['trees'].items():
            columns={}
            for k in items[0]:
                values=[r[k] for r in items]
                is_int=all(type(v) is int for v in values)
                columns[k]=np.array(values,dtype='int64' if is_int else 'float64')
            tree=dirs['data'].mktree(name,{k:a.dtype for k,a in columns.items()})
            tree.extend(columns)
    with uproot.open(out) as f:
        for path,g in db['graphs'].items():
            np.testing.assert_array_equal(np.column_stack(f[path].values()),np.asarray(g['xy']))
        for name,items in db['trees'].items():
            check(f['data/'+name].num_entries==len(items),'Missing rows')
    print(out,len(db['graphs']),'TGraphs.',{k:len(v) for k,v in db['trees'].items()})

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('output',type=Path)
    for name in ['capture','legacy','fixed','timed']:
        p.add_argument('--'+name,type=Path,nargs='+',default=[])
    p.add_argument('--at-outer',type=int,default=0)
    p.add_argument('--at-inner',type=int,default=1)
    p.add_argument('--json',type=Path,help='Save a portable copy of numeric inputs and plotted points')
    p.add_argument('--from-json',type=Path,help='Rebuild the file from saved inputs only')
    a=p.parse_args()
    if a.json and a.json.exists():
        p.error('JSON exists')
    if a.from_json:
        return save(read(a.from_json),a.output)
    check(min(a.at_outer,a.at_inner)>=0,'Negative iteration')
    db=dict(graphs={},trees={},sources=dict(outer_index=a.at_outer,inner_index=a.at_inner),
            notes='Outer k=0 is the first ACTS pass. Inner j=0 is the initial Pede objective. Legacy fits have separate geometry and warnings, no update. Fixed probes resample intact parent TFs at a frozen geometry. linear_ratio is a direct solve, NOT Pede iterations. p16/p84 denote empirical spread. Python diagnostic time excludes tracking, loading, Pede and output. Trial clock includes final replay but excludes queue and acquisition. See sources for IDs. Missing data are omitted or NaN.')
    # Historical capture time includes acquisition. Keep metadata but omit that
    # graph from this alignment-only edition.
    for i,d in enumerate(a.capture):
        capture(db,d,i)
    for i,p in enumerate(a.legacy):
        legacy(db,p,i)
    for i,p in enumerate(a.fixed):
        fixed(db,p,i,a.at_inner)
    timed(db,a.timed,a.at_outer,a.at_inner)
    check(db['graphs'],'No points')
    if a.json:
        with a.json.open('x') as f:
            json.dump(db,f,allow_nan=False,separators=(',',':'))
    save(db,a.output)

if __name__=='__main__':
    main()
