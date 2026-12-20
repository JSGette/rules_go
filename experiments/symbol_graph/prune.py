"""Measure GoLink pruning on six Agent tests. See PRUNE.md."""

import json
import subprocess
import sys
import time
from pathlib import Path

from datadog import DD, ROOT, RUNNER, edit, original, restore, tests
from dwarf import digest
from dwarf_blocks import grow, save
from slots import change

MODES = ("stock", "plan", "prune")
ACTIONS = (
    "GoLinkPlan",
    "GoGraphLinkerBuild",
    "GoLinkShape",
    "GoLinkMap",
    "GoLinkReach",
    "GoLinkProject",
    "GoLink",
)
SAMPLES = ROOT / "prune.jsonl"
version = DD / "pkg/version/version.go"
message = DD / "pkg/logs/message/message.go"
for path in (version, message):
    original[path] = path.read_bytes()


def real(step):
    i = int(step[-1])
    if step.startswith("version"):
        anchor = 'version := fmt.Sprintf("%d.%d.%d", v.Major, v.Minor, v.Patch)\n\tif '
        edit(
            version,
            anchor + 'v.Pre != "" {',
            anchor + ("v.Meta !=", "v.Commit !=", "v.Pre ==")[i - 1] + ' "" {',
        )
    elif step.startswith("time"):
        edit(
            message,
            "return m.IngestionTimestamp / 1000000",
            "return m.IngestionTimestamp / " + str(1000000 + i),
        )
    else:
        raise ValueError(step)


def fixture(a=101, b=201, activate=False, subset=None):
    for f, test in tests.items():
        if subset and test != subset:
            continue
        head = "func " + test + "(t *testing.T) {"
        call = "rulesGoBeta" if activate else "rulesGoAlfa"
        replacement = head + "\n\tif " + call + '() == 0 { t.Fatal("probe") }'
        if original[f].count(head.encode()) != 1:
            raise ValueError(f)
        end = f"\n//go:noinline\nfunc rulesGoAlfa() int {{ return {a} }}\n\n//go:noinline\nfunc rulesGoBeta() int {{ return {b} }}\n"
        f.write_bytes(
            original[f].replace(head.encode(), replacement.encode()) + end.encode()
        )


def info(exe, mode, archive=None):
    if archive is None:
        archive = exe.parent.parent / (exe.name + ".internal.a")
    raw = archive.read_bytes()
    out = {
        "binary": digest(exe.read_bytes()),
        "archive": digest(raw),
        "bytes": len(raw),
    }
    if mode == "prune":

        def sibling(name):
            return exe.with_name(exe.name + name).read_bytes()

        shape = sibling(".shape.a")
        mask = sibling(".dead.json")
        proj = sibling(".project.a")
        doc = json.loads(mask)
        if digest(shape) != doc["Shape"]:
            raise ValueError("invalid shape")
        dead = doc["Dead"] or []
        expected = bytearray(raw)
        for event in dead:
            i, n = event["Start"], event["Size"]
            expected[i : i + n] = bytes(n)
        if expected != proj:
            raise ValueError("unexpected projection")
        out.update(
            shape=digest(shape),
            mask=digest(mask),
            projected=digest(proj),
            candidates=doc["Candidates"],
            dead=len(dead),
            dead_bytes=sum(e["Size"] for e in dead),
        )
    return out


def collect(mode, step, wall, bep, base=DD, inspect=info, actions=ACTIONS):
    outputs = {}
    for line in bep.read_text().splitlines():
        obj = json.loads(line)
        if "buildMetrics" in obj:
            summary = obj["buildMetrics"]["actionSummary"]
        for f in obj.get("namedSetOfFiles", {}).get("files", []):
            if "_test_/" not in f["name"] or not f["name"].endswith("_test"):
                continue
            exe = base.joinpath(*f["pathPrefix"], f["name"])
            outputs[exe.name] = inspect(exe, mode)
            if f.get("digest") and f["digest"] != outputs[exe.name]["binary"]:
                raise ValueError(exe)
    if len(outputs) != 6:
        raise ValueError("missing outputs")
    counts = {}
    cpu = {}
    for a in summary["actionData"]:
        k = a["mnemonic"]
        if k not in actions:
            continue
        counts[k] = int(a.get("actionsExecuted", 0))
        cpu[k] = round(
            sum(
                float(a.get(key, "0s").removesuffix("s"))
                for key in ("userTime", "systemTime")
            ),
            4,
        )
    return {
        "mode": mode,
        "step": step,
        "wall": wall,
        "outputs": outputs,
        "counts": counts,
        "cpu": cpu,
    }


