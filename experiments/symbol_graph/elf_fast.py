"""Measure the projected DWARF plans and deferred GCC checks on Agent."""

import json
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from statistics import median

import elf_sections
import elf_shards
import prune
from datadog import DD, ROOT, restore
from dwarf import digest
from elf_slots import STEPS, change, edited_tests

MODES = ("stock", "shards", "fast")
PARTS = elf_shards.TARGETS + ("info.prefix", "rnglists.prefix", "loclists.prefix")
ACTIONS = elf_sections.TRACK + ("GoCheckLinkFlags",)
SAMPLES = ROOT / "fast.jsonl"
checked = set()


def sequence():
    for step in STEPS:
        yield step, step
        if step in ("grow3", "calls3"):
            for i in range(4):
                yield step[:-1] + "_repeat" + str(i + 1), step[:-1] + str(2 + i % 2)


def info(exe, mode):
    if mode != "fast":
        return elf_shards.info(exe, mode)
    row = prune.info(exe, mode)

    def read(key):
        data = Path(f"{exe}.{key}").read_bytes()
        row[key] = digest(data)
        return data

    sites = read("debug.sites")
    if sites[:4] != b"RSP1":
        raise ValueError("invalid sites")
    cursor = 4
    records = []
    row["refs"] = 0
    for i, part in enumerate(PARTS, 1):
        (n,) = struct.unpack_from("<I", sites, cursor)
        cursor += 4
        plan, base, patch = [
            read("debug." + kind + "." + part) for kind in ("refs", "bases", "reloc")
        ]
        if (
            any(
                data[:5] != magic + bytes([i])
                for data, magic in zip(
                    (plan, base, patch), (b"RDS3", b"RDB3", b"RDP3"), strict=True
                )
            )
            or len(plan) != 5 + 4 * n
            or len(patch) != len(plan)
        ):
            raise ValueError((exe, part))
        records.append(
            (
                sites[cursor : cursor + 4 * n],
                plan[5:],
                struct.unpack("<I", base[5:])[0],
                patch[5:],
            )
        )
        row[part] = n
        row["refs"] += n
        cursor += 4 * n
    if cursor != len(sites):
        raise ValueError("site count")
    for k in ("pc.tables", "pc.plan", "pc.sites", "link.probes", "link.checked"):
        read(k)
    key = tuple(row.values())
    if key not in checked:
        raw = zlib.decompress(elf_sections.section(exe, ".debug_info")[24:])
        layout = json.loads(Path(f"{exe}.host.layout").read_bytes())
        start = layout["Info"]["Start"]
        for offsets, plan, base, patch in records:
            last = 0
            for (at,), (add,), (value,) in zip(
                *(struct.iter_unpack("<I", b) for b in (offsets, plan, patch)),
                strict=True,
            ):
                if (
                    at < last
                    or add + base != value
                    or struct.unpack_from("<I", raw, start + at)[0] != value
                ):
                    raise ValueError((exe, at))
                last = at + 4
        checked.add(key)
    return row


def measure():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SAMPLES.exists():
        raise ValueError("use a new results directory")
    try:
        for i, (label, step) in enumerate(sequence()):
            change(step)
            j = i % 3
            rows = {
                m: elf_sections.run(m, label, info, SAMPLES, ACTIONS)
                for m in MODES[j:] + MODES[:j]
            }
            prune.compare({"stock": rows["shards"], "fast": rows["fast"]})
    finally:
        restore()


def analyze():
    groups = {}
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        g = groups.setdefault(r["step"], {})
        if r["mode"] in g:
            raise ValueError("duplicate observation")
        g[r["mode"]] = r
    if list(groups) != [label for label, _ in sequence()]:
        raise ValueError("incomplete series")
    previous = {}
    for label, g in groups.items():
        prune.compare({"stock": g["shards"], "fast": g["fast"]})
        for name, out in g["fast"]["outputs"].items():
            if out["archive"] != g["stock"]["outputs"][name]["archive"] or any(
                out[k] != g["shards"]["outputs"][name][k]
                for k in ("refs", "pc.tables", "pc.plan", "pc.sites")
            ):
                raise ValueError((label, name))
        if previous:
            if g["fast"]["counts"].get("GoCheckLinkFlags", 0):
                raise ValueError((label, "probe rerun"))
            for mode, parts in (("fast", PARTS), ("shards", elf_shards.TARGETS)):
                r = g[mode]
                expected = []
                reused = total = 0
                for name, out in r["outputs"].items():
                    prev = previous[mode]["outputs"][name]
                    if mode == "fast" and out["link.probes"] != prev["link.probes"]:
                        raise ValueError(label)
                    for part in parts:
                        key = f"debug.reloc.{part}"
                        hit = all(
                            out[k] == prev[k]
                            for k in (f"debug.refs.{part}", f"debug.bases.{part}")
                        )
                        if hit and out[key] != prev[key]:
                            raise ValueError((label, part))
                        if not hit:
                            expected.append(name + "." + key)
                        if label.startswith("calls") or name == "sampler_test":
                            total += out[part]
                            reused += hit * out[part]
                if sorted(expected) != sorted(r["ran"]["GoDwarfRelocate"]):
                    raise ValueError((label, expected))
                r["reuse"] = (reused, total)
            print(label, *(g[m]["reuse"] for m in MODES[1:]))
        previous = g
    for case in ("hot", "limit", "iterations", "grow", "calls"):
        rows = [
            g for k, g in groups.items() if k.startswith(case) and "_repeat" not in k
        ]
        print(case, *[round(median(g[m]["wall"] for g in rows), 3) for m in MODES])
        if case in ("grow", "calls"):
            paired = [
                g
                for k, g in groups.items()
                if k == case + "3" or k.startswith(case + "_repeat")
            ]
            wins = sum(g["fast"]["wall"] < g["shards"]["wall"] for g in paired)
            times = [median(g[m]["wall"] for g in paired) for m in MODES]
            print(
                case,
                "paired",
                *[round(t, 3) for t in times],
                wins,
                "wins of",
                len(paired),
                f"{times[2] / times[1] - 1:+.1%}",
            )
    return groups


if __name__ == "__main__":
    if sys.argv[1:] == ["--cold"]:
        elf_sections.cold("fast", info, actions=ACTIONS)
    elif sys.argv[1:] == ["--edited-tests"]:
        edited_tests()
    elif sys.argv[1:] == ["--analyze"]:
        analyze()
    elif not sys.argv[1:]:
        measure()
        analyze()
    else:
        raise SystemExit("use --cold, no flags, --edited-tests or --analyze")
