"""Measure standalone DWARF references and PC lookup tables on Agent."""

import json
import struct
import subprocess
import sys
import time
import zlib
from bisect import bisect_right
from pathlib import Path
from statistics import median

import prune
from datadog import DD, ROOT, RUNNER, restore
from dwarf import digest
from elf_slots import STEPS, change, edited_tests
from template_elf import ACTIONS

MODES = ("stock", "local", "sections")
NEW = ("GoDwarfRelocate", "GoPCTables")
TRACK = ACTIONS + ("GoRelocate",) + NEW
SAMPLES = ROOT / "sections.jsonl"
checked = set()


def section(exe, name):
    headers = subprocess.check_output(["readelf", "-SW", str(exe)]).splitlines()
    (line,) = [
        l.split(b"]", 1)[1].split() for l in headers if b" " + name.encode() + b" " in l
    ]
    with exe.open("rb") as f:
        f.seek(int(line[3], 16))
        return f.read(int(line[4], 16))


def info(exe, mode):
    row = prune.info(exe, mode)
    row["size"] = exe.stat().st_size
    if mode == "stock":
        return row
    obj = Path(f"{exe}.prelink/go.o")
    row["object_bytes"] = obj.stat().st_size
    row["rela_bytes"] = len(section(obj, ".rela.debug_info"))
    if mode != "sections":
        return row

    def read(suffix):
        b = Path(f"{exe}.{suffix}").read_bytes()
        row[suffix] = digest(b)
        return b

    plan, bases, patch = map(read, ("debug.refs", "debug.bases", "debug.reloc"))
    pc, sites, table = map(read, ("pc.plan", "pc.sites", "pc.tables"))
    row["refs"] = (len(plan) - 4) // 9
    row["funcs"] = (len(pc) - 8) // 8
    key = tuple(row.values())
    if key in checked:
        return row
    layout = json.loads(Path(f"{exe}.host.layout").read_bytes())
    raw = zlib.decompress(section(exe, ".debug_info")[24:])
    start = layout["Info"]["Start"]
    offsets = struct.unpack("<6I", bases[4:])
    for (at, add, tag), (site, value) in zip(
        struct.iter_unpack("<IIB", plan[4:]),
        struct.iter_unpack("<II", patch[4:]),
        strict=True,
    ):
        if (
            site != at
            or not 1 <= tag <= 6
            or add + offsets[tag - 1] != value
            or struct.unpack_from("<I", raw, at + start)[0] != value
        ):
            raise ValueError((exe, "DWARF", site))
    raw = section(exe, ".gopclntab")[layout["PC"]["Start"] :]
    a, n, b, m = struct.unpack("<4I", sites[4:])
    if raw[a : a + n] + raw[b : b + m] != table[8:]:
        raise ValueError("PC placement")
    entries = list(struct.iter_unpack("<II", raw[a : a + n - 4]))
    pcs = [p for p, _ in entries]
    (end,) = struct.unpack_from("<I", raw, a + n - 4)
    if len(pcs) != row["funcs"] or pcs != sorted(pcs) or end <= pcs[-1]:
        raise ValueError("PC index")
    for addr in range(0, end, 256):
        pos = b + (addr // 4096) * 20
        index = (
            struct.unpack_from("<I", raw, pos)[0] + raw[pos + 4 + (addr // 256) % 16]
        )
        if index != bisect_right(pcs, addr) - 1:
            raise ValueError((exe, "findfunc", addr))
    checked.add(key)
    return row


def run(mode, step, inspect=info, samples=SAMPLES, actions=TRACK):
    dest = ROOT / mode
    dest.mkdir(exist_ok=True)
    bep = dest / (step + ".bep")
    with (dest / (step + ".log")).open("w") as log:
        begin = time.monotonic()
        subprocess.run(
            [
                RUNNER,
                mode,
                "--build_event_publish_all_actions",
                "--build_event_json_file=" + str(bep),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
        elapsed = round(time.monotonic() - begin, 4)
    row = prune.collect(mode, step, elapsed, bep, DD, inspect, actions)
    ran = {k: [] for k in NEW}
    for line in bep.read_text().splitlines():
        e = json.loads(line)
        k = e.get("action", {}).get("type")
        if k in NEW:
            ran[k].append(Path(e["id"]["actionCompleted"]["primaryOutput"]).name)
    if any(len(ran[k]) != row["counts"].get(k, 0) for k in NEW):
        raise ValueError("missing action events")
    row["ran"] = ran
    print(mode, step, elapsed, ran if mode == "sections" else "", flush=True)
    with samples.open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    return row


def cold(mode="sections", inspect=info, output="cold.json", actions=TRACK):
    d = ROOT / mode
    row = prune.collect(
        mode,
        "cold",
        float((d / "cold.wall").read_text()),
        d / "cold.bep",
        DD,
        inspect,
        actions,
    )
    (ROOT / output).write_text(json.dumps(row, sort_keys=True))


def measure():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SAMPLES.exists():
        raise ValueError("use a new results directory")
    try:
        for i, step in enumerate(STEPS):
            change(step)
            j = i % 3
            rows = {m: run(m, step) for m in MODES[j:] + MODES[:j]}
            prune.compare({"stock": rows["local"], "sections": rows["sections"]})
    finally:
        restore()


def analyze():
    groups = {}
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        g = groups.setdefault(r["step"], {})
        if r["mode"] in g:
            raise ValueError("duplicate sample")
        g[r["mode"]] = r
    if tuple(groups) != STEPS:
        raise ValueError("incomplete series")
    prev = {}
    for step, g in groups.items():
        row = g["sections"]
        prune.compare({"stock": g["local"], "sections": row})
        for name, r in row["outputs"].items():
            if r["archive"] != g["stock"]["outputs"][name]["archive"]:
                raise ValueError((step, name, "archive"))
            if (
                g["local"]["outputs"][name]["rela_bytes"] - r["rela_bytes"]
                != 24 * r["refs"]
            ):
                raise ValueError((step, name, "RELA"))
            if not prev:
                continue
            for k, inputs, out in [
                (NEW[0], ("debug.refs", "debug.bases"), "debug.reloc"),
                (NEW[1], ("pc.plan",), "pc.tables"),
            ]:
                hit = f"{name}.{out}" not in row["ran"][k]
                if hit != all(r[x] == prev[name][x] for x in inputs) or (
                    hit and r[out] != prev[name][out]
                ):
                    raise ValueError((step, name, k))
        if step.startswith(("limit", "iterations", "hot")) and any(
            row["counts"].get(k, 0) for k in ("GoPrelink", "GoHostLink", *NEW)
        ):
            raise ValueError(step)
        prev = row["outputs"]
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
                [
                    sum(r["counts"].get(k, 0) for r in runs)
                    for k in (*NEW, "GoPrelink", "GoHostLink")
                ],
            )


if __name__ == "__main__":
    if sys.argv[1:] == ["--cold"]:
        cold()
    elif sys.argv[1:] == ["--analyze"]:
        analyze()
    elif sys.argv[1:] == ["--edited-tests"]:
        edited_tests()
    elif not sys.argv[1:]:
        measure()
        analyze()
    else:
        raise SystemExit("use --cold, no flags, --analyze or --edited-tests")
