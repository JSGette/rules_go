"""Measure compact reachability alongside full archives and stock rules_go."""

import json
import os
import subprocess
import sys
from pathlib import Path
from statistics import median

from datadog import DD, ROOT, restore
from dwarf import digest
from dwarf_blocks import grow, save
from prune import ACTIONS, SAMPLES, collect, compare, fixture, real, run
from prune_local import inspect

MODES = ("stock", "multi", "compact")
CASES = ("hot", "version", "time", "grow", "dead", "live")
DETAILS = ROOT / "details.jsonl"


def verify_archives(archives):
    a, b = archives["multi"], archives["compact"]
    if set(a) != set(b):
        raise ValueError("different consumers")
    for target, files in a.items():
        if set(files) != set(b[target]):
            raise ValueError("different sources for " + target)
        for src, row in files.items():
            other = b[target][src]
            if row.get("skipped") and row == other:
                continue
            if not other.get("shape_bytes") or any(
                row[k] != other[k]
                for k in (
                    "archive",
                    "projected",
                    "bytes",
                    "candidates",
                    "dead",
                    "dead_bytes",
                )
            ):
                raise ValueError(f"mismatched projection {target} {src}")


def cold():
    rows = {}
    for mode, suffix in (("stock", "stock"), ("compact", "load")):
        d = ROOT / mode
        base = Path(os.environ["BASES"]) / ("ob-rp-" + suffix) / "execroot/_main"
        rows[mode] = collect(
            mode, "cold", float((d / "cold.wall").read_text()), d / "cold.bep", base
        )
        if mode == "compact":
            (ROOT / "first.json").write_text(json.dumps(inspect(base), sort_keys=True))
    compare(rows)
    (ROOT / "cold.json").write_text(json.dumps(rows, sort_keys=True))


def mains():
    result = {}
    for path in DD.glob("bazel-out/*/bin/pkg/**/*_test~testmain.a"):
        if ".runfiles/" in str(path):
            continue
        shape = path.with_name(path.name + ".compact.a").read_bytes()
        raw = path.read_bytes()
        result[path.name.split("~")[0]] = {
            "bytes": len(raw),
            "shape_bytes": len(shape),
            "archive": digest(raw),
            "shape": digest(shape),
        }
    if len(result) != 6:
        raise ValueError("expected six test mains")
    return result


def series():
    def group(step, i):
        rows = {}
        details = {}
        main = {}
        for mode in MODES[i % 3 :] + MODES[: i % 3]:
            rows[mode] = run(mode, step)
            if mode == "compact":
                main = mains()
            if mode != "stock":
                details[mode] = inspect(DD)
        compare(rows)
        verify_archives(details)
        with DETAILS.open("a") as out:
            print(
                json.dumps(
                    {"step": step, "archives": details, "mains": main}, sort_keys=True
                ),
                file=out,
            )

    group("start", 0)
    for case in CASES:
        if case == "dead":
            fixture()
            group("seed", 0)
        for i in range(1, 4):
            step = case + str(i)
            if case in ("version", "time"):
                real(step)
            elif case == "grow":
                grow(i)
            elif case == "dead":
                fixture(b=201 + i)
            elif case == "live":
                fixture(a=101 + i, b=204)
            group(step, i)
        if case in ("version", "time", "grow"):
            restore()
            group("reset-" + case, 0)
    fixture(a=104, b=204, activate=True)
    group("switch", 0)


def analyze():
    groups = {}
    for row in map(json.loads, SAMPLES.read_text().splitlines()):
        group = groups.setdefault(row["step"], {})
        if row["mode"] in group:
            raise ValueError("duplicate result")
        group[row["mode"]] = row
    details = list(map(json.loads, DETAILS.read_text().splitlines()))
    if list(groups) != [a["step"] for a in details] or len(groups) != 24:
        raise ValueError("incomplete series")
    times = []
    changes = []
    previous = None
    previous_mains = {}
    for (step, group), doc in zip(groups.items(), details):
        if set(group) != set(MODES):
            raise ValueError(step)
        compare(group)
        current = doc["archives"]
        verify_archives(current)
        for mode, row in group.items():
            counts = row["counts"]
            times.append(
                {
                    "step": step,
                    "mode": mode,
                    "wall": row["wall"],
                    "cpu": round(sum(row["cpu"].values()), 4),
                    **{k: counts.get(k, 0) for k in ACTIONS},
                }
            )
            if mode == "stock":
                continue
            if previous:
                for target, files in current[mode].items():
                    for src, item in files.items():
                        prior = previous[mode][target][src]
                        if prior != item:
                            changes.append(
                                {
                                    "step": step,
                                    "mode": mode,
                                    "target": target,
                                    "src": src,
                                    **{
                                        k: int(item[k] != prior[k])
                                        for k in (
                                            "archive",
                                            "shape",
                                            "mask",
                                            "projected",
                                        )
                                    },
                                }
                            )
        if step.startswith(("grow", "time")):
            name = "sampler_test" if step.startswith("grow") else "message_test"
            main = doc["mains"][name]
            if (
                main["archive"] == previous_mains[name]["archive"]
                or main["shape"] != previous_mains[name]["shape"]
            ):
                raise ValueError(f"unexpected main archive for {step}")
            if (
                group["multi"]["counts"].get("GoLinkReach", 0) != 1
                or group["compact"]["counts"].get("GoLinkReach", 0) != 0
            ):
                raise ValueError(f"unexpected reachability execution for {step}")
        previous_mains = doc["mains"]
        previous = current
        if (
            step.startswith(("grow", "time", "version", "live", "dead"))
            or step == "switch"
        ):
            expect = (
                1
                if step.startswith(("grow", "time"))
                else 6
                if step.startswith("live") or step == "switch"
                else 0
            )
            for m in ("multi", "compact"):
                if group[m]["counts"].get("GoLink", 0) != expect:
                    raise ValueError(f"unexpected links for {m} {step}")
            if (
                step == "switch"
                and group["compact"]["counts"].get("GoLinkReach", 0) != 6
            ):
                raise ValueError("missed graph transition")
    save("compact.csv", times)
    save("changes.csv", changes)
    for case in (*CASES, "switch"):
        print(case, end=" ")
        for mode in MODES:
            subset = [
                t for t in times if t["step"].startswith(case) and t["mode"] == mode
            ]
            print(
                mode,
                round(median(r["wall"] for r in subset), 3),
                [sum(r[k] for r in subset) for k in ("GoLinkReach", "GoLink")],
                end=" ",
            )
        print()
    print(
        "verified",
        len(times),
        "builds and",
        6 * len(groups),
        "sets of matching binaries",
    )


if __name__ == "__main__":
    if "--cold" in sys.argv:
        cold()
    else:
        if "--analyze" not in sys.argv:
            subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
            if SAMPLES.exists() or DETAILS.exists():
                raise ValueError("use fresh results")
            try:
                series()
            finally:
                restore()
        analyze()
