"""Measure deferred DWARF constants on the six Agent go_test executables."""

import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from statistics import median

import prune
import template
from datadog import DD, ROOT, edit, original, restore, single, tests
from dwarf import digest
from dwarf_blocks import grow
from prune import SAMPLES, compare

MODES = ("stock", "template", "const")
ACTIONS = template.ACTIONS + ("GoDwarfSplit", "GoDwarfFill")
CASES = ("hot", "limit", "debug")
SAMPLER = "sampler_test"


def info(exe, mode):
    row = template.info(exe, mode)
    if mode != "const":
        return row

    def read(suffix):
        return exe.with_name(exe.name + suffix).read_bytes()

    raw = read(".dwarf.values")
    patch = read(".dwarf.patch")
    doc = json.loads(read(".layout.json"))
    values = json.loads(raw)
    sites = doc.get("Constants", [])
    writes = json.loads(patch)
    if not doc.get("Dwarf") or not len(sites) == len(writes) == len(values):
        raise ValueError("inconsistent DWARF map")

    def key(item):
        return tuple(item[k] for k in ("Member", "Local", "Delta", "Name", "Width"))

    byid = {key(r): r["Value"] for r in values}
    n = 0
    for s, w in zip(sites, writes):
        if (
            w["Name"] != s["Name"]
            or w["Offset"] != s["Offset"]
            or w["Value"] != byid.pop(key(s))
        ):
            raise ValueError("wrong DWARF write")
        n += len(base64.b64decode(w["Value"]))
    row.update(
        normalized=digest(read(".normalized.a")),
        values=digest(raw),
        dwarf=digest(patch),
        records=len(writes),
        value_bytes=n,
        patch_bytes=len(patch),
    )
    return row


def limit(n):
    edit(single, "const maxCatalogEntries = 5000", f"const maxCatalogEntries = {n}")


def probe(n):
    for path in tests:
        path.write_bytes(original[path] + f"\nconst rulesGoDebugProbe = {n}\n".encode())


def cold():
    rows = {}
    for mode, suffix in zip(MODES, ("stock", "load", "replay")):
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


def group(step, i):
    rows = {}
    for m in MODES[i % 3 :] + MODES[: i % 3]:
        rows[m] = prune.run(m, step, inspect=info, actions=ACTIONS)
    compare(rows)


def series():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if SAMPLES.exists():
        raise ValueError("use a new results directory")
    group("start", 0)
    for i in range(1, 4):
        group("hot" + str(i), i)
    for i in range(1, 4):
        limit(5000 + i)
        group("limit" + str(i), i + 1)
    limit(8192)
    group("width", 0)
    restore()
    group("reset", 1)
    template.iterations(1)
    group("iterations", 2)
    restore()
    grow(1)
    group("grow", 0)
    restore()
    probe(5000)
    group("seed", 1)
    for i in range(1, 4):
        probe(5000 + i)
        group("debug" + str(i), i + 2)


def analyze():
    groups = {"cold": json.loads((ROOT / "cold.json").read_text())}
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        g = groups.setdefault(r["step"], {})
        if r["mode"] in g:
            raise ValueError("duplicate run")
        g[r["mode"]] = r
    prev = {}
    for step, g in groups.items():
        compare(g)
        row = g["const"]
        if step.startswith(("limit", "debug")):
            debug = step.startswith("debug")
            targets = row["outputs"] if debug else [SAMPLER]
            for k in targets:
                change = {
                    key
                    for key in (
                        "archive",
                        "normalized",
                        "values",
                        "shape",
                        "layout",
                        "object",
                        "patch",
                        "dwarf",
                        "binary",
                    )
                    if row["outputs"][k][key] != prev[k][key]
                }
                expected = {"archive", "values", "dwarf", "binary"}
                if not debug:
                    expected.update(["normalized", "patch"])
                if change != expected:
                    raise ValueError((step, k, change))
            for action, n in [
                ("GoPrelink", 0),
                ("GoDwarfFill", len(targets)),
                ("GoHostLink", len(targets)),
                ("GoLinkFill", 0 if debug else 1),
            ]:
                if row["counts"].get(action, 0) != n:
                    raise ValueError((step, action))
        if step == "width" and row["counts"].get("GoPrelink") != 1:
            raise ValueError("expected prelink on width change")
        prev = row["outputs"]
    for case in ("cold", *CASES, "width", "iterations", "grow"):
        steps = [case + str(i) for i in range(1, 4)] if case in CASES else [case]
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
                    for k in ("GoLink", "GoPrelink", "GoDwarfFill", "GoHostLink")
                ],
                end=" ",
            )
        print()


if __name__ == "__main__":
    if sys.argv[1:] == ["--cold"]:
        cold()
    elif sys.argv[1:] == ["--analyze"]:
        analyze()
    elif not sys.argv[1:]:
        try:
            series()
        finally:
            restore()
        analyze()
    else:
        raise SystemExit("use --cold, no flags, or --analyze")
