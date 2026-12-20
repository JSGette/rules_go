# Caching dependency symbol classes in GoPrelink

[Measurements](PRELINK_PHASE_RESULTS.md) · [ELF pipeline](ELF_FAST.md)

Enable `--features=go_link_elf_phase` for the same eligible Linux amd64
external test links as go_link_elf_fast. This is an opt-in experiment with
the Go 1.26.10 overlay. Set `--define=GO_PRELINK=deps-classes:4:100` to
choose a strategy, GOMAXPROCS (1 or 4) and GOGC (100 or 400). The example
is the default for this feature. Only GoPrelink gets these runtime settings.
Use a fixed setting during development. Changing a Bazel define can
invalidate analysis.

| Strategy | Producer | Scope |
| --- | --- | --- |
| sdk | none | SDK loader with counters |
| std-classes | GoStdlibLoadIndex | shared standard library classes |
| std-replay | GoStdlibLoadReplay | shared standard library events |
| deps-classes | GoPrelinkIndex | dependency classes per test executable |
| deps-replay | GoPrelinkIndex | dependency events per test executable |

## Action boundary

For each deps strategy Starlark declares the package tree and dependency
archives, excluding archives owned by the test rule itself. This keeps the
internal, external and main archives out of the index.
Bazel writes these paths to a multiline manifest. The linker sorts and
deduplicates archive paths and uses the existing [class](LOAD.md) or
[event](REPLAY.md) format. Paths are relative to the execroot. The
manifest, declared archives and overlay executable determine the index.
An edit to an included dependency invalidates the whole index for that
test. The six target-specific snapshots can duplicate standard library
data. There is no mutable state across invocations.

GoPrelink still needs the Go objects, actual import order, reachability,
global symbol numbers, layout and relocation. Objects outside the index
participate through the ordinary full-key lookup. The direct counter
counts definitions addressed by cached IDs. In replay mode the first
occurrence of each event still applies its effects in the current link.
Only subsequent occurrences reuse that mapping. Neither counter is a
fraction of total linker work. A complete GoPrelink cache hit avoids
this path altogether.

## Profiling

The deterministic .preload.json output contains counts only. Diagnostics
report elapsed and process CPU nanoseconds between SDK benchmark markers.
The label names the beginning of each interval. For example loadlib
includes initialization tasks. LoadSyms time includes index setup and
overlaps loadlib. The memory tuple contains cumulative allocated bytes,
Go heap bytes obtained from the OS and completed collections just before
hostlink. These numbers cannot measure peak RSS.

## Reproduction

Follow the [Agent setup](ELF_SHARDS.md#reproduction) on a disposable
clean checkout at 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd. Use
Bazel 9.3.2, Go 1.26.10, Linux amd64, GCC 11.4.0, GNU BFD 2.40
and Python 3.11+. Export absolute paths for AGENT, FORK (this checkout),
FAST_FORK (6e038cb3), BASES and RESULTS. Apply the Agent compatibility
patch in both worktrees, adjusting the context around prelink_env in
FORK. Use dedicated bases and an empty results directory. The scripts
temporarily edit Agent sources and clean all three output bases.
From experiments/symbol_graph run the following commands.

```bash
set -e
export RUNNER="$PWD/prelink_phase_runner.sh" LC_NUMERIC=C DD_BAZEL_REMOTE_CACHE=off
mkdir -p "$BASES" "$RESULTS/phase"
"$RUNNER" stock
"$RUNNER" fast
python3 prelink_phase.py --sweep
python3 prelink_phase.py
python3 prelink_phase.py --analyze
setting=$(python3 -c 'from prelink_phase import winner; print(winner())')
"$RUNNER" test --define=GO_PRELINK="$setting"
python3 prelink_phase.py --edited-tests
python3 prelink_phase.py --isolate
python3 prelink_phase.py --cold-checks
python3 prelink_phase_http.py
```

The sweep changes the strategy or runtime settings to force six
prelinks for every trial without editing any sources. Selection minimizes
summed GoPrelink CPU among dependency snapshots, assuming a warm index.
The paired series holds the selected setting constant and rotates build
order across stock, fast and phase. A different machine can select a
different configuration. The five-pair comparisons include the third
original edit followed by four switches between versions two and three.

The isolation check alternates between the SDK loader and selected
index five times at identical runtime settings. It uses unchanged
sources and measures GoPrelink CPU separately from analysis. The cold
checks prepare dependencies with --nobuild and clean each dedicated
base before one timed invocation per mode. The server and repository
downloads are warm.

The separate HTTP probe runs immediately after the cold checks, while
bazel-out points at the phase build. It requests all remote outputs and moves the six generated indexes
aside before each invocation and verifies the recovered files and test
executables by SHA-256. A loopback HTTP cache retains only the original
index blobs and action results. Bazel may retain action metadata locally
after the first recovery. The HTTP probe is excluded from all timings.
