"""Measure explicit text seed consumption in a disposable Agent worktree."""

import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from datadog import (
    DD,
    ROOT,
    RUNNER,
    TARGETS,
    edit,
    noops,
    original,
    restore,
    single,
    tests,
)

# RUNNER receives base, plain or slots plus Bazel arguments. Use separate
# output bases for stock and fork. Neither runner enables go_link_save.
packages = {Path(p).name + "_test": DD / "pkg" / p for p in TARGETS}
buildfiles = {name: pkg / "BUILD.bazel" for name, pkg in packages.items()}
original.update({p: p.read_bytes() for p in buildfiles.values()})
created = []
report_path = ROOT / "samples.jsonl"


def run(mode, name, *args):
    out = ROOT / mode
    out.mkdir(exist_ok=True, parents=True)
    bep = out / (name + ".bep")
    cmd = [str(RUNNER), mode, "--build_event_json_file=" + str(bep), *args]
    print(time.strftime("%H:%M:%S"), mode, name, flush=True)
    with (out / (name + ".log")).open("w") as stream:
        start = time.monotonic()
        subprocess.run(cmd, check=True, stdout=stream, stderr=subprocess.STDOUT)
        elapsed = round(time.monotonic() - start, 4)
    return read(mode, name, bep, elapsed)


def read(mode, name, bep, elapsed):
    row = {
        "mode": mode,
        "name": name,
        "wall": elapsed,
        "sha256": {},
        "stats": {},
        "sizes": {},
    }
    files = {}
    for line in bep.read_text().splitlines():
        e = json.loads(line)
        if "buildMetrics" in e:
            summary = e["buildMetrics"]["actionSummary"]
            actions = summary["actionData"]
            row["counts"] = {
                a["mnemonic"]: int(a["actionsExecuted"])
                for a in actions
                if a.get("actionsExecuted")
            }
            row["link"] = next((a for a in actions if a["mnemonic"] == "GoLink"), {})
        for f in e.get("namedSetOfFiles", {}).get("files", []):
            path = f["name"]
            if not (path.endswith("_test") and "_test_/" in path):
                continue
            exe = DD.joinpath(*f["pathPrefix"], path)
            key = exe.name
            digest = hashlib.sha256(exe.read_bytes()).hexdigest()
            if f.get("digest") and digest != f["digest"]:
                raise RuntimeError(f"BEP mismatch for {exe}")
            files[key] = exe
            row["sha256"][key] = digest
            row["sizes"][key] = exe.stat().st_size
            if mode in ("plain", "slots"):
                stats = Path(str(exe) + ".text-stats.json")
                row["stats"][key] = json.loads(stats.read_text())
            if name in ("start", "single1", "all1", "body"):
                if name in ("single1", "body") and key != "sampler_test":
                    continue
                dst = ROOT / mode / "snapshots" / name / key
                dst.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(exe, dst)
    if files.keys() != packages.keys():
        raise ValueError(files)
    if name == "save":
        row["seed_bytes"] = {}
        for key, exe in files.items():
            src = Path(str(exe) + ".rgpc")
            dst = ROOT / mode / (key + ".rgpc")
            shutil.copyfile(src, dst)
            row["seed_bytes"][key] = dst.stat().st_size
    with report_path.open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    print(elapsed, row["counts"], flush=True)
    return row


def seed(mode):
    for key, pkg in packages.items():
        dest = pkg / (key + ".rgpc")
        with dest.open("xb") as dst:
            created.append(dest)
            dst.write((ROOT / mode / dest.name).read_bytes())
        head = 'name = "' + key + '",'
        edit(buildfiles[key], head, head + '\n    link_seed = "' + dest.name + '",')


def change(name):
    if name.startswith("unused"):
        text = "Telemetry is not enabled"
        edit(noops, text, text + " " + name[-1])
    elif name.startswith("single"):
        text = "services in service-rates catalog"
        edit(single, text, text + " " + name[-1])
    elif name.startswith("all"):
        for f, test in tests.items():
            head = "func " + test + "(t *testing.T) {"
            edit(f, head, head + '\n\tt.Log("incremental test edit ' + name[-1] + '")')
    elif name == "body":
        head = "entries := maxCatalogEntries"
        edit(single, head, head + "\n\tif maxEntries == -12345 { entries++ }")


def clean():
    restore()
    for path in created:
        path.unlink()
    created.clear()


def measure(mode, cold=False):
    if mode == "base" and (ROOT / mode / "cold.bep").exists():
        read(
            mode,
            "cold",
            ROOT / mode / "cold.bep",
            float((ROOT / mode / "cold.wall").read_text()),
        )
    if mode in ("plain", "slots"):
        if cold:
            save = read(
                mode,
                "save",
                ROOT / mode / "cold.bep",
                float((ROOT / mode / "cold.wall").read_text()),
            )
        else:
            save = run(mode, "save", "--features=go_link_save")
        seed(mode)
    start = run(mode, "start")
    if mode in ("plain", "slots") and (
        start["sha256"] != save["sha256"]
        or any(
            not s["Hits"] or s["Eligible"] != s["Hits"] for s in start["stats"].values()
        )
    ):
        raise ValueError("initial replay mismatch")
    for case in ("hot", "unused", "single", "all", "body"):
        for p in [noops, single, *tests]:
            if p.read_bytes() != original[p]:
                p.write_bytes(original[p])
        if case in ("single", "all", "body"):
            run(mode, "reset-" + case)
        for name in (
            ["body"] if case == "body" else [case + str(i) for i in range(1, 4)]
        ):
            change(name)
            run(mode, name)


def verify(mode):
    # Force fresh, unseeded links. Use the same source states, including
    # restoration of the previous test edits before the sampler body edit.
    rows = {
        r["name"]: r
        for r in map(json.loads, report_path.read_text().splitlines())
        if r["mode"] == mode
    }
    for case in ("single", "all", "body"):
        restore()
        for name in (
            ["body"] if case == "body" else [case + str(i) for i in range(1, 4)]
        ):
            change(name)
            ref = run(mode, "verify-" + name, "--features=go_link_save")
            if ref["sha256"] != rows[name]["sha256"]:
                raise RuntimeError(f"unseeded mismatch at {name}")


def phases():
    modes = ["plan", "plain", "slots"]
    for i in range(len(modes)):
        for mode in modes[i:] + modes[:i]:
            try:
                if mode != "plan":
                    seed(mode)
                run(
                    mode,
                    "phases" + str(i),
                    "--jobs=1",
                    "--@rules_go//go/config:gc_linkopts=-benchmark=cpu",
                )
            finally:
                clean()


if __name__ == "__main__":
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], cwd=DD, check=True)
    for task in sys.argv[1:]:
        try:
            if task == "phases":
                phases()
            elif task.startswith("verify-"):
                verify(task[7:])
            elif task.startswith("test-"):
                seed(task[5:])
                subprocess.run(
                    [
                        str(RUNNER),
                        task,
                        "--strategy=GoLink=linux-sandbox",
                        "--features=go_link_save",
                    ],
                    check=True,
                )
            else:
                measure(task.split("-")[0], task == "slots-cold")
        finally:
            clean()
