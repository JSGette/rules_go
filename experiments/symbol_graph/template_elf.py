"""Compare an ELF template with stock and the previous Go-only template."""

import json
import os
import subprocess
import sys
from pathlib import Path
from statistics import median

import prune
import template
import template_constants as constants
from datadog import DD, ROOT, restore
from dwarf import digest
from dwarf_blocks import grow
from prune import SAMPLES, compare, fixture
from template_constants import limit, probe

MODES = ("stock", "const", "elf")
ACTIONS = constants.ACTIONS + ("GoElfDebug", "GoElfFinalize")
CASES = ("hot", "limit", "live", "debug")
SAMPLER = "sampler_test"


def info(exe, mode):
    row = constants.info(exe, "const" if mode == "elf" else mode)
    if mode == "elf":
        for key in ("elf", "layout", "debug"):
            b = exe.with_name(exe.name + ".host." + key).read_bytes()
            row["host_" + key] = digest(b)
            row["host_" + key + "_bytes"] = len(b)
    return row


def cold():
    rows = {}
    for mode, suffix in zip(MODES, ("stock", "replay", "load")):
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

    restore()
    fixture()
    group("code-base", 0)
    for i in range(1, 4):
        fixture(a=101 + i)
        group("live" + str(i), i)


def analyze():
    groups = {"cold": json.loads((ROOT / "cold.json").read_text())}
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        g = groups.setdefault(r["step"], {})
        if r["mode"] in g:
            raise ValueError("duplicate run")
        g[r["mode"]] = r
    if len(groups) != 20:
        raise ValueError("incomplete series")
    prev = {}
    for step, g in groups.items():
        if set(g) != set(MODES):
            raise ValueError(f"missing mode for {step}")
        if step.startswith("hot") and any(
            any(r["counts"].values()) for r in g.values()
        ):
            raise ValueError(f"unexpected link action on {step}")
        compare(g)
        row = g["elf"]
        if step.startswith(("limit", "debug", "live", "iterations")):
            code = step.startswith(("live", "iterations"))
            targets = (
                [SAMPLER]
                if step.startswith(("limit", "iterations"))
                else row["outputs"]
            )
            for name in targets:
                keys = (
                    "binary",
                    "archive",
                    "object",
                    "layout",
                    "patch",
                    "dwarf",
                    "host_elf",
                    "host_layout",
                    "host_debug",
                )
                delta = {k for k in keys if prev[name][k] != row["outputs"][name][k]}
                expect = {"binary", "archive"}
                if not code:
                    expect.update(("host_debug", "dwarf"))
                if not step.startswith("debug"):
                    expect.add("patch")
                if delta != expect:
                    raise ValueError((step, name, delta))
            for k, n in (
                ("GoHostLink", 0),
                ("GoPrelink", 0),
                ("GoElfFinalize", len(targets)),
                ("GoElfDebug", 0 if code else len(targets)),
            ):
                if row["counts"].get(k, 0) != n:
                    raise ValueError((step, k))
            if g["const"]["counts"].get("GoHostLink") != len(targets):
                raise ValueError(step)
        if step in ("grow", "width"):
            for action in ("GoPrelink", "GoHostLink"):
                if row["counts"].get(action) != 1:
                    raise ValueError((step, action))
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
                    for k in (
                        "GoLink",
                        "GoPrelink",
                        "GoHostLink",
                        "GoElfDebug",
                        "GoElfFinalize",
                    )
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
