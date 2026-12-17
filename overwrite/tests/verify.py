"""Validate the guest evidence and rebuild the summary without starting QEMU."""
import csv
import json
from pathlib import Path
from statistics import median
import sys

modes = ['eager', 'lazy', 'block']
spec = {
    # old bytes copied, new pages and private subtrees, in the block policy
    'byte': (4096, 1, 1), 'again': (0, 0, 0), 'open_only': (0, 0, 0),
    'cross_page': (8192, 2, 1), 'cross_node': (8192, 2, 2),
    'aligned': (0, 1, 1), 'rewrite': (0, 4096, 16),
}
folder = Path(sys.argv[1] if len(sys.argv) > 1 else 'results')
boots = sorted(folder.glob('boot-*.log'))
assert boots, 'missing boot logs'
runs, records = set(), []
checks, opcount = 0, 0
for log in boots:
    boot = int(log.stem.split('-')[1])
    assert boot not in runs
    runs.add(boot)
    lines = log.read_text().splitlines()
    assert 'BLOCKCOW PASS' in lines and 'LAB_EXIT=0' in lines
    assert not any(any(t in line for t in ('Traceback','WARNING:', 'Oops:', 'Call Trace:', 'BUG:', 'Kernel panic')) for line in lines)
    k = (boot-1) % 3
    assert [x.split()[1] for x in lines if x.startswith("POLICY ")] == modes[k:] + modes[:k]
    items = {}
    for line in lines:
        tag, _, payload = line.partition(" ")
        if tag not in ('VERIFIED','EDGE','COMMIT','ORACLE','MEASURE'):
            continue
        d = json.loads(payload)
        m = d['mode']
        assert m in modes and d['run'] == boot
        key = (tag,m,d.get('workload',''))
        assert key not in items
        items[key] = d
    for m in modes:
        v = items['VERIFIED',m,'']
        assert v['before'] == v['after'] and v['travel'] == [1,9,2]
        assert v['bytes'] == 2**24 and all(v[a] for a in ['delete','abort','trunc','remount'])
        e = items['EDGE',m,'']
        assert all(e[a] for a in ['sparse','shared_unlink','tail_zero','reclaim'])
        c = items['COMMIT',m,'']
        assert c['published'] and c['original_unchanged_before'] and c['reclaim']
        o = items['ORACLE',m,'']
        assert sum(o['actions'].values()) == 160 and o['reclaim'] and o['checks'] >= 160
        assert o['actions'] == items['ORACLE','block','']['actions']
        if m == 'block':
            checks += o['checks']
            opcount += sum(o['actions'].values())
        for name, counts in spec.items():
            d = items['MEASURE',m,name]
            assert d['total_ns'] >= d['open_ns'] > 0
            # Eager and lazy differ on open-only. Same-generation rewrite is private.
            if m != 'block':
                full = name != 'again' and (m == 'eager' or name != 'open_only')
                counts = (2**24,4096,16) if full else (0,0,0)
            assert (d['copied'],d['alloc'],d['clones']) == counts
            assert (d['pages'],d['nodes']) == counts[1:]
            assert d['roots'] == d['root_alloc'] == int(name != 'again')
            assert d['shares'] == 16*(name != 'again' and m != 'eager')
            assert d['deep'] == 16*(name != 'again' and m == 'eager')
            records.append(d)
    assert len(items) == 3 * (len(spec)+4)
assert runs == set(range(1,len(boots)+1))
summary = []
for name in spec:
    for m in modes:
        subset = [d for d in records if d['mode'] == m and d['workload'] == name]
        row = {k:subset[0][k] for k in ('workload','mode','copied','alloc','clones','root_alloc')}
        row['open_us'] = round(median(d['open_ns'] for d in subset) / 1000, 3)
        row['total_us'] = round(median(d['total_ns'] for d in subset) / 1000, 3)
        summary.append(row)
for out, values in [('measurements',records),('median',summary)]:
    with (folder/(out+'.csv')).open('w',newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(values[0]))
        writer.writeheader()
        writer.writerows(values)
d = dict(boots=len(boots), samples=len(records), block_operations=opcount, block_checks=checks,
         block_shared_data_pages=4096 - spec['byte'][1], rows=summary)
(folder/'summary.json').write_text(json.dumps(d, indent=2)+'\n')
print('PASS', len(boots),'boots,',len(records),'measurements, block oracle:',opcount,'ops,',checks,'complete file comparisons.')
