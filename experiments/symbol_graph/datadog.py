"""Measure build wall times from the client. Never run agents concurrently."""

import hashlib
import json
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path

ROOT = Path(os.environ["RESULTS"]).resolve()
DD = Path(os.environ["AGENT"]).resolve()
RUNNER = Path(os.environ["RUNNER"]).resolve()
ROOT.mkdir(exist_ok=True, parents=True)

TARGETS = {
    "util/sort": ("sort", "TestInsertionSort"),
    "util/strings": ("truncate", "TestTruncateString"),
    "version": ("version", "TestNew"),
    "logs/message": ("status", "TestStatusToSeverity"),
    "metrics": ("count", "TestCountSampling"),
    "trace/sampler": ("catalog", "TestNewServiceLookup"),
}
MODES = ["base", "plan", "graph"]
REACH = os.environ.get("REACH") == "1"
if REACH:
    MODES.append("reach")
REPEATS = 4 if REACH else 3
previous = {mode: {} for mode in MODES}
last_snapshot = {}
noops = DD / "comp/core/telemetry/impl/noops/telemetry.go"
single = DD / "pkg/trace/sampler/catalog.go"
tests = {
    DD / "pkg" / path / (file + "_test.go"): test
    for path, (file, test) in TARGETS.items()
}
original = {f: f.read_bytes() for f in [noops, single, *tests]}
report = ROOT / "times.jsonl"


def edit(f, old, new):
    old = old.encode()
    if original[f].count(old) != 1:
        raise ValueError(f"{old} missing or duplicated in {f}")
    f.write_bytes(original[f].replace(old, new.encode()))


def restore():
    for path, text in original.items():
        if path.read_bytes() != text:
            path.write_bytes(text)


def graph_size(data):
    """Count definitions and stored references (edges or closure members)."""
    if not data.startswith((b"RGSG01\n", b"RGSG02\n")):
        raise ValueError("unrecognized graph")
    pos = 7
    symbols = edges = 0
    while pos < len(data):
        n, e, flags = struct.unpack_from("<III", data, pos + 40)
        pos += 52 + 4 * n + 8 * (e + flags)
        symbols += n - 1
        edges += e
    if pos != len(data):
        raise ValueError("truncated graph")
    return symbols, edges


