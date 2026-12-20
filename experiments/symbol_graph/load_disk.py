"""Verify restoring the generated stdlib load index from a Bazel disk cache."""

import json
import subprocess
import sys
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from dwarf import change, digest
from load_symbols import ARTIFACT, INDEX, MODES, find_index, index_info

SAMPLER = "//pkg/trace/sampler:sampler_test"


def run(label, cache_args):
    log = ROOT / (label + ".log")
    events = ROOT / (label + ".bep")
    with log.open("w") as out:
        subprocess.run(
            [
                str(RUNNER),
                MODES[-1],
                *cache_args,
                "--execution_log_json_file=" + str(ROOT / (label + ".exec.json")),
                "--build_event_json_file=" + str(events),
            ],
            stdout=out,
            stderr=subprocess.STDOUT,
            check=True,
        )
    for line in events.read_text().splitlines():
        for f in json.loads(line).get("namedSetOfFiles", {}).get("files", []):
            if f["name"].endswith("sampler_test_/sampler_test"):
                exe = DD.joinpath(*f["pathPrefix"], f["name"])
                return {
                    "index": index_info(find_index().read_bytes()),
                    "binary": digest(exe.read_bytes()),
                }
    raise ValueError("missing sampler output")


def probe(cache_args=None):
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    if cache_args is None:
        (ROOT / "disk").mkdir()
        cache_args = ["--disk_cache=" + str(ROOT / "disk")]
    first = run("a", cache_args)
    # Only move the generated file from this disposable Bazel output base.
    path = find_index()
    if path.is_symlink() or not path.resolve().is_relative_to(
        (DD / "bazel-out").resolve()
    ):
        raise ValueError("unexpected index location")
    backup = ROOT / "saved.loadidx"
    if backup.exists():
        raise ValueError(backup)
    path = path.resolve()
    path.rename(backup)
    try:
        change("single1")
        second = run("b", cache_args)
    finally:
        restore()
        if not path.exists():
            backup.rename(path)
    (ROOT / "outputs.json").write_text(json.dumps({"a": first, "b": second}, indent=2))


def read(label):
    data = (ROOT / (label + ".exec.json")).read_text()
    i = 0
    decoder = json.JSONDecoder()
    selected = {}
    while i < len(data):
        if data[i].isspace():
            i += 1
            continue
        r, i = decoder.raw_decode(data, i)
        name = r["mnemonic"]
        if name != INDEX and not (name == "GoLink" and r.get("targetLabel") == SAMPLER):
            continue
        if name in selected:
            raise ValueError("duplicate " + name)
        selected[name] = {
            "action": r["digest"]["hash"],
            "strategy": r["runner"],
            "hit": r["cacheHit"],
            "outputs": {
                Path(o["path"]).name: o["digest"]["hash"] for o in r["actualOutputs"]
            },
        }
    return selected


def verify(strategy="disk cache hit"):
    e = {label: read(label) for label in "ab"}
    outputs = json.loads((ROOT / "outputs.json").read_text())
    a, b = e["a"][INDEX], e["b"][INDEX]
    if (
        a["hit"]
        or not b["hit"]
        or b["strategy"] != strategy
        or a["action"] != b["action"]
        or a["outputs"] != b["outputs"]
        or outputs["a"]["index"] != outputs["b"]["index"]
        or b["outputs"][ARTIFACT] != outputs["b"]["index"]["digest"]
    ):
        raise ValueError("expected an identical index returned from the cache")
    if (
        outputs["a"]["binary"] == outputs["b"]["binary"]
        or e["b"]["GoLink"]["hit"]
        or e["a"]["GoLink"]["action"] == e["b"]["GoLink"]["action"]
    ):
        raise ValueError("expected a different sampler link")
    (ROOT / "evidence.json").write_text(
        json.dumps({"events": e, "outputs": outputs}, indent=2, sort_keys=True)
    )
    print("Index restored, sampler relinked")


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        probe()
    verify()
