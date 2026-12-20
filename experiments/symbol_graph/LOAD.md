# A shared index for LoadSyms

See [measurements on Datadog Agent](LOAD_RESULTS.md).

Use `--features=go_link_load` to reuse part of the Go symbol loader across
links. This uses the fork's import plan, its overlay of cmd/link for the
Go 1.26.10 Linux amd64 SDK and a standard library built by rules_go.
It targets the ordinary Linux amd64 executable configuration. The
existing eligibility checks for GoLinkPlan apply. The experiment is off
by default. Use `--features=go_link_load_control` alone to measure the
same overlay, plan and instrumentation with the SDK's usual symbol maps.

## What crosses the Bazel action boundary

The compiler already writes two namespaces of content-addressed
definitions into a Go object. Each executable needs to coalesce these
definitions across its own set of archives. The SDK normally builds
maps from their 64-bit and 128-bit keys to a global symbol and size
every time LoadSyms runs. A stable piece of that work is deciding
which definitions in the standard library share a key.

GoStdlibLoadIndex takes the standard library archive tree and the
overlay linker executable. It emits one deterministic stdlib.loadidx
file per library configuration. The standard library provider exposes
this additional output. Only an opted-in link consumes it. Editing
application code does not change the inputs of this action. The index
has no executable-specific symbol numbers or addresses. It is an
ordinary Bazel artifact, with no mutable seed or out-of-band lookup.

The producer walks archives in lexical order and objects in member
order. It assigns a dense nonzero class ID on first occurrence of a key.
Each object's array maps its local hashed definition ordinals to IDs.
A second table maps full keys to IDs for objects outside the tree.
The serialized open-addressed table uses linear probing, compares all
key bytes and separates the two namespaces. The build traverses dense
IDs in order when placing entries so Go map iteration cannot affect the
output. The file includes relative archive paths, member offsets and a
SHA-256 checksum. The checksum detects accidental damage. Like an
object file, the index is a trusted output of a build action.

## What still happens during the link

At LoadSyms entry the overlay opens the declared file, verifies its
checksum and binds the live SDK objects by relative path and offset.
Each indexed definition uses its class ID directly after checking the
key against the current object. Other definitions probe the shared
table by key. A miss uses the original SDK map. This lookup runs even
when a user object appears before the first matching SDK object.

A fresh per-link owner array keeps global symbol numbering in SDK
order. The first occurrence allocates a symbol. A larger zero-extended
definition replaces the owner without changing its number. Equal sizes
preserve the earlier owner. Names, linkname checks, package reference
resolution, flags, reachability, layout, relocation, debug information and
host linking keep their existing semantics. Every link still opens the
archives and walks definitions. No whole package is skipped by this index.

The declared .load.json outputs contain deterministic counters. Diagnostic
elapsed times go to stderr. The measured LoadSyms interval includes index
I/O, verification, allocation, object binding and resolution. It excludes
the earlier Preload calls and the later statistics output. Overlapping
links each have their own clock. Summing these durations does not give
the client's elapsed time.

## Reproduction

Use a disposable clean Agent worktree and the [compatibility setup](README.md).
Set absolute AGENT, RUNNER and RESULTS paths. Use Python 3.11 or newer.
The runner accepts stock, control and load, forwards subsequent flags to
Bazelisk and builds the six test binaries. Keep a separate output base
per mode. Use Agent's default rules_go for stock and the patched fork for
the other two. Keep disk and remote caches off for the main series.
For cold samples, prepare dependencies in each fresh base with batch
--nobuild before measuring the first build with a new server.

Run from experiments/symbol_graph. The harness switches modes in a
rotating order, edits temporary sources and restores them on exit. The
analyzer checks all binary digests, verifies the definition counts and
checks the captured actions. The probe requires a fresh directory on
the same filesystem as the disposable Bazel output base. It moves only
the generated index aside and checks restoration with a changed sampler.
Only share the filtered evidence. The raw execution logs and build events
can contain local environment settings.

```bash
python3 load_symbols.py
python3 load_symbols.py --analyze
python3 load_serial.py
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 load_disk.py
./smoke.sh /path/to/go1.26.10/bin/go
```

The standalone fixture checks repeatable index generation, a corrupt
file, namespace separation, ownership changes, unchanged symbol counts,
byte identity with the unmodified linker and execution of the result.

The separate load_serial.py diagnostic uses the same three edits of six
tests. It alternates the order of control and index builds, sets --jobs=1
and enables the Go linker's -benchmark=cpu output. It cross-checks each
executable against the main stock series. Run it immediately after that
series with the same RESULTS directory. The SDK reports elapsed phase
time with a monotonic clock and allocation volume from runtime.MemStats.
