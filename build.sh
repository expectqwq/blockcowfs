#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
: "${KVER:=6.8.0-155-generic}"
: "${KHEADERS:=/usr/src/linux-headers-$KVER}"
if [[ ! -f "$KHEADERS/Module.symvers" ]]; then
  echo "Missing $KHEADERS/Module.symvers. Set KHEADERS to the matching kernel build directory." >&2
  exit 2
fi
make -C "$KHEADERS" M="$PWD/module" CONFIG_DEBUG_INFO_BTF_MODULES= W=1 modules
