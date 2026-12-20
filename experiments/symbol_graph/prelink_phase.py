"""Benchmark dependency loading inside the Agent ELF prototype."""

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

import elf_fast
import prune
from datadog import DD, ROOT, RUNNER, restore
from dwarf_blocks import grow
from elf_slots import change

INDEXES = ("GoStdlibLoadIndex", "GoStdlibLoadReplay", "GoPrelinkIndex")
ACTIONS = elf_fast.ACTIONS + INDEXES
SWEEP = ROOT / "trials.jsonl"
SERIES = ROOT / "paired.jsonl"
MODES = ("stock", "fast", "phase")
STRATEGIES = ("sdk", "std-classes", "std-replay", "deps-classes", "deps-replay")


def configs():
    for i, settings in enumerate(("4:100", "1:400", "1:100", "4:400")):
        for strategy in STRATEGIES[i:] + STRATEGIES[:i]:
            yield strategy + ":" + settings


def inspect(exe, mode, setting):
    row = elf_fast.info(exe, "fast" if mode == "phase" else mode)
    if mode == "phase":
        row["load"] = json.loads(Path(f"{exe}.preload.json").read_bytes())
        if setting.startswith("deps-"):
            kind = setting.split(":")[0][5:]
            row["load"]["index_bytes"] = Path(f"{exe}.preload.{kind}").stat().st_size
    return row


def diagnostics(log):
    result = {}
    for line in log.read_text().splitlines():
        m = re.search(
            r"rulesgo_(load|phase|memory) (\w+_test)\.preload\.json (.*)", line
        )
        if not m:
            continue
        kind, name, values = m.groups()
        obj = result.setdefault(name, {})
        fields = values.split()
        if kind == "phase":
            obj[fields[0]] = list(map(int, fields[1:]))
        else:
            obj[kind] = list(map(int, fields))
    return result


def collect(mode, step, wall, stem, setting):
    row = prune.collect(
        mode,
        step,
        wall,
        stem.with_suffix(".bep"),
        DD,
        lambda exe, mode: inspect(exe, mode, setting),
        ACTIONS,
    )
    row["profile"] = diagnostics(stem.with_suffix(".log"))
    if mode == "phase" and len(row["profile"]) != row["counts"].get("GoPrelink", 0):
        raise ValueError((step, "missing profiling diagnostics", list(row["profile"])))
    return row


def run(mode, step, setting=None):
    stem = ROOT / mode / step
    stem.parent.mkdir(exist_ok=True)
    args = [
        RUNNER,
        mode,
        "--build_event_json_file=" + str(stem.with_suffix(".bep")),
    ]
    if step != "cold_check":
        args.append("--build_event_publish_all_actions")
    if setting:
        args.append("--define=GO_PRELINK=" + setting)
    with stem.with_suffix(".log").open("w") as log:
        begin = time.monotonic()
        subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True)
        elapsed = round(time.monotonic() - begin, 4)
    row = collect(mode, step, elapsed, stem, setting)
    row["setting"] = setting
    print(step, mode, setting, elapsed, row["cpu"].get("GoPrelink", 0), flush=True)
    return row


def record(row, file):
    with file.open("a") as f:
        print(json.dumps(row, sort_keys=True), file=f)


def compare(old, new):
    prune.compare({"stock": old, "phase": new})
    for name, r in new["outputs"].items():
        if {k: v for k, v in r.items() if k != "load"} != old["outputs"][name]:
            raise ValueError(("mismatched intermediates", name, new["step"]))


def suite():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SWEEP.exists():
        raise ValueError("use an empty results directory")
    baseline = run("fast", "control")
    compare(baseline, run("phase", "initial", "deps-replay:1:400"))
    (ROOT / "control.json").write_text(json.dumps(baseline, sort_keys=True))
    for i, setting in enumerate(configs(), 1):
        row = run("phase", f"trial{i:02}", setting)
        compare(baseline, row)
        if row["counts"].get("GoPrelink") != 6:
            raise ValueError("expected six prelinks")
        record(row, SWEEP)
    print("Selected", winner(), flush=True)


def trials():
    rows = list(map(json.loads, SWEEP.read_text().splitlines()))
    if [r["setting"] for r in rows] != list(configs()):
        raise ValueError("incomplete trial set")
    return rows


def winner():
    return min(
        (r for r in trials() if r["setting"].startswith("deps-")),
        key=lambda r: r["cpu"]["GoPrelink"],
    )["setting"]


def isolate():
    """Compare the same runtime settings with and without a dependency snapshot."""
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    selected = winner()
    control = "sdk:" + selected.split(":", 1)[1]
    path = ROOT / "isolate.jsonl"
    if path.exists():
        raise ValueError("use a new isolation results file")
    baseline = json.loads((ROOT / "control.json").read_text())
    compare(baseline, run("phase", "restore", selected))
    for i in range(1, 6):
        for kind, setting in [("sdk", control), ("index", selected)]:
            row = run("phase", f"{kind}{i}", setting)
            compare(baseline, row)
            if row["counts"].get("GoPrelink") != 6 or any(
                row["counts"].get(k, 0) for k in INDEXES
            ):
                raise ValueError("expected six prelinks and a warm index")
            record(row, path)


