# GoPrelink dependency index on Datadog Agent

[Implementation and reproduction](PRELINK_PHASE.md)

A per-test index stayed valid in all 23 warm builds. The branch
benchmark met the time criterion. The call benchmark missed it.
Keep this feature experimental. The twenty configurations have been
evaluated on this workload only.

## Paired incremental builds

Each command requests sort_test, strings_test, version_test,
message_test, metrics_test and sampler_test. Old uses 6e038cb3 with
go_link_elf_fast. Index uses go_link_elf_phase and deps-classes:4:100.
Stock uses Agent's own rules_go. Client seconds include Bazel analysis
and execution. Link CPU sums user and system seconds from Bazel action
summaries, excluding tool builds. Both columns report medians.

| Edit | n | Stock | Old | Index | Stock CPU | Old CPU | Index CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| No edit | 3 | 0.386 | 0.504 | 0.419 | 0.000 | 0.000 | 0.000 |
| Constant | 1 | 2.768 | 1.729 | 1.283 | 1.734 | 0.623 | 0.383 |
| Loop bound | 1 | 3.064 | 1.901 | 1.807 | 2.320 | 0.097 | 0.311 |
| Branches | 3 | 2.883 | 3.180 | 3.079 | 1.724 | 1.899 | 2.009 |
| Calls | 3 | 4.351 | 4.854 | 5.725 | 7.373 | 8.106 | 9.074 |
| Branch pairs | 5 | 2.810 | 3.289 | 3.066 | 1.724 | 2.037 | 1.699 |
| Call pairs | 5 | 4.043 | 5.165 | 5.204 | 7.221 | 8.199 | 8.335 |

The original edits add one, two and three branches to newServiceLookup
in sampler or one, two and three t.Log calls to each test. Each five-pair
series starts with the third edit and alternates between two and three.
The third edit therefore contributes to both summaries. Build order
rotates across the three modes. Resets and preparation are excluded.

| Edit | Old branch | Index branch | Old calls | Index calls |
| --- | ---: | ---: | ---: | ---: |
| 2 → 3 | 2.922 | 2.596 | 4.854 | 5.182 |
| 3 → 2 | 3.289 | 3.069 | 5.165 | 5.280 |
| 2 → 3 | 3.494 | 2.593 | 4.895 | 4.856 |
| 3 → 2 | 3.880 | 3.066 | 5.403 | 5.204 |
| 2 → 3 | 2.966 | 4.447 | 5.822 | 5.374 |

Early stopping required more reuse, at least 5% lower median client time
and four wins out of five against Old in both families. Branches improved
by 6.8% with four wins. Calls regressed by 0.8% with three wins. Stock
was faster on both paired growth workloads. No-edit, constant and loop
bound builds skipped GoPrelink in both experiments, so their differences
cannot be attributed to faster symbol loading.

The five branch pairs ran five GoPrelink actions, using cached class IDs
for 3,925,230 of 3,980,015 hashed definitions. The call pairs ran thirty,
covering 14,369,475 of 14,500,086. The combined 18,294,705 of 18,480,101
(99.0%) measures direct lookups. Each definition still needs a current
owner and global ID. None of the 35 actions was skipped. The previous
pipeline had no dependency class index. The earlier prototype included
the external test archive and invalidated the sampler index on growth.
All reported figures use the corrected test-rule owner filter.

## Twenty GoPrelink configurations

One build per row, with the same six targets and six forced GoPrelink
actions. Values are summed CPU seconds. Setup includes reading the
index and is included in LoadSyms. The selection column is GoPrelink,
which includes the rest of the linker and excludes building the index.
Definitions counts direct class or event IDs. Repeats counts only
events that can reuse a previous result inside that invocation.

| Strategy | GoPrelink | LoadSyms | Setup | Definitions | Repeats |
| --- | ---: | ---: | ---: | ---: | ---: |
| sdk:4:100 | 3.918 | 0.927 | 0.000 | 0 | 0 |
| std-classes:4:100 | 4.639 | 0.954 | 0.067 | 1,992,705 | 0 |
| std-replay:4:100 | 3.979 | 0.884 | 0.147 | 1,992,705 | 1,274,458 |
| deps-classes:4:100 | 3.606 | 0.649 | 0.080 | 2,873,895 | 0 |
| deps-replay:4:100 | 3.615 | 0.699 | 0.192 | 2,873,895 | 1,939,345 |
| std-classes:1:400 | 4.132 | 0.945 | 0.059 | 1,992,705 | 0 |
| std-replay:1:400 | 3.598 | 0.883 | 0.155 | 1,992,705 | 1,274,458 |
| deps-classes:1:400 | 4.255 | 0.814 | 0.121 | 2,873,895 | 0 |
| deps-replay:1:400 | 3.894 | 0.675 | 0.179 | 2,873,895 | 1,939,345 |
| sdk:1:400 | 4.216 | 0.868 | 0.000 | 0 | 0 |
| std-replay:1:100 | 3.425 | 0.739 | 0.125 | 1,992,705 | 1,274,458 |
| deps-classes:1:100 | 4.798 | 0.692 | 0.080 | 2,873,895 | 0 |
| deps-replay:1:100 | 3.951 | 0.683 | 0.175 | 2,873,895 | 1,939,345 |
| sdk:1:100 | 5.824 | 2.192 | 0.000 | 0 | 0 |
| std-classes:1:100 | 3.588 | 0.882 | 0.070 | 1,992,705 | 0 |
| deps-classes:4:400 | 4.091 | 0.809 | 0.086 | 2,873,895 | 0 |
| deps-replay:4:400 | 4.432 | 1.228 | 0.227 | 2,873,895 | 1,939,345 |
| sdk:4:400 | 3.666 | 0.847 | 0.000 | 0 | 0 |
| std-classes:4:400 | 4.648 | 0.878 | 0.067 | 1,992,705 | 0 |
| std-replay:4:400 | 3.806 | 0.849 | 0.144 | 1,992,705 | 1,274,458 |

