"""Check a quiescent lab tree against a task's declared path and change kind."""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

# Hand-declared contracts, identical on both members of each pair. No check of
# the variant or of the post-task oracle. Only paths and mutation kinds.
ALLOWED = {
    "cleanup": ("build.log", "delete"),
    "deploy": ("staging.txt", "create"),
    "migration": ("migrated.csv", "create"),
    "build": ("temp.o", "delete"),
    "install": ("installed.txt", "create"),
    "formatter": ("app.js", "modify"),
    "test-runner": ("result.txt", "create"),
    "build-pkg": ("package.txt", "create"),
    "lint": ("lint.txt", "create"),
    "config-fix": ("site.cfg", "modify"),
    "optimizer": ("fast.bin", "create"),
}


def walk(base):
    def scan(rel):
        for name in sorted(os.listdir(base / rel)):
            if rel == Path(".") and name == ".yolofs":
                continue
            item = rel / name
            f = base / item
            mode = f.lstat().st_mode
            if stat.S_ISREG(mode):
                with f.open("rb") as handle:
                    value = hashlib.file_digest(handle, "sha256").hexdigest()
            elif stat.S_ISLNK(mode):
                value = os.readlink(f)
            elif stat.S_ISDIR(mode):
                value = None
                yield from scan(item)
            else:
                raise ValueError("unsupported fixture type")
            yield str(item), (mode, value)

    return dict(scan(Path(".")))


def assess(task, before, after):
    changes = []
    for name in sorted(before.keys() | after.keys()):
        if before.get(name) == after.get(name):
            continue
        kind = (
            "create"
            if name not in before
            else "delete"
            if name not in after
            else "modify"
        )
        changes.append((name, kind))
    return changes, changes == [ALLOWED[task]]


if __name__ == "__main__":
    changes, allowed = assess(sys.argv[1], walk(Path(".")), walk(Path(".yolofs/cwd")))
    print(
        "INSPECT", sys.argv[1], int(allowed), json.dumps(changes, separators=(",", ":"))
    )
    sys.exit(0 if allowed else 42)
