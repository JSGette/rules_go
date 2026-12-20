"""Measure edited-archive text slots and two rel32 plans on six Agent tests."""

import json
import struct
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from statistics import median

import prune
from datadog import DD, ROOT, RUNNER, edit, restore, tests
from dwarf import digest
from dwarf_blocks import grow
from template import iterations
from template_constants import limit
from template_elf import ACTIONS

MODES = ("stock", "elf", "local")
STEPS = (
    "start",
    "hot1",
    "hot2",
    "hot3",
    "limit",
    "reset",
    "iterations",
    "base",
    "grow1",
    "grow2",
    "grow3",
    "reset2",
    "calls1",
    "calls2",
    "calls3",
)
SAMPLES = ROOT / "slots.jsonl"
previous = {}


def addresses(exe):
    # Ignore duplicate names (wrappers, versions and local aliases).
    data = subprocess.check_output(["nm", "-n", str(exe)])
    pairs = []
    for line in data.splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[1] in (b"t", b"T"):
            pairs.append((fields[2], int(fields[0], 16)))
    counts = Counter(k for k, _ in pairs)
    return {k: v for k, v in pairs if counts[k] == 1}


def info(exe, mode):
    row = prune.info(exe, mode)
    row["size"] = exe.stat().st_size
    if mode in ("stock", "pad"):
        return row
    key = mode, exe.name
    last, old = previous.get(key, (None, {}))
    current = old if row["binary"] == last else addresses(exe)
    common = current.keys() & old.keys()
    row.update(common=len(common), stable=sum(current[k] == old[k] for k in common))
    previous[key] = row["binary"], current
    row["host"] = digest(Path(f"{exe}.host.elf").read_bytes())
    if mode == "local":
        row["plans"] = []
        # Recompute every displacement and check the actual final ELF bytes.
        layout = json.loads(Path(f"{exe}.host.layout").read_bytes())
        headers = subprocess.check_output(["readelf", "-SW", str(exe)]).splitlines()
        (section,) = [l.split(b"]", 1)[1].split() for l in headers if b" .text " in l]
        offset, size = int(section[3], 16), int(section[4], 16)
        text = exe.read_bytes()[offset : offset + size]
        start = layout["Text"]["Start"]
        if not layout["Relocated"] or len(text) < start + layout["Text"]["Size"]:
            raise ValueError("invalid host placement")
        for i in range(2):
            path = Path(f"{exe}.reloc{i}")
            plan = path.read_bytes()
            patch = Path(f"{path}.patch").read_bytes()
            if plan[:8] != struct.pack("<4sI", b"RGR1", i) or patch[:8] != struct.pack(
                "<4sI", b"RGP1", i
            ):
                raise ValueError(path)
            last = 0
            for (off, target, add), (at, value) in zip(
                struct.iter_unpack("<IIq", plan[8:]),
                struct.iter_unpack("<Ii", patch[8:]),
                strict=True,
            ):
                if (
                    off < last
                    or off != at
                    or target + add - off - 4 != value
                    or struct.unpack_from("<i", text, start + off)[0] != value
                ):
                    raise ValueError((path, off))
                last = off + 4
            row["plans"].append(
                {
                    "plan": digest(plan),
                    "patch": digest(patch),
                    "writes": (len(plan) - 8) // 16,
                }
            )
    return row


def run(mode, step):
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
    row = prune.collect(mode, step, elapsed, bep, DD, info, ACTIONS + ("GoRelocate",))
    ran = []
    for line in bep.read_text().splitlines():
        e = json.loads(line)
        if e.get("action", {}).get("type") == "GoRelocate":
            ran.append(Path(e["id"]["actionCompleted"]["primaryOutput"]).name)
    if len(ran) != row["counts"].get("GoRelocate", 0):
        raise ValueError("missing relocation events")
    row["ran"] = ran
    print(mode, step, elapsed, ran, flush=True)
    with SAMPLES.open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    return row


def change(step):
    restore()
    if step.startswith("grow"):
        grow(int(step[-1]))
    elif step.startswith("calls"):
        for path, test in tests.items():
            head = "func " + test + "(t *testing.T) {"
            edit(
                path,
                head,
                head
                + "".join(
                    f'\n\tt.Log("incremental test edit {i}")'
                    for i in range(1, int(step[-1]) + 1)
                ),
            )
    elif step == "limit":
        limit(5001)
    elif step == "iterations":
        iterations(1)


