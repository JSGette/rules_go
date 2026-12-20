# Projected DWARF plans and deferred GCC checks

Enable `--features=go_link_elf_fast` to try the selected variant.
It inherits the [sharded ELF prototype](ELF_SHARDS.md) restrictions
and is disabled by default. The older feature names keep their
original formats. See [measurements](ELF_FAST_RESULTS.md).

## Splitting plans

The pinned linker produces separate streams of write offsets and
addends. A relocation action only needs its addends and the BFD base.
It can reuse values when an edit moves their destinations in .debug_info.
Within each stream the original record order is preserved.

Three large plans have an extra prefix partition. A record goes there
when both its .debug_info site and target offset are below the limits.

| Target | Site limit | Target limit | Tail tag | Prefix tag |
| --- | ---: | ---: | ---: | ---: |
| .debug_info | 1280 KiB | 1280 KiB | 1 | 7 |
| .debug_rnglists | 1280 KiB | 160 KiB | 4 | 8 |
| .debug_loclists | 1280 KiB | 480 KiB | 5 | 9 |

The other three plans keep tags 2, 3 and 6. These boundaries were
selected on the Agent workload. Crossing a boundary only changes the
partition assigned to a record.

* GoPrelink writes nine RDS3 streams, each with a one-byte tag and
  little-endian uint32 addends. RSP1 in .debug.sites contains nine
  groups in tag order, each with a uint32 count and that many uint32
  write offsets. The site file is an input to GoElfDebug only.
* GoHostLink uses recipe 8 and emits one RDB3 base per partition.
  The three additional bases mirror their original destination.
* GoDwarfRelocate validates tags and arithmetic and writes RDP3,
  a tagged stream of resolved uint32 values. GoElfDebug joins these
  with the sites by ordinal. It validates counts, site order, bounds,
  zero fields and byte ownership across all nine partitions before
  applying constants and recompressing .debug_info.

## Checking compiler options once per unchanged plan

The overlay records the actual argument vectors used by the Go SDK
to test four flags on the GCC/BFD path. It prepares the recipe on
the assumption that explicit build IDs, export-dynamic-symbol, zlib
debug compression and -no-pie are supported. Other probes still run
in the SDK. GoCheckLinkFlags builds the same small C program with
the recorded flags and declared compiler toolchain. A failed check
blocks the host action through its declared stamp input. This
experimental mode requires all four options on the tested path.
A change to the probe arguments or compiler invalidates the check.
The .link.probes file excludes temporary paths and Go payloads.

## Reproduction

Use the [Agent setup](ELF_SHARDS.md#reproduction), Bazelisk 9.3.2,
Go 1.26.10, Linux amd64, GCC 11.4.0, GNU BFD 2.40, Python 3.11+
and NumPy. Use a disposable clean Agent checkout. Export absolute
paths for AGENT, FORK (this checkout), SHARDS_FORK (3b943de8),
BASES and RESULTS. Apply the same compatibility patch to both forks.
Use an empty results directory and dedicated output bases. The
scripts temporarily edit Agent files and clean the fast output base.
Run from experiments/symbol_graph.

```bash
set -e
export RUNNER="$PWD/elf_fast_runner.sh" LC_NUMERIC=C DD_BAZEL_REMOTE_CACHE=off
mkdir -p "$BASES" "$RESULTS/fast"
"$RUNNER" stock
"$RUNNER" shards
python3 elf_fast_capture.py
"$RUNNER" fast --nobuild
"$RUNNER" fast clean
d="$RESULTS/fast"
TIMEFORMAT="%R"
{ time "$RUNNER" fast --build_event_json_file="$d/cold.bep" >"$d/cold.log" 2>&1; } 2>"$d/cold.wall"
python3 elf_fast.py --cold
python3 elf_fast.py
python3 elf_fast.py --analyze
"$RUNNER" test
python3 elf_fast.py --edited-tests
export BUILDER="$BASES/ob-rp-load/execroot/_main/bazel-out/k8-opt-exec/bin/external/rules_go++go_sdk+go_work_sdk/builder"
python3 elf_fast_sweep.py
```

The sweep uses the actual Bazel-built builder in a standalone workspace
and runs the relocation subgraph on recorded inputs. It compares all
action events against changed input digests and verifies each patch
against independent arithmetic. Start and reset builds prepare inputs
and are excluded from comparisons. The full Agent series includes
three distinct growth edits per family and four more transitions
between versions two and three. The last five pairs include the third
original edit. They overlap with the original series.
