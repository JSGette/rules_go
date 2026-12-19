# Caching local symbol resolution and reachability

[Datadog Agent measurements](REACHABILITY_RESULTS.md) cover execution times, symbol visits and ELF layout.

Use `--features=go_link_reachability` with the Go 1.26.10 Linux amd64 SDK.
This opts into the import plan and symbol graph paths. Disabling either
underlying feature explicitly disables this path. The earlier graph-only
experiment remains available via `--features=go_symbol_graph`.

## What Bazel computes

* GoSymbolGraph writes RGSG02 records per archive. It resolves Self, Hashed64,
  Hashed and None references to stable slots in the object's local-to-global
  symbol table. The linker still fills that table. References to other packages
  and builtins go through the normal resolver.
* An ordinary symbol qualifies for a cached reachable set only if every
  outgoing edge stays within defined symbols in the same object and every
  member qualifies. The indexer walks at most 32 distinct symbols per root,
  supports cycles and discards the whole candidate on overflow. Type symbols,
  package initializers, reflection markers, weak edges and special method
  or interface relocations prevent this shortcut. Other symbols retain
  immediate edges or use the original Go code.
* GoStdlibGraph indexes the GoStdlib archive tree once per configuration.
  It creates a matching tree of sidecars with relative paths. A binary
  consumes the tree, opening only the files for archives actually loaded.
  A change to the standard library tree invalidates the entire index action.
* The overlay hooks deadcodePass.mark before its work-queue push. If all
  members still refer to the indexed definitions, it sets their reachable
  bits directly. A changed owner (for example after hash coalescing) forces
  the stock traversal. All owners are checked before mutating any bit.
  Field tracking and -dumpdep use the original queue so their parent and
  reporting semantics survive. The linker still checks the object digest
  and still performs global symbol merging, dynamic reachability, layout
  and relocations.

## Counters

`ClosedRoots` counts newly marked roots handled without a queue push.
`ClosedGroups` is the subset with at least one other member in the set.
`ClosedChildren` counts additional previously unmarked members. A single
leaf counts as a root, not as a multi-symbol group. `ChangedDefinitions`
counts declined shortcuts. `Visits` counts actual pops, so the approximate
share of work-queue entries avoided is (ClosedRoots + ClosedChildren)
divided by (Visits + ClosedRoots + ClosedChildren). Compare that estimate
to the observed Visits in the graph-only variant for the same binary.
`ResolvedSlots` and `DynamicRefs` count only outgoing references handled
in MarkGraph. They exclude stock paths and the closed-set shortcut.
`StdArchives` is included in Archives. Snapshots are retained if GoLink
does not run.

## Reproduce

Follow [the harness setup](README.md) with GRAPH pointing at 65825d7e.
Use the same Agent compatibility changes in a new checkout of this branch
and export its path as REACH_RULES. Extend the runner's case statement with

```bash
 reach) flags+=(--override_module=rules_go="$REACH_RULES" --features=go_link_plan --features=go_link_reachability) ;;
```

With a fresh RESULTS directory and the other variables from the setup,
run the following from the fork root.

```bash
export REACH=1
python3 experiments/symbol_graph/datadog.py
python3 experiments/symbol_graph/summarize.py "$RESULTS"
go run experiments/symbol_graph/layout.go "$RESULTS/snapshots" > "$RESULTS/layout.csv"
```

This runs one reference build and four builds per scenario for each of the
four modes. The order rotates for each repetition. The graph columns in
measurements.csv compare the union of per-archive manifest files between
consecutive builds of the same mode. The stdlib tree is accounted for
separately. RGSG02 stores closure members in place of immediate edges,
so its reference counts should only be compared within the same mode.

The layout utility requires Linux ELF binaries with a symbol table. It
compares each changed executable to its prior version. For nonempty .text
functions with unique names and addresses it checks addresses, sizes and
final machine bytes. Payload bytes are the sum of the symbol sizes.
Separately, it reconstructs the complete file's SHA-256 using 4 KiB
blocks from the preceding executable and any remaining new blocks.
The block counts exclude manifest and transfer overhead. Both checks
are offline and use the fully linked binaries. Neither shows which
relocations can be safely skipped before the next link.

The standalone smoke test requires Python 3 and the SDK. It tests both
formats, linker output and dependency dumps. An SDK-internal test checks
cycles, a remapped descendant, size limits and open components.
