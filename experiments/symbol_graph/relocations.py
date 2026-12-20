"""Measure deferred rel32 actions. Run only on a clean disposable Agent worktree."""

import json
import struct
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from dwarf import change, digest
from dwarf_blocks import grow, save

SAMPLES = ROOT / "relocs.jsonl"
LINK = ("GoLink", "GoPrelink", "GoRelocate", "GoHostLink")
MODES = ("stock", "dense", "slots", "padded")
DEFERRED = ("dense", "padded")


last_records = {}


def read_parts(exe, mode):
    parts = {}
    previous = last_records.get((mode, exe.name), {})
    current = {}
    for i in range(12):
        last = 0
        identical = 0
        path = Path(f"{exe}.reloc{i}")
        plan = path.read_bytes()
        patch = Path(str(path) + ".patch").read_bytes()
        if plan[:8] != struct.pack("<4sI", b"RGR1", i) or patch[:8] != struct.pack(
            "<4sI", b"RGP1", i
        ):
            raise ValueError(path)
        # Re-evaluate the formula independently of the builder.
        records = struct.iter_unpack("<IIq", plan[8:])
        writes = struct.iter_unpack("<Ii", patch[8:])
        for (off, dest, add), (at, value) in zip(records, writes, strict=True):
            if off != at or off < last or dest + add - off - 4 != value:
                raise ValueError(path)
            last = off + 4
            if off in current:
                raise ValueError(f"duplicate write at {off}")
            current[off] = (dest, add)
            identical += previous.get(off) == current[off]
        parts[path.name] = {
            "identical": identical,
            "plan": digest(plan),
            "patch": digest(patch),
            "writes": (len(patch) - 8) // 8,
        }
    if not any(r["writes"] for r in parts.values()):
        raise ValueError("no deferred relocations")
    last_records[mode, exe.name] = current
    return parts


def collect(mode, step, bep, elapsed):
    outputs = {}
    ran = []
    cpu = {}
    counts = {}
    for line in bep.read_text().splitlines():
        e = json.loads(line)
        if "buildMetrics" in e:
            for a in e["buildMetrics"]["actionSummary"]["actionData"]:
                kind = a["mnemonic"]
                if kind in LINK:
                    counts[kind] = int(a.get("actionsExecuted", 0))
                    cpu[kind] = round(
                        sum(
                            float(a.get(k, "0s").removesuffix("s"))
                            for k in ("userTime", "systemTime")
                        ),
                        4,
                    )
        if e.get("action", {}).get("type") == "GoRelocate":
            ran.append(Path(e["id"]["actionCompleted"]["primaryOutput"]).name)
        for f in e.get("namedSetOfFiles", {}).get("files", []):
            if "_test_/" not in f["name"] or not f["name"].endswith("_test"):
                continue
            exe = DD.joinpath(*f["pathPrefix"], f["name"])
            data = exe.read_bytes()
            info = {"sha": digest(data), "size": len(data)}
            if info["sha"] != f.get("digest", info["sha"]):
                raise ValueError(exe)
            if mode in DEFERRED:
                info["parts"] = read_parts(exe, mode)
                if step in ("start", "single1", "all1", "body1") and (
                    step in ("start", "all1") or exe.name == "sampler_test"
                ):
                    dest = (
                        ROOT
                        / mode
                        / "snapshots"
                        / ("body" if step == "body1" else step)
                    )
                    dest.mkdir(parents=True, exist_ok=True)
                    (dest / exe.name).write_bytes(data)
            outputs[exe.name] = info
    if len(outputs) != 6 or counts.get("GoRelocate", 0) != len(ran):
        raise ValueError(f"incomplete events {mode} {step}")
    return {
        "mode": mode,
        "step": step,
        "wall": elapsed,
        "outputs": outputs,
        "ran": ran,
        "cpu": cpu,
        "counts": counts,
    }