def build(mode, name):
    out = ROOT / mode
    out.mkdir(exist_ok=True)
    log = out / (name + ".log")
    bep = out / (name + ".bep")
    cmd = [str(RUNNER), mode, "--build_event_json_file=" + str(bep)]
    print(time.strftime("%H:%M:%S"), mode, name, "starting", flush=True)
    with log.open("w") as stream:
        start = time.monotonic()
        result = subprocess.run(
            cmd, check=False, stdout=stream, stderr=subprocess.STDOUT
        )
        elapsed = round(time.monotonic() - start, 4)
        (out / (name + ".wall")).write_text(str(elapsed))
    if result.returncode:
        raise RuntimeError(log.read_text()[-2200:])
    events = [json.loads(line) for line in bep.read_text().splitlines()]
    metrics = next(e["buildMetrics"] for e in events if "buildMetrics" in e)
    timing = metrics["timingMetrics"]
    action = {a["mnemonic"]: a for a in metrics["actionSummary"]["actionData"]}
    counts = {
        k: int(a.get("actionsExecuted", 0))
        for k, a in action.items()
        if a.get("actionsExecuted")
    }
    digests = {}
    stats = {}
    paths = set()

    for e in events:
        for f in e.get("namedSetOfFiles", {}).get("files", []):
            p = f.get("name", "")
            if p.endswith("_test") and "_test_/" in p:
                exe = DD.joinpath(*f["pathPrefix"], p)
                digest = hashlib.sha256(exe.read_bytes()).hexdigest()
                if f.get("digest") and f["digest"] != digest:
                    raise RuntimeError(f"BEP digest mismatch {p}")
                digests[p] = digest
                if mode in ("graph", "reach"):
                    stats[p] = json.loads(
                        Path(str(exe) + ".graph-stats.json").read_text()
                    )
                    if not stats[p]["FastEdges"]:
                        raise ValueError(f"No graph edges consumed for {p}")
                    if mode == "reach":
                        if not stats[p]["StdArchives"] or not stats[p]["ClosedRoots"]:
                            raise ValueError(
                                f"No stdlib or cached reachability for {p}"
                            )
                        # Save one copy per distinct executable for the offline
                        # layout comparison. This is outside the build timer.
                        if last_snapshot.get(p) != digest:
                            target = ROOT / "snapshots" / name / exe.name
                            target.parent.mkdir(exist_ok=True, parents=True)
                            shutil.copyfile(exe, target)
                            last_snapshot[p] = digest
                    paths.update(Path(str(exe) + ".graphs").read_text().splitlines())
                if name in (
                    "start",
                    f"unused{REPEATS}",
                    f"single{REPEATS}",
                    f"all{REPEATS}",
                ):
                    test = TARGETS[
                        p.split("_test_/")[0].rsplit("/", 1)[0].removeprefix("pkg/")
                    ][1]
                    run = subprocess.run(
                        [str(exe.resolve()), "-test.v", "-test.run=^" + test + "$"],
                        cwd=DD,
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    if "--- PASS: " + test not in run.stdout:
                        raise ValueError(run.stdout)
    if len(digests) != 6:
        raise ValueError(digests)
    row = {
        "mode": mode,
        "name": name,
        "wall": elapsed,
        "timing": timing,
        "counts": counts,
        "go": {k: a for k, a in action.items() if k.startswith("Go") and k in counts},
        "sha256": digests,
    }
    if mode in ("graph", "reach"):
        # Outside the timed interval. Compare unique graph files, counting
        # shared dependencies once, even when used by multiple link actions.
        current = {}
        for path in sorted(paths):
            data = (DD / path).read_bytes()
            current[path] = (
                hashlib.sha256(data).digest(),
                len(data),
                *graph_size(data),
            )
        same = [p for p in paths if current[p] == previous[mode].get(p)]
        row.update(
            stats=stats,
            graphs=len(paths),
            same=len(same),
            graph_bytes=sum(v[1] for v in current.values()),
            same_bytes=sum(current[p][1] for p in same),
            symbols=sum(v[2] for v in current.values()),
            same_symbols=sum(current[p][2] for p in same),
            edges=sum(v[3] for v in current.values()),
            same_edges=sum(current[p][3] for p in same),
        )
        previous[mode] = current
    with report.open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    print(time.strftime("%H:%M:%S"), mode, name, elapsed, counts, flush=True)


def sequence(name, i):
    for mode in MODES[i % len(MODES) :] + MODES[: i % len(MODES)]:
        build(mode, name)


def main():
    if report.exists():
        raise ValueError("use fresh directory")
    subprocess.run(
        ["git", "diff", "--exit-code", "HEAD"],
        cwd=DD,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    for mode in MODES:
        build(mode, "start")
    for n in range(1, 5 if REACH else 6):
        sequence("hot" + str(n), n)
    for n in range(1, REPEATS + 1):
        edit(noops, "Telemetry is not enabled", "Telemetry is not enabled " + str(n))
        sequence("unused" + str(n), n)
    for n in range(1, REPEATS + 1):
        edit(
            single,
            "services in service-rates catalog",
            "services in service-rates catalog " + str(n),
        )
        sequence("single" + str(n), n + 1)
    for n in range(1, REPEATS + 1):
        for f, test in tests.items():
            head = "func " + test + "(t *testing.T) {"
            edit(f, head, head + '\n\tt.Log("incremental test edit ' + str(n) + '")')
        sequence("all" + str(n), n + 2)


if __name__ == "__main__":
    try:
        main()
    finally:
        restore()
