# Caching DWARF references and runtime PC indexes

Enable `--features=go_link_elf_sections` to extend
[local text slots](ELF_SLOTS.md) with two Bazel actions. The same
limits apply, including the Go 1.26.10 Linux amd64 SDK, a single
internal test archive, external cgo linking, debug info and GNU BFD
2.40. The feature is off by default. See [measurements](ELF_SECTIONS_RESULTS.md).

## DWARF

1. The SDK overlay omits eligible R_DWARFSECREF records from both the
   ELF relocation count and the .rela.debug_info writer. Each omitted
   four-byte write leaves a zero field. A separate .debug.refs file
   stores RDS1 followed by nine-byte records. Each record contains
   the uint32 site relative to the Go contribution to .debug_info,
   the uint32 target offset within its section, and a one-byte section
   tag. Other writes, including absolute addresses, remain in go.o.
2. GoHostLink uses the version 6 recipe. The GNU map gives the offsets
   of go.o within .debug_info, .debug_abbrev, .debug_line, .debug_rnglists,
   .debug_loclists and .debug_addr. The .debug.bases output contains
   RDB1 and those six uint32 offsets. Its digest excludes the sizes
   and paths. Section sizes and bounds are validated against the
   object and executable when recording the placements.
3. GoDwarfRelocate takes only those two data files and the builder.
   It adds the selected base, checking site order, tags and overflow.
   RDP1 records contain a uint32 site and uint32 resolved value.
4. GoElfDebug checks bounds and zero fields, applies the writes and
   the existing constant patch, and recompresses .debug_info. Even a
   cache hit still requires writing these offsets if GoElfDebug runs.

## PC lookup

The SDK still computes function layout, record sizes, pcdata,
funcdata and the bodies of runtime function records. It leaves space
for two indexes inside .gopclntab and outputs two separate files.

* RPC1 in .pc.plan holds the final PC offset and pairs of entry PC
  offsets and differences between consecutive function record offsets.
  All are little-endian uint32 values relative to runtime.text or the
  beginning of the runtime function table, respectively.
* RPS1 in .pc.sites holds two offset and length pairs identifying the
  output ranges inside the Go contribution to .gopclntab. The output
  locations can move independently of the lookup data.

GoPCTables reads .pc.plan. It constructs the PC-to-function index
including the final PC sentinel and the runtime.findfunctab accelerator.
Each 4096-byte bucket starts with a function index followed by up to
16 one-byte deltas for 256-byte subbuckets. The output starts with RPT1
and the byte length of the first index. GoElfFinalize validates and
fills both non-overlapping ranges before recomputing build IDs. The
SDK overlay uses the pinned [Go linker layout](https://github.com/golang/go/blob/go1.26.10/src/cmd/link/internal/ld/pcln.go).

## Reproduction

Follow the [Agent setup](ELF_SLOTS.md#reproduction) using the same
compatibility patch on both forks. Export absolute paths for AGENT,
BASES, RESULTS, FORK and SLOTS_FORK. FORK is the new checkout.
SLOTS_FORK is revision 9f0f4b29. Use a disposable clean Agent tree and
three dedicated output bases. The script edits tracked files and
restores them in a finally block. Use an empty results directory on the
same filesystem as the output bases. Run from experiments/symbol_graph
using Bazelisk and DD_BAZEL_REMOTE_CACHE=off.

```bash
set -e
export RUNNER="$PWD/elf_sections_runner.sh" LC_NUMERIC=C
mkdir -p "$BASES" "$RESULTS/sections"
"$RUNNER" stock
"$RUNNER" local
"$RUNNER" sections --nobuild
"$RUNNER" sections clean
d="$RESULTS/sections"
TIMEFORMAT="%R"
{ time "$RUNNER" sections --build_event_json_file="$d/cold.bep" >"$d/cold.log" 2>&1; } 2>"$d/cold.wall"
python3 elf_sections.py --cold
python3 elf_sections.py
python3 elf_sections.py --analyze
"$RUNNER" test
python3 elf_sections.py --edited-tests
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 elf_sections_http.py
```

The loopback HTTP check moves the two generated patches aside before
each build, keeps only the two first-version action results and blobs,
and compares all outputs with the main series. Raw execution logs and
build events may contain local paths. Share only the filtered evidence.
