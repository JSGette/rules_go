"""Recover a deferred rel32 patch after adding a branch to sampler."""

import json
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from dwarf import digest
from elf_slots import change, info
from load_http import Handler

TARGET = "//pkg/trace/sampler:sampler_test"
EXE = DD / "bazel-bin/pkg/trace/sampler/sampler_test_/sampler_test"
STEPS = ("start", "grow1")
REFS = {
    r["step"]: r["outputs"][EXE.name]
    for r in map(json.loads, (ROOT.parent / "slots.jsonl").read_text().splitlines())
    if r["mode"] == "local"
}
PATCH = REFS["start"]["plans"][0]["patch"]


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
        "--strategy=GoRelocate=linux-sandbox",
        "--execution_log_json_file=" + str(ROOT / (step + ".exec.json")),
    ]
    with (ROOT / (step + ".log")).open("w") as log:
        subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True)
    result = info(EXE, "local")
    # Retain hashes of the prelink sections to explain host cache misses.
    obj = Path(f"{EXE}.prelink") / "go.o"
    data = obj.read_bytes()
    result["sections"] = {}
    for line in subprocess.check_output(["readelf", "-SW", str(obj)]).splitlines():
        if b"] ." not in line:
            continue
        name, kind, _, offset, size, *_ = line.split(b"]", 1)[1].split()
        if kind == b"NOBITS":
            continue
        start, n = int(offset, 16), int(size, 16)
        result["sections"][name.decode()] = {
            "bytes": n,
            "hash": digest(data[start : start + n]),
        }
    return result


def probe():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.entries = {}
        server.trace = []
        server.wanted = PATCH
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        outputs = {}
        try:
            path = Path(f"{EXE}.reloc0.patch")
            for step in STEPS:
                backup = ROOT / (step + ".saved-patch")
                if path.is_symlink() or backup.exists():
                    raise ValueError("unexpected patch path")
                generated = path.resolve()
                if generated.exists():
                    if not generated.is_relative_to((DD / "bazel-out").resolve()):
                        raise ValueError("unexpected patch path")
                    generated.rename(backup)
                try:
                    outputs[step] = run(step, server.server_port)
                finally:
                    if backup.exists() and not generated.exists():
                        backup.rename(generated)
        finally:
            restore()
            server.shutdown()
            thread.join()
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
        if r.get("targetLabel") != TARGET or r.get("mnemonic") != "GoRelocate":
            continue
        (output,) = r["actualOutputs"]
        name = Path(output["path"]).name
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
    for s in STEPS:
        for k in ("binary", "host", "plans"):
            if outputs[s][k] != REFS[s][k]:
                raise ValueError((s, k))
    path = EXE.name + ".reloc0.patch"
    a, b = [e[s][path] for s in STEPS]
    if (
        a["hit"]
        or not b["hit"]
        or b["strategy"] != "remote cache hit"
        or a["key"] != b["key"]
        or a["patch"] != PATCH
        or b["patch"] != PATCH
    ):
        raise ValueError("unexpected non-local plan result")
    trace = json.loads((ROOT / "http.json").read_text())
    for key in ("/ac/" + a["key"], "/cas/" + PATCH):
        sizes = {method: n for method, k, n in trace if k == key}
        if sizes["PUT"] != sizes["GET"] or sizes["PUT"] <= 0:
            raise ValueError(key)
    (ROOT / "evidence.json").write_text(
        json.dumps({"events": e, "outputs": outputs, "http": trace}, indent=2)
    )
    print("verified HTTP AC and CAS recovery of non-local rel32 writes")


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        probe()
    verify()
