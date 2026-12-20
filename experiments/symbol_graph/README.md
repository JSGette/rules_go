# Per-archive symbol graphs for Go links

See the [Datadog Agent measurements](RESULTS.md).
See [local reachability and standard library indexing](REACHABILITY.md) for the next experiment.
See [replaying relocated text](SLOTS.md) for the layout and seed experiment.
See [DWARF section actions](DWARF.md) for a seed-free experiment with the Bazel action cache.
See [bounded DWARF blocks](BLOCKS.md) for reuse within a section.
See [deferred text relocations](RELOCATIONS.md) for seed-free GoRelocate actions.
See [shared standard library symbol classes](LOAD.md) for caching part of LoadSyms.
See [replaying hashed definition effects](REPLAY.md) for reuse during symbol loading.
See [discarding dead text before GoLink](PRUNE.md) for executable-specific input pruning.
See [automatic local archive selection](LOCAL.md) for pruning shared dependencies across consumers.
See [compact reachability inputs](COMPACT.md) for reusing masks after function sizes change.
See [instruction templates](TEMPLATE.md) for caching Go prelinks across changes to live code.
See [deferred DWARF constants](TEMPLATE_CONSTANTS.md) for reusing a prelink after changing integer values.
See [ELF templates](TEMPLATE_ELF.md) for reusing the external linker output across code and DWARF edits.
See [local text slots](ELF_SLOTS.md) for caching relative branches when functions grow.
See [DWARF references and PC tables](ELF_SECTIONS.md) for section-level action reuse with text slots.
See [DWARF destinations](ELF_SHARDS.md) for caching references to six debug sections independently.
See [projected DWARF plans and GCC checks](ELF_FAST.md) for the twenty-policy comparison.
See [prelink loading](PRELINK_PHASE.md) for per-target dependency indexes and SDK phase timings.

Experimental flag `--features=go_symbol_graph`. This includes the
[package plan](../link_plan/README.md) unless that feature is disabled.
It targets the **Go 1.26.10 Linux amd64 SDK and Linux amd64 executables**.
Use the normal GoLink path without this flag. Race, MSan, coverage, other
build modes and split links retain their existing behavior.

## Boundary

1. A single GoGraphLinkerBuild action builds cmd/link using the selected SDK
   with a Go overlay. It checks each insertion point and leaves the SDK
   untouched. The resulting executable also implements the archive indexer.
2. Each GoSymbolGraph action depends on one archive and the indexer. It reads
   the Go members via cmd/internal/archive and cmd/internal/goobj, records the
   package references with UsedInIface set, and constructs an adjacency list
   of strong relocations and relevant auxiliary references per local symbol.
   References are deduplicated in encounter order. The action does not depend
   on a binary's import list, main package or global symbol numbering.
3. GoLink receives the usual input archives, a manifest and the declared
   .symgraph files. Only listed graphs may be opened. Each object is matched
   by archive member offset, symbol count and SHA-256. A graph for an
   unopened archive is also reported as unused to Bazel. The object digest
   deliberately invalidates a graph on a body change even when its edges
   would be identical.
4. The overlay supplies prefiltered reference flags during loadObjRefs and
   uses the cached edges in deadcodePass.flood. It still resolves references
   against the current link's global symbol table. The usual code handles
   Go types, package initializers, weak references, special interface and
   method relocations, mutable or native symbols, and objects without a graph
   (including the standard library). Reflection detection still runs before
   the fast path.

This is partial reuse of object decoding. The SDK already maps most object
data directly and decodes many relocations lazily. Indexing scans even dead
symbols, incurs a separate spawn per archive and adds I/O, digest verification
and allocations. The linker still loads the archives, merges symbols,
computes global reachability, lays out data and applies relocations. Reusing
an index does not eliminate these costs. No additional cache service or
persistent worker is needed. The experiment measures local Bazel action
reuse. Remote cache performance is untested.

The binary's sibling `.graph-stats.json` reports counts from cmd/link.
Visits counts symbols popped by the dead-code work queue, including repeats.
FastVisits counts visits served from a graph, including leaf symbols.
FastEdges counts actual calls to mark using a graph edge. None of these
counts are fractions of CPU time. When Bazel skips GoLink the existing stats
file is unchanged.

## Check correctness

Run from the fork root with a matching SDK.

```bash
experiments/symbol_graph/smoke.sh /path/to/go/bin/go
```

This checks deterministic indexes, byte equality with stock cmd/link,
reflection, interface dispatch, rejection of a stale graph, and the behavior
of a rebuilt executable after a body edit.

## Datadog Agent

Use a disposable clean checkout at 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd.
Follow the [Agent setup](../link_plan/README.md) for the compatibility patch,
local strategies and disabled caches. Leave the module override out of
user.bazelrc. Install Bazelisk. The harness requires three output bases.
A runner accepts a mode followed by extra Bazel build flags. For example,

```bash
#!/usr/bin/env bash
set -eu
cd "$AGENT"
mode=$1
shift
flags=()
case $mode in
 base) ;;
 plan) flags+=(--override_module=rules_go="$PLAN" --features=go_link_plan) ;;
 graph) flags+=(--override_module=rules_go="$GRAPH" --features=go_link_plan --features=go_symbol_graph) ;;
 *) exit 2 ;;
esac
exec bazelisk --output_base="$RESULTS/ob-$mode" --host_jvm_args=-XX:ActiveProcessorCount=4 --host_jvm_args=-Xmx3500m build "${flags[@]}" "$@" \
  //pkg/util/sort:sort_test //pkg/util/strings:strings_test //pkg/version:version_test \
  //pkg/logs/message:message_test //pkg/metrics:metrics_test //pkg/trace/sampler:sampler_test
```

Export AGENT, RESULTS (empty), RUNNER (executable script), PLAN (6faa653a
with Agent compatibility changes), GRAPH (this fork with the same changes)
as absolute paths. Set DD_BAZEL_REMOTE_CACHE=off. Run
`python3 experiments/symbol_graph/datadog.py` from the fork.
The harness modifies and restores eight source files. It builds each variant
once to establish a reference, then rotates the order for repeated builds.
The start runs are excluded from warm comparisons. Measure a separate cold
run after fetching dependencies with --nobuild and shutting down Bazel if
needed. The harness stores BEP, logs, wall times and times.jsonl under
RESULTS. Only share the summaries, since raw logs can contain local paths
and environment settings.

Run `python3 experiments/symbol_graph/summarize.py "$RESULTS"` to check all
cross-variant digests and which binaries changed. The script writes
measurements.csv, counters.csv and summary.json. The "same" columns refer
to identical graph files since the preceding graph build, deduplicated
over the union of the six manifests. The "symbols" columns include definitions
marked for fallback. The "edges" columns include only precomputed candidate
edges. Counters are snapshots of the last successful link for each target,
including when Bazel reuses that binary.
