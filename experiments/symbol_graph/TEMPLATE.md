# Reusing a complete Go prelink after instruction edits

See [measurements on the Datadog Agent](TEMPLATE_RESULTS.md).

Enable `--features=go_link_template` on an ordinary cgo-enabled go_test
with one internal test archive. This is a pinned experiment for native
Go 1.26.10, Linux amd64. It forces external linking. Compare against
an external baseline. The feature is off by default. It leaves go_binary,
pure Go, race, MSan, coverage, static and split links alone. Use it in
isolation with the package plan enabled.

## What Bazel can cache

* GoLinkPlan resolves the ordinary import configuration. GoLinkTemplate
  reads the archive under test, clears selected instruction ranges in
  a copy and rewrites the exact packagefile path in a second configuration.
* GoPrelink consumes that copy and all the other normal link inputs.
  The original internal archive is excluded from the Go archive set.
  A file separately required as a native input, tool or stamp stays
  protected. The SDK runs deadcode, layout, relocation and debug info
  generation once. It records placements before assembly using loader
  object identity, symbol IDs and section offsets. It emits a tree with
  go.o, native objects and the external link command, plus a separate
  placement map. No previous workspace, seed or worker is needed.
* GoLinkFill checks the template digest against the current archive,
  walks the ordered live placements and packs just those bytes. It runs
  even on an edit confined to dead instructions. Its output can stay
  identical. The placement map is a trusted action output.
* GoHostLink checks the versioned recipe, copies go.o and fills the
  reserved zero ranges in .text before invoking the host linker. A
  malformed, overlapping or out-of-bounds write fails. The normal host
  command and ELF finalization run on the filled bytes. Neither a template
  nor a partial executable is a runnable output.

A hit can skip the entire SDK prelink after a change in reachable
instructions. Any change to the live patch still requires the copy
and host link. A remote hit can mean transferring a large uncompressed
object tree. The ratio of patch bytes to object bytes does not measure
the fraction of CPU work saved.

## Scope of the key

Use ordinary package STEXT with exact data size and the exclusions in
eligibleText. Keep wrappers, duplicate definitions, linknames, init
functions and generated symbols out of the deferred path. Allow only
four-byte R_CALL and R_PCREL writes, preserving the field and the three
preceding bytes. Zero-width metadata records remain intact. One other
kind of write or unordered fields retain the whole body. This assumes
the pinned external amd64 linker does not need the omitted bytes to
make other decisions. Unresolvable ownership, section or placement
errors fail the experimental link.

The full archive still carries sizes, order, package fingerprints,
export data, debug data, PC tables and all relocation records. Any
change there invalidates the template. The generated test main, other
packages and toolchain inputs are unchanged parts of the key. Code
growth generally triggers a full prelink. This is independent of the
[compact reachability](COMPACT.md) path, which deliberately discards
information required by layout.

## Reproduction

Use the [Agent setup](LOCAL.md#reproduction) and its compatibility patch,
a disposable clean checkout and Bazelisk. Set FORK, AGENT, RUNNER,
RESULTS and BASES to absolute paths. RUNNER points to template_runner.sh.
Use dedicated output bases and an empty results directory on the same
filesystem. Run from experiments/symbol_graph with DD_BAZEL_REMOTE_CACHE
set to off. The series temporarily edits tracked files and restores them
in a finally block. The HTTP probe moves a generated tree aside and uses
a short-lived server on 127.0.0.1. Keep raw logs private.

```bash
set -e
bash smoke.sh /path/to/go1.26.10/bin/go
mkdir -p "$RESULTS" "$BASES"
export LC_NUMERIC=C
TIMEFORMAT="%R"
for mode in stock template; do
    out="$RESULTS/$mode"
    mkdir "$out"
    "$RUNNER" "$mode" --nobuild >"$out/pre.log" 2>&1
    "$RUNNER" "$mode" clean >"$out/clean.log" 2>&1
    { time "$RUNNER" "$mode" --build_event_json_file="$out/cold.bep" >"$out/cold.log" 2>&1; } 2>"$out/cold.wall"
done
python3 template.py --cold
python3 template.py
python3 template.py --capacity
python3 template.py --analyze
"$RUNNER" test
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 template_http.py
```
