"""Recover deferred DWARF and PC tables after adding a branch to sampler."""

import json
import subprocess
import sys
import threading
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from elf_sections import NEW, change
from elf_sections import info as section_info
from elf_shards import TARGETS
from elf_shards import info as shard_info
from load_http import Handler

TARGET = "//pkg/trace/sampler:sampler_test"
EXE = DD / "bazel-bin/pkg/trace/sampler/sampler_test_/sampler_test"
STEPS = ("start", "grow1", "grow2", "grow3")
SHARDED = "--shards" in sys.argv
MODE = "shards" if SHARDED else "sections"
REFS = {
    r["step"]: r["outputs"][EXE.name]
    for r in map(json.loads, (ROOT.parent / f"{MODE}.jsonl").read_text().splitlines())
    if r["mode"] == MODE
}
FILES = (
    {name: "debug.reloc." + name for name in TARGETS}
    if SHARDED
    else dict(zip(NEW, ("debug.reloc", "pc.tables"), strict=True))
)
BLOBS = {REFS["start"][k] for k in FILES.values()}


def run(step, port):
    change(step)
    args = [
        RUNNER,
        "http",
        "--disk_cache=",
        f"--remote_cache=http://127.0.0.1:{port}",
        "--remote_instance_name=",
        "--remote_max_connections=4",
        "--remote_accept_cached",
        "--remote_upload_local_results",
        "--noremote_cache_async",
        "--noremote_cache_compression",
        "--strategy=GoDwarfRelocate=linux-sandbox",
        "--strategy=GoPCTables=linux-sandbox",
        "--execution_log_json_file=" + str(ROOT / (step + ".exec.json")),
    ]
    with (ROOT / (step + ".log")).open("w") as log:
        subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True)
    return (shard_info if SHARDED else section_info)(EXE, MODE)


def restore_file(backup, generated):
    if not generated.exists():
        backup.rename(generated)


def read_records():
    if SHARDED:
        records = []
        for name in TARGETS:
            data = Path(f"{EXE}.debug.refs.{name}").read_bytes()
            records.extend((name, data[i : i + 8]) for i in range(5, len(data), 8))
        return records
    data = Path(f"{EXE}.debug.refs").read_bytes()
    return [(TARGETS[data[i + 8] - 1], data[i : i + 8]) for i in range(4, len(data), 9)]


def probe():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.entries = {}
        server.trace = []
        server.wanted = REFS["start"][next(iter(FILES.values()))]
        server.additional = BLOBS
        server.wanted_actions = BLOBS
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        outputs = {}
        changes = {}
        prev = None
        try:
            for step in STEPS:
                with ExitStack() as stack:
                    for suffix in FILES.values():
                        path = Path(f"{EXE}.{suffix}")
                        backup = ROOT / (step + ".saved-" + suffix)
                        if path.is_symlink() or backup.exists():
                            raise ValueError("unexpected patch path")
                        generated = path.resolve()
                        if generated.exists():
                            if not generated.is_relative_to(
                                (DD / "bazel-out").resolve()
                            ):
                                raise ValueError("unexpected patch path")
                            generated.rename(backup)
                            stack.callback(restore_file, backup, generated)
                    outputs[step] = run(step, server.server_port)
                    refs = read_records()
                    if prev is not None:
                        if len(prev) != len(refs):
                            raise ValueError("unexpected record count")
                        counts = {}
                        for before, (name, record) in zip(prev, refs, strict=True):
                            if before != (name, record):
                                counts[name] = counts.get(name, 0) + 1
                        changes[step] = counts
                    prev = refs
        finally:
            restore()
            server.shutdown()
            thread.join()
            (ROOT / "changes.json").write_text(json.dumps(changes))
            (ROOT / "outputs.json").write_text(json.dumps(outputs))
            (ROOT / "http.json").write_text(json.dumps(server.trace))


def events(step):
    data = (ROOT / (step + ".exec.json")).read_text()
    decoder = json.JSONDecoder()
    selected = {}
    i = 0
    while i < len(data):
        if data[i].isspace():
            i += 1
            continue
        r, i = decoder.raw_decode(data, i)
        if r.get("targetLabel") != TARGET or r.get("mnemonic") not in NEW:
            continue
        (output,) = r["actualOutputs"]
        name = Path(output["path"]).name
        if name not in {f"{EXE.name}.{suffix}" for suffix in FILES.values()}:
            continue
        if name in selected:
            raise ValueError(name)
        selected[name] = {
            "key": r["digest"]["hash"],
            "strategy": r["runner"],
            "hit": r["cacheHit"],
            "patch": output["digest"]["hash"],
        }
    return selected


def verify():
    e = {s: events(s) for s in STEPS}
    outputs = json.loads((ROOT / "outputs.json").read_text())
    trace = json.loads((ROOT / "http.json").read_text())
    for s in STEPS:
        if outputs[s] != REFS[s]:
            raise ValueError(f"{s} differs from timed series")
    for action, suffix in FILES.items():
        name = EXE.name + "." + suffix
        a = e["start"][name]
        if a["hit"] or a["patch"] != REFS["start"][suffix]:
            raise ValueError(action)
        hits = downloads = 0
        for step in STEPS[1:]:
            b = e[step].get(name)
            # Bazel can retain the remote action metadata locally and
            # fetch the missing output without logging another spawn.
            same = REFS[step][suffix] == a["patch"]
            downloads += same
            if b is None:
                if not same or not hits:
                    raise ValueError((step, action, "unexpected missing spawn"))
                continue
            if (
                b["patch"] != REFS[step][suffix]
                or b["hit"] != (a["key"] == b["key"])
                or b["hit"] != same
            ):
                raise ValueError((step, action, "unexpected action result"))
            if b["hit"]:
                if b["strategy"] != "remote cache hit":
                    raise ValueError((step, action, "unexpected strategy"))
                hits += 1
        if not hits:
            raise ValueError(("missing HTTP recovery", action))
        for key, count in (
            ("/ac/" + a["key"], hits),
            ("/cas/" + a["patch"], downloads),
        ):
            put = [n for method, k, n in trace if k == key and method == "PUT"]
            get = [n for method, k, n in trace if k == key and method == "GET"]
            if len(put) != 1 or put[0] <= 0 or get != put * count:
                raise ValueError((key, put, get))
        print(
            action,
            "verified",
            hits,
            "AC hits and",
            downloads,
            "CAS downloads of",
            put[0],
            "bytes",
        )
    (ROOT / "evidence.json").write_text(
        json.dumps(
            {
                "events": e,
                "outputs": outputs,
                "http": trace,
                "changed_records": json.loads((ROOT / "changes.json").read_text()),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        probe()
    verify()
