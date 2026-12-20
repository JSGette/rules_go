"""Show which fragments survive locally and which return from disk."""

import json
import subprocess
import sys

from datadog import DD, ROOT, restore
from dwarf_blocks import grow
from dwarf_disk import read_events, run


def probe():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    cache = ROOT / "disk"
    cache.mkdir()
    try:
        grow(2)
        a = run("a", cache, "blocks")
        restore()
        b = run("b", cache, "blocks")
        grow(2, delta=4)
        c = run("c", cache, "blocks")
        if (
            len({a["sha"], b["sha"], c["sha"]}) != 3
            or a["sections"] != c["sections"]
            or a["sections"] == b["sections"]
        ):
            raise ValueError(
                "the two growth edits must share debug bytes but change the executable"
            )
    finally:
        restore()


def verify():
    events = read_events()
    a, b, c = (events[key] for key in "abc")
    for action in ("GoLink", "GoDwarfPack"):
        if len({r[action]["action"] for r in (a, b, c)}) != 3 or any(
            r[action]["hit"] for r in (a, b, c)
        ):
            raise ValueError("unexpected whole-binary hit")
    raw = [
        {k: v for k, v in r["GoLink"]["outputs"].items() if ".part" in k}
        for r in (a, b, c)
    ]
    if not (len(raw[0]) == 30 and raw[0] == raw[2] and raw[0].keys() == raw[1].keys()):
        raise ValueError("unexpected block identity")
    hits = []
    retained = []
    for key in raw[0]:
        out = key + ".deflate"
        if raw[0][key] == raw[1][key]:
            if out in b or out in c:
                raise ValueError(f"unnecessary action {out}")
            retained.append(out)
            continue
        if (
            a[out]["action"] == b[out]["action"]
            or a[out]["hit"]
            or b[out]["hit"]
            or not c[out]["hit"]
            or c[out]["strategy"] != "disk cache hit"
            or a[out]["action"] != c[out]["action"]
            or a[out]["outputs"] != c[out]["outputs"]
        ):
            raise ValueError(f"unexpected execution history for {out}")
        hits.append(out)
    if not hits or not retained:
        raise ValueError("expected both disk hits and unchanged blocks")
    print("disk hits", len(hits), "unchanged", len(retained))
    (ROOT / "evidence.json").write_text(
        json.dumps(
            {"events": events, "disk_hits": hits, "unchanged": retained},
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        probe()
    verify()
