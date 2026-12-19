# Agent measurements for go_link_reachability

The six original executables required 299,677 queue pops, down from
671,352 with go_symbol_graph. Most shortcuts were leaves. Of 365,719
closed roots, 4,937 had another member, and marking them saved another
5,956 enqueues. A change of owner forced the original traversal 3,610
times. Of the 1,170,449 references processed via indexed immediate
edges, 1,095,947 used precomputed local slots. Imported package and
builtin references still required dynamic resolution.

## Initial executables

| Binary | Stdlib archives | Previous pops | New pops | Reduction | Marked children |
| --- | ---: | ---: | ---: | ---: | ---: |
| message_test | 218 | 107,339 | 45,292 | 57.8% | 1,071 |
| metrics_test | 227 | 150,020 | 66,982 | 55.4% | 1,242 |
| sampler_test | 216 | 152,534 | 71,538 | 53.1% | 1,111 |
| sort_test | 209 | 84,550 | 37,405 | 55.8% | 806 |
| strings_test | 209 | 92,419 | 41,094 | 55.5% | 913 |
| version_test | 209 | 84,490 | 37,366 | 55.8% | 813 |

For each executable in each of the 17 input states, the new pop count
plus closed roots and newly reached children matched the previous pop
count. For skipped links, both counters are snapshots of the last link.

## Median client seconds

| Scenario | Stock | Plan | Graph | Reachability | Change vs graph |
| --- | ---: | ---: | ---: | ---: | ---: |
| No edit | 1.378 | 1.461 | 1.489 | 2.336 | +56.9% |
| Inactive noops | 5.773 | 1.904 | 2.549 | 2.336 | -8.3% |
| Edit sampler | 7.923 | 8.917 | 9.448 | 9.825 | +4.0% |
| Edit six tests | 14.544 | 12.921 | 16.304 | 16.400 | +0.6% |

The new variant took 368.331 seconds cold with a fresh server and
empty action cache after --nobuild. For orientation, earlier single cold
measurements in the same environment were 355.503 seconds for stock,
310.647 for plan and 339.859 for graph. Cold runs were not interleaved.
The reachability build produced 331 application/dependency indexes and
a tree with 350 standard library indexes (11,094,418 bytes). No incremental
build regenerated this tree. Each active sampler edit regenerated one
application index.

## Median CPU seconds

| Scenario | Stock | Plan | Graph | Reachability | Change vs graph |
| --- | ---: | ---: | ---: | ---: | ---: |
| No edit | 0.000 | 0.000 | 0.000 | 0.000 | — |
| Inactive noops | 4.712 | 0.000 | 0.014 | 0.011 | -18.5% |
| Edit sampler | 4.250 | 5.267 | 5.935 | 6.627 | +11.7% |
| Edit six tests | 24.160 | 22.332 | 25.735 | 28.053 | +9.0% |

Sum of user and system time for GoLink, GoSymbolGraph and GoStdlibGraph
from BEP, then median of the four builds. GoLinkPlan did not execute
in the edit loop. All 28 links after active edits still ran for each
variant. All three fork variants skipped the four unnecessary links for
the inactive dependency. This optimization comes from GoLinkPlan.

## Individual samples in seconds

| Scenario | Stock | Plan | Graph | Reachability |
| --- | --- | --- | --- | --- |
| No edit | 1.371, 2.034, 1.385, 1.033 | 1.456, 1.466, 2.037, 1.033 | 1.496, 2.123, 1.306, 1.482 | 2.412, 1.784, 2.260, 2.524 |
| Inactive noops | 6.273, 5.272, 4.638, 11.099 | 1.818, 1.651, 1.990, 4.771 | 2.439, 1.492, 2.659, 2.793 | 1.927, 2.634, 2.038, 3.385 |
| Edit sampler | 7.408, 8.033, 11.858, 7.813 | 7.747, 9.565, 8.295, 9.540 | 11.728, 8.027, 8.931, 9.966 | 9.985, 9.666, 5.891, 11.269 |
| Edit six tests | 10.023, 16.361, 17.316, 12.726 | 12.909, 17.170, 12.497, 12.933 | 19.390, 18.703, 11.633, 13.905 | 11.364, 18.214, 16.235, 16.565 |

## Layout and output reuse after linking

| Change | Function samples | Address and size | Also identical code | Identical function bytes¹ | Reusable ELF bytes² | Same offset² |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| single1 | 10,503 | 100.000% | 98.658% | 96.316% | 96.007% | 96.007% |
| single2-4 | 31,509 | 100.000% | 100.000% | 100.000% | 99.941% | 99.941% |
| all1 | 44,470 | 47.900% | 31.351% | 16.588% | 5.877% | 5.261% |
| all2-4 | 133,410 | 100.000% | 100.000% | 100.000% | 99.920% | 99.920% |

¹ Fraction of measured function payload in functions with the same name,
address, size and identical machine code. Locations come from the .text
symbols in each new executable. Only unambiguous names and start addresses
are used. Ratios pool counts or bytes for all changed binaries in the row.

² Fraction of complete ELF bytes reproducible from the preceding version
of that executable in 4 KiB blocks, with and without requiring the same
offset. The reconstruction digest matched for all 28 changed executables.
These measurements use the finished ELF files and do not measure cached
relocation work or remote cache hits.

Single1 lengthens a warning string. All1 inserts a t.Log call in each
test. Subsequent edits change one digit without changing string length.
The four observations are intentionally different. These selected edits
do not represent an average development workload.

## Setup

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, Linux amd64, four CPUs,
16 GiB, Bazel 9.3.2 and Go 1.26.10, local execution without remote or
additional disk cache. Stock uses rules_go 0.65.0 plus Agent patches.
Plan uses 6faa653a and graph uses 65825d7e. All forks have Agent
compatibility changes. Four reference commands were followed by four
rotating repeats per edit category, 68 builds total. The 306 executable
comparisons to stock matched by SHA-256. All 96 focused test invocations
succeeded outside the timed interval. See [protocol](REACHABILITY.md).

## Diagnostic link phases

One additional serial build per fork variant on restored sources, using
`--jobs=1 --@rules_go//go/config:gc_linkopts=-benchmark=cpu`. Sum of
cmd/link phase durations in seconds across six executables. Loadlib
allocation is cumulative Go heap allocation in MiB across those phases,
not peak memory. Execution order was graph, reachability, then plan.

| Mode | Loadlib | Deadcode | Loadlib + Deadcode | Loadlib MiB | Hostlink | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| plan | 2.540 | 0.589 | 3.128 | 271.292 | 10.561 | 17.095 |
| graph | 5.913 | 0.791 | 6.704 | 309.391 | 8.533 | 21.426 |
| reach | 6.347 | 0.391 | 6.737 | 401.564 | 12.376 | 23.245 |

The decline in deadcode time was about the same size as the increase in
loadlib time. Reading graph files, decoding slices and checking object
digests remain on the load path. Hostlink also varied substantially
across the three runs. With only one serial observation per mode these
phase timings are diagnostic. The warm series does not demonstrate a
general speedup. Keep this option experimental.

For single1 all 10,503 functions retained their addresses and sizes,
but 141 had different bytes. A cache of relocated code would also
need to validate symbol targets and their addresses. Identical layout
alone is insufficient.

After restoring the checkout, all six complete Bazel test targets passed
with linux-sandbox for GoLink and cached test results disabled. The
standalone smoke test passed, including the SDK loader tests for cycles,
changed owners and bounded closure size.
