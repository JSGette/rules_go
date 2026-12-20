"""Recover all six dependency snapshots through a loopback Bazel HTTP cache."""

import json
import subprocess
import threading
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from dwarf import digest
from elf_slots import change
from load_http import Handler
from prelink_phase import SERIES, winner


def binaries():
    result = {}
    base = (DD / "bazel-out").resolve()
    for line in (ROOT / "phase/cold_check.bep").read_text().splitlines():
        for f in json.loads(line).get("namedSetOfFiles", {}).get("files", []):
            if "_test_/" in f["name"] and f["name"].endswith("_test"):
                exe = DD.joinpath(*f["pathPrefix"], f["name"]).resolve()
                if not exe.is_relative_to(base):
                    raise ValueError(exe)
                result[exe.name] = exe
    if len(result) != 6:
        raise ValueError("run --cold-checks first")
    return result


def put_back(path, backup):
    if not path.exists():
        backup.rename(path)
    else:
        backup.unlink()


def probe():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    setting = winner()
    kind = setting.split(":")[0][5:]
    exes = binaries()
    files = {k: Path(f"{p}.preload.{kind}") for k, p in exes.items()}
    for p in files.values():
        if p.is_symlink() or not p.is_file():
            raise ValueError(p)
    indexes = {k: digest(p.read_bytes()) for k, p in files.items()}
    targets = {
        r["step"]: r["outputs"]
        for r in map(json.loads, SERIES.read_text().splitlines())
        if r["mode"] == "phase"
    }
    report = {"indexes": indexes, "steps": {}}
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.entries = {}
        server.trace = []
        server.wanted = next(iter(indexes.values()))
        server.additional = server.wanted_actions = set(indexes.values())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for step in ("start", "grow1", "calls1"):
                change(step)
                mark = len(server.trace)
                with ExitStack() as stack:
                    for p in files.values():
                        backup = ROOT / (p.name + ".saved")
                        if backup.exists() or p.is_symlink():
                            raise ValueError(p)
                        p.rename(backup)
                        stack.callback(put_back, p, backup)
                    args = [
                        RUNNER,
                        "phase",
                        "--define=GO_PRELINK=" + setting,
                        f"--remote_cache=http://127.0.0.1:{server.server_port}",
                        "--disk_cache=",
                        "--remote_download_outputs=all",
                        "--remote_instance_name=",
                        "--remote_max_connections=4",
                        "--remote_accept_cached",
                        "--remote_upload_local_results",
                        "--noremote_cache_async",
                        "--noremote_cache_compression",
                        "--strategy=GoPrelinkIndex=linux-sandbox",
                    ]
                    with (ROOT / ("http-" + step + ".log")).open("w") as log:
                        subprocess.run(
                            args, stdout=log, stderr=subprocess.STDOUT, check=True
                        )
                    if {k: digest(p.read_bytes()) for k, p in files.items()} != indexes:
                        raise ValueError(("changed index", step))
                    hashes = {k: digest(p.read_bytes()) for k, p in exes.items()}
                    if hashes != {k: r["binary"] for k, r in targets[step].items()}:
                        raise ValueError(("changed ELF", step))
                    report["steps"][step] = {
                        "trace": server.trace[mark:],
                        "binary": hashes,
                    }
        finally:
            restore()
            server.shutdown()
            thread.join()
            (ROOT / "http.json").write_text(json.dumps(report, sort_keys=True))
    actions = set()
    for step, record in report["steps"].items():
        method = "PUT" if step == "start" else "GET"
        paths = {path for verb, path, _ in record["trace"] if verb == method}
        ac = {p for p in paths if p.startswith("/ac/")}
        cas = {p for p in paths if p.startswith("/cas/")}
        if cas != {"/cas/" + d for d in indexes.values()}:
            raise ValueError(("incomplete CAS transfer", step))
        if step == "start":
            actions = ac
        if len(actions) != 6 or (step == "grow1" and ac != actions):
            raise ValueError(("unexpected AC entries", step))
        print(step, method, len(ac), "action results and", len(cas), "blobs")


if __name__ == "__main__":
    probe()