def cold_checks():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    selected = winner()
    rows = {}
    for mode in MODES:
        setting = selected if mode == "phase" else None
        flags = ["--define=GO_PRELINK=" + selected] if setting else []
        with (ROOT / mode / "clean.log").open("w") as log:
            for args in [["--nobuild", *flags], ["clean"]]:
                subprocess.run(
                    [RUNNER, mode, *args],
                    check=True,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
        rows[mode] = run(mode, "cold_check", setting)
    compare(rows["fast"], rows["phase"])
    for name, output in rows["stock"]["outputs"].items():
        if output["archive"] != rows["fast"]["outputs"][name]["archive"]:
            raise ValueError(("cold archive mismatch", name))
    (ROOT / "cold_checks.json").write_text(json.dumps(rows, sort_keys=True))


def measure():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SERIES.exists():
        raise ValueError("use a new paired results file")
    selected = winner()
    run("phase", "prepare", selected)
    try:
        for i, (label, step) in enumerate(elf_fast.sequence()):
            change(step)
            j = i % 3
            rows = {}
            for mode in MODES[j:] + MODES[:j]:
                row = run(mode, label, selected if mode == "phase" else None)
                record(row, SERIES)
                rows[mode] = row
            compare(rows["fast"], rows["phase"])
    finally:
        restore()


def edited_tests():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    try:
        change("calls3")
        grow(3)
        subprocess.run([RUNNER, "test", "--define=GO_PRELINK=" + winner()], check=True)
    finally:
        restore()


def audit(rows):
    # Confirm actual executions from individual events even when the
    # aggregate action summary omits a mnemonic.
    recorded = []
    for row in rows:
        mode, step = row["mode"], row["step"]
        actual = {}
        for line in (ROOT / mode / (step + ".bep")).read_text().splitlines():
            obj = json.loads(line)
            key = obj.get("action", {}).get("type")
            if key in ACTIONS:
                name = Path(obj["id"]["actionCompleted"]["primaryOutput"]).name
                actual.setdefault(key, []).append(name)
        for key in (*INDEXES, "GoPrelink"):
            if len(actual.get(key, [])) != row["counts"].get(key, 0):
                raise ValueError((mode, step, key, "action count mismatch"))
        if mode == "phase" and {
            p.split(".")[0] for p in actual.get("GoPrelink", [])
        } != set(row["profile"]):
            raise ValueError((step, "profile target mismatch"))
        recorded.append({"mode": mode, "step": step, "executed": actual})
    (ROOT / "executed.json").write_text(json.dumps(recorded, sort_keys=True))


def analyze():
    selected = winner()
    groups = {}
    for row in map(json.loads, SERIES.read_text().splitlines()):
        g = groups.setdefault(row["step"], {})
        if row["mode"] in g:
            raise ValueError("duplicate observation")
        g[row["mode"]] = row
    if list(groups) != [label for label, _ in elf_fast.sequence()]:
        raise ValueError("incomplete paired series")
    for step, g in groups.items():
        compare(g["fast"], g["phase"])
        r = g["phase"]
        if r["setting"] != selected or any(r["counts"].get(k, 0) for k in INDEXES):
            raise ValueError((step, "index miss"))
        for name, out in r["outputs"].items():
            if (
                out["archive"] != g["stock"]["outputs"][name]["archive"]
                or out["load"]["direct"] <= 0
            ):
                raise ValueError((step, name))
    passed = True
    for family in ("grow", "calls"):
        paired = [
            g
            for k, g in groups.items()
            if k == family + "3" or k.startswith(family + "_repeat")
        ]
        if len(paired) != 5:
            raise ValueError(f"{family}: expected five pairs")
        expected = 1 if family == "grow" else 6
        if any(len(g["phase"]["profile"]) != expected for g in paired):
            raise ValueError(f"{family}: unexpected prelink count")
        samples = [
            g["phase"]["outputs"][name]["load"]
            for g in paired
            for name in g["phase"]["profile"]
        ]
        direct = sum(s["direct"] for s in samples)
        hashed = sum(s["hashed"] for s in samples)
        times = [median(g[m]["wall"] for g in paired) for m in MODES]
        wins = sum(g["phase"]["wall"] < g["fast"]["wall"] for g in paired)
        passed &= direct > 0 and times[2] <= 0.95 * times[1] and wins >= 4
        print(family, times, wins, "wins", direct, "of", hashed, "definitions indexed")
    print("Early stopping criterion", passed)
    audit(trials() + [r for g in groups.values() for r in g.values()])
    return groups


if __name__ == "__main__":
    if sys.argv[1:] == ["--cold-checks"]:
        cold_checks()
    elif sys.argv[1:] == ["--isolate"]:
        isolate()
    elif sys.argv[1:] == ["--sweep"]:
        suite()
    elif sys.argv[1:] == ["--analyze"]:
        analyze()
    elif sys.argv[1:] == ["--edited-tests"]:
        edited_tests()
    elif not sys.argv[1:]:
        measure()
        analyze()
    else:
        raise SystemExit(
            "use --cold-checks, --isolate, --sweep, no flags, --analyze or --edited-tests"
        )
