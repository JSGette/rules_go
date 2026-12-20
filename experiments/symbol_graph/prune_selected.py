"""Repeat the version edits with the same package selected in every binary."""

import json
import subprocess
import time

from datadog import DD, ROOT, RUNNER, edit, restore
from prune import SAMPLES, collect, compare, info, real, version

USERS = {
    "version_test": "version",
    "metrics_test": "metrics",
    "message_test": "logs/message",
}
PACKAGE = "github.com/DataDog/datadog-agent/pkg/version"


def build(mode, step):
    stem = ROOT / "selected" / (mode + "-" + step)
    bep = stem.with_suffix(".bep")
    with stem.with_suffix(".log").open("w") as log:
        begin = time.monotonic()
        subprocess.run(
            [str(RUNNER), mode, "--build_event_json_file=" + str(bep)],
            check=True,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        elapsed = round(time.monotonic() - begin, 4)
    row = collect(mode, step, elapsed, bep)
    if mode == "selected":
        targets = {}
        for name in sorted(USERS):
            exe = DD / "bazel-bin/pkg" / USERS[name] / (name + "_") / name
            cfg = exe.with_name(name + ".link.importcfg").read_text()
            prefix = "packagefile " + PACKAGE + "="
            (path,) = (
                line[len(prefix) :]
                for line in cfg.splitlines()
                if line.startswith(prefix)
            )
            archive = DD / path
            targets[name] = info(exe, "prune", archive)
        row["selected"] = targets
    print(mode, step, elapsed, row["counts"], flush=True)
    return row


def check_edit(row, previous):
    live = row["step"] == "live-version"
    expected = {
        "GoLinkShape": 3,
        "GoLinkReach": 0,
        "GoLinkProject": 3,
        "GoLink": 3 if live else 0,
    }
    for action, count in expected.items():
        if row["counts"].get(action, 0) != count:
            raise ValueError(f"unexpected {action} count in {row['step']}")
    for target, detail in row["selected"].items():
        prior = previous[target]
        if detail["binary"] != row["outputs"][target]["binary"]:
            raise ValueError(f"wrong output path for {target}")
        for key in ("archive", "shape", "mask", "projected", "binary"):
            changed = key == "archive" or (live and key in ("projected", "binary"))
            if (detail[key] != prior[key]) != changed:
                raise ValueError(f"unexpected {key} for {target} in {row['step']}")


def main():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    (ROOT / "selected").mkdir()
    reference = {
        r["step"]: r
        for r in map(json.loads, SAMPLES.read_text().splitlines())
        if r["mode"] == "stock"
    }
    previous = None
    try:
        for step in (
            "start",
            "version1",
            "version2",
            "version3",
            "reset-version",
            "live-version",
        ):
            if step == "live-version":
                original = "major, _ := strconv.ParseInt(parts[0], 10, 64)"
                edit(version, original, original.replace("10", "11"))
                reference[step] = build("stock", step)
            elif step == "reset-version":
                restore()
            elif step != "start":
                real(step)
            row = build("selected", step)
            compare({"stock": reference[step], "selected": row})
            if previous is not None:
                check_edit(row, previous)
            previous = row["selected"]
            with (ROOT / "selected.jsonl").open("a") as out:
                print(
                    json.dumps(
                        {"measured": row, "reference": reference[step]}, sort_keys=True
                    ),
                    file=out,
                )
    finally:
        restore()


if __name__ == "__main__":
    main()
