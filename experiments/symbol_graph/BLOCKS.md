# Bounded compression actions inside DWARF sections

See the [Datadog Agent measurements](BLOCKS_RESULTS.md).

The [section experiment](DWARF_RESULTS.md) found that adding a branch
changed all five large debug sections. Even on that edit, 95.6% of raw
bytes matched in small 4 KiB blocks. Launching thousands of compressors
for a single target would introduce substantial scheduling overhead.
This prototype limits the number of actions independently of ELF size.

## Implementation

Use `--features=go_dwarf_blocks` with the Go 1.26.10 Linux amd64 SDK.
This opts into the same plan and ELF path as
[`go_dwarf_cache`](DWARF.md). The same eligibility checks and limitations
apply. Disabling the plan or the section cache disables this path. The
default behavior is unchanged.

GoLink still performs external linking, all relocations and ELF
extraction. It splits each of five uncompressed sections into six raw
files. For each file a separate GoDwarfCompress action depends on that
file and the builder executable. A final GoDwarfPack action consumes the
compact ELF and all 30 compressed outputs. No worker, per-machine mutable
state or caller-supplied snapshot participates.

The number six is a heuristic. We looked at the previous Agent snapshots
when choosing it. Two or three ranges left no matching fragments in
.debug_info and .debug_line on the original sampler growth edit. More
ranges improve granularity but cost additional launches. Five ranges
per section have a common width, based on the integer quotient of length
and six rounded up to 16 KiB. If these five ranges would consume the
section, the original quotient is used. The remainder is last, except
for .debug_loclists where it is first to preserve common suffixes after
insertions. Tiny or absent sections still have six declared outputs.
The boundaries can all shift at rounding thresholds. This layout is
tuned on the experiment's workload and needs testing on other repositories.

## One zlib stream per section

The compressor writes a private 12-byte header with the uncompressed
length and Adler-32, followed by raw DEFLATE at BestSpeed. A sync flush
ends the fragment byte-aligned without a final block. Each compressor
starts with an empty dictionary. Empty fragments contain only the header.

Packing joins the fragments in declaration order. It combines the
checksums using each right-hand fragment's original length, writes a
single final empty block and emits the big-endian Adler-32 trailer.
The result is one ordinary zlib stream with an ELF64 compression header.
No decompression is needed during assembly. The builder checks structural
markers and trusts Bazel's action outputs. The independent test harness
inflates the result and compares it with stock. Resetting compression
history at a boundary can increase output size.

## Reproduction

Use Python 3.11 or newer, a disposable Agent worktree, the [DWARF setup](DWARF.md) and a fresh
RESULTS directory. Add a `blocks` runner mode that builds with the fork
and `--features=go_dwarf_blocks`. Use a separate output base for stock.
The harness takes the sampler edits and test functions from the previous
experiment. The three body edits add one, two, then three conditionals
to newServiceLookup. The first is identical to the earlier growth edit.

```bash
cd experiments/symbol_graph
python3 dwarf_blocks.py
python3 dwarf_blocks.py --analyze
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 dwarf_block_disk.py
```

The main series alternates the order of Stock and Blocks. The two
controls use the fork server afterwards. Cold builds are separate,
each using a fresh server after a batch --nobuild. The harness writes
dwarf.jsonl, times.csv, parts.csv and phases.csv. The phase timings come
from the local BEP files. It compares all logical sections
except build ID notes, and verifies the actual actions for each modified
output against changes in raw fragment digests. The block cache probe
returns to an earlier debug state with different code after a reset.
It checks which actions were entirely skipped and which ran as disk
cache hits. Execution logs and BEP files can contain environment data.
Only share the filtered evidence and measurements.
