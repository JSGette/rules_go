"""Measure Go instruction templates on the six Agent tests in datadog.py."""

import json
import os
import struct
import subprocess
import sys
from pathlib import Path
from statistics import median

import prune
from datadog import DD, ROOT, edit, restore, single
from dwarf import digest
from dwarf_blocks import grow
from prune import SAMPLES, compare, fixture

MODES = ("stock", "template")
CASES = ("hot", "iterations", "limit", "grow", "dead", "live")
ACTIONS = prune.ACTIONS + ("GoPrelink", "GoLinkTemplate", "GoLinkFill", "GoHostLink")


def info(exe, mode):
    row = prune.info(exe, mode)
    if mode == "stock":
        return row

    def read(suffix):
        return exe.with_name(exe.name + suffix).read_bytes()

    shape = read(".template.a")
    layout = read(".layout.json")
    patch = read(".instructions")
    obj = (exe.with_name(exe.name + ".prelink") / "go.o").read_bytes()
    doc = json.loads(layout)
    if doc["Shape"] != digest(shape) or not patch.startswith(b"RGT1"):
        raise ValueError("invalid template")
    pos = 4
    live = doc["Live"] or []
    for p in live:
        off, n = struct.unpack_from("<II", patch, pos)
        if off != p["Offset"] or not n:
            raise ValueError("invalid patch")
        pos += 8 + n
    if pos != len(patch):
        raise ValueError("bad length")
    row.update(
        shape=digest(shape),
        layout=digest(layout),
        patch=digest(patch),
        object=digest(obj),
        object_bytes=len(obj),
        payload=len(patch) - 4 - 8 * len(live),
        spans=doc["Candidates"],
        live=len(live),
    )
    return row


def cold():
    rows = {}
    for mode, suffix in zip(MODES, ("stock", "load")):
        d = ROOT / mode
        base = Path(os.environ["BASES"]) / ("ob-rp-" + suffix) / "execroot/_main"
        rows[mode] = prune.collect(
            mode,
            "cold",
            float((d / "cold.wall").read_text()),
            d / "cold.bep",
            base,
            info,
            ACTIONS,
        )
    compare(rows)
    (ROOT / "cold.json").write_text(json.dumps(rows, sort_keys=True))


def iterations(i):
    edit(single.with_name("catalog_test.go"), "n := 100", f"n := {100 + i}")


def group(step, i):
    compare(
        {
            m: prune.run(m, step, inspect=info, actions=ACTIONS)
            for m in (MODES[::-1] if i % 2 else MODES)
        }
    )


def series():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SAMPLES.exists():
        raise ValueError("use a new results directory")

    group("start", 0)
    for k, case in enumerate(CASES):
        if case == "dead":
            fixture()
            group("seed", 0)
        for i in range(1, 4):
            if case == "iterations":
                iterations(i)
            elif case == "limit":
                edit(
                    single,
                    "const maxCatalogEntries = 5000",
                    f"const maxCatalogEntries = {5000 + i}",
                )
            elif case == "grow":
                grow(i)
            elif case == "dead":
                fixture(b=201 + i)
            elif case == "live":
                fixture(a=101 + i, b=204)
            group(case + str(i), i + k)
        if case in ("iterations", "limit", "grow"):
            restore()
            group("reset-" + case, k)
    fixture(a=104, b=204, activate=True)
    group("switch", 1)
    fixture(a=104, b=205, activate=True)
    group("reactivated", 0)
    fixture(a=105, b=205, activate=True)
    group("retired", 1)


def capacity():
    """Follow-up on a local constant in production code without adding branches."""
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if not SAMPLES.exists() or any(
        json.loads(line)["step"].startswith("capacity")
        for line in SAMPLES.read_text().splitlines()
    ):
        raise ValueError("run after the main series, once")
    group("capacity-base", 0)
    for i in range(1, 4):
        edit(single, "len(rates)+1)", f"len(rates)+{1 + i})")
        group("capacity" + str(i), i)


def analyze():
    groups = {"cold": json.loads((ROOT / "cold.json").read_text())}
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        group = groups.setdefault(r["step"], {})
        if r["mode"] in group:
            raise ValueError("duplicate step")
        group[r["mode"]] = r
    previous = {}
    for step, group in groups.items():
        compare(group)
        row = group["template"]
        if step.startswith(("live", "dead")) or step in ("reactivated", "retired"):
            live = step.startswith("live") or step == "reactivated"
            for name, r in row["outputs"].items():
                delta = {
                    k
                    for k in ("archive", "shape", "layout", "object", "patch", "binary")
                    if r[k] != previous[name][k]
                }
                if delta != ({"archive", "patch", "binary"} if live else {"archive"}):
                    raise ValueError((step, name, delta))
            if (
                row["counts"].get("GoPrelink", 0)
                or row["counts"].get("GoHostLink", 0) != 6 * live
            ):
                raise ValueError(step)
        previous = row["outputs"]
    cases = CASES + (("capacity",) if "capacity1" in groups else ())
    for case in ("cold", *cases, "switch", "reactivated", "retired"):
        steps = [case + str(i) for i in range(1, 4)] if case in cases else [case]
        print(case, end=" ")
        for m in MODES:
            rows = [groups[s][m] for s in steps]
            print(
                m,
                median(r["wall"] for r in rows),
                round(
                    median(
                        sum(v for k, v in r["cpu"].items() if k != "GoGraphLinkerBuild")
                        for r in rows
                    ),
                    3,
                ),
                [
                    sum(r["counts"].get(k, 0) for r in rows)
                    for k in ("GoLink", "GoPrelink", "GoHostLink")
                ],
                end=" ",
            )
        print()


if __name__ == "__main__":
    if sys.argv[1:] == ["--cold"]:
        cold()
    elif sys.argv[1:] == ["--analyze"]:
        analyze()
    elif sys.argv[1:] in ([], ["--capacity"]):
        try:
            if sys.argv[1:]:
                capacity()
            else:
                series()
        finally:
            restore()
        analyze()
    else:
        raise SystemExit("use --cold, no flags, --capacity or --analyze")
