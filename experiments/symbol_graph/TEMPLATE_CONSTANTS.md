# Deferred DWARF constants in Go test links

Use `--features=go_link_template_dwarf` to enable the [instruction
template](TEMPLATE.md) with two extra Bazel actions. The original
`go_link_template` remains available for comparison. Both are opt-in
experiments on the Go 1.26.10 native Linux amd64 SDK, ordinary external
cgo executables and a single internal test archive. Use unstripped
builds with debug information enabled. Both use a pinned overlay of
cmd/link and the normal host linker. See [measurements](TEMPLATE_CONSTANTS_RESULTS.md).

## Action boundaries

1. GoDwarfSplit reads the internal test archive. It recognizes the SDK's
   DW_ABRV_INT_CONSTANT records in named SDWARFCONST symbols, checking
   their null-terminated names and four-byte R_DWARFSECREF type references.
   It copies the signed LEB128 bytes into a values file. In a separate
   archive it keeps every continuation bit and clears the seven data
   bits. The padded zero has exactly the original width. A symbol with
   an unknown record layout stays intact.
2. GoLinkTemplate reads the normalized archive and the import plan.
   The original archive path identifies the entry to replace in that
   plan. The SDK and GoLinkFill consume the template and normalized
   archive respectively. Neither needs the original archive bytes.
3. GoPrelink emits go.o, native objects, a version 4 host recipe and
   the existing placement map extended with .debug_info offsets.
   The SDK resolves offsets from the actual object reader, symbol
   identity and section address after layout. Missing or ambiguous
   placements fail the action.
4. GoDwarfFill reads the values and the placement map. It matches
   member, local symbol index, relative position, name and width.
   It rejects stale, duplicate or overlapping records. It emits a
   section-relative patch without reading the archives or go.o.
5. GoHostLink applies the instruction and DWARF patches to a private
   copy of go.o before the normal host link. It checks the uncompressed
   section bounds, abbreviation, name, placeholder and signed LEB128
   continuation bits. The final ELF gets the ordinary debug information
   and build ID. Bazel action outputs are trusted inputs.

Changing an unused private constant can leave the normalized archive,
instruction patch and SDK prelink unchanged. A change to an immediate
in live code may require an instruction patch as well. If the encoded
width changes, the archive, placements and prelink can all change.
Export data, package fingerprints, type references, other DWARF records
and all other archives remain in the key. This does not support arbitrary
debug rewrites or other SDK record formats.

## Reproduction

Follow the [Agent setup](LOCAL.md#reproduction) with the compatibility
patch, Bazelisk and disposable checkouts. Use absolute paths for AGENT,
FORK, RESULTS and BASES. Point TEMPLATE_FORK at b87a7539 with the same
compatibility patch for the previous prototype. Set RUNNER to the absolute
path of template_constants_runner.sh. Use an empty results directory and
three dedicated output bases on one filesystem. The scripts temporarily
edit tracked files, restore them in a finally block and move a generated
tree aside for the HTTP check. Use Bash, Python 3.11+, readelf and
DD_BAZEL_REMOTE_CACHE=off. Run from experiments/symbol_graph.

```bash
set -e
bash smoke.sh /path/to/go1.26.10/bin/go
mkdir -p "$RESULTS" "$BASES"
export LC_NUMERIC=C
TIMEFORMAT="%R"
for mode in stock template const; do
    out="$RESULTS/$mode"
    mkdir "$out"
    "$RUNNER" "$mode" --nobuild >"$out/pre.log" 2>&1
    "$RUNNER" "$mode" clean >"$out/clean.log" 2>&1
    { time "$RUNNER" "$mode" --build_event_json_file="$out/cold.bep" >"$out/cold.log" 2>&1; } 2>"$out/cold.wall"
done
python3 template_constants.py --cold
python3 template_constants.py
python3 template_constants.py --analyze
"$RUNNER" test
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 template_http.py --constants
```

The HTTP fixture uses a temporary loopback cache. It retains the
measured action result and the tree members needed for recovery.
The probe compares execution digests and readelf output for the original
sampler, a same-width edit and a width change. Keep raw logs private.
