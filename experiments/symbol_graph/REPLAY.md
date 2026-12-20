# Replaying hashed definition effects in the Go loader

[Measurements on Datadog Agent](REPLAY_RESULTS.md) · [Earlier class index](LOAD.md)

Enable `--features=go_link_replay` on a Linux amd64 executable with the
Go 1.26.10 toolchain. This opt-in prototype uses the same GoLinkPlan
eligibility checks and linker overlay as go_link_load. Select one feature
at a time. Replay takes precedence if both are requested.

## What Bazel caches

GoStdlibLoadReplay reads the declared standard library package tree using
the overlay linker. It emits one deterministic stdlib.replayidx per
library configuration. The action has no application inputs. Bazel only
runs the producer when a link requests the file. The previous index and
this snapshot are alternative artifacts.

The producer assigns classes to the two namespaces of content-addressed
definitions using the same full keys as [the class index](LOAD.md). It
also records each distinct combination of class, size, alignment and
Local, UsedInIface and WasmExport flags. A class can have several such
records. For each object it emits a sequence of 32-bit record IDs in the
SDK's original short-key then long-key order. Archive paths are relative
to the library tree. IDs follow lexical archive order, member order and
definition order. A checksum covers the file. The consumer also checks
each loaded object's hashed definition and key blocks against a stored
digest before applying its sequence.

## What happens at link time

For a matching object the overlay replaces the two hashed preloadSyms
calls with a pass over that sequence. A fresh array maps record IDs to
global symbol numbers. On the first occurrence, the linker chooses or
updates the owner, applies the flags and alignment and fills in the
mapping. A later occurrence can copy the global number directly into
the object's local symbol table. The ready array lasts for one link.
Neither it nor any global symbol numbers are serialized.

This shortcut relies on the Go 1.26.10 loader's behavior.

* The first occurrence of a key establishes the global number. A larger
  zero-extended value can replace the owner while preserving the number.
  Equal sizes preserve the previous owner. Once a size has been considered,
  seeing the same size again cannot change that decision.
* Alignment only increases. Local and UsedInIface are set by union.
  Repeating an earlier effect cannot undo intervening changes.
* WasmExports is an ordered list. Export occurrences always run in full.
* Hashed definitions skip name and ABI lookup in the SDK. Package symbols,
  named non-package definitions, linkname checks and references retain
  their normal handling. Definitions from application archives can appear
  before, between or after indexed objects. Their full-key lookups share
  the owner table, with misses falling back to the SDK hash maps.

The snapshot is a trusted action output. Linkers still read the archives,
verify metadata, visit every local ordinal and build their own global
tables. They still handle reachability, layout, relocation and host linking.
An object with zero new effects still needs the local mapping pass.

## Measurements

* `direct` counts all standard library ordinals processed by the snapshot.
  It equals `events_applied + events_reused`. The latter counts direct
  copies from the ready array within this link.
* `objects_reused` counts objects with at least one hashed definition for
  which all events were ready. `objects` includes objects without hashes.
* `external_matches` counts definitions from other archives hitting the
  class table. These still pass through the usual symbol-loading code.
* Deterministic counters go into the declared .load.json outputs. Timing
  samples go to stderr. On Linux the overlay reads getrusage(RUSAGE_SELF)
  at entry, after setup and at the end of LoadSyms. This covers user and
  system CPU across all threads in the process, including runtime work.
  Setup includes opening, reading, verification, allocation and binding.
  Elapsed intervals use a monotonic clock. The counters and timings
  exclude the earlier Preload calls and writing out the counters.

## Reproduction

Follow [the Agent configuration](LOAD.md#reproduction) with fresh roots.
Use the same six tests for each mode and separate output bases. The runner
must map stock to the Agent defaults, load to go_link_load on this fork,
and replay to go_link_replay on the same fork. Prepare each base with
batch --nobuild and measure the first build before the warm series.
Set BASES to the directory containing ob-rp-stock, ob-rp-load and
ob-rp-replay, with each output base named after its mode. Save each mode's
cold.log, cold.bep (JSON build events) and cold.wall (seconds) in its
corresponding RESULTS subdirectory named stock, load or replay. Set
AGENT, RESULTS and RUNNER as in the earlier experiment.
Use a disposable clean Agent checkout. The harness temporarily edits
sources and restores them on exit. The main and serial measurements run
with both disk and remote caching off.

From experiments/symbol_graph run

```bash
./smoke.sh /path/to/go1.26.10/bin/go
python3 load_cold.py --replay
python3 load_symbols.py --replay
python3 load_symbols.py --replay --analyze
python3 load_serial.py --replay
```

The optional HTTP test uses the digest from the cold.json file written by
load_cold.py. Use a fresh child directory on the same filesystem as the
output base.

```bash
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 load_http.py --replay
```

The test starts an ephemeral HTTP cache on 127.0.0.1. It keeps only the
measured CAS object and matching action result in memory. It builds the
six targets, moves the generated snapshot out of the disposable output
base and changes a sampler string. It checks the HTTP uploads and downloads,
the action keys, the output digests and the new sampler link. This measures
cache behavior on one host. No latency or throughput inference across
machines is possible. Only export the filtered evidence and HTTP trace.
Raw Bazel logs may contain environment settings.
