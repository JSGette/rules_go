"""Revisit an older DWARF state with a new binary via Bazel's disk cache."""

import json
import subprocess
import sys
from pathlib import Path

from datadog import DD, ROOT, RUNNER, edit, restore, tests
from dwarf import digest, inspect_elf

DWARF_ACTIONS = ("GoLink", "GoDwarfCompress", "GoDwarfPack")


def run(label, cache, mode="cache", actions=DWARF_ACTIONS):
    bep = ROOT / (label + ".bep")
    log = ROOT / (label + ".log")
    with log.open("w") as out:
        subprocess.run(
            [
                str(RUNNER),
                mode,
                "--disk_cache=" + str(cache),
                "--build_event_publish_all_actions",
                "--execution_log_json_file=" + str(ROOT / (label + ".exec.json")),
                "--build_event_json_file=" + str(bep),
            ],
            check=True,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    result = {"step": label, "actions": []}
    for line in bep.read_text().splitlines():
        e = json.loads(line)
        a = e.get("action", {})
        if a.get("type") in actions:
            result["actions"].append(
                {
                    "type": a["type"],
                    "output": Path(e["id"]["actionCompleted"]["primaryOutput"]).name,
                    "strategy": a.get("strategy", ""),
                }
            )
        for f in e.get("namedSetOfFiles", {}).get("files", []):
            if f["name"].endswith("sampler_test_/sampler_test"):
                exe = DD.joinpath(*f["pathPrefix"], f["name"]).read_bytes()
                result["sha"] = digest(exe)
                result["sections"] = {
                    k: v for k, v in inspect_elf(exe).items() if ".debug_" in k
                }
    result["summary"] = [s for s in log.read_text().splitlines() if " processes:" in s]
    print(json.dumps(result), flush=True)
    return result


def main():
    subprocess.run(["git", "diff", "--exit-code", "HEAD"], check=True, cwd=DD)
    cache = ROOT / "disk"
    cache.mkdir()
    path, test = next((p, t) for p, t in tests.items() if p.parent.name == "sampler")
    head = "func " + test + "(t *testing.T) {"
    try:
        edit(path, head, head + '\n\tt.Log("incremental test edit 1")')
        a = run("a", cache)
        restore()
        b = run("b", cache)
        edit(path, head, head + '\n\tt.Log("incremental test edit 2")')
        c = run("c", cache)
        if (
            len({a["sha"], b["sha"], c["sha"]}) != 3
            or a["sections"] != c["sections"]
            or a["sections"] == b["sections"]
        ):
            raise ValueError("unexpected binary or section identity")
    finally:
        restore()


def read_events(actions=DWARF_ACTIONS):
    """Extract evidence without exporting environment variables and arguments."""
    decoder = json.JSONDecoder()
    table = {}
    for step in "abc":
        data = (ROOT / (step + ".exec.json")).read_text()
        i = 0
        table[step] = {}
        while i < len(data):
            if data[i].isspace():
                i += 1
                continue
            r, i = decoder.raw_decode(data, i)
            if r.get("targetLabel") != "//pkg/trace/sampler:sampler_test":
                continue
            name = r["mnemonic"]
            if name not in actions:
                continue
            if name in ("GoDwarfCompress", "GoRelocate"):
                name = Path(r["listedOutputs"][0]).name
            table[step][name] = {
                "strategy": r["runner"],
                "hit": r["cacheHit"],
                "action": r["digest"]["hash"],
                "outputs": {
                    Path(o["path"]).name: o["digest"]["hash"]
                    for o in r["actualOutputs"]
                },
            }
    return table


def verify():
    table = read_events()
    a, b, c = (table[k] for k in "abc")
    if len(a) != 7 or a.keys() != b.keys() or b.keys() != c.keys():
        raise ValueError("unexpected action set")
    for key in a:
        reused = key.endswith(".zlib")
        if (
            a[key]["hit"]
            or b[key]["hit"]
            or c[key]["hit"] != reused
            or (reused and c[key]["strategy"] != "disk cache hit")
            or a[key]["action"] == b[key]["action"]
            or (a[key]["action"] == c[key]["action"]) != reused
            or (a[key]["outputs"] == c[key]["outputs"]) != reused
        ):
            raise ValueError("unexpected reuse for " + key)
    (ROOT / "evidence.json").write_text(json.dumps(table, sort_keys=True, indent=2))


if __name__ == "__main__":
    if "--verify-only" not in sys.argv:
        main()
    verify()
