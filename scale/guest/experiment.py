"""Guest only. Replay the file mutations of bounded fixtures, never model commands."""
from pathlib import Path
import os, subprocess, sys, fcntl, struct, time, json, re

MODE, BOOT = sys.argv[1], int(sys.argv[2])
HOME = Path('/home/lab')
assert os.getuid() == 1000 and os.environ['HOME'] == str(HOME)
assert MODE in ('eager','block') and BOOT > 0
SETUP = 'permission = false\nstaging = true\nauto_snapshot = false\n'
VIEW = Path('.yolofs/cwd')

def emit(tag, **row):
    print(tag, json.dumps(dict(mode=MODE, boot=BOOT, **row), sort_keys=True), flush=True)

def ctl(*args):
    p = subprocess.run(['yolo', *args], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
    if p.returncode:
        raise RuntimeError((args,p.returncode,p.stdout,p.stderr))
    return p.stdout.rstrip()

def project(name):
    d = HOME/name
    d.mkdir()
    os.chdir(d)
    Path('yolofs.toml').write_text(SETUP)

def stat():
    with open('data.bin','rb') as f:
        return struct.unpack('9Q',fcntl.ioctl(f, 0x80484207, bytes(72)))

def timed(path, payload):
    begin = time.perf_counter_ns()
    fd = os.open(path, os.O_RDWR)
    size = os.pwrite(fd,payload,0)
    os.close(fd)
    end = time.perf_counter_ns()
    assert size == 1
    return end-begin

MIB = 1<<20
slab = b'A'*MIB

def check(path, mb, first):
    # Verify all bytes outside the timing interval using a bounded buffer.
    with open(path,'rb') as f:
        assert f.read(MIB) == first+slab[1:]
        for _ in range(mb-1):
            assert f.read(MIB) == slab
        assert f.read(1)==b''

def speed(mb):
    folder='size'+str(mb)
    project(folder)
    for path in ('data.bin','control.bin'):
        with open(path,'wb') as f:
            for j in range(mb):
                assert f.write(slab)==MIB
    ctl('mount')
    current = str(VIEW/'data.bin')
    timed('control.bin',b'B')
    timed(current,b'B')
    for i in range(7):
        ctl('snapshot','point'+str(i))
        payload=bytes([67+i])
        before=stat()
        order=(i+BOOT)%2
        if order: direct=timed('control.bin',payload)
        staged=timed(current,payload)
        if not order: direct=timed('control.bin',payload)
        after=stat()
        pages,copied=after[3]-before[3],after[4]-before[4]
        assert copied == (mb*MIB if MODE=='eager' else 4096)
        assert pages == (mb*256 if MODE=='eager' else 1)
        assert after[8]-before[8]==1
        assert after[5]-before[5]==(mb if MODE=='eager' else 1)
        for path,first in [(current,payload),('control.bin',payload),('data.bin',b'A')]:
            with open(path,'rb') as f:
                assert f.read(2)==first+b'A'
        emit('TIMING',mib=mb,index=i,direct_first=order,direct_ns=direct,view_ns=staged,
             bytes_copied=copied,data_pages=pages,nodes=after[5]-before[5])
    check(current,mb,payload)
    check('data.bin',mb,b'A')
    ctl('travel','1')
    check(current,mb,b'B')
    ctl('abort','--force')
    ctl('unmount')
    check('data.bin',mb,b'A')
    emit('TIMING_OK',mib=mb,rollback=True,samples=7,original_intact=True)
    import shutil
    os.chdir(HOME)
    shutil.rmtree(HOME/folder)

if __name__=='__main__':
    sizes=[1,16,64,256]
    pos=(BOOT-1)%len(sizes)
    for mb in sizes[pos:]+sizes[:pos]:
        speed(mb)
