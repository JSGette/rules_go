"""Run from a disposable Datadog Agent checkout with rules_go overridden."""

import argparse
import collections
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

# Directory, source, before, after, focused test in the corresponding executable.
EDITS = {
    "sort": (
        "util/sort",
        "sort.go",
        "temp <= elements",
        "temp < elements",
        "TestInsertionSort",
    ),
    "strings": (
        "util/strings",
        "truncate.go",
        "if len(s) <= limit",
        "if limit == 0 { return s[:0] }; if len(s) <= limit",
        "TestTruncateString",
    ),
    "version": (
        "version",
        "version.go",
        "Version string has wrong format",
        "Invalid version format",
        "TestNew",
    ),
    "message": (
        "logs/message",
        "status.go",
        "if sev, exists := statusSeverityMapping[status]; exists {",
        "if status == StatusInfo { return SevInfo }; if sev, exists := statusSeverityMapping[status]; exists {",
        "TestStatusToSeverity",
    ),
    "metrics": (
        "metrics",
        "count.go",
        "c.value += sample.Value",
        "c.value = sample.Value + c.value",
        "TestCountSampling",
    ),
    "sampler": (
        "trace/sampler",
        "catalog.go",
        "services in service-rates catalog",
        "services in the service-rates catalog",
        "TestNewServiceLookup",
    ),
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_spawns(path):
    # Bazel JSON execution logs are a sequence of objects, not a JSON array.
    decoder = json.JSONDecoder()
    with path.open() as stream:
        buffer = ""
        while True:
            part = stream.read(1024 * 1024)
            buffer += part
            pos = 0
            while True:
                pos = re.compile(r"\s*").match(buffer, pos).end()
                if pos == len(buffer):
                    break
                try:
                    record, pos = decoder.raw_decode(buffer, pos)
                except json.JSONDecodeError:
                    if not part:
                        raise
                    break
                yield record
            buffer = buffer[pos:]
            if not part:
                return


def observe(args, mode, step, names, original_archives):
    targets = [f"//pkg/{EDITS[n][0]}:{n}_test" for n in names]
    prefix = args.out / (mode + "-" + step)
    log = prefix.with_suffix(".jsonlog")
    console = prefix.with_suffix(".log")
    bep = prefix.with_suffix(".bep")
    cmd = [
        "bazelisk",
        *args.startup,
        "build",
        "--disk_cache=",
        "--remote_cache=",
        "--remote_executor=",
        "--execution_log_json_file=" + str(log),
        "--build_event_json_file=" + str(bep),
        "--@rules_go//go/config:gc_linkopts=-benchmark=cpu",
        "--features=" + ("-" if mode == "base" else "") + "go_link_plan",
        *targets,
    ]
    start = time.monotonic()
    with console.open("w") as out:
        subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT, check=True)
    wall = round(time.monotonic() - start, 3)
    counts, links = collections.Counter(), []
    for r in read_spawns(log):
        key = r["mnemonic"]
        counts[key] += 1
        if key in ("GoLink", "GoLinkPlan"):
            metrics = r["metrics"]
            by_path = {
                i["path"]: i["digest"]
                for i in r["inputs"]
                if i["path"].endswith(".a") and "digest" in i
            }
            target = r["targetLabel"]
            if step == "start" and key == "GoLink":
                original_archives[target] = by_path
            same = [
                d
                for path, d in by_path.items()
                if original_archives.get(target, {}).get(path) == d
            ]
            links.append(
                {
                    "action": key,
                    "target": r["targetLabel"],
                    "runner": r.get("runner"),
                    "hit": r.get("cacheHit", False),
                    "duration": metrics.get("executionWallTime"),
                    "total": metrics.get("totalTime"),
                    "archives": len(by_path),
                    "unchanged": len(same),
                    "bytes": sum(int(d["sizeBytes"]) for d in by_path.values()),
                    "same_bytes": sum(int(d["sizeBytes"]) for d in same),
                }
            )
    phases = collections.Counter()
    for phase, ns in re.findall(
        r"Benchmark(\w+)\s+1\s+(\d+) ns/op", console.read_text()
    ):
        phases[phase] += int(ns)
    binaries, plans = {}, {}
    # Datadog uses configuration transitions. bazel-bin may point at a
    # different configuration, including a stale binary from another build.
    artifacts = set()
    with bep.open() as stream:
        for line in stream:
            for file in json.loads(line).get("namedSetOfFiles", {}).get("files", []):
                if "name" in file:
                    artifacts.add(Path(*file.get("pathPrefix", []), file["name"]))
    for name in names:
        folder, _, _, _, test = EDITS[name]
        suffix = f"pkg/{folder}/{name}_test_/{name}_test"
        (exe,) = [p for p in artifacts if str(p).endswith(suffix) and p.is_file()]
        binaries[name] = digest(exe)
        if step in ("activate", "used"):
            test = "TestLinkActivation"
        run = subprocess.run(
            [str(exe.resolve()), "-test.v", "-test.run=^" + test + "$"],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        if "--- PASS: " + test not in run.stdout:
            raise RuntimeError(run.stdout + run.stderr)
        if mode == "plan":
            cfg = exe.with_name(exe.name + ".link.importcfg")
            skipped = exe.with_name(exe.name + ".link.skipped").read_text().splitlines()
            plans[name] = {
                "digest": digest(cfg),
                "size": cfg.stat().st_size,
                "excluded": len(skipped),
                "entries": cfg.read_text().count("packagefile "),
            }
    row = {
        "mode": mode,
        "step": step,
        "wall": wall,
        "spawns": counts,
        "links": links,
        "phases_ns": phases,
        "binaries": binaries,
        "plans": plans,
    }
    print(
        mode, step, wall, dict(counts), "cmd/link ns", phases["TotalTime"], flush=True
    )
    with (args.out / "rows.jsonl").open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    return row


def measure_serverless_dependency(args):
    """Edit a dependency of metrics_test used only with the serverless tag."""
    dep = Path("comp/core/telemetry/impl/noops")
    src = dep / "telemetry.go"
    subprocess.run(["git", "diff", "--exit-code", "HEAD", "--", src], check=True)
    before = src.read_bytes()
    literal = b"Telemetry is not enabled"
    if before.count(literal) != 1:
        raise RuntimeError("unexpected source version")
    reference = None
    for mode in ("base", "plan"):
        archives = {}
        last = None
        try:
            for n in range(4):
                step = "start" if not n else f"native_graph_{n}"
                if n:
                    src.write_bytes(before.replace(literal, literal + str(n).encode()))
                row = observe(args, mode, step, ["metrics"], archives)
                if reference is None:
                    reference = row["binaries"]
                if reference != row["binaries"]:
                    raise RuntimeError("the dormant dependency changed the executable")
                # Use BEP to locate the active configuration, including no-op builds.
                with (args.out / f"{mode}-{step}.bep").open() as stream:
                    (root,) = {
                        Path(*f["pathPrefix"])
                        for line in stream
                        for f in json.loads(line)
                        .get("namedSetOfFiles", {})
                        .get("files", [])
                        if f.get("name", "").endswith("metrics_test_/metrics_test")
                    }
                archive = root / dep / "noops.a"
                current = digest(archive)
                if current == last:
                    raise RuntimeError("expected changed noops archive")
                last = current
                if mode == "plan":
                    skipped = (
                        root / "pkg/metrics/metrics_test_/metrics_test.link.skipped"
                    )
                    if str(archive) not in skipped.read_text().splitlines():
                        raise RuntimeError("noops was not marked unused")
                with (args.out / "noops.tsv").open("a") as out:
                    print(mode, step, current, sep="\t", file=out)
                if n and row["spawns"].get("GoLink", 0) != int(mode == "base"):
                    raise RuntimeError("unexpected GoLink count")
        finally:
            src.write_bytes(before)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--targets", nargs="+", choices=EDITS, default=list(EDITS))
    parser.add_argument("--startup", action="append", default=[])
    parser.add_argument(
        "--serverless-probe",
        action="store_true",
        help="Edit an existing unused dependency of metrics_test",
    )
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    if (
        subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        != "5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd"
    ):
        raise RuntimeError("expected the pinned Agent checkout")
    if args.serverless_probe:
        return measure_serverless_dependency(args)
    names = args.targets
    if not {"sort", "strings"}.issubset(names):
        parser.error("sort and strings are required for the controlled edit")
    build = Path("pkg/util/sort/BUILD.bazel")
    test = build.with_name("sort_test.go")
    sources = {n: Path("pkg") / EDITS[n][0] / EDITS[n][1] for n in names}
    tests = {n: path.with_name(path.stem + "_test.go") for n, path in sources.items()}
    files = [build, *tests.values(), *sources.values()]
    subprocess.run(["git", "diff", "--exit-code", "HEAD", "--", *files], check=True)
    originals = {p: p.read_text() for p in files}

    def change(path, old, new):
        if originals[path].count(old) != 1:
            raise ValueError(f"expected exactly one {old!r} in {path}")
        path.write_text(originals[path].replace(old, new))

    def restore():
        for path, data in originals.items():
            if path.read_text() != data:
                path.write_text(data)

    results = {}

    def series(mode):
        original_archives = {}

        def build_step(step, subset=names):
            row = observe(args, mode, step, subset, original_archives)
            if mode == "plan" and results[step] != row["binaries"]:
                raise RuntimeError(
                    f"executable mismatch at {step}: {results[step]} != {row['binaries']}"
                )
            results[step] = row["binaries"]
            return row

        try:
            build_step("start")
            build_step("noop")
            for n in names:
                change(sources[n], *EDITS[n][2:4])
            build_step("bodies")
            build_step("repeat")
            for n in names:
                signature = f"func {EDITS[n][4]}(t *testing.T) {{"
                change(
                    tests[n],
                    signature,
                    signature + '\n\tt.Log("incremental link probe")',
                )
            build_step("test_edit")
            restore()
            # Deliberately overdeclare a dependency, then activate it without
            # changing BUILD again. Report this separately from unmodified targets.
            change(
                build,
                'deps = ["@com_github_stretchr_testify//assert"]',
                'deps = ["//pkg/util/strings", "@com_github_stretchr_testify//assert"]',
            )
            build_step("declared", ["sort"])
            change(sources["strings"], *EDITS["strings"][2:4])
            build_step("unused", ["sort"])
            change(
                test,
                "import (",
                'import (\n\tutil "github.com/DataDog/datadog-agent/pkg/util/strings"',
            )
            with test.open("a") as out:
                print(
                    '\nfunc TestLinkActivation(t *testing.T) { if util.TruncateUTF8("abc", 1) != "a" { t.Fatal("bad result") } }',
                    file=out,
                )
            build_step("activate", ["sort"])
            change(
                sources["strings"],
                EDITS["strings"][2],
                'if limit == 1 && s == "abc" { return s[:1] }; if len(s) <= limit',
            )
            build_step("used", ["sort"])
        finally:
            restore()

    series("base")
    series("plan")


if __name__ == "__main__":
    main()
