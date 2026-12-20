# Caching DWARF references by destination

`--features=go_link_elf_shards` enables the [section prototype](ELF_SECTIONS.md)
with six independent GoDwarfRelocate actions per eligible binary.
The previous flag still selects one action. Both are off by default.
The same Go 1.26.10, Linux amd64, external cgo test link and GNU BFD
2.40 restrictions apply. See [measurements](ELF_SHARDS_RESULTS.md).

All writes still go into the Go contribution to .debug_info. Each
action handles a different *referenced* section. Tags 1 through 6
denote .debug_info, .debug_abbrev, .debug_line, .debug_rnglists,
.debug_loclists and .debug_addr in that order. The suffix of the
declared Bazel output identifies the destination, e.g. .debug.refs.line.

| Producer | Output | Data following the four-byte magic and one-byte tag |
| --- | --- | --- |
| GoPrelink | .debug.refs.* (RDS2) | Ordered pairs of write offset and section-relative addend |
| GoHostLink | .debug.bases.* (RDB2) | Start of the Go contribution within the referenced section |
| GoDwarfRelocate | .debug.reloc.* (RDP2) | Ordered pairs of write offset and final section offset |

Fields after the header are little-endian uint32. The overlay partitions
the records while emitting ELF relocations. The version 7 host recipe
requires six base outputs. Each relocation action reads just its own
plan and base. Even an empty plan or patch has a tagged header.
A change to the .debug_line base can therefore leave the other five
action keys intact. No action needs a previous binary or an explicit
cache client.

GoElfDebug checks patch count, tag order, bounds, zero sites and
overlaps. A bitmap tracks byte ownership across the six patches, since
even a write of zero must exclude subsequent writes to the same bytes.
The consumer still applies all records when it runs, fills constants
and recompresses .debug_info. Prelink traversal, PC indexes, text
relocations and build ID generation retain their existing boundaries.

## Reproduction

Use the [Agent setup](ELF_SLOTS.md#reproduction) with a clean disposable
Agent checkout at 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd and two
compatibility-patched forks. Export absolute paths for AGENT, FORK
(this change), SECTIONS_FORK (5cfc446a), BASES and RESULTS. Use
Bazelisk, Python 3.11+ and readelf. Run from experiments/symbol_graph.
Use a new empty results directory on the same filesystem as the three
dedicated output bases. The cold runs clean those output bases. The
scripts temporarily edit Agent files. Run one command at a time.

```bash
set -e
export RUNNER="$PWD/elf_shards_runner.sh" LC_NUMERIC=C DD_BAZEL_REMOTE_CACHE=off
mkdir -p "$BASES" "$RESULTS"
cold_build() {
    local mode=$1 d="$RESULTS/$1"
    mkdir -p "$d"
    "$RUNNER" "$mode" --nobuild
    "$RUNNER" "$mode" clean
    TIMEFORMAT="%R"
    { time "$RUNNER" "$mode" --build_event_json_file="$d/cold.bep" >"$d/cold.log" 2>&1; } 2>"$d/cold.wall"
}
"$RUNNER" stock
"$RUNNER" sections
cold_build shards
python3 elf_shards.py --cold
python3 elf_shards.py
python3 elf_shards.py --analyze
"$RUNNER" test
python3 elf_shards.py --edited-tests
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 elf_sections_http.py --shards
for mode in stock sections; do
    cold_build "$mode"
    python3 elf_shards.py --cold "$mode"
done
```

The analyzer checks the action events against the plan and base
digests, compares final ELF hashes against the single-action layout,
checks input archives against stock and validates resolved values
in the decompressed executable. The last cold check independently
partitions the original single-action files and compares all 108
digests with the sharded cold outputs.

The separate loopback HTTP probe moves the six generated DWARF patches
aside before each sampler build, retaining only the initial six action
results and blobs. It checks the hashes against the timed series and
counts AC hits and CAS downloads separately. Avoid publishing raw
Bazel logs, which can include local paths.
