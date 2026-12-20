"""Measure bounded DWARF block actions on six Agent tests. See BLOCKS.md."""

import csv
import json
import subprocess
import sys
from datetime import datetime
from statistics import median

from datadog import DD, ROOT, edit, restore, single
from dwarf import SAMPLES, change, run

MODES = ("stock", "fast", "cache", "blocks")
CASES = ("hot", "unused", "single", "all", "body")


def grow(n, delta=0):
    head = "entries := maxCatalogEntries"
    lines = "".join(
        f"\n\tif maxEntries == -{12345 + i + delta} {{ entries += {i + 1} }}"
        for i in range(n)
    )
    edit(single, head, head + lines)


def measure(modes):
    def series(name, i):
        for m in modes if i % 2 == 0 else modes[::-1]:
            run(m, name)

    series("start", 0)
    for case in CASES:
        if case in ("single", "all", "body"):
            restore()
            series("reset-" + case, 0)
        for i in range(1, 4):
            name = case + str(i)
            if case == "body":
                if i == 1:
                    change("body")
                else:
                    grow(i)
            else:
                change(name)
            series(name, i)
    restore()


def save(name, rows):
    with (ROOT / name).open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def action_times(mode, step):
    """Observe elapsed post-link tails. Concurrent work may overlap GoLink."""
    spans = {}
    for line in (ROOT / mode / (step + ".bep")).read_text().splitlines():
        action = json.loads(line).get("action", {})
        mnemonic = action.get("type")
        if mnemonic not in ("GoLink", "GoDwarfCompress", "GoDwarfPack"):
            continue
        t0, t1 = (datetime.fromisoformat(action[k]) for k in ("startTime", "endTime"))
        spans.setdefault(mnemonic, []).append((t0, t1))
    if not spans.get("GoLink"):
        return None
    t0 = min(start for start, _ in spans["GoLink"])
    link_end = max(end for _, end in spans["GoLink"])
    end = max(t for s in spans.values() for _, t in s)
    compress = spans.get("GoDwarfCompress", [])
    return {
        "mode": mode,
        "step": step,
        "links": len(spans["GoLink"]),
        "compress": len(compress),
        "link_window_ms": round((link_end - t0).total_seconds() * 1000),
        "tail_ms": round((end - link_end).total_seconds() * 1000),
        "compress_sum_ms": round(
            sum((t - s).total_seconds() for s, t in compress) * 1000
        ),
    }


def analyze():
    samples = {}
    times = []
    parts = []
    previous = {}
    for line in SAMPLES.read_text().splitlines():
        row = json.loads(line)
        mode, step = row["mode"], row["name"]
        if (mode, step) in samples:
            raise ValueError(f"duplicate {mode} {step}")
        current = row["binaries"]
        samples[mode, step] = current
        counts = row["counts"]
        times.append(
            {
                "mode": mode,
                "step": step,
                "wall": row["wall"],
                "cpu": round(sum(row["cpu"].values()), 4),
                "links": counts.get("GoLink", 0),
                "compress": counts.get("GoDwarfCompress", 0),
                "pack": counts.get("GoDwarfPack", 0),
                "size": sum(b["size"] for b in current.values()),
            }
        )
        if mode not in ("cache", "blocks"):
            continue
        prev = previous.get(mode, {})
        changed = []
        packed = 0
        for target, b in current.items():
            before = prev.get(target, {})
            if b["sha"] == before.get("sha"):
                continue
            packed += 1
            for key, part in b["raw"].items():
                same = part["digest"] == before.get("raw", {}).get(key, {}).get(
                    "digest"
                )
                if not same:
                    suffix = "deflate" if mode == "blocks" else "zlib"
                    changed.append(f"{target}.debug_{key}.{suffix}")
                if step != "start":
                    parts.append(
                        {
                            "mode": mode,
                            "step": step,
                            "target": target,
                            "key": key,
                            "skipped": int(same),
                            "size": part["size"],
                            "compressed": part["compressed"],
                        }
                    )
        if step != "start" and (
            sorted(changed) != sorted(row["executed"])
            or len(changed) != times[-1]["compress"]
            or packed != times[-1]["pack"]
        ):
            raise ValueError(
                f"action mismatch {mode}/{step}: {len(changed)} expected, {row['executed']}"
            )
        previous[mode] = current

    steps = [step for mode, step in samples if mode == "stock"]
    if len(steps) != 19 or len(samples) != len(MODES) * len(steps):
        raise ValueError("incomplete series")
    for step in steps:
        for target, binary in samples["stock", step].items():
            for mode in MODES[1:]:
                if samples[mode, step][target]["sections"] != binary["sections"]:
                    raise ValueError(f"ELF section mismatch {step}/{target}/{mode}")
            if (
                samples["fast", step][target]["sha"]
                != samples["cache", step][target]["sha"]
            ):
                raise ValueError(f"section control mismatch {step}/{target}")
    save("times.csv", times)
    save("phases.csv", [a for m, n in samples if (a := action_times(m, n))])
    save("parts.csv", parts)
    for case in CASES:
        for mode in MODES:
            sel = [r for r in times if r["mode"] == mode and r["step"].startswith(case)]
            print(
                case,
                mode,
                median(r["wall"] for r in sel),
                median(r["cpu"] for r in sel),
                [r["wall"] for r in sel],
            )
    for step in ("single1", "all1", "all2", "body1", "body2", "body3"):
        for mode in ("cache", "blocks"):
            sel = [r for r in parts if r["mode"] == mode and r["step"] == step]
            print(
                step,
                mode,
                sum(r["skipped"] for r in sel),
                len(sel),
                sum(r["size"] * r["skipped"] for r in sel),
                sum(r["size"] for r in sel),
            )


if __name__ == "__main__":
    if sys.argv[1:] == ["--analyze"]:
        analyze()
    else:
        subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
        if SAMPLES.exists():
            raise ValueError("use an empty RESULTS directory")
        try:
            measure(["blocks", "stock"])
            measure(["cache"])
            measure(["fast"])
        finally:
            restore()
        analyze()
