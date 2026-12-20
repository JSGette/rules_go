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

MODES = ("stock", "control", "load")
SAMPLES = ROOT / "load.jsonl"
ACTIONS = ("GoLink", "GoLinkPlan", "GoStdlibLoadIndex", "GoGraphLinkerBuild")


def index_info(data):
    if data[:7] != b"RGLD01\n" or digest(data[:-32]) != data[-32:].hex():
        raise ValueError("invalid index")
    keys, slots = struct.unpack_from("<II", data, 7)
    cursor = 15 + 17 * keys + 4 * slots
    archives = set()
    count = objects = 0
    while cursor < len(data) - 32:
        size = struct.unpack_from("<I", data, cursor)[0]
        archives.add(data[cursor + 4 : cursor + 4 + size])
        width = struct.unpack_from("<I", data, cursor + 12 + size)[0]
        cursor += 16 + size + 4 * width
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
    }


def timings(log):
    return {
        name: {"ns": int(t), "setup_ns": int(setup)}
        for name, t, setup in re.findall(
            r"rulesgo_load (\w+_test)\.load\.json (\d+) (\d+)", log.read_text()
        )
    }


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
    if mode == "load":
        row["index"] = index_info(find_index().read_bytes())
    return row


def find_index():
    paths = list((DD / "bazel-out").glob("*/bin/external/*/stdlib_/stdlib.loadidx"))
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
    indices = set()
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        mode, step = r["mode"], r["step"]
        if (mode, step) in rows:
            raise ValueError("duplicate sample")
        rows[mode, step] = r
        if mode == "load":
            indices.add(r["index"]["digest"])
        if step != "start" and any(
            r["counts"].get(k, 0) for k in ("GoStdlibLoadIndex", "GoGraphLinkerBuild")
        ):
            raise ValueError("unexpected rebuild")
        times.append(
            {
                "mode": mode,
                "step": step,
                "wall": r["wall"],
                "cpu": r["cpu"].get("GoLink", 0),
                "links": len(r["links"]),
                "indexes": r["counts"].get("GoStdlibLoadIndex", 0),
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
    if len(steps) != 19 or len(rows) != 57 or len(indices) != 1:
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
            if step == "start":
                baseline.append({"target": name, **y})
            if name in c["timings"] and name in b["timings"]:
                phases.append(
                    {
                        "target": name,
                        "step": step,
                        "control_ms": round(b["timings"][name]["ns"] / 1e6, 3),
                        "load_ms": round(c["timings"][name]["ns"] / 1e6, 3),
                        "setup_ms": round(c["timings"][name]["setup_ns"] / 1e6, 3),
                        **y,
                    }
                )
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
