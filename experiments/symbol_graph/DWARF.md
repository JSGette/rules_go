# Caching relocated DWARF with Bazel

See the [Datadog Agent measurements](DWARF_RESULTS.md).

The [previous experiment](SLOTS_RESULTS.md) found that external linking
accounted for over half the linker time on six Agent tests. The external
command compressed debug sections using GNU ld. This prototype moves five
large compression jobs into Bazel. It keeps the SDK layout, external symbol
resolution and final native relocations.

## Modes

* `--features=go_dwarf_cache` enables GoLinkPlan. The GoLink builder requests
  uncompressed DWARF from cmd/link. It emits a compact ELF and the relocated
  bytes from .debug_info, .debug_line, .debug_frame, .debug_loclists and
  .debug_rnglists. Each GoDwarfCompress action reads just one file and emits
  an ELF compression header and zlib stream. GoDwarfPack joins the compact
  file and those five results, then applies the content-derived build ID.
* `--features=go_dwarf_fast` runs the same extraction, zlib BestSpeed
  compression and assembly inside GoLink, with identical output bytes.
  This isolates changes to compression from the cost of extra actions.
* `--features=go_link_plan` alone uses the original SDK compression path.
  With none of these features the default link behavior is unchanged.

There is no seed selection, persistent worker or direct CAS client.
Bazel owns input digests, action lookup and output delivery. A section at
the same path with the same digest, builder and arguments can reuse an
earlier compression action even when the final binary changes. A change to
any byte invalidates the entire section. The compact ELF and raw sections
add materialization and transfer overhead. The supported SDK still loads
archives, generates DWARF, resolves references and invokes the host linker.

This is an opt-in experiment for Go 1.26.10, Linux amd64 executable links
with cgo, normal mode, no stripping, static link, coverage, race or MSan.
It excludes go_split_link, which has a different object handoff. Explicit
compression settings in gc_linkopts take precedence. Disabling the plan
disables this experimental path. The file rewriter expects a little-endian
amd64 ET_EXEC with the section table at EOF and non-allocated debug data
after all segments. Unsupported layouts fail the experimental build. It
keeps section indices, loadable code and data, relocations and FIPS data.
Build ID notes are finalized only after compression. The selected sections
must be ordinary uncompressed PROGBITS with byte alignment. Unselected
small debug sections remain uncompressed. Consequently file size, layout
on disk, compressed data and build IDs can differ from the stock executable.

## Reproduction on a disposable checkout

Use the [Agent setup](README.md) with the matching compatibility patch.
Set AGENT, RUNNER and RESULTS to absolute paths. Start with a clean
worktree and a new results directory. A runner takes a mode and forwards
any extra arguments to Bazelisk before the six labels. Use separate
output bases for stock and the fork.

| Mode | rules_go | Flags |
| --- | --- | --- |
| stock | Agent default | None |
| cache | Patched fork | --features=go_dwarf_cache |
| fast | Patched fork | --features=go_dwarf_fast |
| plan | Patched fork | --features=go_link_plan |

Run from this directory. Keep disk and remote caching off for the main
series. The last command requires a separate directory for its local disk
cache and event logs.

```bash
python3 dwarf.py cache,stock fast plan
python3 analyze_dwarf.py "$RESULTS"
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 dwarf_disk.py
```

The timing harness rotates the first two modes and then runs the controls
on the same fork server. It edits and restores Go sources. It records
client wall time, execution counts, CPU time, output digests and section
identities outside the timed interval. The analyzer checks the action
output names in the Bazel build events against changes in raw sections.
It compares section data, type, normalized flags, address, length, link,
info, alignment and entry size, ignoring the two build ID notes and file
offsets. It also checks whole-file digests for stock versus plan and fast
versus cache. The probe revisits old section bytes after an intervening
build. Inspect Bazel's disk cache hits alongside the per-action events.
Keep raw logs and build events private because they can include local
environment details.

The disk probe reads Bazel's execution log and writes a filtered
`evidence.json` containing only action and output digests, runner names and
hit status for the sampler link pipeline. It checks all five hits and
verifies that both the link and final pack executed. To check existing
logs again, use the same probe RESULTS directory and add `--verify-only`.
