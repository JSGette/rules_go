"""Check the Agent runs and produce compact, shareable measurements."""

import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median


def write_csv(path, rows):
    with path.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def cpu(row):
    return round(
        sum(
            float(row["link"].get(key, "0s").removesuffix("s"))
            for key in ("userTime", "systemTime")
        ),
        4,
    )


def main(root):
    data = defaultdict(dict)
    samples = []
    counters = []
    phases = []
    for line in (root / "samples.jsonl").read_text().splitlines():
        row = json.loads(line)
        mode, name = row["mode"], row["name"]
        if name in data[mode]:
            raise ValueError(f"duplicate {mode} {name}")
        data[mode][name] = row
        samples.append(
            {
                "mode": mode,
                "name": name,
                "wall": row["wall"],
                "link_cpu": cpu(row),
                "links": row["counts"].get("GoLink", 0),
                "plans": row["counts"].get("GoLinkPlan", 0),
                "elf_bytes": sum(row["sizes"].values()),
                "seed_bytes": sum(row.get("seed_bytes", {}).values()),
            }
        )
        if name.startswith("phases"):
            log = (root / mode / (name + ".log")).read_text()
            groups = defaultdict(list)
            for phase, ns in re.findall(r"Benchmark(\w+)\s+1\s+(\d+) ns/op", log):
                groups[phase].append(int(ns))
            if len(groups["Asmb"]) != 6 or len(groups["Hostlink"]) != 6:
                raise ValueError(f"missing phase data for {mode} {name}")
            for phase, values in groups.items():
                phases.append(
                    {
                        "mode": mode,
                        "run": name,
                        "phase": phase,
                        "links": len(values),
                        "seconds": sum(values) / 1e9,
                    }
                )

    for mode in ("plain", "slots"):
        rows = data[mode]
        initial = rows["start"]["sha256"]
        if rows["save"]["sha256"] != initial:
            raise ValueError(f"initial {mode} mismatch")
        for name, row in rows.items():
            if name.startswith("phases") and row["sha256"] != initial:
                raise ValueError(f"diagnostic {mode} mismatch")
            if name not in data["base"]:
                continue
            if mode == "plain" and row["sha256"] != data["base"][name]["sha256"]:
                raise ValueError(f"dense layout differs from stock at {name}")
            changed = [k for k, d in row["sha256"].items() if d != initial[k]]
            if name.startswith(("hot", "unused", "reset")):
                if changed:
                    raise ValueError(f"unexpected change at {mode} {name}")
                continue
            if name == "start":
                changed = list(initial)
            elif mode == "slots" and rows["verify-" + name]["sha256"] != row["sha256"]:
                raise ValueError(f"seeded mismatch at {name}")
            if row["counts"].get("GoLink", 0) != len(changed):
                raise ValueError(f"unexpected link count {mode} {name}")
            for key in sorted(changed):
                s = row["stats"][key]
                if not (
                    0 < s["Hits"] <= s["Eligible"] <= s["Functions"]
                    and 0
                    <= s["ForwardedHits"]
                    <= s["ReusedRelocs"]
                    <= s["EligibleRelocs"]
                    <= s["Relocs"]
                ):
                    raise ValueError(s)
                counters.append({"mode": mode, "name": name, "target": key, **s})

    for name, row in data["plan"].items():
        reference = "start" if name.startswith("phases") else name
        if row["sha256"] != data["base"][reference]["sha256"]:
            raise ValueError(f"stock linker diagnostic mismatch at {name}")
    write_csv(root / "times.csv", samples)
    write_csv(root / "reuse.csv", counters)
    if phases:
        write_csv(root / "phases.csv", phases)
    for mode in ("base", "plan", "plain", "slots"):
        if "start" not in data[mode]:
            continue
        for case in ("hot", "unused", "single", "all", "body"):
            chosen = [
                r for r in samples if r["mode"] == mode and r["name"].startswith(case)
            ]
            print(
                mode,
                case,
                "median wall",
                median(r["wall"] for r in chosen),
                "median link cpu",
                median(r["link_cpu"] for r in chosen),
            )
        if mode in ("base", "plan"):
            continue
        for name in ("start", "single1", "all1", "body"):
            chosen = [r for r in counters if r["mode"] == mode and r["name"] == name]
            sums = {k: sum(r[k] for r in chosen) for k in chosen[0] if k[0].isupper()}
            print(mode, name, sums)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
