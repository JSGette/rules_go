"""Recover a Go object or host ELF from HTTP AC/CAS across a live edit."""

import json
import stat
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from dwarf import digest
from dwarf_blocks import grow
from load_http import Handler
from template import info, iterations

ELF = "--elf" in sys.argv
CONSTANTS = ELF or "--constants" in sys.argv
MODE = "elf" if ELF else ("const" if CONSTANTS else "template")
ACTION = "GoHostLink" if ELF else "GoPrelink"
BLOB = "host_elf" if ELF else "object"
TARGET = "//pkg/trace/sampler:sampler_test"
NAME = "sampler_test"
BASE = DD / "bazel-bin/pkg/trace/sampler/sampler_test_"
INIT = json.loads((ROOT.parent / "cold.json").read_bytes())[MODE]["outputs"][NAME]
TREE = BASE / (NAME + (".host.elf" if ELF else ".prelink"))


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
        "--strategy=GoPrelink=linux-sandbox",
        "--strategy=GoHostLink=linux-sandbox",
        "--execution_log_json_file=" + str(ROOT / (label + ".exec.json")),
    ]
    with (ROOT / (label + ".log")).open("w") as log:
        subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True)
    if CONSTANTS:
        if ELF:
            from template_elf import info as inspect_constants
        else:
            from template_constants import info as inspect_constants

        row = inspect_constants(BASE / NAME, MODE)
        dump = subprocess.run(
            ["readelf", "--debug-dump=info", str(BASE / NAME)],
            capture_output=True,
            check=True,
        )
        suffix = b"sampler.maxCatalogEntries"
        pos = dump.stdout.find(suffix)
        block = dump.stdout[pos : pos + 512].splitlines()
        if pos < 0 or len(block) < 3 or b"DW_AT_const_value" not in block[2]:
            raise ValueError("unexpected constant record")
        row["debug_value"] = int(block[2].rsplit(b":", 1)[1])
        return row
    return info(BASE / NAME, MODE)


def move_tree(src, dst):
    # Bazel removes owner write access. Renaming a directory across
    # parents updates ".." and requires write permission on Linux.
    mode = stat.S_IMODE(src.stat().st_mode)
    src.chmod(mode | stat.S_IWUSR)
    try:
        src.rename(dst)
    except OSError:
        src.chmod(mode)
        raise
    dst.chmod(mode)


def probe():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.entries = {}
        server.trace = []
        server.wanted = INIT["host_layout" if ELF else "layout"]
        server.tree_member = INIT[BLOB]
        server.max_blob = 128 * 1024 * 1024
        server.additional = {digest(b""), INIT[BLOB]}
        if not ELF:
            server.additional.update(digest(p.read_bytes()) for p in TREE.iterdir())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        outputs = {}
        try:
            grow(2)
            run("prime", server.server_port)
            restore()
            outputs["base"] = run("base", server.server_port)
            backup = ROOT / "saved-tree"
            if (
                TREE.is_symlink()
                or not TREE.resolve().is_relative_to((DD / "bazel-out").resolve())
                or backup.exists()
            ):
                raise ValueError("unexpected tree path")
            tree = TREE.resolve()
            move_tree(tree, backup)
            try:
                if CONSTANTS:
                    from template_constants import limit

                    limit(5001)
                else:
                    iterations(1)
                outputs["edit"] = run("edit", server.server_port)
            finally:
                if not tree.exists():
                    move_tree(backup, tree)
            restore()
            if CONSTANTS:
                limit(8192)
            else:
                grow(1)
            outputs["change"] = run("change", server.server_port)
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
        if row.get("targetLabel") != TARGET or row["mnemonic"] != ACTION:
            continue
        archives = {
            o["path"]: o["digest"]["hash"]
            for o in row["inputs"]
            if o["path"].endswith(".a")
        }
        if any(
            p.endswith(("sampler_test.internal.a", ".normalized.a")) for p in archives
        ):
            raise ValueError("unexpected raw archive input")
        if ELF and any(
            o["path"].endswith((".instructions", ".dwarf.patch", ".dwarf.values"))
            for o in row["inputs"]
        ):
            raise ValueError("unexpected patch input")
        selected.append(
            {
                "key": row["digest"]["hash"],
                "hit": row["cacheHit"],
                "strategy": row["runner"],
                "shapes": {
                    k: v for k, v in archives.items() if k.endswith(".template.a")
                },
                "outputs": {
                    Path(o["path"]).name: o["digest"]["hash"]
                    for o in row["actualOutputs"]
                },
            }
        )
    (event,) = selected
    return event


def verify():
    events = {step: event(step) for step in ("base", "edit", "change")}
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
        len(a["shapes"]) != (0 if ELF else 1)
        or a["shapes"] != b["shapes"]
        or a["outputs"] != b["outputs"]
    ):
        raise ValueError("unexpected template inputs or outputs")
    steps = (
        ("start", "limit1", "width") if CONSTANTS else ("start", "iterations1", "grow1")
    )
    if CONSTANTS and (
        [rows[k]["debug_value"] for k in events] != [5000, 5001, 8192]
        or rows["base"]["dwarf"] == rows["edit"]["dwarf"]
    ):
        raise ValueError("DWARF patch was not applied correctly")
    for step, ref in zip(events, steps):
        if rows[step]["binary"] != refs[ref]:
            raise ValueError("mismatch " + step)
    for k in ("archive", "shape", "object", "layout", "patch", "binary"):
        if (rows["base"][k] == rows["edit"][k]) != (k in ("shape", "object", "layout")):
            raise ValueError(k)
    if ELF and (
        rows["base"]["host_elf"] != rows["edit"]["host_elf"]
        or rows["base"]["host_debug"] == rows["edit"]["host_debug"]
    ):
        raise ValueError("unexpected ELF template reuse")
    trace = json.loads((ROOT / "http.json").read_bytes())
    for path in ("/ac/" + a["key"], "/cas/" + INIT[BLOB]):
        sizes = {method: size for method, key, size in trace if key == path}
        if sizes["PUT"] != sizes["GET"] or sizes["PUT"] <= 0:
            raise ValueError("missing AC/CAS transfer")
    (ROOT / "evidence.json").write_text(
        json.dumps(
            {"events": events, "outputs": rows, "http": trace}, indent=2, sort_keys=True
        )
    )
    print(
        f"verified AC hit and {BLOB} retrieval, miss on width change"
        if CONSTANTS
        else "verified AC hit and go.o retrieval on a live edit, miss on growth"
    )


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        probe()
    verify()
