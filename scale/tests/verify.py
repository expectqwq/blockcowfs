import csv,json,sys
from pathlib import Path
from statistics import median
out=Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).resolve().parents[1]/'runs'
records,meds,summary=[],[],[]
sizes=[1,16,64,256]
logs=sorted(out.glob('boot-*.log'),key=lambda p:int(p.stem.split('-')[1]))
assert logs
for b,path in enumerate(logs,1):
    assert path.stem==f'boot-{b}'
    lines=path.read_text().splitlines()
    assert 'BLOCKCOW PASS' in lines and 'LAB_EXIT=0' in lines
    assert not any(any(s in l for s in ('BUG:','WARNING:','Oops:','Traceback','Call Trace:','oom-kill')) for l in lines)
    policies=['eager','block'] if b%2 else ['block','eager']
    assert [s.split()[1] for s in lines if s.startswith('POLICY ')]==policies
    ok=[]
    for line in lines:
        tag,_,data=line.partition(' ')
        if tag not in ['TIMING','TIMING_OK']: continue
        row=json.loads(data)
        mb=row['mib']
        assert row['boot']==b and mb in sizes and row['mode'] in policies
        if tag=='TIMING_OK':
            assert row['samples']==7 and row['original_intact'] and row['rollback']
            ok.append((row['mode'],mb))
            continue
        assert row['direct_first']==(b+row['index'])%2
        assert min(row['direct_ns'],row['view_ns'])>0
        assert (row['bytes_copied'],row['data_pages'],row['nodes'])==((mb*2**20,256*mb,mb) if row['mode']=='eager' else (4096,1,1))
        records.append(row)
    pos=(b-1)%4
    assert ok==[(m,mb) for m in policies for mb in sizes[pos:]+sizes[:pos]]
    for mb in sizes:
        row=dict(boot=b,mib=mb)
        rows=[r for r in records if r['boot']==b and r['mib']==mb]
        row['direct_ms']=median(x['direct_ns'] for x in rows)/1e6
        for mode in ('eager','block'):
            group=[x for x in rows if x['mode']==mode]
            assert [x['index'] for x in group]==list(range(7))
            row[mode+'_ms']=median(x['view_ns'] for x in group)/1e6
        meds.append(row)
for mb in sizes:
    row={'mib':mb}
    for key in ('direct_ms','eager_ms','block_ms'):
        row[key]=median(x[key] for x in meds if x['mib']==mb)
    row['drop_pct']=100*(1-row['block_ms']/row['eager_ms'])
    row['eager_copied_B']=mb*2**20
    row['block_copied_B']=4096
    summary.append(row)
for basename,rows in [('measurements',records),('medians_by_boot',meds),('summary',summary)]:
    with (out/(basename+'.csv')).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
print('PASS',len(logs),'boots',len(records),'pairs',summary)
