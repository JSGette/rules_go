"""Record cold runs before editing any source files."""

import json
import os
from pathlib import Path

from load_symbols import MODES, ROOT, digest, index_info, metrics, timings


def cold(mode):
    base = Path(os.environ["BASES"]) / ("ob-rp-" + mode) / "execroot/_main/bazel-out"
    paths = {
        p.name: p
        for p in base.glob("*/bin/pkg/**/*_test_/*_test")
        if ".runfiles/" not in str(p) and p.is_file()
    }
    if len(paths) != 6:
        raise ValueError(f"{mode} found {sorted(paths)}")
    p = ROOT / mode
    counts, cpu = metrics(p / "cold.bep")
    row = {
        "wall": float((p / "cold.wall").read_text()),
        "counts": counts,
        "cpu": cpu,
        "timings": timings(p / "cold.log"),
        "sha": {k: digest(f.read_bytes()) for k, f in paths.items()},
    }
    if mode != "stock":
        row["symbols"] = {
            k: json.loads(Path(str(f) + ".load.json").read_text())
            for k, f in paths.items()
        }
        name = "stdlib.replayidx" if mode == "replay" else "stdlib.loadidx"
        action = "GoStdlibLoadReplay" if mode == "replay" else "GoStdlibLoadIndex"
        (idx,) = base.glob("*/bin/external/*/stdlib_/" + name)
        row["index"] = index_info(idx.read_bytes())
        assert counts[action] == 1 and len(row["timings"]) == 6
    print(mode, row["wall"], row["counts"], row["cpu"], row.get("index"))
    return row


if __name__ == "__main__":
    rows = {m: cold(m) for m in MODES}
    for mode, r in rows.items():
        assert r["sha"] == rows["stock"]["sha"], mode
    if "replay" in rows:
        values = rows["replay"]["symbols"]
        print(
            "replay",
            {k: sum(r[k] for r in values.values()) for k in values["sampler_test"]},
        )
    (ROOT / "cold.json").write_text(json.dumps(rows, indent=2, sort_keys=True))
