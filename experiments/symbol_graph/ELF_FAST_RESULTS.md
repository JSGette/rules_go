# Twenty DWARF partition policies on Datadog Agent

[Implementation and reproduction](ELF_FAST.md)

Across the six original growth edits the selected policy reused
3,286,835 of 4,141,837 section-relative DWARF references (79.36%).
The six-way control reused 2,707,185 (65.36%). The measured time
improvement was inconsistent. Keep this feature experimental.

## Full Agent builds

Each command requests sort_test, strings_test, version_test,
message_test, metrics_test and sampler_test. The table gives median
client seconds and aggregate link CPU seconds. Control is 3b943de8
with go_link_elf_shards. Projected is go_link_elf_fast. Stock uses
Agent's pinned rules_go with its patches. Inspection is untimed.

| Edit | n | Stock | Control | Projected | Stock CPU | Control CPU | Projected CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| No change | 3 | 0.369 | 0.465 | 0.403 | 0 | 0 | 0 |
| Constant | 1 | 4.067 | 1.743 | 1.676 | 2.775 | 0.629 | 0.357 |
| Loop bound | 1 | 3.015 | 1.067 | 1.154 | 1.636 | 0.120 | 0.134 |
| Branch growth | 3 | 3.037 | 4.071 | 3.771 | 1.985 | 2.542 | 2.252 |
| New calls | 3 | 4.558 | 6.140 | 5.391 | 8.157 | 10.184 | 8.839 |
| Branch pairs | 5 | 3.125 | 3.846 | 3.401 | 1.967 | 2.493 | 2.252 |
| Call pairs | 5 | 4.686 | 6.140 | 6.654 | 8.157 | 9.745 | 10.724 |

The original series successively adds one, two and three branches to
newServiceLookup in sampler or one, two and three t.Log calls in each
test. Each paired series starts with the third edit, then alternates
between versions two and three four times. The third edit therefore
belongs to both summaries. The order of the three modes rotates.

The stopping test required improved reuse and at least 5% lower median
client time in both growth families with at least four wins in five
pairs against Control. Branch pairs improved by 11.6% with four wins.
Call pairs regressed by 8.4% with three wins. Neither family improved
reuse on the two-to-three transitions. The experiment reached its
limit of twenty policies. It did not meet the early stopping test.

| Pair | Branch control | Branch projected | Calls control | Calls projected |
| --- | ---: | ---: | ---: | ---: |
| 2 → 3 | 4.619 | 3.771 | 6.140 | 5.391 |
| 3 → 2 | 3.506 | 3.639 | 5.369 | 5.445 |
| 2 → 3 | 4.326 | 3.401 | 5.543 | 6.654 |
| 3 → 2 | 3.846 | 3.260 | 6.829 | 6.776 |
| 2 → 3 | 3.044 | 3.002 | 7.376 | 6.728 |

The projected cold build took 112.623 seconds after --nobuild and
bazel clean with a running server and prepared dependencies. Only
this mode was measured cold in this series. GoCheckLinkFlags ran six
times cold (1.289 aggregate CPU seconds) and zero times in warm builds.
Four successful GCC probes per changed prelink moved into those
cacheable actions. Other compiler checks retain their original path.

## Reuse in the full builds

Counts cover edited targets only. Each reused record avoids resolving
the target offset. GoPrelink still generates the plans and GoElfDebug
applies every record when it runs.

| Edit | Control reused | Projected reused | Eligible | Projected share | Actions before | Actions after |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| grow1 | 254,649 | 254,649 | 254,649 | 100% | 0 | 0 |
| grow2 | 254,323 | 254,323 | 254,649 | 99.87% | 1 | 1 |
| grow3 | 254,323 | 254,323 | 254,649 | 99.87% | 1 | 1 |
| calls1 | 0 | 471,259 | 1,125,962 | 41.85% | 36 | 31 |
| calls2 | 878,727 | 987,118 | 1,125,964 | 87.67% | 14 | 14 |
| calls3 | 1,065,163 | 1,065,163 | 1,125,964 | 94.60% | 7 | 8 |

Across the three call additions reuse improved from 57.55% to 74.71%.
On the five call pairs, projected GoDwarfRelocate actions used 0.161
CPU seconds in total, versus 30.424 for GoPrelink and 12.178 for
GoHostLink. A larger cache hit rate here has limited leverage over
end-to-end time. The compiler probe and partition changes were tested
together. Their individual wall time effects remain unresolved.

## Isolated Bazel replay

The sweep takes the original six-destination plans and offsets from
the Agent control builds. It separates sites from addends, partitions
the three large destinations and runs the actual GoDwarfRelocate
builder in a separate Bazel workspace. Each policy has eight builds,
including untimed setup and reset. The table sums actions and CPU over
the six edits. These CPU figures cover the relocation actions alone.

Site and target compare the respective offset to the threshold. Both
requires both comparisons to hold. Either requires at least one.
Target limits scale by 1, 1/8 and 3/8 for info, rnglists and loclists.
The primary selection metric was reused records. The same edits served
for selection and measurement. Timings are a small sample.

| Rule | KiB | Reused | Actions | CPU ms |
| --- | ---: | ---: | ---: | ---: |
| site | 512 | 2,860,306 | 62 | 180 |
| site | 1024 | 2,882,049 | 62 | 153 |
| site | 1280 | 2,921,078 | 62 | 235 |
| site | 1536 | 2,845,760 | 68 | 224 |
| site | 1792 | 2,865,319 | 69 | 228 |
| target | 512 | 2,916,895 | 55 | 179 |
| target | 1024 | 2,967,562 | 61 | 358 |
| target | 1280 | 3,009,722 | 61 | 376 |
| target | 1536 | 3,049,508 | 61 | 156 |
| target | 1792 | 2,919,997 | 69 | 150 |
| both | 512 | 2,902,651 | 55 | 192 |
| both | 1024 | 3,173,535 | 55 | 191 |
| both | 1280 | 3,286,835 | 55 | 147 |
| both | 1536 | 3,189,942 | 58 | 170 |
| both | 1792 | 3,062,806 | 66 | 186 |
| either | 512 | 2,860,306 | 62 | 199 |
| either | 1024 | 2,899,178 | 62 | 192 |
| either | 1280 | 2,937,562 | 62 | 170 |
| either | 1536 | 2,868,488 | 68 | 152 |
| either | 1792 | 2,853,262 | 70 | 151 |

## Setup and verification

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, four Linux amd64 CPUs,
Go 1.26.10, GCC 11.4.0, GNU BFD 2.40, Bazel 9.3.2. The two forks use
the same Agent compatibility changes. Separate output bases, local
stock GoLink, sandboxed experimental actions, disk and remote caches
disabled. Link CPU sums user and system time from build events and
excludes tool builds.

The 69 warm invocations cover 23 source states per mode including
resets and repeats. All 138 projected ELF digests matched the sharded
control. All internal archive digests matched stock. The slot layout
differs from stock. The checker verified the decompressed DWARF writes
and matched execution events to changed plan and base digests. Offline
projection from the original inputs reproduced 756 file digests across
27 target states. Both sets of six tests passed with test caching off.
Builder unit tests and the Go 1.26.10 overlay smoke test passed.
