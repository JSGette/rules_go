"""One real dependency, two consumers with different live functions."""

import json
import subprocess

from datadog import DD, ROOT, edit, original, restore
from prune import compare, run
from prune_local import MODES, inspect

SOURCE = DD / "pkg/config/basic/validate_basic.go"
SAMPLES = ROOT / "consumers.jsonl"
MASKS = ROOT / "consumer_archives.jsonl"
original[SOURCE] = SOURCE.read_bytes()


def snapshot():
    return {
        name: row
        for name, files in inspect(DD).items()
        for path, row in files.items()
        if path.endswith("/pkg/config/basic/basic.a")
    }


def main():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SAMPLES.exists() or MASKS.exists():
        raise ValueError("use fresh results")
    first = json.loads((ROOT / "cold.json").read_text())
    previous = None
    for i, kind in enumerate(("Pointer", "Uintptr", "Float32", "Float64", "Pointer")):
        step = "basic" + str(i)
        anchor = "if v.Kind() == reflect.Pointer {"
        edit(SOURCE, anchor, anchor.replace("Pointer", kind))
        rows = {}
        for mode in MODES[:: (-1 if i % 2 else 1)]:
            rows[mode] = run(mode, step, SAMPLES)
            if mode == "multi":
                current = snapshot()
                with MASKS.open("a") as out:
                    print(
                        json.dumps(
                            {"step": step, "kind": kind, "archives": current},
                            sort_keys=True,
                        ),
                        file=out,
                    )
        compare(rows)
        if kind == "Pointer" and rows["multi"]["outputs"] != first["stock"]["outputs"]:
            raise ValueError("baseline changed")
        if set(current) != {"metrics_test", "message_test"}:
            raise ValueError("unexpected archive consumers")
        if previous is not None:
            changed = [
                name
                for name, detail in rows["stock"]["outputs"].items()
                if detail["binary"] != previous["outputs"][name]["binary"]
            ]
            print(kind, "changed binaries", changed, flush=True)
        previous = rows["stock"]


if __name__ == "__main__":
    try:
        main()
    finally:
        restore()
