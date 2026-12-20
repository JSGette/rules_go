# Local text slots and ELF relocation actions

`--features=go_link_elf_slots` extends the [ELF template](TEMPLATE_ELF.md)
for changes that grow code in the internal test archive. It inherits the
Go 1.26.10, external Linux amd64, unstripped cgo and GNU BFD constraints.
See [Agent measurements](ELF_SLOTS_RESULTS.md).

## Layout

The loader identifies live text by the object defining each symbol. Only
the archive passed as the instruction template participates. Within a run
of local text, the linker rounds the next address to 128 bytes. At the end
of a run, it rounds up to 4096 bytes. Non-local runs keep the standard
packing. The linker still lays out all functions in order and uses its
normal gap filling. Growth beyond a boundary, changes outside the test
archive and new or removed symbols can move later addresses. This has
a smaller scope than the older [global slots](SLOTS.md).

Padding changes code addresses, debug information and build IDs.
`--features=go_link_elf_pad` is the matched reference. It uses identical
padding and leaves all relocation calculations in the SDK. Neither
feature is enabled by default. Do not mix with other layout experiments.

## Actions

GoPrelink still computes reachability, layout, debug records and all
native ELF relocations. During assembly it defers the same eligible
four-byte, non-weak R_CALL and R_PCREL operations between STEXT symbols
in the same section as [the earlier experiment](RELOCATIONS.md). Each
write records its site, destination and signed addend. Output order
follows the SDK text list, independent of parallel writer scheduling.

* GoRelocate 0 receives operations where both endpoints are outside
  the test archive. Its input can remain identical when an edit fits
  within the reserved area.
* GoRelocate 1 receives operations touching the archive at either end.
  An edit can change one of these branch offsets even with stable
  function entry addresses.
* GoHostLink reads the unfilled version 5 recipe. It does not depend
  on either patch. GoElfDebug retains its own DWARF action.
* GoElfFinalize applies the two sets of rel32 writes in the final
  executable at the mapped Go contribution to .text. It tracks ownership
  of all four bytes, including zero displacement bytes. It rejects
  overlapping relocations or instructions and then performs the existing
  DWARF and build ID finalization.

The two actions reuse the RGR1 and RGP1 formats. No previous executable
or explicit seed is needed. A hit saves the computation of displacements.
The SDK must still walk the relocation records on a GoPrelink miss.
New PC tables or DWARF records can change go.o and force another host
link even when all entry addresses remain stable.

## Reproduction

Use the [Agent setup](TEMPLATE_ELF.md#reproduction), Bazelisk, nm,
readelf, Python 3.11+ and disposable checkouts. Set AGENT, FORK, BASES,
RESULTS and RUNNER to absolute paths. FORK is the compatibility-patched
checkout with this change. ELF_FORK points at ad491b33 with the same
compatibility patch. RUNNER points to elf_slots_runner.sh. Use three
dedicated output bases and an empty results directory on one filesystem.
The scripts temporarily edit tracked Agent files. Do not run them
concurrently in the same checkout.

Run from experiments/symbol_graph with DD_BAZEL_REMOTE_CACHE=off.
Warm up all three output bases first. For a cold build, clean the
dedicated output base for that mode after preparing its dependencies.
Measure the next invocation with the running server.

```bash
set -e
mkdir -p "$RESULTS" "$BASES"
for mode in stock elf local; do "$RUNNER" "$mode"; done
python3 elf_slots.py --cold
python3 elf_slots.py
python3 elf_slots.py --analyze
"$RUNNER" test
python3 elf_slots.py --edited-tests
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 elf_slots_http.py
```

All warm commands request Bazel action events. The analyzer checks
the execution records against changes in plan and patch hashes, the
resolved values against the executable, and each binary against its
layout control. Inspection and the extra pad builds are untimed.
The HTTP probe uses a temporary loopback cache and moves one generated
patch aside before each build. Keep raw logs private.
