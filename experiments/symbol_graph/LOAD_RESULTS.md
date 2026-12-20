# Reusing standard library symbol classes on Datadog Agent

[Implementation and reproduction](LOAD.md) · [Previous relocation experiment](RELOCATIONS_RESULTS.md)

The shared index served **86.19% of hashed definitions across 24
incremental relinks**. All 24 still ran GoLink. The indexed LoadSyms
finished sooner in 6 of the 24 matched pairs with four Bazel jobs.
The timings give no consistent reason to enable the index by default.
The reproducible saving came from the existing GoLinkPlan, which avoided
all three relinks for edits in an unused package.

## Client elapsed seconds

| Scenario | Stock | Control | Index |
| --- | ---: | ---: | ---: |
| Cold | 113.707 | 125.150 | 115.704 |
| No change | 0.470 | 1.082 | 0.982 |
| Unused package | 2.572 | 0.718 | 0.580 |
| Sampler string | 3.563 | 3.760 | 2.902 |
| Six tests | 5.046 | 6.959 | 6.035 |
| Sampler body growth | 4.432 | 3.071 | 3.176 |

* Stock uses the Agent's rules_go 0.65.0 and three standard patches.
* Control uses the fork's GoLinkPlan and instrumented Go linker, with
  the SDK's original hash maps.
* Index uses the same fork, plan and instrumentation with a shared
  GoStdlibLoadIndex artifact. Compare these last two to isolate the index.

We built six test executables on Linux amd64 with four CPUs, Bazel 9.3.2,
Go 1.26.10, Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd and
JSGette/rules_go 5ed3e502 with Agent compatibility changes. The main
series ran locally with disk and remote caching disabled. Each mode had
its own output base. Cold includes a new server and analysis after a
batch --nobuild in a fresh base. The repository downloads and OS page
cache could be warm. Cold ran once per mode.

The warm rows are medians of three trials per mode, rotating the order.
The six-test edits add one t.Log call per test and then change a digit
twice. Body edits grow newServiceLookup by one conditional at a time.
The 57 builds include initial checks and resets, excluded from medians.
Source edits, reading outputs and comparing digests are outside the timer.
The client timings include emitting build events. Results are noisy even
on unchanged inputs, where all three modes ran zero links.

## GoLink CPU seconds

| Scenario | Stock | Control | Index |
| --- | ---: | ---: | ---: |
| No change | 0.000 | 0.000 | 0.000 |
| Unused package | 2.028 | 0.000 | 0.000 |
| Sampler string | 2.537 | 2.065 | 1.636 |
| Six tests | 8.693 | 10.958 | 9.728 |
| Sampler body growth | 2.414 | 1.677 | 2.254 |

These are medians of Bazel's summed user and system CPU time for GoLink
actions per build. The separate cold GoGraphLinkerBuild consumed 49.978
CPU seconds in Control and 48.392 in Index. Producing the index itself
cost 0.292 CPU seconds. These actions can overlap with compilation.

## How much work the index can share

One 6,018,669-byte index covers 350 standard library archives containing
411 Go objects. It assigned 499,447 hashed definitions to 173,691 distinct
keys. Two independent generations and Bazel produced identical bytes.
The initial six links saw the following subsets, counting each shared
archive once per consuming link.

| Binary | Stdlib archives | Hashed definitions | Direct IDs | External hits | Fallback | Table coverage |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| message_test | 218 | 447,638 | 342,007 | 68,694 | 36,937 | 91.75% |
| metrics_test | 227 | 641,549 | 358,184 | 184,906 | 98,459 | 84.65% |
| sampler_test | 216 | 796,003 | 329,478 | 312,349 | 154,176 | 80.63% |
| sort_test | 209 | 336,879 | 321,012 | 9,175 | 6,692 | 98.01% |
| strings_test | 209 | 337,494 | 321,012 | 9,792 | 6,690 | 98.02% |
| version_test | 209 | 340,418 | 321,012 | 10,595 | 8,811 | 97.41% |
| All | 1,288 | 2,899,981 | 1,992,705 | 595,511 | 311,765 | 89.25% |

The six binaries contained 4,784,899 definitions in total. The denominator
for coverage includes only the 2,899,981 hashed ones. Direct IDs use
ordinals followed by key validation. Other archives probe the index by
key. Misses go to the SDK hash maps. The links replaced 194 owners with
larger definitions while keeping their global IDs.

The 24 relinks after active edits weight sampler more heavily. Of
13,476,012 hashed definitions, 7,954,983 used direct IDs, 3,660,632 matched
by key and 1,860,397 fell back to the SDK maps. Every link still reads
archives, visits definitions and assigns global symbols. These counts
measure lookup coverage. They cannot be read as a fraction of CPU saved.

## Paired LoadSyms elapsed times

| Edit | Matched links | Control ms | Index ms | Setup ms | Faster with index |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sampler string | 3 | 828.2 | 1436.2 | 25.6 | 2 |
| Six tests | 18 | 4438.2 | 6145.6 | 303.2 | 3 |
| Sampler body growth | 3 | 648.3 | 891.1 | 39.2 | 1 |
| All active edits | 24 | 5914.7 | 8473.0 | 367.9 | 6 |

Each pair uses the same edited sources and target in Control and Index.
These are sums of elapsed intervals inside the linker. Parallel actions
overlap. The median paired increase was 67.0 ms. Setup includes reading
and checking the file, allocating owners and binding live objects. It is
included in the Index column. Removing setup time alone would leave
the measured total above Control. The sampler string result includes a
995 ms indexed run, so the sum and the win count tell different stories.

## One Bazel job

We repeated the six-test edits with --jobs=1 and the SDK's
-benchmark=cpu, alternating which mode went first. Values are totals
for six links per edit. Loadlib includes LoadSyms. The Go phase timers
measure elapsed time. The allocation counts use runtime.MemStats.

| Edit | Control Loadlib ms | Index Loadlib ms | Control LoadSyms ms | Index LoadSyms ms |
| --- | ---: | ---: | ---: | ---: |
| Add calls | 1616.2 | 2393.0 | 1360.9 | 2245.2 |
| Change digits | 1737.1 | 866.2 | 1556.0 | 746.0 |
| Change digits again | 1448.5 | 1031.8 | 1287.8 | 882.8 |

Median Loadlib allocation volume rose from 284,505,064 to 290,987,080
bytes per six links (+6.18 MiB), with 104,707 versus 114,476 allocations.
Median total GoLink CPU went from 9.546 to 8.608 seconds. The direction
of the timing difference changed across edits and concurrency settings.
Three samples cannot establish a dependable speedup.

## Correctness and recovery

All six executable SHA-256 digests agreed across the three modes in all
19 source states. The serial binaries also matched Stock. All six tests
passed with sandboxed GoLink and test result caching disabled. The main
series used one index digest and never ran its producer again.

In a separate fresh Bazel disk cache, we built the six targets, moved
the generated index aside and changed the sampler string. The execution
log recorded a disk cache hit with the same index action and output
digests. The sampler link ran with a new action digest and produced the
same binary as Stock for the edit. Remote caching was not exercised.

The next useful experiment would need to skip a larger unit of work,
such as visiting a whole group of objects during symbol loading. It
should retain the control and check whether the reduced visits pay for
reading the cached representation and mapping local IDs to global IDs.
