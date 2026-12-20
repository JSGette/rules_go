"""Measure destination-specific DWARF patches against version 6 and stock."""

import json
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from statistics import median

import elf_sections
import prune
from datadog import DD, ROOT, restore
from dwarf import digest
from elf_slots import STEPS, change, edited_tests

MODES = ("stock", "sections", "shards")
TARGETS = ("info", "abbrev", "line", "rnglists", "loclists", "addr")
SAMPLES = ROOT / "shards.jsonl"
checked = set()


def info(exe, mode):
    if mode != "shards":
        return elf_sections.info(exe, mode)
    row = prune.info(exe, mode)
    row["size"] = exe.stat().st_size
    row["refs"] = 0
    inputs = []
    for tag, name in enumerate(TARGETS, 1):
        files = []
        for kind, magic in (("refs", b"RDS2"), ("bases", b"RDB2"), ("reloc", b"RDP2")):
            key = f"debug.{kind}.{name}"
            data = Path(f"{exe}.{key}").read_bytes()
            if data[:5] != magic + bytes([tag]):
                raise ValueError((exe, key))
            row[key] = digest(data)
            files.append(data[5:])
        plan, base, patch = files
        if len(plan) % 8 or len(plan) != len(patch):
            raise ValueError((exe, name))
        row[name] = len(plan) // 8
        row["refs"] += row[name]
        inputs.append((plan, struct.unpack("<I", base)[0], patch))
    for k in ("pc.tables", "pc.plan", "pc.sites"):
        row[k] = digest(Path(f"{exe}.{k}").read_bytes())
    key = tuple(row.values())
    if key not in checked:
        raw = zlib.decompress(elf_sections.section(exe, ".debug_info")[24:])
        layout = json.loads(Path(f"{exe}.host.layout").read_bytes())
        start = layout["Info"]["Start"]
        for plan, base, patch in inputs:
            last = 0
            for (at, add), (site, value) in zip(
                struct.iter_unpack("<II", plan),
                struct.iter_unpack("<II", patch),
                strict=True,
            ):
                if (
                    at < last
                    or at != site
                    or add + base != value
                    or struct.unpack_from("<I", raw, start + site)[0] != value
                ):
                    raise ValueError((exe, site))
                last = at + 4
        checked.add(key)
    return row


def cold_control(exe, mode):
    """Project the previous format independently and compare every shard digest."""
    row = info(exe, mode)
    if mode != "sections":
        return row
    expected = json.loads((ROOT / "cold.json").read_text())["outputs"][exe.name]
    refs, bases, patch = [
        Path(f"{exe}.debug.{kind}").read_bytes()[4:]
        for kind in ("refs", "bases", "reloc")
    ]
    plans = [bytearray(b"RDS2" + bytes([i + 1])) for i in range(len(TARGETS))]
    patches = [bytearray(b"RDP2" + bytes([i + 1])) for i in range(len(TARGETS))]
    for j in range(row["refs"]):
        i = refs[9 * j + 8] - 1
        plans[i].extend(refs[9 * j : 9 * j + 8])
        patches[i].extend(patch[8 * j : 8 * j + 8])
    for i, name in enumerate(TARGETS):
        base = b"RDB2" + bytes([i + 1]) + bases[4 * i : 4 * i + 4]
        for kind, b in (("refs", plans[i]), ("bases", base), ("reloc", patches[i])):
            if digest(b) != expected[f"debug.{kind}.{name}"]:
                raise ValueError((exe, kind, name, "projection mismatch"))
    return row


def measure():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SAMPLES.exists():
        raise ValueError("use a new results directory")
    try:
        for i, step in enumerate(STEPS):
            change(step)
            j = i % len(MODES)
            rows = {
                m: elf_sections.run(m, step, info, SAMPLES)
                for m in MODES[j:] + MODES[:j]
            }
            prune.compare({"stock": rows["sections"], "shards": rows["shards"]})
    finally:
        restore()


