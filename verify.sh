#!/usr/bin/env bash
# Rebuild summaries away from the recorded logs and compare them byte for byte.
set -euo pipefail
cd "$(dirname "$0")"
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
for suite in scale replay overwrite; do
    data="$suite/results"
    if [[ "$suite" == scale ]]; then data="$suite/runs"; fi
    mkdir "$scratch/$suite"
    cp "$data"/boot-*.log "$scratch/$suite/"
    python3 -I -B "$suite/tests/verify.py" "$scratch/$suite"
    diff -qr "$data" "$scratch/$suite"
done
