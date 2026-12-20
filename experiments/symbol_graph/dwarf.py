"""Measure compression actions and verify logical ELF contents on Agent tests."""

import hashlib
import json
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

from datadog import DD, ROOT, RUNNER, restore
from slots import change

SECTIONS = ["info", "line", "frame", "loclists", "rnglists"]
ACTIONS = ["GoLink", "GoDwarfCompress", "GoDwarfPack"]
SAMPLES = ROOT / "dwarf.jsonl"


def digest(b):
    return hashlib.sha256(b).hexdigest()


def inspect_elf(data):
    """Compare every section except content IDs. Normalize compressed sections."""
    if data[:6] != b"\x7fELF\x02\x01":
        raise ValueError("expected little endian ELF64")
    off = struct.unpack_from("<Q", data, 40)[0]
    size, n, shstr = struct.unpack_from("<HHH", data, 58)
    if size != 64:
        raise ValueError("unexpected section table")
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, off + i * size) for i in range(n)
    ]
    names = sections[shstr]
    strings = data[names[4] : names[4] + names[5]]
    hashes = {}
    for i, (
        index,
        kind,
        flags,
        addr,
        start,
        length,
        link,
        info,
        align,
        entsize,
    ) in enumerate(sections):
        name = strings[index : strings.index(0, index)].decode()
        if name in (".note.gnu.build-id", ".note.go.buildid"):
            continue
        payload = data[start : start + length] if kind != 8 else b""
        if flags & 0x800:
            algorithm, length, align = struct.unpack_from("<QQQ", payload)
            if algorithm != 1:
                raise ValueError("expected ZLIB")
            payload = zlib.decompress(payload[24:])
            flags &= ~0x800
        if kind != 8 and len(payload) != length:
            raise ValueError(name)
        hashes[f"{i}-{name}"] = digest(
            struct.pack(
                "<IQQQIIQQ", kind, flags, addr, length, link, info, align, entsize
            )
            + payload
        )
    return hashes


previous = {}


def block_hits(key, data, size):
    """Potential reuse in the previous raw section, outside the build timer."""
    before = previous.get((key, size), set())
    current = set()
    hits = 0
    for start in range(0, len(data), size):
        block = data[start : start + size]
        ident = hashlib.sha256(block).digest()
        if ident in before:
            hits += len(block)
        current.add(ident)
    previous[key, size] = current
    return hits


def collect(mode, name, bep, wall):
    row = {"mode": mode, "name": name, "wall": wall, "binaries": {}, "executed": []}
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
            row["cpu"] = {
                a["mnemonic"]: round(
                    sum(
                        float(a.get(k, "0s").removesuffix("s"))
                        for k in ("userTime", "systemTime")
                    ),
                    4,
                )
                for a in actions
                if a["mnemonic"] in ACTIONS
            }
        if e.get("action", {}).get("type") == "GoDwarfCompress":
            row["executed"].append(
                Path(
                    e["id"].get("actionCompleted", {}).get("primaryOutput", "unknown")
                ).name
            )
        for f in e.get("namedSetOfFiles", {}).get("files", []):
            p = f["name"]
            if not (p.endswith("_test") and "_test_/" in p):
                continue
            exe = DD.joinpath(*f["pathPrefix"], p)
            data = exe.read_bytes()
            binary = {
                "sha": digest(data),
                "size": len(data),
                "sections": inspect_elf(data),
            }
            if f.get("digest") and f["digest"] != binary["sha"]:
                raise ValueError(p)
            if mode in ("cache", "blocks"):
                raw = {}
                inputs = SECTIONS
                suffix = ".zlib"
                if mode == "blocks":
                    inputs = [f"{s}.part{i}" for s in SECTIONS for i in range(6)]
                    suffix = ".deflate"
                for section in inputs:
                    path = Path(str(exe) + ".debug_" + section)
                    part = path.read_bytes()
                    raw[section] = {
                        "digest": digest(part),
                        "size": len(part),
                        "hits4k": block_hits(path.name, part, 4096),
                        "hits64k": block_hits(path.name, part, 65536),
                        "compressed": Path(str(path) + suffix).stat().st_size,
                    }
                binary["raw"] = raw
                binary["compact"] = Path(str(exe) + ".dwarf.elf").stat().st_size
            row["binaries"][exe.name] = binary
    if len(row["binaries"]) != 6:
        raise ValueError("missing outputs")
    with SAMPLES.open("a") as out:
        print(json.dumps(row, sort_keys=True), file=out)
    print(
        mode,
        name,
        wall,
        [row["counts"].get(a, 0) for a in ACTIONS],
        row["cpu"],
        flush=True,
    )


def run(mode, name):
    out = ROOT / mode
    out.mkdir(exist_ok=True, parents=True)
    bep = out / (name + ".bep")
    with (out / (name + ".log")).open("w") as stream:
        start = time.monotonic()
        subprocess.run(
            [
                str(RUNNER),
                mode,
                "--build_event_publish_all_actions",
                "--build_event_json_file=" + str(bep),
            ],
            check=True,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
        elapsed = round(time.monotonic() - start, 4)
    collect(mode, name, bep, elapsed)


def measure(modes):
    def series(name, i):
        for m in modes if i % 2 == 0 else modes[::-1]:
            run(m, name)

    series("start", 0)
    for case in ("hot", "unused", "single", "all", "body"):
        if case in ("single", "all", "body"):
            restore()
            series("reset-" + case, 0)
        for i in range(1, 2 if case == "body" else 4):
            name = case + str(i) if case != "body" else case
            change(name)
            series(name, i)
    restore()


if __name__ == "__main__":
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    try:
        for modes in sys.argv[1:]:
            measure(modes.split(","))
    finally:
        restore()
