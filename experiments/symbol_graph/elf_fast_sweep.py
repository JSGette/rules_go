"""Replay 20 partition policies in a standalone Bazel action graph."""

import hashlib
import json
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path

import numpy as np

ROOT = Path(os.environ["RESULTS"]).resolve()
WORK = ROOT / "sweep"
TAGS = ("info", "abbrev", "line", "rnglists", "loclists", "addr")
SCALES = {"info": 8, "rnglists": 1, "loclists": 3}
STEPS = ("start", "grow1", "grow2", "grow3", "reset", "calls1", "calls2", "calls3")
RULE = """
def _impl(ctx):
    results = []
    for plan in ctx.files.plans:
        base = ctx.files.bases[ctx.files.plans.index(plan)]
        if plan.basename[:-5] != base.basename[:-5]:
            fail("mismatched base")
        out = ctx.actions.declare_file(plan.basename[:-5] + ".patch")
        ctx.actions.run(
            executable = ctx.file.builder,
            inputs = [plan, base],
            outputs = [out],
            arguments = ["dwarfrelocate", plan.path, base.path, out.path],
            mnemonic = "GoDwarfRelocate",
        )
        results.append(out)
    return [DefaultInfo(files = depset(results))]

replay = rule(
    implementation = _impl,
    attrs = {
        "plans": attr.label_list(allow_files = True),
        "bases": attr.label_list(allow_files = True),
        "builder": attr.label(allow_single_file = True),
    },
)
"""
BUILD = """load(":replay.bzl", "replay")
replay(name = "measure", plans = glob(["*.plan"]), bases = glob(["*.base"]), builder = "builder")
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load():
    steps = {}
    for row in map(json.loads, (ROOT / "capture.jsonl").read_text().splitlines()):
        step = row["step"]
        if step.startswith("reset"):
            continue
        steps[step] = {}
        for path in (ROOT / "inputs" / step).glob("*.debug.refs.*"):
            name, tag = path.name.split(".debug.refs.")
            plan = path.read_bytes()
            base = path.with_name(f"{name}.debug.bases.{tag}").read_bytes()
            original = row["outputs"][name]
            if (
                digest(plan) != original["debug.refs." + tag]
                or digest(base) != original["debug.bases." + tag]
            ):
                raise ValueError(path)
            records = np.frombuffer(plan[5:], "<u4").reshape(-1, 2)
            steps[step][name, tag] = (records, base[5:])
        if len(steps[step]) != (6 if step.startswith("grow") else 36):
            raise ValueError(step)
    steps["reset"] = {k: v for k, v in steps["start"].items() if k[0] == "sampler_test"}
    return steps


def partitions(tag, records, policy, limit):
    if tag not in SCALES:
        yield TAGS.index(tag) + 1, records[:, 1]
        return
    site = records[:, 0] < limit
    target = records[:, 1] < limit * SCALES[tag] // 8
    mask = {
        "site": site,
        "target": target,
        "both": site & target,
        "either": site | target,
    }[policy]
    yield TAGS.index(tag) + 1, records[~mask, 1]
    yield 7 + list(SCALES).index(tag), records[mask, 1]


def trial(steps, policy, k):
    prev = {}
    rows = []
    for step in STEPS:
        expected = {}
        changed = []
        reused = total = 0
        for (name, tag), (records, base) in steps[step].items():
            for i, add in partitions(tag, records, policy, k * 1024):
                ident = f"{name}.{i}"
                stamp = bytes([i])
                plan = b"RDS3" + stamp + add.tobytes()
                b = b"RDB3" + stamp + base
                key = digest(plan + b)
                if prev.get(ident) != key:
                    (WORK / (ident + ".plan")).write_bytes(plan)
                    (WORK / (ident + ".base")).write_bytes(b)
                    prev[ident] = key
                    changed.append(ident + ".patch")
                else:
                    reused += len(add)
                total += len(add)
                expected[ident] = (
                    b"RDP3" + stamp + (add + struct.unpack("<I", base)[0]).tobytes()
                )
        bep = WORK / "events.json"
        with (WORK / "build.log").open("w") as log:
            start = time.monotonic()
            subprocess.run(
                [
                    "bazelisk",
                    "--ignore_all_rc_files",
                    *(
                        [
                            "--host_jvm_args=-Djavax.net.ssl.trustStore="
                            + os.environ["BAZEL_TRUST_STORE"]
                        ]
                        if "BAZEL_TRUST_STORE" in os.environ
                        else []
                    ),
                    "--output_base=" + str(ROOT / "sweep-ob"),
                    "--host_jvm_args=-XX:ActiveProcessorCount=4",
                    "--host_jvm_args=-Xmx768m",
                    "build",
                    "--jobs=4",
                    "--strategy=GoDwarfRelocate=linux-sandbox",
                    "--build_event_json_file=" + str(bep),
                    "--build_event_publish_all_actions",
                    "//:measure",
                ],
                cwd=WORK,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
            )
            wall = time.monotonic() - start
        ran = []
        cpu = 0
        for line in bep.read_text().splitlines():
            obj = json.loads(line)
            if obj.get("action", {}).get("type") == "GoDwarfRelocate":
                ran.append(Path(obj["id"]["actionCompleted"]["primaryOutput"]).name)
            for data in (
                obj.get("buildMetrics", {})
                .get("actionSummary", {})
                .get("actionData", [])
            ):
                if data["mnemonic"] == "GoDwarfRelocate":
                    cpu = sum(
                        float(data.get(k, "0s")[:-1])
                        for k in ("userTime", "systemTime")
                    )
        if step not in ("start", "reset") and sorted(ran) != sorted(changed):
            raise ValueError((policy, k, step, ran, changed))
        for name, value in expected.items():
            if (WORK / "bazel-bin" / (name + ".patch")).read_bytes() != value:
                raise ValueError(name)
        rows.append(
            {
                "step": step,
                "wall": round(wall, 4),
                "cpu": round(cpu, 4),
                "reused": reused,
                "total": total,
                "ran": sorted(ran),
            }
        )
    return {"policy": policy, "kib": k, "rows": rows}


def main():
    steps = load()
    WORK.mkdir(exist_ok=True)
    (WORK / "MODULE.bazel").write_text('module(name = "dwarf_replay")\n')
    (WORK / ".bazelversion").write_text("9.3.2\n")
    (WORK / "BUILD.bazel").write_text(BUILD)
    (WORK / "replay.bzl").write_text(RULE)
    shutil.copyfile(os.environ["BUILDER"], WORK / "builder")
    (WORK / "builder").chmod(0o755)
    results = ROOT / "sweep.jsonl"
    if results.exists():
        raise ValueError("use a new sweep result file")
    for policy in ("site", "target", "both", "either"):
        for kib in (512, 1024, 1280, 1536, 1792):
            row = trial(steps, policy, kib)
            with results.open("a") as f:
                print(json.dumps(row), file=f)
            print(
                policy,
                kib,
                sum(
                    r["reused"]
                    for r in row["rows"]
                    if r["step"] not in ("start", "reset")
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
