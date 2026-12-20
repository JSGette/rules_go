"""Preserve real GoPrelink outputs from the six-way sharded control."""

import shutil
import subprocess

from datadog import DD, ROOT, restore
from dwarf import digest
from elf_sections import run
from elf_shards import TARGETS, info
from elf_slots import change


def capture():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], cwd=DD, check=True)
    if (ROOT / "inputs").exists():
        raise ValueError("use a new results directory")
    try:
        for step in (
            "start",
            "grow1",
            "grow2",
            "grow3",
            "reset2",
            "calls1",
            "calls2",
            "calls3",
            "reset",
        ):
            change(step)
            row = run("shards", step, info, ROOT / "capture.jsonl")
            if step.startswith("reset"):
                continue
            out = ROOT / "inputs" / step
            out.mkdir(parents=True)
            for exe in (DD / "bazel-bin/pkg").rglob("*_test.debug.refs.info"):
                name = exe.name.split(".")[0]
                if name not in row["outputs"] or (
                    step.startswith("grow") and name != "sampler_test"
                ):
                    continue
                for target in TARGETS:
                    for kind in ("refs", "bases"):
                        key = f"debug.{kind}.{target}"
                        f = exe.with_name(f"{name}.{key}")
                        shutil.copyfile(f, out / f.name)
                        if (
                            digest((out / f.name).read_bytes())
                            != row["outputs"][name][key]
                        ):
                            raise ValueError(f)
            if len(list(out.iterdir())) != (12 if step.startswith("grow") else 72):
                raise ValueError(step)
    finally:
        restore()


if __name__ == "__main__":
    capture()
