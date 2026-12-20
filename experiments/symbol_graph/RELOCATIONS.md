# Caching Go text relocations as Bazel actions

See [measurements on Datadog Agent](RELOCATIONS_RESULTS.md) and the earlier
[seeded text experiment](SLOTS.md).

Enable `--features=go_link_relocs` for normal external Linux amd64 executable
links with the native Go 1.26.10 SDK. Add `--features=go_link_slots` to
reserve space between functions and compilation units. The default layout
is dense. This path forces external linking, so use a cgo configuration
where the reference also links externally for a meaningful comparison.
It uses the regular archives and import plan. It does not need a previous
executable, a seed, an index or a long-running worker.

## Action graph

1. GoLinkPlan writes an import configuration. GoPrelink runs the SDK
   linker with the fork's overlay. It loads objects, computes reachability,
   lays out the program and visits relocations. It captures the existing
   external-link handoff, including go.o, native objects and host command.
   The tree contains unresolved writes and cannot be linked on its own.
2. While writing ordinary Go text, cmd/link defers four-byte, non-weak
   R_CALL and R_PCREL writes to other STEXT symbols in the same section.
   The hook runs after the SDK's external relocation cases. It excludes
   generated sources, subsymbols and functions with out-of-order or
   overlapping writes. Data references and host relocation records stay
   on their existing paths. Each worker records operations for its own
   symbols. After joining the writers, the linker emits the operations in
   text order as twelve separately declared files.
3. Each GoRelocate action reads one such file and the builder executable.
   The input is a private little-endian RGR1 record stream with a uint32
   shard index followed by triples of uint32 site, uint32 target and
   int64 addend. Site and target are offsets from the Go object's .text.
   The action checks that target + addend − site − 4 fits int32. Its RGP1
   output contains the index followed by pairs of site and displacement.
4. GoHostLink validates the version 2 recipe and all twelve patches,
   applies them to a private copy of go.o, runs the normal external
   compiler driver and finalizes the executable and its content ID.
   The original object remains immutable. Version 1 handoffs from
   go_split_link continue to use an unmodified object.

The shard key is the higher of the site and target offsets divided by
the range width, capped at 11. The width is the eligible text extent
divided by twelve and rounded up to a multiple of 16 KiB. This keeps
references from early code to late callees in the late range. Crossing
a width threshold can invalidate many plans at once. There are always
twelve actions even if some ranges are empty.

## Scope

All inputs to the actions are declared. Changing a single record
invalidates its entire shard. A hit saves the displacement calculation,
overflow checks and patch generation. Prelink still visits the relocations,
exports the operands and writes go.o. Host linking still copies the object,
validates offsets, applies all writes and links native code. These costs
are important when interpreting a high reuse percentage.

The flag is off by default. It requires the fork's import plan, an available
SDK overlay, and a non-static build without race, msan or coverage.
The existing split-cgo path takes precedence. Do not combine with the
graph, seed or DWARF experiments. The prelink handoff rejects unsupported
linker options. This is a prototype for the pinned Linux toolchain.

## Reproduction

Use a disposable clean worktree of DataDog/datadog-agent and the
[Agent setup](README.md). Set absolute AGENT, RUNNER and RESULTS paths.
Use Python 3.11 or newer. The runner receives a mode, forwards subsequent
Bazel flags and builds all six test targets using Bazelisk. Disable disk
and remote caches in the main series. Use one output base for stock and
another for the patched fork.

| Mode | rules_go | Extra features |
| --- | --- | --- |
| stock | Agent default | none |
| dense | fork | go_link_relocs |
| slots | fork | go_link_slots |
| padded | fork | go_link_relocs and go_link_slots |

Run from experiments/symbol_graph. The main harness edits and restores
sources, records measurements and then checks each changed output.
Cold builds are measured separately in empty output bases after a batch
analysis-only build. Run the disk probe in a fresh directory.

```bash
python3 relocations.py
python3 relocations.py --analyze
for mode in dense padded; do
  go run layout.go "$RESULTS/$mode/snapshots" -fixed > "$RESULTS/layout-$mode.csv"
done
mkdir "$RESULTS/local"
RESULTS="$RESULTS/local" python3 relocations_local.py
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 relocations_disk.py
```

relocs.jsonl includes hashes, action counts and timings. The analyzer
writes times.csv and parts.csv. The latter counts unchanged individual
operands and whole actions skipped on relinked executables. When the original build events are
present the analyzer also saves per-target spans.csv. The interval
between prelink and host link includes action launch, any required
relocation work, scheduling and input processing. The local series
overrides all four link strategies with local execution and compares
binary digests with the corresponding main series. The layout
check compares unique named ELF functions with the initial state.
The probe verifies disk hits against action and output digests in the
execution log. Share only filtered evidence.json and the measurements.
Raw execution logs and build events can contain environment data.
