# Cache reachability across changes to instruction sizes

[Agent measurements](COMPACT_RESULTS.md) · [Local archive selection](LOCAL.md)

Enable `--features=go_link_prune_compact` on Linux amd64 with the Go
1.26.10 SDK. This includes automatic selection of local archives and
uses the same Starlark actions as go_link_prune_local. Both experiments
are off by default. The ordinary final link is still an SDK GoLink.

## Cache boundary

The earlier GoLinkShape zeroed the bytes of ordinary package functions.
A change in machine code length moved the following symbols. This changed
the shape even when every reachability edge stayed the same. Absolute
ranges in the old mask were also invalid after a move.

In compact mode GoLinkShape emits an analysis-only archive. GoLinkReach
loads it with an SDK overlay and stops after the actual deadcode pass.
Each output identifies dead definitions by their zero-based index in the
ordered candidate list. GoLinkProject reads the new compiler archive,
recomputes the compact digest, validates the candidate count and checks
that the IDs are strictly increasing and in range. It resolves the IDs
to byte ranges in the current archive before zeroing dead instructions.
The final link sees the same projected bytes as the full-shape experiment.
A generated test main also carries the fingerprints of its dependencies.
Reach uses its own compact copy of the main. GoLink receives the original
main, with no pruning applied to it.

The intended behavior for a body edit with unchanged edges is

1. Compilation and GoLinkShape run for the changed archives.
2. If the compact digests and other reachability inputs match, Bazel
   can reuse GoLinkReach and all its masks.
3. GoLinkProject runs for changed archives and consumers. It preserves
   metadata, fingerprints, live instructions and all non-candidate data.
4. Only a byte-identical projection with all other inputs unchanged can
   keep the GoLink action key. A change to a live function still links.
   A changed metadata byte can also force a link for dead code.

## Format and assumptions

The overlay uses cmd/internal/goobj and cmd/internal/archive from the
pinned SDK. It preserves package names and indices, symbol order, flags,
types, method tables, auxiliary edges, relocation targets and native
members. The compact copy makes these changes for analysis only.

* Skip the compiler export member, which the SDK linker already ignores.
  Clear the object's fingerprint and its import fingerprints. The
  analysis overlay tolerates a missing import fingerprint. The stock
  final link retains the original package consistency checks.
* Replace each eligible, nonempty STEXT body with one zero byte. Keep
  the relocation types, targets and addends, clearing instruction offsets.
  This relies on the SDK examining edges for these functions up to
  deadcode and doing no layout or relocation before the early exit.
* Omit unnamed package DWARF payloads, clear their relocation offsets
  and normalize DWARF section offsets. Preserve outgoing edges. Clear
  anonymous DWARF reference sizes.
* Omit data for anonymous, edge-free auxiliary function records and
  coalesce eligible full-hash PC table leaves. Ordinary relocations or
  other auxiliary uses of the same reference disqualify a leaf.
* Rebuild symbol data offsets, block boundaries, member sizes and padding.
  The compact artifact must never be linked into an executable directly.

The [single-archive exclusions](PRUNE.md#safety-boundary-of-the-experiment)
still apply. This is a conservative experiment on a specific toolchain.
Symbol reordering, new edges, other metadata and other changes to the main archive
can invalidate the analysis. Large full-sized projections and the extra
CPU cost on misses remain. A mask is a trusted Bazel action output.
The digest binds it to the analysis input for that archive.

## Reproduction

Use the [Agent setup](LOCAL.md#reproduction) with the compatibility patch
and no global module override. Point RUNNER at
[prune_compact_runner.sh](prune_compact_runner.sh). Set FORK, AGENT, RUNNER,
RESULTS and BASES to absolute paths. Use fresh disposable paths on one
filesystem for RESULTS and BASES. The scripts change and restore source
files. The HTTP probe moves a generated mask and starts a short-lived
server on 127.0.0.1. Use Bash, Python 3.11 or newer and Bazelisk. Run
from experiments/symbol_graph with DD_BAZEL_REMOTE_CACHE set to off.

```bash
set -e
./smoke.sh /path/to/go1.26.10/bin/go
mkdir -p "$RESULTS" "$BASES"
export LC_NUMERIC=C
TIMEFORMAT="%R"
for mode in compact stock; do
    out="$RESULTS/$mode"
    mkdir "$out"
    "$RUNNER" "$mode" --nobuild >"$out/pre.log" 2>&1
    "$RUNNER" "$mode" clean >"$out/clean.log" 2>&1
    { time "$RUNNER" "$mode" --build_event_json_file="$out/cold.bep" >"$out/cold.log" 2>&1; } 2>"$out/cold.wall"
done
"$RUNNER" multi
python3 prune_compact.py --cold
python3 prune_compact.py
python3 prune_compact.py --analyze
"$RUNNER" test
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 prune_compact_http.py
```

For the exact full-shape baseline use a second checkout at a08c0ccd with
the same Agent patch and point MULTI_FORK at it. Otherwise the runner
uses the current fork's previous feature. Keep the raw Bazel logs private.
