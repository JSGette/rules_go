# Automatic selection of local archives

[Measurements on Agent](LOCAL_RESULTS.md) · [Single archive prototype](PRUNE.md)

Use `--features=go_link_prune_local` on Linux amd64 with the Go 1.26.10
SDK. The feature is off by default. It takes precedence over the manual
selector if both experiments are enabled. The ordinary final Go linker
is unchanged. Starlark declares the action graph. An SDK linker overlay
reads Go objects and computes reachability.

## What Bazel shares

* Each configured archive can provide a GoLinkShape file. It depends
  only on the compiled archive and the overlay tool. Consumers can reuse
  it across binaries, including ones with different sets of live symbols.
  Bazel only runs the action when the output is requested.
* The link rule selects dependencies from the same Bazel repository as
  the executable. It leaves the main archive, other repositories and
  providers without shape support alone. Different configurations of
  the same package keep their own shapes.
* GoLinkMap takes the existing GoLinkPlan outputs and a deterministic list
  of archive paths. It rewrites exact packagefile paths for the reachability
  pass and the final link. It also remaps the unused input lists. Archive
  contents never enter this action. A path cannot be both used and skipped.
* One GoLinkReach runs per executable. It uses the SDK's deadcode pass
  and emits an independent mask per archive. It identifies object members
  by archive path and byte offset. Each mask contains its own shape
  digest and an ordered subset of eligible dead text ranges. An excluded
  archive receives an explicit skipped marker without reading its shape.
* One GoLinkProject per archive and consumer reads just the original and
  its mask. An omitted archive produces an empty file absent from the
  import configuration. Otherwise the action checks the mask and replaces
  only the dead instructions with zeros.
* GoLink consumes the projections. The selected original archives drop
  out of its Go archive inputs. Overlapping tool, native and stamping
  inputs remain declared. The existing final linker still performs all
  its own work whenever this action misses.

A source edit can change one shape, invalidate reachability in multiple
links and still leave most masks unchanged. Bazel can then reuse those
projections. Sharing a single mask across binaries would be incorrect.
The same definition may be live in one executable and dead in another.

## Costs and scope

The [single archive safety limits](PRUNE.md#safety-boundary-of-the-experiment)
still apply. Shapes and active projections are full-sized. Header bytes,
metadata, size changes, inline copies and relocations remain visible in
the shape. A graph change still requires a new SDK pass. Project actions
scale with the number of archive and consumer pairs. This is a cost for
cold builds and for remote caches. The experiment does not predict
performance on large binaries from the number of dead symbols.

## Reproduction

Use the [Agent setup](PRUNE.md#reproduction) with fresh disposable output
bases. Omit the global --override_module line in the earlier example.
The runner applies the override only to the experimental builds. Set
DD_BAZEL_REMOTE_CACHE to off. Use [prune_local_runner.sh](prune_local_runner.sh)
and set FORK
to the absolute path of the compatibility-patched checkout. The stock
and multi runner modes use output bases ob-rp-stock and
ob-rp-replay. Multi uses the patched fork and go_link_prune_local alone.
The test mode runs those six targets with the same feature and test caching
disabled. The http mode builds only //pkg/logs/message:message_test with
that feature. Store cold.wall, cold.log and cold.bep in each mode's
subdirectory under RESULTS. Run these commands from this directory
with AGENT, RUNNER, RESULTS and BASES set to absolute paths.

```bash
set -e
./smoke.sh /path/to/go1.26.10/bin/go
mkdir -p "$RESULTS" "$BASES"
export LC_NUMERIC=C
TIMEFORMAT="%R"
for mode in stock multi; do
    out="$RESULTS/$mode"
    mkdir "$out"
    "$RUNNER" "$mode" --nobuild >"$out/pre.log" 2>&1
    "$RUNNER" "$mode" clean >"$out/clean.log" 2>&1
    { time "$RUNNER" "$mode" --build_event_json_file="$out/cold.bep" >"$out/cold.log" 2>&1; } 2>"$out/cold.wall"
done
python3 prune_local.py --cold
python3 prune_local.py
python3 prune_local.py --analyze
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 prune_http.py --local-archives
"$RUNNER" test
python3 prune_local.py --hot
python3 prune_consumers.py
```

The HTTP check starts a local cache on 127.0.0.1 and moves a generated
test executable aside. Use one filesystem for RESULTS and BASES.
Run it immediately after the main series so the initial build has to
materialize the unmodified binary. The harness restores edited source
files. Keep raw build and execution logs private.
