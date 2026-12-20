"""Check that a dead edit preserves the final GoLink AC key."""

import json
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from datadog import DD, ROOT, RUNNER, edit, restore
from dwarf import digest
from load_http import Handler
from prune import fixture, info, real, version

LOCAL = "--local-archives" in sys.argv
TARGET = "//pkg/logs/message:message_test" if LOCAL else "//pkg/util/sort:sort_test"
PACKAGE, BINARY = TARGET[2:].split(":")
STEPS = ("start", "version1", "parse1") if LOCAL else ("seed", "dead1", "live1")


def run(label, port):
    args = [
        str(RUNNER),
        "http",
        "--disk_cache=",
        f"--remote_cache=http://127.0.0.1:{port}",
        "--remote_instance_name=",
        "--remote_max_connections=4",
        "--remote_accept_cached",
        "--remote_upload_local_results",
        "--noremote_cache_async",
        "--noremote_cache_compression",
        "--strategy=GoLink=linux-sandbox",
        "--execution_log_json_file=" + str(ROOT / (label + ".exec.json")),
    ]
    with (ROOT / (label + ".log")).open("w") as log:
        subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True)
    exe = DD / "bazel-bin" / PACKAGE / (BINARY + "_") / BINARY
    if LOCAL:
        files = json.loads(exe.with_name(BINARY + ".reach.json").read_bytes())
        (dep,) = [
            item
            for item in files
            if item["Active"] and item["Source"].endswith("/pkg/version/version.a")
        ]

        def sha(path):
            return digest((DD / path).read_bytes())

        return exe, {
            "binary": digest(exe.read_bytes()),
            "archive": sha(dep["Source"]),
            "projected": sha(dep["Projected"]),
            "inputs": {item["Projected"]: sha(item["Projected"]) for item in files},
            "sources": [item["Source"] for item in files],
        }

    return exe, info(exe, "prune")


def read(label):
    data = (ROOT / (label + ".exec.json")).read_text()
    decoder = json.JSONDecoder()
    selected = {}
    pos = 0
    while pos < len(data):
        if data[pos].isspace():
            pos += 1
            continue
        r, pos = decoder.raw_decode(data, pos)
        name = r["mnemonic"]
        if not name.startswith("GoLink") or r.get("targetLabel") != TARGET:
            continue
        if LOCAL and name != "GoLink":
            continue
        if name in selected:
            raise ValueError("duplicate " + name)
        selected[name] = {
            "action": r["digest"]["hash"],
            "hit": r["cacheHit"],
            "strategy": r["runner"],
            "outputs": {
                Path(o["path"]).name: o["digest"]["hash"] for o in r["actualOutputs"]
            },
            "archive_inputs": {
                (o["path"] if LOCAL else Path(o["path"]).name): o["digest"]["hash"]
                for o in r["inputs"]
                if o["path"].endswith(
                    ".a" if LOCAL else (".internal.a", ".project.a", ".shape.a")
                )
            },
        }
    return selected


def reference():
    return {
        r["step"]: r["outputs"][BINARY]["binary"]
        for r in map(json.loads, (ROOT.parent / "prune.jsonl").read_text().splitlines())
        if r["mode"] == "stock"
    }


def probe():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    wanted = reference()[STEPS[0]]
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.entries = {}
        server.trace = []
        server.wanted = wanted
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        outputs = {}
        try:
            if not LOCAL:
                fixture(subset="TestInsertionSort")
            exe, outputs["seed"] = run("seed", server.server_port)
            if outputs["seed"]["binary"] != wanted:
                raise ValueError("wrong binary before edit")
            if exe.is_symlink() or not exe.resolve().is_relative_to(
                (DD / "bazel-out").resolve()
            ):
                raise ValueError(exe)
            backup = ROOT / "saved-test"
            if backup.exists():
                raise ValueError("use a new probe directory")
            exe = exe.resolve()
            exe.rename(backup)
            try:
                if LOCAL:
                    real("version1")
                else:
                    fixture(b=202, subset="TestInsertionSort")
                _, outputs["dead"] = run("dead", server.server_port)
            finally:
                if not exe.exists():
                    backup.rename(exe)
            if LOCAL:
                old = "major, _ := strconv.ParseInt(parts[0], 10, 64)"
                edit(version, old, old.replace("10", "11"))
            else:
                fixture(a=102, b=202, subset="TestInsertionSort")
            _, outputs["live"] = run("live", server.server_port)
        finally:
            restore()
            server.shutdown()
            thread.join()
            (ROOT / "http.json").write_text(json.dumps(server.trace, indent=2))
            (ROOT / "outputs.json").write_text(json.dumps(outputs, indent=2))


def verify():
    events = {step: read(step) for step in ("seed", "dead", "live")}
    rows = json.loads((ROOT / "outputs.json").read_text())
    refs = reference()
    a, b, c = (events[s]["GoLink"] for s in ("seed", "dead", "live"))
    if a["hit"] or not b["hit"] or b["strategy"] != "remote cache hit" or c["hit"]:
        raise ValueError("unexpected GoLink cache behavior")
    if a["action"] != b["action"] or c["action"] == b["action"]:
        raise ValueError("wrong action keys")
    for step, ref in zip(("seed", "dead", "live"), STEPS):
        row = rows[step]
        link = events[step]["GoLink"]
        if link["outputs"][BINARY] != row["binary"] or row["binary"] != refs[ref]:
            raise ValueError("different binary " + step)
        if LOCAL:
            inputs = link["archive_inputs"]
            if set(inputs).intersection(row["sources"]) or any(
                inputs.get(k) != v for k, v in row["inputs"].items()
            ):
                raise ValueError("unexpected local archive inputs")
            # Retain only projected archive paths in the exported evidence.
            link["archive_inputs"] = {k: inputs[k] for k in row["inputs"]}
        elif link["archive_inputs"] != {BINARY + ".project.a": row["projected"]}:
            raise ValueError("wrong final inputs " + step)
    if (
        rows["seed"]["archive"] == rows["dead"]["archive"]
        or rows["dead"]["projected"] != rows["seed"]["projected"]
        or rows["live"]["projected"] == rows["dead"]["projected"]
    ):
        raise ValueError("invalid projection")
    trace = json.loads((ROOT / "http.json").read_text())
    for key in ("/ac/" + a["action"], "/cas/" + refs[STEPS[0]]):
        sizes = {method: size for method, path, size in trace if path == key}
        if sizes["PUT"] != sizes["GET"]:
            raise ValueError("HTTP mismatch")
    (ROOT / "evidence.json").write_text(
        json.dumps(
            {"events": events, "outputs": rows, "http": trace}, indent=2, sort_keys=True
        )
    )
    print("Verified remote GoLink hit after dead edit and miss after live edit")


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        probe()
    verify()
