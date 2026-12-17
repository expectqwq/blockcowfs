#!/bin/bash
set -eu
test -f /.measured-guest && test "$HOME" = /home/lab || exit 77
cd /home/lab
insmod /blockcowfs.ko
grep blockcowfs /proc/filesystems
export NO_COLOR=1 LC_ALL=C
if (( $1 % 2 )); then order='eager block'; else order='block eager'; fi
for fs in $order; do
 echo "POLICY $fs"
 mkdir "$fs"
 mount -t blockcowfs -o "$fs" none "$fs"
 # YoloFS starts lookup at /. A separate root keeps its project and
 # staging store on one superblock without changing the original module.
 dirs='bin lib lib64 usr proc sys dev etc'
 for d in $dirs; do mkdir "$fs/$d"; mount --bind "/$d" "$fs/$d"; done
 mkdir -p "$fs/home/lab" "$fs/run/user/1000" "$fs/tmp"
 chmod 1777 "$fs/tmp"
 chown 1000:1000 "$fs/home/lab" "$fs/run/user/1000"
 for file in experiment.py precommit.py actions.jsonl; do cat "/$file" > "$fs/$file"; done
 chroot "$fs" /bin/setpriv --reuid=1000 --regid=1000 --clear-groups python3 -B -u /experiment.py "$fs" "$1"
 for d in $dirs; do umount "$fs/$d"; done
 umount "$fs"
done
rmmod blockcowfs
if dmesg | grep -E 'BUG:|Oops:|Kernel panic|WARNING:|Call Trace:|refcount_t:|general protection fault'; then exit 1; fi
echo 'BLOCKCOW PASS'