def analyze():
    groups = {}
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        g = groups.setdefault(r["step"], {})
        if r["mode"] in g or r["mode"] not in MODES:
            raise ValueError("unexpected sample")
        g[r["mode"]] = r
    if tuple(groups) != STEPS:
        raise ValueError("incomplete series")
    prev = {}
    old_prev = {}
    for step, g in groups.items():
        row = g["shards"]
        prune.compare({"stock": g["sections"], "shards": row})
        expected = []
        old_expected = []
        for name, r in row["outputs"].items():
            old = g["sections"]["outputs"][name]
            if r["archive"] != g["stock"]["outputs"][name]["archive"] or any(
                r[k] != old[k] for k in ("refs", "pc.tables", "pc.plan", "pc.sites")
            ):
                raise ValueError((step, name, "input or PC mismatch"))
            if not prev:
                continue
            if any(old[k] != old_prev[name][k] for k in ("debug.refs", "debug.bases")):
                old_expected.append(f"{name}.debug.reloc")
            elif old["debug.reloc"] != old_prev[name]["debug.reloc"]:
                raise ValueError((step, name, "unstable control"))
            for dest in TARGETS:
                out = f"debug.reloc.{dest}"
                if any(
                    r[k] != prev[name][k]
                    for k in (f"debug.refs.{dest}", f"debug.bases.{dest}")
                ):
                    expected.append(f"{name}.{out}")
                elif r[out] != prev[name][out]:
                    raise ValueError((step, name, dest, "unstable output"))
        if prev and sorted(old_expected) != sorted(
            g["sections"]["ran"]["GoDwarfRelocate"]
        ):
            raise ValueError((step, "unexpected control actions", old_expected))
        if prev and sorted(expected) != sorted(row["ran"]["GoDwarfRelocate"]):
            raise ValueError((step, "unexpected DWARF actions", expected))
        if step.startswith(("limit", "iterations", "hot")) and any(
            row["counts"].get(k, 0)
            for k in ("GoPrelink", "GoHostLink", *elf_sections.NEW)
        ):
            raise ValueError(step)
        if step.startswith(("grow", "calls")):
            edited = (
                list(row["outputs"]) if step.startswith("calls") else ["sampler_test"]
            )
            total = sum(row["outputs"][name]["refs"] for name in edited)
            rebuilt = 0
            for path in expected:
                name, dest = path.split(".debug.reloc.")
                if name not in edited:
                    raise ValueError((step, name, "unexpected rebuild"))
                rebuilt += row["outputs"][name][dest]
            print(step, "reused", total - rebuilt, "of", total, "references")
        prev = row["outputs"]
        old_prev = g["sections"]["outputs"]
    for case in ("hot", "limit", "iterations", "grow", "calls"):
        steps = [g for step, g in groups.items() if step.startswith(case)]
        for m in MODES:
            runs = [g[m] for g in steps]
            print(
                case,
                m,
                median(r["wall"] for r in runs),
                round(
                    median(
                        sum(v for k, v in r["cpu"].items() if k != "GoGraphLinkerBuild")
                        for r in runs
                    ),
                    3,
                ),
                sum(r["counts"].get("GoDwarfRelocate", 0) for r in runs),
            )


if __name__ == "__main__":
    if sys.argv[1:] == ["--cold"]:
        elf_sections.cold("shards", info)
    elif len(sys.argv) == 3 and sys.argv[1] == "--cold" and sys.argv[2] in MODES[:2]:
        elf_sections.cold(sys.argv[2], cold_control, f"cold-{sys.argv[2]}.json")
    elif sys.argv[1:] == ["--analyze"]:
        analyze()
    elif sys.argv[1:] == ["--edited-tests"]:
        edited_tests()
    elif not sys.argv[1:]:
        measure()
        analyze()
    else:
        raise SystemExit(
            "use --cold [stock|sections], no flags, --analyze or --edited-tests"
        )
