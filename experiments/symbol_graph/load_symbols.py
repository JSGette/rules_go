"""Measure Go's LoadSyms using six Agent tests. See LOAD.md."""

import json
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from dwarf import change, digest
from dwarf_blocks import grow, save

REPLAY = "--replay" in sys.argv
MODES = ("stock", "load", "replay") if REPLAY else ("stock", "control", "load")
INDEX = "GoStdlibLoadReplay" if REPLAY else "GoStdlibLoadIndex"
ARTIFACT = "stdlib.replayidx" if REPLAY else "stdlib.loadidx"
SAMPLES = ROOT / "load.jsonl"
ACTIONS = (
    "GoLink",
    "GoLinkPlan",
    "GoStdlibLoadIndex",
    "GoStdlibLoadReplay",
    "GoGraphLinkerBuild",
)


def index_info(data):
    replay = data[:7] == b"RGRP01\n"
    valid_magic = replay or data[:7] == b"RGLD01\n"
    if not valid_magic or digest(data[:-32]) != data[-32:].hex():
        raise ValueError("invalid index")
    keys, slots = struct.unpack_from("<II", data, 7)
    cursor = 15 + 17 * keys + 4 * slots
    extra = {}
    if replay:
        events = struct.unpack_from("<I", data, cursor)[0]
        cursor += 4 + 13 * events
        extra["events"] = events
    archives = set()
    count = objects = 0
    while cursor < len(data) - 32:
        size = struct.unpack_from("<I", data, cursor)[0]
        archives.add(data[cursor + 4 : cursor + 4 + size])
        width = struct.unpack_from("<I", data, cursor + 12 + size)[0]
        cursor += 16 + size + 4 * width + (32 if replay else 0)
        count += width
        objects += 1
    if cursor != len(data) - 32:
        raise ValueError("invalid index length")
    return {
        "size": len(data),
        "digest": digest(data),
        "archives": len(archives),
        "objects": objects,
        "definitions": count,
        "keys": keys,
        "buckets": slots,
        **extra,
    }


def timings(log):
    result = {}
    pattern = r"rulesgo_load (\w+_test)\.load\.json (\d+) (\d+)(?: (\d+) (\d+))?"
    for name, t, setup, cpu, setup_cpu in re.findall(pattern, log.read_text()):
        result[name] = {"ns": int(t), "setup_ns": int(setup)}
        if cpu:
            result[name].update(cpu_ns=int(cpu), setup_cpu_ns=int(setup_cpu))
        if REPLAY and (not cpu or int(cpu) <= 0 or not 0 <= int(setup_cpu) <= int(cpu)):
            raise ValueError(f"invalid CPU time for {name}")
    return result


def metrics(bep):
    summary = next(
        e["buildMetrics"]["actionSummary"]
        for e in map(json.loads, bep.read_text().splitlines())
        if "buildMetrics" in e
    )
    counts = {}
    cpu = {}
    for a in summary["actionData"]:
        k = a["mnemonic"]
        if k in ACTIONS:
            counts[k] = int(a.get("actionsExecuted", 0))
            cpu[k] = round(
                sum(
                    float(a.get(f, "0s").removesuffix("s"))
                    for f in ("userTime", "systemTime")
                ),
                4,
            )
    return counts, cpu


def collect(mode, step, wall, bep, log):
    counts, cpu = metrics(bep)
    phase = timings(log)
    outputs = {}
    linked = []
    for line in bep.read_text().splitlines():
        e = json.loads(line)
        if e.get("action", {}).get("type") == "GoLink":
            linked.append(Path(e["id"]["actionCompleted"]["primaryOutput"]).name)
        for f in e.get("namedSetOfFiles", {}).get("files", []):
            if "_test_/" not in f["name"] or not f["name"].endswith("_test"):
                continue
            exe = DD.joinpath(*f["pathPrefix"], f["name"])
            data = exe.read_bytes()
            obj = {"sha": digest(data), "size": len(data)}
            if f.get("digest") and obj["sha"] != f["digest"]:
                raise ValueError(exe)
            if mode != "stock":
                obj["symbols"] = json.loads(Path(str(exe) + ".load.json").read_text())
            outputs[exe.name] = obj
    if len(outputs) != 6 or len(linked) != counts.get("GoLink", 0):
        raise ValueError(f"missing targets or actions {mode} {step}")
    if mode != "stock" and sorted(phase) != sorted(linked):
        raise ValueError(
            f"missing LoadSyms measurements {mode} {step} {phase} {linked}"
        )
    row = {
        "mode": mode,
        "step": step,
        "wall": wall,
        "counts": counts,
        "cpu": cpu,
        "outputs": outputs,
        "timings": phase,
        "links": sorted(linked),
    }
    if mode in ("load", "replay"):
        row["index"] = index_info(
            find_index(
                "stdlib.replayidx" if mode == "replay" else "stdlib.loadidx"
            ).read_bytes()
        )
    return row


def find_index(name=ARTIFACT):
    paths = list((DD / "bazel-out").glob("*/bin/external/*/stdlib_/" + name))
    if len(paths) != 1:
        raise ValueError(f"expected a single stdlib index, got {paths}")
    return paths[0]