def run(mode, step, samples=SAMPLES, *, inspect=info, actions=ACTIONS):
    dest = ROOT / mode
    dest.mkdir(exist_ok=True)
    bep = dest / (step + ".bep")
    with (dest / (step + ".log")).open("w") as log:
        begin = time.monotonic()
        subprocess.run(
            [str(RUNNER), mode, "--build_event_json_file=" + str(bep)],
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
        wall = round(time.monotonic() - begin, 4)
    row = collect(mode, step, wall, bep, inspect=inspect, actions=actions)
    print(mode, step, wall, row["counts"], flush=True)
    with samples.open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    return row


def compare(group):
    reference = group["stock"]["outputs"]
    for row in group.values():
        for k, r in row["outputs"].items():
            if any(r[field] != reference[k][field] for field in ("binary", "archive")):
                raise ValueError(f"mismatch {row['mode']} {row['step']} {k}")


def cold():
    import os

    group = {}
    for m in MODES:
        path = ROOT / m
        base = (
            Path(os.environ["BASES"])
            / (
                "ob-"
                + {"stock": "rp-stock", "plan": "rp-load", "prune": "rp-replay"}[m]
            )
            / "execroot/_main"
        )
        group[m] = collect(
            m, "cold", float((path / "cold.wall").read_text()), path / "cold.bep", base
        )
    compare(group)
    (ROOT / "cold.json").write_text(json.dumps(group, sort_keys=True, indent=2))


def series():
    def group(step, i):
        order = MODES[i % 3 :] + MODES[: i % 3]
        compare({mode: run(mode, step) for mode in order})

    group("start", 0)
    for i in range(1, 4):
        group("hot" + str(i), i)
    for i in range(1, 4):
        change("unused" + str(i))
        group("unused" + str(i), i)
    restore()
    group("reset", 0)
    for case in ("version", "time"):
        for i in range(1, 4):
            real(case + str(i))
            group(case + str(i), i)
        restore()
        group("reset-" + case, 0)
    for i in range(1, 4):
        grow(i)
        group("grow" + str(i), i)
    restore()
    fixture()
    group("seed", 0)
    for i in range(1, 4):
        fixture(b=201 + i)
        group("dead" + str(i), i)
    for i in range(1, 4):
        fixture(a=101 + i, b=204)
        group("live" + str(i), i)
    fixture(a=104, b=204, activate=True)
    group("switch", 1)
    fixture(a=104, b=205, activate=True)
    group("reactivated", 2)
    fixture(a=105, b=205, activate=True)
    group("retired", 0)


def analyze():
    series = {}
    times = []
    changes = []
    last = {}
    for row in map(json.loads, SAMPLES.read_text().splitlines()):
        step = row["step"]
        mode = row["mode"]
        group = series.setdefault(step, {})
        if mode in group:
            raise ValueError(f"duplicate {step} {mode}")
        group[mode] = row
        counts = row["counts"]
        times.append(
            {
                "mode": mode,
                "step": step,
                "wall": row["wall"],
                "link_cpu": row["cpu"].get("GoLink", 0),
                "pipeline_cpu": round(sum(row["cpu"].values()), 4),
                **{name: counts.get(name, 0) for name in ACTIONS},
            }
        )
        if mode != "prune":
            continue
        for k, r in row["outputs"].items():
            if k in last:
                delta = {
                    field: int(last[k][field] != r[field])
                    for field in ("archive", "shape", "mask", "projected", "binary")
                }
                changes.append({"step": step, "target": k, **delta})
                if step.startswith(("dead", "live")) or step in (
                    "reactivated",
                    "retired",
                ):
                    live = step.startswith("live") or step == "reactivated"
                    if delta != {
                        "archive": 1,
                        "shape": 0,
                        "mask": 0,
                        "projected": int(live),
                        "binary": int(live),
                    }:
                        raise ValueError(f"unexpected {step} {k} {delta}")
                if step == "switch" and not all(delta.values()):
                    raise ValueError(f"missing reachability transition {k} {delta}")
            last[k] = r
    if len(series) != 29:
        raise ValueError("incomplete series")
    for step, group in series.items():
        if set(group) != set(MODES):
            raise ValueError(step)
        compare(group)
        if step.startswith(("dead", "live")) or step in (
            "reactivated",
            "retired",
            "switch",
        ):
            for mode, row in group.items():
                skipped = mode == "prune" and (
                    step.startswith("dead") or step == "retired"
                )
                counts = row["counts"]
                if counts.get("GoLink", 0) != (0 if skipped else 6):
                    raise ValueError(f"wrong link count {step} {mode}")
                if mode == "prune" and (
                    counts.get("GoLinkReach", 0) != (6 if step == "switch" else 0)
                    or counts.get("GoLinkProject", 0) != 6
                ):
                    raise ValueError(f"wrong pruning actions {step}")
    save("times.csv", times)
    save("changes.csv", changes)
    print(
        "verified",
        len(times),
        "builds and",
        6 * len(series),
        "sets of matching binaries",
    )


if __name__ == "__main__":
    if "--cold" in sys.argv:
        cold()
    elif "--analyze" not in sys.argv:
        subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
        if SAMPLES.exists():
            raise ValueError("use fresh results")
        try:
            series()
        finally:
            restore()
    if "--cold" not in sys.argv:
        analyze()
