"""Summarize datadog.py's JSONL and verify the full series."""

import csv
import json
import sys
from pathlib import Path
from statistics import median

modes = ("base", "plan", "graph")
groups = {"start": 1, "hot": 5, "unused": 3, "single": 3, "all": 3}
root = Path(sys.argv[1])
rows = [json.loads(line) for line in (root / "times.jsonl").read_text().splitlines()]
if any(r["mode"] == "reach" for r in rows):
    modes = (*modes, "reach")
    groups.update(hot=4, unused=4, single=4, all=4)
index = {(r["mode"], r["name"]): r for r in rows}
assert len(rows) == len(index) == sum(groups.values()) * len(modes)
matched = 0
last = None
for kind, n in groups.items():
    for i in range(1, n + 1):
        step = kind if kind == "start" else f"{kind}{i}"
        hashes = index["base", step]["sha256"]
        assert len(hashes) == 6
        for mode in modes[1:]:
            assert hashes == index[mode, step]["sha256"], (mode, step)
            matched += len(hashes)
        if last:
            changed = [p for p, v in hashes.items() if last[p] != v]
            assert (
                len(changed) == {"hot": 0, "unused": 0, "single": 1, "all": 6}[kind]
            ), (
                step,
                changed,
            )
            if kind == "single":
                assert changed[0].endswith("sampler_test")
        last = hashes
print(matched, "matching executable digests")


def cpu(r, *mnemonics):
    return round(
        sum(
            float(r["go"].get(k, {}).get(t, "0s").removesuffix("s"))
            for k in mnemonics
            for t in ("userTime", "systemTime")
        ),
        4,
    )


measurements = []
for r in rows:
    a = r["counts"]
    measurements.append(
        dict(
            mode=r["mode"],
            step=r["name"],
            wall_s=r["wall"],
            execution_s=int(r["timing"].get("executionPhaseTimeInMs", 0)) / 1000,
            compiled=a.get("GoCompilePkg", 0) + a.get("GoCompilePkgExternal", 0),
            plans=a.get("GoLinkPlan", 0),
            indexed=a.get("GoSymbolGraph", 0),
            std_graphs=a.get("GoStdlibGraph", 0),
            links=a.get("GoLink", 0),
            link_cpu_s=cpu(r, "GoLink"),
            graph_cpu_s=cpu(r, "GoSymbolGraph"),
            combined_cpu_s=cpu(r, "GoLink", "GoSymbolGraph", "GoStdlibGraph"),
            **{
                k: r.get(k, "")
                for k in (
                    "graphs",
                    "same",
                    "graph_bytes",
                    "same_bytes",
                    "symbols",
                    "same_symbols",
                    "edges",
                    "same_edges",
                )
            },
        )
    )
with (root / "measurements.csv").open("w") as f:
    w = csv.DictWriter(f, fieldnames=measurements[0].keys())
    w.writeheader()
    w.writerows(measurements)

with (root / "counters.csv").open("w") as f:
    w = csv.writer(f)
    fields = sorted({k for r in rows for c in r.get("stats", {}).values() for k in c})
    w.writerow(["mode", "snapshot", "target", *fields])
    for r in rows:
        for path, c in r.get("stats", {}).items():
            w.writerow(
                [r["mode"], r["name"], Path(path).name, *(c.get(k, "") for k in fields)]
            )

summary = {}
for group in groups:
    summary[group] = {}
    for mode in modes:
        sample = [
            r for r in measurements if r["mode"] == mode and r["step"].startswith(group)
        ]
        summary[group][mode] = {
            "wall": [r["wall_s"] for r in sample],
            **{
                k: median(r[k] for r in sample)
                for k, v in sample[0].items()
                if isinstance(v, (int, float))
            },
        }
        print(
            group,
            mode,
            summary[group][mode]["wall"],
            summary[group][mode]["wall_s"],
            "s",
        )
(root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