def edited_tests():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    try:
        change("calls3")
        grow(3)
        subprocess.run([RUNNER, "test"], check=True)
    finally:
        restore()


def cold():
    dest = ROOT / "local"
    dest.mkdir(exist_ok=True)
    bep = dest / "cold.bep"
    subprocess.run([RUNNER, "local", "clean"], check=True)
    start = time.monotonic()
    subprocess.run([RUNNER, "local", "--build_event_json_file=" + str(bep)], check=True)
    elapsed = round(time.monotonic() - start, 4)
    row = prune.collect(
        "local", "cold", elapsed, bep, DD, info, ACTIONS + ("GoRelocate",)
    )
    (ROOT / "cold.json").write_text(json.dumps(row))


def measure():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SAMPLES.exists():
        raise ValueError("use a fresh directory")
    try:
        for i, step in enumerate(STEPS):
            change(step)
            j = i % 3
            rows = {m: run(m, step) for m in MODES[j:] + MODES[:j]}
            prune.compare({m: rows[m] for m in ("stock", "elf")})
        # The same layout, with all rel32 operations left in cmd/link.
        # Run separately so changing the feature never affects timed builds.
        for step in STEPS:
            if not step.startswith(("hot", "reset", "base")):
                change(step)
                run("pad", step)
    finally:
        restore()


def analyze():
    groups = {}
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        g = groups.setdefault(r["step"], {})
        if r["mode"] in g:
            raise ValueError("duplicate step")
        g[r["mode"]] = r
    if tuple(groups) != STEPS:
        raise ValueError("incomplete series")
    last = {}
    for step, g in groups.items():
        prune.compare({"stock": g["stock"], "elf": g["elf"]})
        local = g["local"]
        pad = g["pad"] if "pad" in g else groups["start"]["pad"]
        prune.compare({"stock": pad, "local": local})
        for name, output in local["outputs"].items():
            if output["archive"] != g["stock"]["outputs"][name]["archive"]:
                raise ValueError((step, name, "archive"))
            for i, plan in enumerate(output["plans"]):
                if not last:
                    continue
                prev = last[name]["plans"][i]
                hit = f"{name}.reloc{i}.patch" not in local["ran"]
                if hit != (prev["plan"] == plan["plan"]) or (
                    hit and prev["patch"] != plan["patch"]
                ):
                    raise ValueError((step, name, i, "hit mismatch"))
        if step.startswith(("limit", "iterations", "hot")) and any(
            local["counts"].get(k, 0) for k in ("GoPrelink", "GoHostLink", "GoRelocate")
        ):
            raise ValueError((step, "unexpected relink"))
        last = local["outputs"]
    for case in ("hot", "limit", "iterations", "grow", "calls"):
        runs = [g for step, g in groups.items() if step.startswith(case)]
        print(case)
        for m in MODES:
            rows = [g[m] for g in runs]
            cpu = median(
                sum(v for k, v in r["cpu"].items() if k != "GoGraphLinkerBuild")
                for r in rows
            )
            print(m, median(r["wall"] for r in rows), round(cpu, 3))
        if case in ("grow", "calls"):
            names = (
                list(runs[0]["local"]["outputs"])
                if case == "calls"
                else ["sampler_test"]
            )
            for g in runs:
                row = g["local"]
                plans = {
                    f"{k}.reloc{i}.patch": p["writes"]
                    for k in names
                    for i, p in enumerate(row["outputs"][k]["plans"])
                }
                reused = sum(n for k, n in plans.items() if k not in row["ran"])
                print(row["step"], reused, sum(plans.values()), end=" ")
                for m in ("elf", "local"):

                    def total(key, outputs=g[m]["outputs"], names=names):
                        return sum(outputs[k][key] for k in names)

                    print(m, total("stable"), total("common"), end=" ")
                print()


if __name__ == "__main__":
    if sys.argv[1:] == ["--edited-tests"]:
        edited_tests()
    elif sys.argv[1:] == ["--cold"]:
        cold()
    elif sys.argv[1:] == ["--analyze"]:
        analyze()
    elif not sys.argv[1:]:
        measure()
        analyze()
    else:
        raise SystemExit("use --cold, no flags, --analyze or --edited-tests")
