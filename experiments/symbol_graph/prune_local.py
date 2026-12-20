"""Measure automatic pruning on Agent. See LOCAL.md for setup."""

import json
import os
import struct
import subprocess
import sys
from pathlib import Path
from statistics import median

from datadog import DD, ROOT, edit, restore
from dwarf import digest
from dwarf_blocks import grow, save
from prune import (
    ACTIONS,
    SAMPLES,
    change,
    collect,
    compare,
    fixture,
    real,
    run,
    version,
)

MODES = ("stock", "multi")
CASES = ("hot", "unused", "version", "parse", "time", "grow", "dead", "joint", "live")
DETAILS = ROOT / "archives.jsonl"


def resolve_ordinals(raw, doc):
    """Independently recover original STEXT ranges from Go 1.26.10 objects."""
    if raw[:8] != b"!<arch>\n":
        raise ValueError("not a Go archive")
    spans = []
    pos = 8
    while pos < len(raw):
        size = int(raw[pos + 48 : pos + 58])
        data = pos + 60
        end = data + size
        pos = end + (size & 1)
        if not raw.startswith(b"go object ", data):
            continue
        base = raw.find(b"\n!\n\0go120ld", data, end)
        if base < 0:
            continue
        base += 3
        offsets = struct.unpack_from("<19I", raw, base + 20)
        symbols = base + offsets[3]
        for i in range((offsets[4] - offsets[3]) // 21):
            kind, flags, flags2, n = struct.unpack_from(
                "<BBBI", raw, symbols + 21 * i + 10
            )
            # Ignore duplicate-eligible symbols, types, itabs, dictionaries,
            # init functions, linkname, ABI wrappers and Wasm exports.
            if kind != 1 or flags & 0x41 or flags2 & 0x7E or not n:
                continue
            start, stop = struct.unpack_from("<II", raw, base + offsets[13] + 4 * i)
            if stop - start == n:
                spans.append({"Start": base + offsets[16] + start, "Size": n})
    ids = doc.get("DeadIDs", [])
    if (
        doc["Candidates"] != len(spans)
        or doc["Dead"]
        or ids != sorted(set(ids))
        or any(i < 0 or i >= len(spans) for i in ids)
    ):
        raise ValueError("invalid compact mask")
    return [spans[i] for i in ids]


def inspect(base):
    """Check independent projections against the compiler's archives."""
    targets = {}
    for cfg in base.glob("bazel-out/*/bin/pkg/**/*_test_/*.reach.json"):
        if ".runfiles/" in str(cfg):
            continue
        name = cfg.name.removesuffix(".reach.json")
        if name in targets:
            raise ValueError(f"duplicate {name}")
        targets[name] = target = {}

        def paths(suffix, cfg=cfg, name=name):
            return {
                line.split("=", 1)[1]
                for line in cfg.with_name(name + suffix + ".importcfg")
                .read_text()
                .splitlines()
                if line.startswith("packagefile ")
            }

        plan, shapes, projects = map(paths, (".link", ".shape", ".project"))
        for item in json.loads(cfg.read_bytes()):
            src = item["Source"]
            active = item["Active"]
            if (
                (src in plan) != active
                or (item["Shape"] in shapes) != active
                or (item["Projected"] in projects) != active
                or src in shapes | projects
                or src in target
            ):
                raise ValueError(f"bad mapping for {src}")
            mask = (base / item["Mask"]).read_bytes()
            doc = json.loads(mask)
            proj = (base / item["Projected"]).read_bytes()
            if not active:
                if doc != {"Skipped": True} or proj:
                    raise ValueError(f"wrong omitted archive {src}")
                target[src] = {"skipped": True}
                continue
            raw = (base / src).read_bytes()
            shape = (base / item["Shape"]).read_bytes()
            if digest(shape) != doc["Shape"]:
                raise ValueError(f"wrong shape for {src}")
            expected = bytearray(raw)
            dead = (
                resolve_ordinals(raw, doc) if doc.get("Compact") else doc["Dead"] or []
            )
            for entry in dead:
                start, n = entry["Start"], entry["Size"]
                expected[start : start + n] = bytes(n)
            if expected != proj:
                raise ValueError(f"wrong projection for {src}")
            target[src] = {
                "archive": digest(raw),
                "shape": doc["Shape"],
                "mask": digest(mask),
                "projected": digest(proj),
                "bytes": len(raw),
                "candidates": doc["Candidates"],
                "dead": len(dead),
                "dead_bytes": sum(e["Size"] for e in dead),
            }
            if doc.get("Compact"):
                target[src]["shape_bytes"] = len(shape)
            target[src]["mask_bytes"] = len(mask)
        count = int(cfg.with_name(name + ".reach.count").read_text())
        if count != sum(not x.get("skipped") for x in target.values()):
            raise ValueError(name)
    if len(targets) != 6:
        raise ValueError(f"expected six targets, got {list(targets)}")
    return targets


def cold():
    rows = {}
    for mode, suffix in zip(MODES, ("stock", "replay")):
        d = ROOT / mode
        base = Path(os.environ["BASES"]) / ("ob-rp-" + suffix) / "execroot/_main"
        rows[mode] = collect(
            mode, "cold", float((d / "cold.wall").read_text()), d / "cold.bep", base
        )
        if mode == "multi":
            (ROOT / "first.json").write_text(json.dumps(inspect(base), sort_keys=True))
    compare(rows)
    (ROOT / "cold.json").write_text(json.dumps(rows, sort_keys=True))


def series():
    def group(step, i):
        rows = {}
        for mode in MODES[:: (-1 if i % 2 else 1)]:
            rows[mode] = run(mode, step)
            if mode == "multi":
                with DETAILS.open("a") as out:
                    print(
                        json.dumps(
                            {"step": step, "targets": inspect(DD)}, sort_keys=True
                        ),
                        file=out,
                    )
        compare(rows)

    group("start", 0)
    for j, case in enumerate(CASES):
        if case == "dead":
            fixture()
            group("seed", 0)
        for i in range(1, 4):
            step = case + str(i)
            if case == "unused":
                change(step)
            elif case in ("version", "time"):
                real(step)
            elif case == "parse":
                old = "major, _ := strconv.ParseInt(parts[0], 10, 64)"
                edit(version, old, old.replace("10", str(10 + i)))
            elif case == "grow":
                grow(i)
            elif case == "dead":
                fixture(b=201 + i)
            elif case == "joint":
                real("version" + str(i))
                fixture(b=204 + i)
            elif case == "live":
                fixture(a=101 + i, b=207)
            group(step, i + j)
        if case in ("unused", "version", "parse", "time", "grow"):
            restore()
            group("reset-" + case, j)
    fixture(a=104, b=207, activate=True)
    group("switch", 1)
    fixture(a=104, b=208, activate=True)
    group("reactivated", 0)
    fixture(a=105, b=208, activate=True)
    group("retired", 1)


def hot():
    """Repeat no-change builds after returning both servers to clean sources."""
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    samples = ROOT / "hot.jsonl"
    if samples.exists():
        raise ValueError("use fresh hot results")
    first = json.loads((ROOT / "cold.json").read_text())
    for i in range(13):
        for mode in MODES[:: (-1 if i % 2 else 1)]:
            row = run(mode, "confirm" + str(i), samples)
            if row["outputs"] != first[mode]["outputs"] or (
                i and any(row["counts"].values())
            ):
                raise ValueError(f"unexpected no-change build {mode} {i}")


def check_actions(step, group, delta):
    if not (
        step.startswith(("version", "parse", "dead", "joint", "live"))
        or step in ("reactivated", "retired", "switch")
    ):
        return
    live = step.startswith(("parse", "live")) or step in ("reactivated", "switch")
    affected = 3 if step.startswith(("version", "parse")) else 6
    if group["stock"]["counts"].get("GoLink", 0) != affected:
        raise ValueError(f"wrong stock link count for {step}")
    expected = {
        "GoLinkShape": len({item["source"] for item in delta if item["archive"]}),
        "GoLinkReach": 6 if step == "switch" else 0,
        "GoLinkProject": len(delta),
        "GoLink": affected if live else 0,
    }
    for action, n in expected.items():
        if group["multi"]["counts"].get(action, 0) != n:
            raise ValueError(f"unexpected {action} count for {step}")
    if (
        len({item["target"] for item in delta if item["projected"]})
        != expected["GoLink"]
    ):
        raise ValueError(f"unexpected projected inputs for {step}")


def analyze():
    groups = {}
    for row in map(json.loads, SAMPLES.read_text().splitlines()):
        group = groups.setdefault(row["step"], {})
        if row["mode"] in group:
            raise ValueError("duplicate result")
        group[row["mode"]] = row
    details = list(map(json.loads, DETAILS.read_text().splitlines()))
    if list(groups) != [a["step"] for a in details] or len(groups) != 37:
        raise ValueError("incomplete series")
    times = []
    changes = []
    previous = {}
    for (step, group), doc in zip(groups.items(), details):
        if set(group) != set(MODES):
            raise ValueError(step)
        compare(group)
        for mode, row in group.items():
            times.append(
                {
                    "step": step,
                    "mode": mode,
                    "wall": row["wall"],
                    "cpu": round(sum(row["cpu"].values()), 4),
                    **{k: row["counts"].get(k, 0) for k in ACTIONS},
                }
            )
        start = len(changes)
        current = doc["targets"]
        if step != "start":
            for name, target in current.items():
                for src, item in target.items():
                    prior = previous[name][src]
                    if item != prior:
                        changes.append(
                            {
                                "step": step,
                                "target": name,
                                "source": src,
                                **{
                                    k: int(item[k] != prior[k])
                                    for k in ("archive", "shape", "mask", "projected")
                                },
                            }
                        )
        check_actions(step, group, changes[start:])
        previous = current
    save("local.csv", times)
    save("changes.csv", changes)
    for case in (*CASES, "switch", "reactivated", "retired"):
        print(case, end=" ")
        for mode in MODES:
            subset = [
                t for t in times if t["step"].startswith(case) and t["mode"] == mode
            ]
            print(
                mode,
                round(median(r["wall"] for r in subset), 3),
                [
                    sum(r[k] for r in subset)
                    for k in ("GoLinkShape", "GoLinkReach", "GoLinkProject", "GoLink")
                ],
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
    if "--hot" in sys.argv:
        hot()
    elif "--cold" in sys.argv:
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
