"""Validate dwarf.py samples and tabulate only actions for affected binaries."""

import csv
import json
import sys
from pathlib import Path
from statistics import median


def write(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def main(root):
    samples = {}
    times = []
    counters = []
    prev = {}
    for line in (root / "dwarf.jsonl").read_text().splitlines():
        r = json.loads(line)
        mode, name = r["mode"], r["name"]
        if (mode, name) in samples:
            raise ValueError(f"duplicate {mode} {name}")
        samples[mode, name] = r["binaries"]
        count = r["counts"]
        times.append(
            {
                "mode": mode,
                "step": name,
                "wall": r["wall"],
                "cpu": round(sum(r["cpu"].values()), 4),
                **{
                    a: count.get(a, 0)
                    for a in ("GoLinkPlan", "GoLink", "GoDwarfCompress", "GoDwarfPack")
                },
                "elf_bytes": sum(x["size"] for x in r["binaries"].values()),
            }
        )
        if mode != "cache":
            continue
        changed = []
        packs = 0
        for target, binary in r["binaries"].items():
            before = prev.get(target, {})
            if binary["sha"] == before.get("sha"):
                continue
            packs += 1
            for key, part in binary["raw"].items():
                ident = f"{target}.debug_{key}.zlib"
                same = part["digest"] == before.get("raw", {}).get(key, {}).get(
                    "digest"
                )
                if not same:
                    changed.append(ident)
                counters.append(
                    {
                        "step": name,
                        "target": target,
                        "section": key,
                        "skipped": int(same),
                        **part,
                    }
                )
        prev = r["binaries"]
        if name != "start" and (
            sorted(changed) != sorted(r["executed"])
            or len(changed) != count.get("GoDwarfCompress", 0)
            or packs != count.get("GoDwarfPack", 0)
        ):
            raise ValueError(
                f"unexpected action set {name}: {changed} vs {r['executed']}, {count}"
            )
    modes = ["stock", "plan", "fast", "cache"]
    steps = [name for mode, name in samples if mode == "stock"]
    if len(steps) != 17 or len(samples) != len(modes) * len(steps):
        raise ValueError("incomplete series")
    verified = 0
    for name in steps:
        for target, ref in samples["stock", name].items():
            for mode in modes[1:]:
                b = samples[mode, name][target]
                if b["sections"] != ref["sections"]:
                    diff = [
                        k
                        for k in ref["sections"]
                        if ref["sections"][k] != b["sections"].get(k)
                    ]
                    raise ValueError(
                        f"logical ELF mismatch {mode}/{name}/{target}: {diff}"
                    )
                other = "stock" if mode == "plan" else "fast"
                if b["sha"] != samples[other, name][target]["sha"]:
                    raise ValueError(f"file mismatch {mode}/{name}/{target}")
            verified += 1
    print("verified states including skipped outputs per mode", verified)
    write(root / "measurements.csv", times)
    write(root / "sections.csv", counters)
    for scenario in ("hot", "unused", "single", "all", "body"):
        for mode in modes:
            sel = [
                r for r in times if r["mode"] == mode and r["step"].startswith(scenario)
            ]
            print(
                scenario,
                mode,
                median(r["wall"] for r in sel),
                median(r["cpu"] for r in sel),
                [r["wall"] for r in sel],
            )
    for step in ("single1", "all1", "all2", "body"):
        rows = [r for r in counters if r["step"] == step]
        print(
            step,
            sum(r["skipped"] for r in rows),
            len(rows),
            *(sum(r[k] for r in rows) for k in ("size", "hits4k", "hits64k")),
        )
    for mode in modes:
        print(
            mode,
            "initial bytes",
            sum(r["size"] for r in samples[mode, "start"].values()),
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
