# Reusing Go text after relocation

See the [Datadog Agent measurements](SLOTS_RESULTS.md).

The experiment targets normal Linux amd64 executable links with the Go
1.26.10 Linux amd64 SDK. The default SDK linker is unchanged. The two
variants share GoLinkPlan and an overlay build of cmd/link. Neither requires
per-package symbol graphs.

* `--features=go_link_fragments` keeps the standard text layout.
* `--features=go_link_slots` also reserves space in the first address pass.
  Within a compilation unit the next function starts on at least a 64-byte
  boundary. On a change of unit we add 512 bytes and round up to 2 KiB.
  This preserves order, symbol sizes and the linker's padding logic. It
  does not guarantee stable addresses. A small edit can cross a boundary.
  Only ordinary STEXT with a unit participates. Unsupported debug layouts
  fail the experimental link.

## How to use a previous build

1. Build a go_binary or go_test with one variant and
   `--features=go_link_save`. GoLink produces a sibling `.rgpc` and
   `.text-stats.json` in the output tree. Use local outputs for this
   experiment. In a remote setup these additional outputs must be fetched.
2. Stage the trusted snapshot in a separate, immutable location. For example,
   copy the original output into the target's source package as
   `baseline.rgpc` and add `link_seed = "baseline.rgpc"` to the rule.
3. Build with the same variant. Drop `go_link_save` to avoid writing a
   replacement. Edit sources normally. Keep the snapshot fixed across runs.

The seed is a **trusted code input**, like a prebuilt object. The checksum
detects accidental corruption. It does not authenticate the producer.
Bazel tracks the file as an explicit action input. No action opens the
previous output at its own path, searches a developer cache or mutates a
seed. A missing declared file or damaged record fails the build. Bazel can
cache the whole action with these inputs. Selecting a prior snapshot is
still an explicit step outside the build graph. No remote CAS service or
cross-revision AC lookup was tested.

## What a hit skips

During writeBlock, after copying the original symbol, the overlay checks all
its relocations. Only ordinary Go text with a nonempty set of supported
four-byte R_CALL and R_PCREL writes qualifies. It checks bounds, reachability,
sections, symbol kinds and weak flags. Generated symbols, unsupported
targets or a single unsupported write send the entire function through
the stock handler.

A SHA-256 key covers the original length and bytes, then fixed-size records
in relocation order containing offset, kind, addend and target minus source
address. This allows source and target to move together. For external ELF
references across sections, the Go linker writes zero and increments a
counter. Such records carry a distinct tag and zero delta. A hit copies the
prior payload, restores the section relocation count and skips relocsym.
The current input still supplies every host relocation and addend to asmb2.
The host linker still runs. This works only for the pinned linker semantics.

RGPC01 stores keys, uint32 lengths and payloads in text order followed by
a SHA-256 checksum. Saving requires extra memory and I/O. Even a hit still
requires loading the archive, computing reachability and layout, reading
relocations, hashing and copying bytes. A high hit rate alone says little
about elapsed time.

Counters cover writes of nonzero size for ordinary STEXT handled in
writeBlock. `ReusedRelocs` includes `ForwardedHits`, the placeholders that
still need the host. `Bytes` counts symbol sizes from Textp, excluding
inter-symbol padding. `ReusedBytes` counts payload copied before host linking.
Counters for targets skipped by Bazel describe their last link.

## Reproduction

Run `experiments/symbol_graph/smoke.sh /path/to/go/bin/go` for the
standalone fixture. It checks deterministic serialization, corruption,
source changes, a new callee, cross-layout reuse and comparison with
unseeded output. The seeded and unseeded outputs must match within each
layout. Padding intentionally changes the executable.

For Datadog, use a disposable clean worktree, the [same compatibility
changes and environment as the graph experiment](README.md), and the
same six targets. Set AGENT, RESULTS and RUNNER to absolute paths. The
runner takes a mode, forwards all other arguments and builds the six
targets with Bazelisk. Use the stock workspace for base. For plain and
slots use the patched fork and the respective variant above, without
go_link_save. For test-plain and test-slots substitute
`test --nocache_test_results --test_output=errors` for build.
Use separate stock and fork output bases. Disable remote and disk caches.

```bash
cd experiments/symbol_graph
python3 slots.py base slots test-slots verify-slots plain test-plain
python3 slots.py phases plan
python3 analyze_slots.py "$RESULTS"
for mode in base slots plain; do
  go run layout.go "$RESULTS/$mode/snapshots" -fixed > "$RESULTS/$mode/layout.csv"
done
```

The harness restores eight Go files and six BUILD files and removes only
its own staged seeds. Use a fresh RESULTS directory. To reuse cold runs,
put their Bazel JSON events and client seconds under
`$RESULTS/{base,slots}/cold.{bep,wall}`. Run `base` immediately after the
stock build and `slots-cold` in place of `slots` immediately after a cold
slots build with go_link_save. This ensures that the worktree output
symlinks still point at the correct build. The fixed layout comparison
uses the original executable independently for each edit.

For the diagnostic pass use the same fork output base for both replay variants
and a control mode `plan` with GoLinkPlan only. Three rounds rotate the three modes and serialize actions with
`--jobs=1 --@rules_go//go/config:gc_linkopts=-benchmark=cpu`. Phases are
diagnostic and excluded from edit timings. Run
`python3 analyze_slots.py "$RESULTS"` to check digests and collect
`times.csv`, `reuse.csv` and optionally `phases.csv`. The reuse file includes
only the initial replay and relinks of edited binaries. Treat BEP files and
raw logs as local data as they can include environment settings.