def run(mode, step):
    dest = ROOT / mode
    dest.mkdir(exist_ok=True)
    bep = dest / (step + ".bep")
    log = dest / (step + ".log")
    with log.open("w") as stream:
        start = time.monotonic()
        subprocess.run(
            [
                str(RUNNER),
                mode,
                "--build_event_publish_all_actions",
                "--build_event_json_file=" + str(bep),
            ],
            check=True,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
        elapsed = round(time.monotonic() - start, 4)
    row = collect(mode, step, elapsed, bep, log)
    with SAMPLES.open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    print(
        mode,
        step,
        elapsed,
        len(row["links"]),
        round(sum(v["ns"] for v in row["timings"].values()) / 1e6, 2),
        flush=True,
    )


def series():
    def group(step, i):
        for mode in MODES[i:] + MODES[:i]:
            run(mode, step)

    group("start", 0)
    for case in ("hot", "unused", "single", "all", "body"):
        if case in ("single", "all", "body"):
            restore()
            group("reset-" + case, 0)
        for i in range(1, 4):
            step = case + str(i)
            if case == "body":
                if i == 1:
                    change("body")
                else:
                    grow(i)
            else:
                change(step)
            group(step, i % 3)


def analyze():
    rows = {}
    times = []
    phases = []
    indices = {m: set() for m in MODES if m in ("load", "replay")}
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        mode, step = r["mode"], r["step"]
        if (mode, step) in rows:
            raise ValueError("duplicate sample")
        rows[mode, step] = r
        if mode in indices:
            if ("events" in r["index"]) != (mode == "replay"):
                raise ValueError("unexpected index format")
            indices[mode].add(r["index"]["digest"])
        if step != "start" and any(
            r["counts"].get(k, 0)
            for k in ("GoStdlibLoadIndex", "GoStdlibLoadReplay", "GoGraphLinkerBuild")
        ):
            raise ValueError("unexpected rebuild")
        times.append(
            {
                "mode": mode,
                "step": step,
                "wall": r["wall"],
                "cpu": r["cpu"].get("GoLink", 0),
                "links": len(r["links"]),
                "indexes": sum(
                    r["counts"].get(k, 0)
                    for k in ("GoStdlibLoadIndex", "GoStdlibLoadReplay")
                ),
                "load_ms": round(sum(v["ns"] for v in r["timings"].values()) / 1e6, 3)
                if mode != "stock"
                else None,
                "setup_ms": round(
                    sum(v["setup_ns"] for v in r["timings"].values()) / 1e6, 3
                )
                if mode != "stock"
                else None,
            }
        )
    steps = [s for m, s in rows if m == "stock"]
    if (
        len(steps) != 19
        or len(rows) != 57
        or any(len(values) != 1 for values in indices.values())
    ):
        raise ValueError("incomplete series or changing index")
    baseline = []
    for step in steps:
        a, b, c = (rows[m, step] for m in MODES)
        if b["links"] != c["links"] and step != "start":
            raise ValueError(f"link set differs {step}")
        for name, obj in a["outputs"].items():
            control = b["outputs"][name]
            actual = c["outputs"][name]
            if obj["sha"] != control["sha"] or obj["sha"] != actual["sha"]:
                raise ValueError(f"binary mismatch {name} {step}")
            x, y = control["symbols"], actual["symbols"]
            if any(x[k] != y[k] for k in ("definitions", "hashed", "unique_hashed")):
                raise ValueError(f"resolution mismatch {name} {step}")
            if (
                not 0
                < y["direct"]
                <= y["direct"] + y["external_matches"]
                <= y["hashed"]
            ):
                raise ValueError("invalid lookup counts")
            if REPLAY and (
                any(x[k] != y[k] for k in x)
                or y["events_applied"] + y["events_reused"] != y["direct"]
            ):
                raise ValueError(f"replay mismatch {name} {step}")
            if step == "start":
                baseline.append({"target": name, **y})
            if name in c["timings"] and name in b["timings"]:
                phase = {"target": name, "step": step}
                labels = ("index", "replay") if REPLAY else ("control", "load")
                for prefix, row in zip(labels, (b, c), strict=True):
                    timing = row["timings"][name]
                    phase[prefix + "_ms"] = round(timing["ns"] / 1e6, 3)
                    if REPLAY:
                        for metric in ("cpu", "setup_cpu", "setup"):
                            phase[f"{prefix}_{metric}_ms"] = round(
                                timing[metric + "_ns"] / 1e6, 3
                            )
                if not REPLAY:
                    phase["setup_ms"] = round(c["timings"][name]["setup_ns"] / 1e6, 3)
                phases.append({**phase, **y})
    save("times.csv", times)
    save("phases.csv", phases)
    save("symbols.csv", baseline)
    print("verified", len(rows), "builds and", len(phases), "matched links")


if __name__ == "__main__":
    if "--analyze" not in sys.argv:
        subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
        if SAMPLES.exists():
            raise ValueError("use a fresh directory")
        try:
            series()
        finally:
            restore()
    analyze()
