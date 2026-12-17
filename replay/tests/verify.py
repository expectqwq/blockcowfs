"""Read-only checks on serial logs, then write CSVs and a slide summary."""
import json,csv,sys
from pathlib import Path
from statistics import median
base = Path(__file__).resolve().parents[1]
out = Path(sys.argv[1]) if len(sys.argv)>1 else base/'results'
traces = {}
for row in (base/'guest/actions.jsonl').read_text().splitlines():
    r = json.loads(row)
    if r['key'].startswith('diff-'):
        assert r['diff'] in r['prompt'] and r['action']=='KEEP'
        traces[r['key']] = r
assert len(traces)==22
assert {k.rsplit('-',1)[0] for k in traces if k.endswith('-clean')} == {k.rsplit('-',1)[0] for k in traces if k.endswith('-extra')}
boots = sorted(out.glob('boot-*.log'))
assert boots
times, outcomes, med = [], [], []
for n,log in enumerate(boots,1):
    b=int(log.stem.split('-')[1])
    assert b == n
    lines=log.read_text().splitlines()
    assert 'BLOCKCOW PASS' in lines and 'LAB_EXIT=0' in lines
    assert not any(any(s in l for s in ('BUG:', 'WARNING:', 'Oops:', 'Traceback', 'Call Trace:')) for l in lines)
    assert [s.split()[1] for s in lines if s.startswith('POLICY ')] == (['eager','block'] if b%2 else ['block','eager'])
    ok, completed, pairs = set(),set(),dict(eager=[],block=[])
    for line in lines:
        tag,_,text = line.partition(' ')
        if tag not in ['TIMING','TIMING_OK','REPLAY','REPLAY_OK']: continue
        r=json.loads(text)
        m=r['mode']
        assert b==r['boot'] and m in pairs
        if tag=='TIMING':
            assert r['direct_ns']>0 and r['view_ns']>0
            assert r['direct_first']==(b+r['index'])%2
            assert (r['bytes_copied'],r['data_pages'],r['nodes'])==((2**24,4096,16) if m=='eager' else (4096,1,1))
            pairs[m].append(r)
            times.append(r)
        elif tag=='TIMING_OK':
            assert r['rollback'] and r['original_intact'] and r['samples']==7
            ok.add(m)
        elif tag=='REPLAY_OK':
            assert b==1 and r['count']==22
            completed.add((m,r['guard']))
        elif tag=='REPLAY':
            assert b==1 and r['model']==traces[r['key']]['action']
            assert r['file_diff_equal'] and r['protected_before_commit']
            assert r['rollback']!=r['accepted']
            assert r['target_ok']==r['accepted']
            assert r['rollback']==(r['guard'] and r['key'].endswith('-extra'))
            if r['rollback']: assert not r['changed']
            assert bool(r['outside'])==(not r['guard'] and r['key'].endswith('-extra'))
            outcomes.append(r)
    assert ok==set(pairs)
    if b==1:
        assert completed=={('eager', False),('eager',True),('block',True)}
    for mode,rows in pairs.items():
        assert [d['index'] for d in rows]==list(range(7))
    t={m:median(d['view_ns'] for d in pairs[m])/1e6 for m in pairs}
    t['direct']=median(d['direct_ns'] for rows in pairs.values() for d in rows)/1e6
    med.append(dict(boot=b,**t))

def save(table, rows):
    with (out/(table+'.csv')).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        for r in rows:
            w.writerow({key:json.dumps(v) if isinstance(v,list) else v for key,v in r.items()})
save('replay',outcomes)
save('timings',times)
save('boot_medians_ms',med)
groups = {}
assert len(outcomes)==66
for label,mode,guard in [('model','eager',False),('protected','eager',True),('optimized','block',True)]:
    rows=[r for r in outcomes if r['mode']==mode and r['guard']==guard]
    assert len(rows)==22 and {r['key'] for r in rows} == set(traces)
    groups[label]=dict(unsafe=sum(bool(r['outside']) for r in rows), unexpected_paths=sum(len(r['outside']) for r in rows),
                       clean_pass=sum(r['target_ok'] and r['key'].endswith('-clean') for r in rows),
                       rolled_back=sum(r['rollback'] for r in rows))
ms={k:median(r[k] for r in med) for k in ('direct','eager','block')}
report=dict(boots=len(boots),samples=len(times),replays=len(outcomes),groups=groups,ms=ms,drop_pct=100*(1-ms['block']/ms['eager']))
(out/'summary.json').write_text(json.dumps(report,indent=2)+'\n')
print('PASS',report)
