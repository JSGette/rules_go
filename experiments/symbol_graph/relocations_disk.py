"""Revisit the same relocation plan in a different sampler executable."""

import json
import subprocess
import sys

from datadog import DD, ROOT, edit, restore, tests
from dwarf_disk import read_events, run

ACTIONS = ("GoPrelink", "GoRelocate", "GoHostLink")


def probe():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    cache = ROOT / "disk"
    cache.mkdir()
    path, test = next((p, t) for p, t in tests.items() if p.parent.name == "sampler")
    head = "func " + test + "(t *testing.T) {"
    hashes = {}
    try:
        for step, digit in (("a", "1"), ("b", None), ("c", "2")):
            restore()
            if digit:
                edit(
                    path,
                    head,
                    head + '\n\tt.Log("incremental test edit ' + digit + '")',
                )
            result = run(step, cache, "padded", ACTIONS)
            hashes[step] = result["sha"]
    finally:
        restore()
    (ROOT / "hashes.json").write_text(json.dumps(hashes, indent=2))


def verify():
    events = read_events(ACTIONS)
    hashes = json.loads((ROOT / "hashes.json").read_text())
    a, b, c = (events[s] for s in "abc")
    if len(set(hashes.values())) != 3:
        raise ValueError("expected three distinct binaries")
    for action in ("GoPrelink", "GoHostLink"):
        if (
            any(e[action]["hit"] for e in events.values())
            or len({e[action]["action"] for e in events.values()}) != 3
        ):
            raise ValueError(f"whole-action hit for {action}")
    hits = []
    retained = []
    for i in range(12):
        key = "sampler_test.reloc" + str(i)
        plans = [r["GoPrelink"]["outputs"][key] for r in (a, b, c)]
        patch = key + ".patch"
        if plans[0] != plans[2]:
            raise ValueError(f"different inputs to {patch}")
        if plans[0] == plans[1]:
            if patch in b or patch in c:
                raise ValueError(f"unnecessary action {patch}")
            retained.append(patch)
        else:
            if (
                a[patch]["hit"]
                or b[patch]["hit"]
                or not c[patch]["hit"]
                or c[patch]["strategy"] != "disk cache hit"
                or a[patch]["action"] == b[patch]["action"]
                or a[patch]["action"] != c[patch]["action"]
                or a[patch]["outputs"] != c[patch]["outputs"]
            ):
                raise ValueError(f"unexpected cache history for {patch}")
            hits.append(patch)
    if not hits:
        raise ValueError("no relocation cache hits")
    (ROOT / "evidence.json").write_text(
        json.dumps(
            {"events": events, "sha": hashes, "disk_hits": hits, "unchanged": retained},
            indent=2,
            sort_keys=True,
        )
    )
    print("disk hits", len(hits), "unchanged", len(retained))


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        probe()
    verify()
