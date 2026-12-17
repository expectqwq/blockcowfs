"""Guest-side black-box checks. All paths belong to a fresh disposable mount."""
from pathlib import Path
import fcntl, json, os, random, struct, subprocess, sys, time

MODE = sys.argv[1]
ROUND = int(sys.argv[2])
PAGE = 4096
M = 1 << 20
B = 16 * M
base, view = Path('data.bin'), Path('.yolofs/cwd/data.bin')
names = 'pages nodes roots alloc copied clones shares deep root_alloc'.split()
config = 'permission = false\nstaging = true\nauto_snapshot = false\n'

def stats():
    with base.open('rb') as fd:
        return dict(zip(names, struct.unpack('9Q', fcntl.ioctl(fd, 0x80484207, bytes(72)))))

def live():
    s = stats()
    return tuple(s[k] for k in ('pages','nodes','roots'))

def emit(tag, **kwargs):
    print(tag, json.dumps(dict(mode=MODE, run=ROUND, **kwargs), sort_keys=True))

def yolo(*args):
    subprocess.run(['yolo', *args], check=True, stdin=subprocess.DEVNULL)

def batch():
    original = b'A' * B
    gold = bytearray(original)
    base.write_bytes(original)
    Path('yolofs.toml').write_text(config)
    yolo('mount')
    clean = live()
    assert view.read_bytes() == original
    # Prepopulate the journal page and a staged version outside timed windows.
    with view.open('r+b') as f:
        assert f.write(b'B') == 1
    gold[0] = 66
    yolo('snapshot', 'initial')

    def measure(name, payload, at, expected, pages, nodes, version=True):
        before = stats()
        t0 = time.perf_counter_ns()
        fd = os.open(view, os.O_RDWR)
        t1 = time.perf_counter_ns()
        if payload:
            assert os.pwrite(fd, payload, at) == len(payload)
        os.close(fd)
        t2 = time.perf_counter_ns()
        after = stats()
        d = {k: after[k] - before[k] for k in names}
        emit('MEASURE', workload=name, open_ns=t1-t0, total_ns=t2-t0, **d)
        assert d['root_alloc'] == int(version)
        assert d['deep'] == 16 * (MODE == 'eager' and version)
        assert d['shares'] == 16 * (MODE != 'eager' and version)
        if MODE != 'block':
            expected = B if version and (payload or MODE == 'eager') else 0
            pages = expected // PAGE
            nodes = pages // 256
        assert (d['copied'], d['alloc'], d['clones']) == (expected, pages, nodes), d
        assert d['pages'] == pages and d['nodes'] == nodes
        gold[at:at+len(payload)] = payload
        # Read and compare every byte, not just the modified prefix.
        assert view.read_bytes() == gold, name

    measure('byte', b'C', 0, PAGE, 1, 1)
    measure('again', b'D', 1, 0, 0, 0, False)
    yolo('snapshot', 'two')
    measure('open_only', b'', 0, 0, 0, 0)
    yolo('snapshot', 'three')
    measure('cross_page', b'EF', PAGE - 1, 2*PAGE, 2, 1)
    yolo('snapshot', 'four')
    measure('cross_node', b'GH', M - 1, 2*PAGE, 2, 2)
    yolo('snapshot', 'five')
    measure('aligned', b'I' * PAGE, 257*PAGE, 0, 1, 1)
    yolo('snapshot', 'six')
    measure('rewrite', b'Z' * B, 0, 0, B//PAGE, 16)
    yolo('snapshot', 'seven')
    assert base.read_bytes() == original
    yolo('travel','1')
    assert view.read_bytes() == b'B' + original[1:]
    with view.open('r+b') as f:
        f.seek(23)
        f.write(b'X')
    fork = b'B' + original[1:23] + b'X' + original[24:]
    assert view.read_bytes() == fork
    yolo('snapshot','fork')
    yolo('unmount')
    yolo('mount')
    assert view.read_bytes() == fork
    view.unlink()
    assert not view.exists() and base.read_bytes() == original
    yolo('snapshot','removed')
    yolo('travel','9')
    assert view.read_bytes() == fork
    with view.open('wb') as f:
        f.write(b'end')
    assert view.read_bytes() == b'end'
    yolo('travel','2')
    assert view.read_bytes() == b'CD' + original[2:]
    yolo('abort', '--force')
    assert view.read_bytes() == original
    assert base.read_bytes() == original
    # Upper inodes may keep lower references until yolo_evict_inode.
    after_abort = live()
    assert not list(Path('.yolofs/inodes').glob('*/*'))
    yolo('unmount')
    assert live() == clean, (live(),clean)
    emit('VERIFIED', bytes=B, travel=[1,9,2], remount=True, delete=True,
         trunc=True, abort=True, before=clean, after_abort=after_abort, after=live())
    yolo('mount')
    with view.open('r+b') as f:
        f.seek(M+1)
        f.write(b'commit')
    assert base.read_bytes() == original
    yolo('commit')
    yolo('unmount')
    assert base.read_bytes() == original[:M+1] + b'commit' + original[M+7:]
    assert live() == clean
    emit('COMMIT', original_unchanged_before=True, published=True, reclaim=True)

def clone(src, dst):
    with src.open('rb') as a, dst.open('xb') as b:
        left = src.stat().st_size
        while left:
            n = min(M, left)
            assert os.copy_file_range(a.fileno(), b.fileno(), n) == n
            left -= n

def edge_cases():
    before = live()
    src = Path('short')
    dst = Path('clone')
    src.write_bytes(b'k'*(M + 97))
    clone(src,dst)
    os.truncate(dst, M+7)
    os.truncate(dst, M+PAGE)
    assert dst.read_bytes() == b'k'*(M+7) + bytes(PAGE-7)
    assert src.read_bytes() == b'k'*(M+97)
    os.truncate(src, 0)
    assert dst.read_bytes() == b'k'*(M+7) + bytes(PAGE-7)
    with src.open('wb') as fd:
        fd.seek(2*M + 11)
        fd.write(b'hi')
    dst.unlink()
    clone(src, dst)
    src.unlink()
    assert dst.read_bytes() == bytes(2*M+11) + b'hi'
    with dst.open('r+b') as fd:
        fd.seek(PAGE-1)
        fd.write(b'Y!')
        fd.seek(PAGE-2)
        assert fd.read(4) == b'\x00Y!\x00'
    dst.unlink()
    assert before == live()
    emit('EDGE', sparse=True, tail_zero=True, shared_unlink=True, reclaim=True)

def oracle():
    # Every operation is checked against independent eager bytearray copies.
    baseline = live()
    rng = random.Random(1200+ROUND)
    seq = 0
    Path('v0').write_bytes(b'a'*8321)
    states = {Path('v0'): bytearray(b'a'*8321)}
    actions = dict(clone=0, truncate=0, write=0, unlink=0)
    checks = 0
    for op in range(160):
        p = rng.choice(list(states))
        val = states[p]
        kind = rng.randrange(5)
        if (kind == 0 and len(states) < 8) or len(states) == 1:
            seq += 1
            q = Path('v' + str(seq))
            clone(p,q)
            states[q] = val.copy()
            actions['clone'] += 1
        elif kind == 1:
            n = rng.randrange(25000)
            os.truncate(p,n)
            if n < len(val):
                del val[n:]
            else:
                val.extend(bytes(n-len(val)))
            actions['truncate'] += 1
        elif kind == 2 and len(states)>2:
            p.unlink()
            del states[p]
            actions['unlink'] += 1
        else:
            at = rng.randrange(18000)
            text = rng.randbytes(rng.randrange(1,8193))
            with p.open('r+b') as fd:
                assert os.pwrite(fd.fileno(),text,at) == len(text)
            if at > len(val):
                val.extend(bytes(at-len(val)))
            val[at:at+len(text)] = text
            actions['write'] += 1
        for k, v in states.items():
            assert k.read_bytes() == v, (op, k)
            checks += 1
    for p in states:
        p.unlink()
    assert live() == baseline
    emit('ORACLE', actions=actions, checks=checks, reclaim=True)

if __name__ == '__main__':
    os.chdir('/home/lab')
    batch()
    edge_cases()
    oracle()
