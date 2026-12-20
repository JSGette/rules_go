# DWARF destination reuse on Datadog Agent

[Implementation and reproduction](ELF_SHARDS.md)

Splitting the plan isolated .debug_line when adding branches in
sampler. The two later edits each reused 254,323 of 254,649 eligible
references. Median build time for the three edits was essentially flat.
Adding calls in six tests showed a different tradeoff. More than half
of the records were reused, but the additional actions consumed
slightly more aggregate relocation CPU.

## Six targets per command

Seconds for Agent's stock rules_go, one DWARF action per target
(5cfc446a) and six destination actions per target. CPU sums linker
action user and system times from Bazel build events, excluding tool
builds. Times include unchanged targets. Inspection is untimed.

| Edit | Stock | One | Six | Stock CPU | One CPU | Six CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| hot | 0.442 | 0.401 | 0.406 | 0.000 | 0.000 | 0.000 |
| limit | 2.314 | 1.796 | 1.748 | 1.707 | 0.298 | 0.389 |
| iterations | 2.249 | 1.106 | 1.285 | 1.629 | 0.084 | 0.083 |
| grow | 3.606 | 4.877 | 4.871 | 2.220 | 3.628 | 3.196 |
| calls | 5.093 | 6.537 | 6.112 | 9.189 | 10.470 | 10.059 |

* hot is the median of three no-op builds.
* limit changes maxCatalogEntries from 5000 to 5001. iterations changes
  the TestCatalogRegression loop bound. Each was run once. Both
  prototypes skipped prelink, host link and DWARF relocation in both.
* grow adds one, two and three branches to newServiceLookup. Client
  times with one action were 4.811, 4.877 and 5.819 seconds. With six
  they were 3.430, 4.871 and 4.988.
* calls adds one more t.Log to each of six tests per step. Times with
  one action were 6.537, 5.480 and 7.331 seconds. With six they were
  6.183, 5.893 and 6.112.

Growth rows show medians over different edits. Each edited target
still ran GoPrelink, GoHostLink and GoElfDebug. Both growth medians
were slower than stock. The small samples and variation between steps
limit conclusions about wall time.

After a no-build analysis and bazel clean with prepared dependencies
and a running server, a single cold build took 109.748 seconds for
stock, 125.493 for one action and 106.458 for six. Link CPU was
8.089, 12.325 and 10.115 seconds respectively. There was one
sample per mode, in the order six, stock, one. The cold timings
cannot establish a speedup. For example, Bazel reported action
execution starting at 22.194, 25.304 and 19.856 seconds,
respectively.

## Reuse and action cost

Only edited targets enter the denominators below. CPU is summed over
GoDwarfRelocate actions on that step. A skipped action reuses the
resolved offsets. The SDK still visits references and the consumer
still applies the writes and compresses .debug_info.

| Step | Skipped before | Skipped after | References reused after | Share | Before CPU ms | After CPU ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| grow1 | 1/1 | 6/6 | 254,649 / 254,649 | 100% | 0 | 0 |
| grow2 | 0/1 | 5/6 | 254,323 / 254,649 | 99.87% | 14 | 3 |
| grow3 | 0/1 | 5/6 | 254,323 / 254,649 | 99.87% | 16 | 2 |
| calls1 | 0/6 | 0/36 | 0 / 1,125,962 | 0% | 62 | 103 |
| calls2 | 0/6 | 22/36 | 878,727 / 1,125,964 | 78.04% | 40 | 36 |
| calls3 | 0/6 | 29/36 | 1,065,163 / 1,125,964 | 94.60% | 37 | 15 |

Across grow, reuse went from 254,649 to 763,295 out of 763,947.
Only 314 records changed in each of grow2 and grow3, all in the
326-record .debug_line plan. Relocation CPU fell from 30 to 5 ms
across three edits. The sharded prelink alone took 5.747 CPU seconds.

Across calls, reuse went from zero to 1,943,890 of 3,377,890 (57.55%).
The number of relocation processes rose from 18 to 57, with 154 ms of
CPU against 139 ms before. The first edit accounts for most of this
overhead. In calls2 sort_test missed all six, metrics_test and
sampler_test missed line and rnglists, version_test missed line and
loclists, and the remaining tests missed line. On calls3 only line
missed across all six, plus loclists for metrics_test.

All base digests were stable across these edits. The plans still
encode absolute sites within the Go contribution. Comparing the
initial and calls3 .debug_abbrev plans by ordinal, all 1,508 addends
matched. Of the sites, 684 stayed fixed, 805 moved by 93 bytes and
19 moved by 102. A possible next experiment is to separate placement
from the payload by using compilation-unit-relative sites. Extra
processes per compilation unit would merit particular scrutiny.

In the original tree, 1,125,914 records across the six executables
required 19,140,754 bytes for the old plans, bases and patches and
18,015,308 for the new ones. Moving the tag into the header saves
one byte per reference before header overhead. These are logical
sizes before compression and CAS deduplication.

## Recovery and correctness

A separate loopback HTTP cache retained only the six initial action
results and corresponding blobs. Removing the six local patch files
before each sampler build produced six remote AC hits at grow1.
Bazel reused local metadata for the five stable destinations in grow2
and grow3. The trace shows 16 successful CAS downloads totaling
6,106,440 bytes. Only the .debug_line patch was rebuilt on those two
steps. Remote cache performance on a real network remains unmeasured.

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, Go 1.26.10, GNU BFD
2.40, Bazel 9.3.2 and four Linux amd64 CPUs. Targets were sort_test,
strings_test, version_test, message_test, metrics_test and sampler_test.
Stock used Agent's rules_go 0.65.0 with three patches. Both forks used
the same Agent compatibility changes. Separate output bases, local
stock GoLink, sandboxed experimental linkers and disk and remote
caches off for timings. The warm series rotated the three modes.

All 90 final ELF digest comparisons matched the single-action control.
The slot layout differs from stock. All internal archive digests matched
stock. Partitioning the previous cold plans, bases and patches offline
reproduced all 108 new file digests. The harness independently
validated resolved values in decompressed .debug_info. Both original
and edited sources passed six tests each with test result caching off.
The Go 1.26.10 overlay smoke test and builder unit tests passed.
