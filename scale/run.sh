#!/usr/bin/env bash
# Host. The only image modified by debugfs is a disposable guest copy.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
cd "$here"
: "${RUNTIME:=$here/../runtime.tar.gz}"
: "${LOGDIR:=$here/fresh}"
: "${ROUNDS:=3}"
if [[ ! -f ../module/blockcowfs.ko || ../module/blockcowfs.c -nt ../module/blockcowfs.ko ]]; then bash ../build.sh; fi
[[ "$ROUNDS" =~ ^[1-9][0-9]*$ ]] || { echo 'ROUNDS must be positive'; exit 2; }
printf '7e9dd723087ba9aa4c471c5b8e0fbb8c24544c7a0a87bdc484625a6393d8e76e  %s\n' "$RUNTIME" | sha256sum -c -
mkdir -p "$LOGDIR"
ram=$(mktemp -d /dev/shm/porter-block.XXXXXXXX)
trap 'rm -rf -- "$ram"' EXIT
tar -xzf "$RUNTIME" -C "$ram"
sed -i "s/-m 1536M /-m 3328M /" "$ram/boot.sh"
grep -q -- "-m 3328M " "$ram/boot.sh"
img="$ram/root.img"
debugfs -R 'cat /init' "$img" >"$ram/init.old"
sed -e 's/= perf-\*/= bc-*/' -e 's|/perf.sh "$mode"|/bc.sh "${mode#bc-}"|' "$ram/init.old" > "$ram/init"
grep -q 'bash /bc.sh' "$ram/init"
chmod 755 "$ram/init"
debugfs -w -R 'rm /init' "$img"
for f in "$ram/init" ../module/blockcowfs.ko guest/bc.sh guest/*.py; do
 debugfs -w -R "write $f /${f##*/}" "$img"
done
export BUILD="$ram" TMPDIR="$ram" FW="$ram/fw" QEMU_MODULE_DIR="$ram/lib"
export PATH="$ram/bin:$PATH" LD_LIBRARY_PATH="$ram/lib"
for ((i=1; i<=ROUNDS; i++)); do
 log="$LOGDIR/boot-$i.log"
 timeout 360 bash "$ram/boot.sh" "bc-$i" | stdbuf -oL tr -d '\r' | tee "$log"
 grep -q '^LAB_EXIT=0$' "$log" && grep -q '^BLOCKCOW PASS$' "$log" || exit 1
 if grep -E 'BUG:|Oops:|kernel panic|WARNING:|Call Trace:|refcount_t:|general protection fault' "$log"; then exit 1; fi
done
python3 -B tests/verify.py "$LOGDIR"