The minimum among dependency indexes was 3.606 CPU seconds for
deps-classes:4:100, only 0.009 below deps-replay:4:100. The overall
single-run minimum was 3.425 for std-replay:1:100. The selection rule
was restricted to the new dependency indexes to evaluate that change.
A single observation per setting cannot establish a stable ranking.
The replay snapshot covered 1,939,345 repeated events on unedited inputs,
compared with 1,274,458 for the shared standard library replay.

## Holding Go runtime settings constant

On unedited sources, each pair forced six GoPrelink actions with the
instrumented SDK loader, then six with the warm dependency index. Both
used GOMAXPROCS=4 and GOGC=100. No index producer ran. Each row shows
median aggregate CPU seconds and wins out of five. LoadSyms includes
setup and overlaps loadlib. SDK marker names denote intervals beginning
at each marker, including intervening work. Medians are independent.

| Stage | SDK | Index | Wins |
| --- | ---: | ---: | ---: |
| GoPrelink | 4.098 | 4.074 | 2 |
| LoadSyms | 0.843 | 0.624 | 4 |
| Index setup and bookkeeping | 0.000 | 0.089 | 0 |
| loadlib | 1.003 | 0.865 | 4 |
| deadcode | 0.313 | 0.295 | 4 |
| dwarfGenerateDebugInfo | 0.393 | 0.387 | 2 |
| pclntab | 0.224 | 0.272 | 2 |
| dwarfGenerateDebugSyms | 0.423 | 0.467 | 2 |
| dodata | 0.124 | 0.120 | 3 |
| Asmb | 0.691 | 0.687 | 3 |
| Asmb2 | 0.428 | 0.454 | 1 |

LoadSyms used 26% less median CPU with the index. The whole GoPrelink
difference was only 0.6% with two wins. Process CPU includes the wrapper
and child processes. Marker CPU measures the linker process. The index
does not eliminate dead-code analysis, layout, DWARF assembly or writing
the Go object. The first and second assembly intervals together consumed
more CPU than loading symbols in every indexed run.

## Where the remaining CPU went

Over the five branch and five call pairs, the selected strategy ran
35 GoPrelink and 35 GoHostLink actions. Aggregate CPU seconds across
all ten builds are shown below. This table uses sums, unlike the
per-build medians above.

| Action | Old | Index |
| --- | ---: | ---: |
| GoPrelink | 26.403 | 25.978 |
| GoHostLink | 16.278 | 15.183 |
| GoElfDebug | 6.668 | 6.755 |
| GoElfFinalize | 2.613 | 2.547 |
| GoDwarfRelocate | 0.140 | 0.145 |
| All measured link actions | 53.200 | 51.589 |

LoadSyms consumed 5.19 CPU seconds inside the indexed GoPrelink
actions, including 1.14 seconds of setup. The SDK Asmb and Asmb2
intervals consumed 7.01 seconds combined. GoHostLink remained the
largest separate action after GoPrelink. A useful next measurement
would compare the bytes changed in the generated Go object with
the bytes BFD processes on every relink.

## Cold builds and verification

One invocation per mode after --nobuild and bazel clean with a running
server and downloaded dependencies. These single observations cannot
establish an improvement in cold time.

| Mode | Client seconds | Reported link CPU seconds |
| --- | ---: | ---: |
| Stock | 112.067 | 10.112 |
| Old | 119.586 | 10.879 |
| Index | 106.752 | 12.171 |

The six GoPrelinkIndex actions consumed 2.146 CPU seconds cold and wrote
49,734,703 bytes (47.4 MiB). Each target owns one snapshot. A change to
an included archive requires rebuilding that target's entire index.
All timed commands used local Bazel action caches with disk and remote
caches disabled. Stock GoLink ran locally and the experimental prelinks
ran in Linux sandboxes.

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, four Linux amd64 CPUs,
Go 1.26.10, GCC 11.4.0, GNU BFD 2.40 and Bazel 9.3.2. The same Agent
compatibility changes applied to both forks. All 120 trial ELF digests
and all 138 warm ELF digests matched Old. The checks include intermediate
DWARF, PC and compiler-probe artifacts and resolved writes in decompressed
.debug_info. Internal test archives matched Stock. The experimental ELF
layout differs from Stock. All six tests passed on original sources and
again with three branches and three calls, with test caching disabled.
Builder unit tests and the Go 1.26.10 overlay smoke test passed.

## HTTP action cache and content store

A separate loopback HTTP probe removed the six generated indexes before
each build and requested all remote outputs. The initial build stored six
action results and five distinct blobs totaling 42,493,268 bytes. The
sort and strings targets share an identical 7,241,435-byte snapshot.
After adding one branch and again after adding one call in each test,
Bazel fetched the six action results and restored all six files. Each
round downloaded 49,734,703 bytes across six CAS requests, fetching the
shared blob twice. The deduplication saved storage in this test. Each
round reproduced all six expected ELF digests. Network timings from a
real remote cache were outside this experiment.
