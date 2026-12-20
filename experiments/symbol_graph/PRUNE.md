# Pruning dead function bodies before GoLink

[Datadog Agent measurements](PRUNE_RESULTS.md) · [Package plan](../link_plan/README.md)

Enable `--features=go_link_prune` for the Go 1.26.10 Linux amd64 SDK and
Linux amd64 test binaries. With no further flags the prototype selects
the test's internal archive. This is the package compiled together with
its same-package tests. To follow one package through its consumers,
including ordinary executables, also set

```text
--define=rules_go_prune_import=github.com/DataDog/datadog-agent/pkg/version
```

The value is the exact rules_go import map. Keep it fixed across the edit
loop. It selects the test archive for that package, or an unambiguous
transitive Go archive when used by another target. The main archive is
excluded. A consumer without a match retains GoLinkPlan. The setting is
a prototype interface and changing it can invalidate Bazel analysis.

## Action graph

1. **GoLinkPlan** prepares the existing package import configuration.
2. **GoLinkShape** takes the selected archive and the plan. It produces
   an archive with zeros in place of eligible machine instructions and
   two import configurations. One directs the analysis to this archive.
   The other directs the final link to the projected archive. Paths are
   stable within the execroot.
3. **GoLinkReach** runs a Go SDK linker overlay through the end of the
   SDK deadcode pass. The main archive, other dependencies, options and
   target are those of this executable. The selected archive's instruction
   bytes are absent. The action records an ordered subset of dead ranges
   and a SHA-256 digest of the shape. It exits before layout, relocation,
   debug compression or host linking. The output contains no addresses,
   clock values, absolute paths or previous build state.
4. **GoLinkProject** recomputes the shape from the original archive,
   checks the mask digest and validates that its ranges form an ordered
   subset of the eligible definitions. It restores all instructions
   outside those ranges. The compiler's archive stays intact.
5. **GoLink** invokes the usual SDK linker on the projected archive.
   It has no dependency on the raw selected Go archive in its archive
   set. Native inputs, stamps and tools remain protected even on path
   overlap. Bazel can keep the final action key across a dead edit.
   No action reads the previous executable.

The two intermediate archive files are each as large as the original.
Bazel can cache them independently. A change to a dead immediate that
leaves all other bytes intact still runs compilation, GoLinkShape and
GoLinkProject. The two expensive actions, GoLinkReach and GoLink, can
both stay cached. A change to a live immediate can reuse GoLinkReach
while rerunning GoLink. A changed call target or other relocation changes
the shape, forcing a fresh reachability pass. The final linker always
does its own reachability work when it runs.

## Safety boundary of the experiment

The shape transformation relies on the pinned Go linker's deadcode
algorithm using relocation edges and metadata for ordinary text. The
plugin preserves the contents of type data, method tables and other
non-text sections consumed by the linker. It considers only package
definitions of kind STEXT with matching data and symbol sizes. It excludes
duplicate-eligible symbols, linkname symbols, ABI wrappers, package init
symbols, Wasm exports and symbols flagged as Go types, itabs or dictionaries.
Unmatched or ambiguous object members and definitions that do not own
their global symbol are retained. The final mask is specific to one link.
The artifact is a trusted output of Bazel actions.

Code size, relocations, inline copies, debug information, exported data
and fingerprints can all invalidate reuse. An unreachable standalone
function can have reachable inlined copies. This prototype deliberately
keeps such changes visible. It does not remove whole symbols, rewrite
object indices or infer reachability from a source-level call graph.

The experiment is off by default. It requires the ordinary GoLinkPlan
path and excludes coverage, race, MSan, split linking and the other
symbol, load, fragment, relocation and DWARF experiments. No claim is
made for other SDK versions or every native linking configuration.

## Reproduction

Use the [Agent setup](LOAD.md#reproduction), Python 3.11 or newer, a
disposable clean checkout and a runner building the same six tests.
Set AGENT, RUNNER, RESULTS and BASES to absolute paths. Use stock, plan
and prune modes with respective output bases ob-rp-stock, ob-rp-load
and ob-rp-replay under BASES. Plan uses go_link_plan alone. Selected
uses prune with the import map above. The http mode builds only
//pkg/util/sort:sort_test with prune. Keep remote and disk caching off
outside the HTTP test. Never run these scripts concurrently on one
checkout. They temporarily edit sources and restore them on exit.

Save the first build after a clean in each mode's RESULTS subdirectory
as cold.wall (seconds), cold.log and cold.bep (JSON build events). From
experiments/symbol_graph run

```bash
./smoke.sh /path/to/go1.26.10/bin/go
python3 prune.py --cold
python3 prune.py
python3 prune.py --analyze
python3 prune_selected.py
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 prune_http.py
```

The HTTP check moves the generated sort_test out of its disposable
output base, which must be on the same filesystem as RESULTS. A temporary
loopback server retains the measured binary and matching action result.
Only export the filtered evidence. The raw execution and build event
logs may contain local environment settings.