def run(mode, step, *flags):
    dest = ROOT / mode
    dest.mkdir(exist_ok=True)
    bep = dest / (step + ".bep")
    with (dest / (step + ".log")).open("w") as log:
        start = time.monotonic()
        subprocess.run(
            [
                str(RUNNER),
                mode,
                *flags,
                "--build_event_publish_all_actions",
                "--build_event_json_file=" + str(bep),
            ],
            check=True,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        elapsed = round(time.monotonic() - start, 4)
    row = collect(mode, step, bep, elapsed)
    with SAMPLES.open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    print(mode, step, elapsed, row["counts"], flush=True)


def series(modes):
    def build(step, i=0):
        for m in modes if i % 2 == 0 else modes[::-1]:
            run(m, step)

    restore()
    build("start")
    for case in ("hot", "unused", "single", "all", "body"):
        if case in ("single", "all", "body"):
            restore()
            build("reset-" + case)
        for i in range(1, 4):
            step = case + str(i)
            if case == "body":
                if i == 1:
                    change("body")
                else:
                    grow(i)
            else:
                change(step)
            build(step, i)
    restore()


def action_spans(mode, step):
    """Measure per-binary elapsed times, including the wait for all patches."""
    path = ROOT / mode / (step + ".bep")
    groups = {}
    for line in path.read_text().splitlines():
        e = json.loads(line)
        a = e.get("action", {})
        kind = a.get("type")
        if kind not in LINK:
            continue
        label = e["id"]["actionCompleted"]["label"]
        spans = groups.setdefault(label, {})
        start, end = (datetime.fromisoformat(a[k]) for k in ("startTime", "endTime"))
        spans.setdefault(kind, []).append((start, end))

    def ms(delta):
        return round(delta.total_seconds() * 1000, 2)

    for label, spans in groups.items():
        first = "GoPrelink" if mode in DEFERRED else "GoLink"
        [(start, end)] = spans[first]
        host = spans.get("GoHostLink", [(end, end)])
        [(hs, he)] = host
        patches = spans.get("GoRelocate", [])
        yield {
            "mode": mode,
            "step": step,
            "label": label,
            "link_or_prelink_ms": ms(end - start),
            "relocate_actions": len(patches),
            "relocate_sum_ms": round(sum(ms(b - a) for a, b in patches), 2),
            "prelink_to_host_gap_ms": ms(hs - end),
            "host_ms": ms(he - hs),
            "elapsed_ms": ms(he - start),
        }


def analyze():
    prev = {}
    rows = {}
    times = []
    parts = []
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        m, step = r["mode"], r["step"]
        outputs = r["outputs"]
        if (m, step) in rows or len(outputs) != 6:
            raise ValueError((m, step))
        rows[m, step] = {k: v["sha"] for k, v in outputs.items()}
        expected = []
        active = 0
        for name, obj in outputs.items():
            old = prev.get(m, {}).get(name, {})
            if step == "start" or old.get("sha") == obj["sha"] or m not in DEFERRED:
                continue
            active += 1
            for key, part in obj["parts"].items():
                prior = old["parts"][key]
                same = part["plan"] == prior["plan"]
                if not same:
                    expected.append(key + ".patch")
                elif (
                    part["patch"] != prior["patch"]
                    or part["identical"] != part["writes"]
                ):
                    raise ValueError(f"unstable relocation output {key}")
                parts.append(
                    {
                        "mode": m,
                        "step": step,
                        "target": name,
                        "part": key,
                        "writes": part["writes"],
                        "identical": part["identical"],
                        "skipped": int(same),
                    }
                )
        counts = r["counts"]
        if (
            step != "start"
            and m in DEFERRED
            and (
                sorted(expected) != sorted(r["ran"])
                or active != counts.get("GoHostLink", 0)
                or active != counts.get("GoPrelink", 0)
            )
        ):
            raise ValueError(
                f"action mismatch {m}/{step} {counts} {active} {expected} {r['ran']}"
            )
        prev[m] = outputs
        times.append(
            dict(
                mode=m,
                step=step,
                wall=r["wall"],
                cpu=round(sum(r["cpu"].values()), 4),
                size=sum(v["size"] for v in outputs.values()),
                **{k: counts.get(k, 0) for k in LINK},
                **{k + "_cpu": r["cpu"].get(k, 0) for k in LINK},
            )
        )
    steps = [step for m, step in rows if m == "stock"]
    if len(steps) != 19 or len(rows) != 19 * len(MODES):
        raise ValueError("incomplete series")
    for step in steps:
        for ref, mode in [("stock", "dense"), ("slots", "padded")]:
            if rows[ref, step] != rows[mode, step]:
                raise ValueError(f"binary mismatch {ref}/{mode} {step}")
    if (ROOT / "stock" / "start.bep").exists():
        save("spans.csv", [s for m, n in rows for s in action_spans(m, n)])
    save("times.csv", times)
    save("parts.csv", parts)
    for step in ("single1", "all1", "all2", "body1", "body2", "body3"):
        for mode in DEFERRED:
            group = [r for r in parts if r["mode"] == mode and r["step"] == step]
            print(
                mode,
                step,
                sum(r["skipped"] for r in group),
                len(group),
                sum(r["writes"] * r["skipped"] for r in group),
                sum(r["writes"] for r in group),
            )


if __name__ == "__main__":
    if sys.argv[1:] != ["--analyze"]:
        subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
        if SAMPLES.exists():
            raise ValueError("use a fresh RESULTS directory")
        try:
            series(["stock", "padded"])
            series(["dense"])
            series(["slots"])
        finally:
            restore()
    analyze()
