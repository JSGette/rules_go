"""Repeat the active edits with both pipelines using local execution."""

import json
import subprocess

from datadog import DD, ROOT, restore
from dwarf import change
from dwarf_blocks import grow, save
from relocations import LINK, SAMPLES, run


def main():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    reference = ROOT.parent / "relocs.jsonl"
    if SAMPLES.exists() or not reference.exists():
        raise ValueError("use a fresh child directory of the main series")
    flags = ["--strategy=" + k + "=local" for k in LINK]

    def pair(step, i):
        for m in ["padded", "stock"] if i % 2 == 0 else ["stock", "padded"]:
            run(m, step, *flags)

    try:
        pair("start", 0)
        for i in range(1, 4):
            change("all" + str(i))
            pair("all" + str(i), i)
        restore()
        pair("reset-body", 0)
        for i in range(1, 4):
            if i == 1:
                change("body")
            else:
                grow(i)
            pair("body" + str(i), i + 1)
    finally:
        restore()
    refs = {
        (r["mode"], r["step"]): r["outputs"]
        for r in map(json.loads, reference.read_text().splitlines())
    }
    times = []
    for r in map(json.loads, SAMPLES.read_text().splitlines()):
        m, step = r["mode"], r["step"]
        outputs = r["outputs"]
        for k, b in outputs.items():
            if b["sha"] != refs[m, step][k]["sha"]:
                raise ValueError(f"{m} {step} {k} executable mismatch")
        times.append(
            {
                "mode": m,
                "step": step,
                "wall": r["wall"],
                "cpu": round(sum(r["cpu"].values()), 4),
                **{k: r["counts"].get(k, 0) for k in LINK},
            }
        )
    save("local.csv", times)


if __name__ == "__main__":
    main()
