"""Recover reachability from an isolated Bazel HTTP cache after code growth."""

import json
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from dwarf import digest
from dwarf_blocks import grow
from load_http import Handler
from prune import fixture

TARGET = "//pkg/trace/sampler:sampler_test"
NAME = "sampler_test"
BASE = DD / "bazel-bin/pkg/trace/sampler/sampler_test_"
INIT = json.loads((ROOT.parent / "first.json").read_bytes())[NAME]
(SRC,) = [p for p in INIT if p.endswith("sampler_test.internal.a")]
MASK = INIT[SRC]["mask"]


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
        "--strategy=GoLinkReach=linux-sandbox",
        "--execution_log_json_file=" + str(ROOT / (label + ".exec.json")),
    ]
    with (ROOT / (label + ".log")).open("w") as log:
        subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True)
    (mapping,) = [
        item
        for item in json.loads((BASE / (NAME + ".reach.json")).read_bytes())
        if item["Source"] == SRC
    ]
    row = {
        k: digest((DD / v).read_bytes())
        for k, v in mapping.items()
        if k in ("Source", "Projected", "Mask", "Shape")
    }
    row["binary"] = digest((BASE / NAME).read_bytes())
    return DD / mapping["Mask"], row


def probe():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.entries = {}
        server.trace = []
        server.wanted = MASK
        server.additional = {item["mask"] for item in INIT.values()} | {
            digest(f"{len(INIT)}\n".encode()),
            digest(b""),
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        outputs = {}
        try:
            # First ensure a different graph is resident in Bazel's local cache.
            fixture(subset="TestNewServiceLookup")
            run("prime", server.server_port)
            restore()
            mask, outputs["base"] = run("base", server.server_port)
            if (
                outputs["base"]["Mask"] != MASK
                or mask.is_symlink()
                or not mask.resolve().is_relative_to((DD / "bazel-out").resolve())
            ):
                raise ValueError("unexpected baseline mask")
            backup = ROOT / "saved-mask"
            if backup.exists():
                raise ValueError("use a new probe directory")
            mask = mask.resolve()
            mask.rename(backup)
            try:
                grow(1)
                _, outputs["growth"] = run("growth", server.server_port)
            finally:
                if not mask.exists():
                    backup.rename(mask)
            restore()
            fixture(a=104, b=204, activate=True, subset="TestNewServiceLookup")
            _, outputs["switch"] = run("switch", server.server_port)
        finally:
            restore()
            server.shutdown()
            thread.join()
            (ROOT / "outputs.json").write_text(json.dumps(outputs, indent=2))
            (ROOT / "http.json").write_text(json.dumps(server.trace, indent=2))


def event(label):
    data = (ROOT / (label + ".exec.json")).read_text()
    decoder = json.JSONDecoder()
    selected = []
    i = 0
    while i < len(data):
        if data[i].isspace():
            i += 1
            continue
        row, i = decoder.raw_decode(data, i)
        if row.get("targetLabel") != TARGET or row["mnemonic"] != "GoLinkReach":
            continue
        archives = {
            o["path"]: o["digest"]["hash"]
            for o in row["inputs"]
            if o["path"].endswith(".a")
        }
        if set(archives).intersection(INIT) or any(
            p.endswith("~testmain.a") for p in archives
        ):
            raise ValueError("unexpected raw archive input")
        selected.append(
            {
                "key": row["digest"]["hash"],
                "hit": row["cacheHit"],
                "strategy": row["runner"],
                "shapes": {
                    k: v for k, v in archives.items() if k.endswith(".compact.a")
                },
                "outputs": {
                    Path(o["path"]).name: o["digest"]["hash"]
                    for o in row["actualOutputs"]
                },
            }
        )
    (reach,) = selected
    return reach


def verify():
    events = {step: event(step) for step in ("base", "growth", "switch")}
    rows = json.loads((ROOT / "outputs.json").read_bytes())
    refs = {
        r["step"]: r["outputs"][NAME]["binary"]
        for r in map(json.loads, (ROOT.parent / "prune.jsonl").read_text().splitlines())
        if r["mode"] == "stock"
    }
    a, b, c = events.values()
    if (
        a["hit"]
        or not b["hit"]
        or b["strategy"] != "remote cache hit"
        or c["hit"]
        or not (a["key"] == b["key"] != c["key"])
    ):
        raise ValueError("unexpected cache behavior")
    if (
        a["shapes"] != b["shapes"]
        or len(a["shapes"]) != len(INIT) + 1
        or a["outputs"] != b["outputs"]
        or MASK not in b["outputs"].values()
    ):
        raise ValueError("unexpected reachability inputs or masks")
    for step, ref in zip(events, ("start", "grow1", "switch")):
        if (
            rows[step]["binary"] != refs[ref]
            or rows[step]["Mask"] not in events[step]["outputs"].values()
        ):
            raise ValueError("result mismatch " + step)
    for k in rows["base"]:
        if (rows["base"][k] == rows["growth"][k]) != (k in ("Mask", "Shape")):
            raise ValueError("unexpected growth change " + k)
    trace = json.loads((ROOT / "http.json").read_bytes())
    for path in ("/ac/" + a["key"], "/cas/" + MASK):
        sizes = {method: size for method, key, size in trace if key == path}
        if sizes["PUT"] != sizes["GET"] or sizes["PUT"] <= 0:
            raise ValueError("inconsistent HTTP results")
    (ROOT / "evidence.json").write_text(
        json.dumps(
            {"events": events, "outputs": rows, "http": trace}, indent=2, sort_keys=True
        )
    )
    print("verified HTTP reachability recovery on growth and miss on call change")


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        probe()
    verify()
