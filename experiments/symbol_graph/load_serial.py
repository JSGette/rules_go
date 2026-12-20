"""Measure the SDK Loadlib phase with one Bazel job, outside the main series."""

import json
import re
import subprocess

from datadog import DD, ROOT, RUNNER, restore
from dwarf import change, digest
from dwarf_blocks import save
from load_symbols import MODES, REPLAY, SAMPLES, metrics, timings


def main():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    reference = {
        r["step"]: r["outputs"]
        for r in map(json.loads, SAMPLES.read_text().splitlines())
        if r["mode"] == "stock"
    }
    dest = ROOT / "serial"
    dest.mkdir()
    rows = []
    try:
        for i in range(1, 4):
            step = "all" + str(i)
            change(step)
            for mode in MODES[:0:-1] if i % 2 else MODES[1:]:
                name = mode + "-" + step
                log = dest / (name + ".log")
                bep = dest / (name + ".bep")
                with log.open("w") as out:
                    subprocess.run(
                        [
                            str(RUNNER),
                            mode,
                            "--jobs=1",
                            "--@rules_go//go/config:gc_linkopts=-benchmark=cpu",
                            "--build_event_json_file=" + str(bep),
                        ],
                        check=True,
                        stdout=out,
                        stderr=subprocess.STDOUT,
                    )
                binaries = {}
                for line in bep.read_text().splitlines():
                    for f in (
                        json.loads(line).get("namedSetOfFiles", {}).get("files", [])
                    ):
                        if "_test_/" in f["name"] and f["name"].endswith("_test"):
                            p = DD.joinpath(*f["pathPrefix"], f["name"])
                            binaries[p.name] = digest(p.read_bytes())
                if binaries != {k: v["sha"] for k, v in reference[step].items()}:
                    raise ValueError(f"{name} binary mismatch")
                results = re.findall(
                    r"BenchmarkLoadlib\s+1\s+(\d+) ns/op\s+(\d+) B/op\s+(\d+) allocs/op",
                    log.read_text(),
                )
                counts, cpu = metrics(bep)
                observed = timings(log)
                if counts.get("GoLink") != 6 or len(results) != 6 or len(observed) != 6:
                    raise ValueError(f"expected six links {name}")
                elapsed, size, allocs = (
                    sum(map(int, col)) for col in zip(*results, strict=True)
                )
                rows.append(
                    {
                        "mode": mode,
                        "step": step,
                        "loadlib_ms": round(elapsed / 1e6, 3),
                        "loadlib_bytes": size,
                        "loadlib_allocations": allocs,
                        "loadsyms_ms": round(
                            sum(v["ns"] for v in observed.values()) / 1e6, 3
                        ),
                        "setup_ms": round(
                            sum(v["setup_ns"] for v in observed.values()) / 1e6, 3
                        ),
                        "link_cpu": cpu["GoLink"],
                    }
                )
                if REPLAY:
                    for key in ("cpu", "setup_cpu"):
                        rows[-1]["loadsyms_" + key + "_ms"] = round(
                            sum(v[key + "_ns"] for v in observed.values()) / 1e6, 3
                        )
                print(rows[-1], flush=True)
    finally:
        restore()
    save("serial.csv", rows)


if __name__ == "__main__":
    main()
