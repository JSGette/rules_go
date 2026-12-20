# Replaying hashed definitions on Datadog Agent

[Implementation and reproduction](REPLAY.md) · [Earlier class index](LOAD_RESULTS.md)

The snapshot avoided repeating the owner and attribute work for
**5,092,368 of 7,954,983 standard library ordinals (64.01%)**
across 24 incremental relinks. All 24 still ran GoLink. The median paired
change in LoadSyms CPU was -2.9 ms. Total CPU for the phase
rose from 5.302 to 6.391 seconds. These timings do not justify enabling
replay by default.

## Client elapsed seconds

| Scenario | Stock | Class index | Replay |
| --- | ---: | ---: | ---: |
| Cold | 128.418 | 116.222 | 122.593 |
| No change | 0.444 | 1.046 | 0.479 |
| Unused package | 2.148 | 0.455 | 0.483 |
| Sampler string | 2.775 | 3.343 | 2.727 |
| Six tests | 4.621 | 5.267 | 5.358 |
| Sampler body growth | 3.943 | 4.071 | 4.186 |

* Stock uses the Agent's rules_go 0.65.0 and three standard patches.
* Class index uses go_link_load on this fork, with the original
  [shared class lookup](LOAD.md).
* Replay uses go_link_replay on the same revision. Both fork modes
  use GoLinkPlan and the same instrumented Go linker.

We built the same six test executables on Linux amd64 with four CPUs,
Go 1.26.10, Bazel 9.3.2, Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd
and JSGette/rules_go aadf8ee7 with Agent compatibility changes. Each cold
run started a new server after batch --nobuild in its own empty output
base. Dependencies and OS caches could be warm. Cold ran once per mode
in Stock, Replay, Class index order. Some separate fixture checks overlapped
cold startup. Cold differences are descriptive only.

The main series used local execution with disk and remote caching off.
Warm rows are medians of three trials per scenario, rotating mode order.
The six-test series adds one t.Log call per test, then replaces a digit
twice. Body edits add one conditional at a time to newServiceLookup.
Initial checks and resets are included in the 57 builds and excluded
from the table. Source edits and reading outputs fall outside the timer.

No-change builds ran zero links. For each of the three edits in the unused
telemetry package, Stock ran one link and both fork modes ran zero.
GoLinkPlan accounts for that win. An action skipped by the plan provides
no evidence on work inside LoadSyms.

## GoLink CPU seconds

| Scenario | Stock | Class index | Replay |
| --- | ---: | ---: | ---: |
| No change | 0.000 | 0.000 | 0.000 |
| Unused package | 1.512 | 0.000 | 0.000 |
| Sampler string | 1.681 | 2.143 | 2.021 |
| Six tests | 8.220 | 9.304 | 9.273 |
| Sampler body growth | 2.262 | 2.680 | 2.665 |

These are per-build medians of Bazel's summed user and system CPU time.
The separate cold GoGraphLinkerBuild took 48.266 CPU seconds with the
class index and 53.692 with replay. The respective artifact producers
took 0.253 and 0.511 CPU seconds. Actions can overlap with compilation.

## Two kinds of reuse

Bazel built the 8,291,082-byte snapshot once and reused it across all
warm builds. It covers 350 standard library archives, 411 Go objects and
499,447 definitions. There are 173,691 distinct keys and 173,789 distinct
combinations of key, size, alignment and flags. The older 6,018,669-byte
index stores keys and ordinal mappings without the extra effects.

Within a link, each already applied effect can supply its global number
directly. The following counts are for the six original binaries. Common
objects are counted once per consuming link.

| Binary | Hashed definitions | SDK ordinals | First effects | Repeated effects | Repeated / SDK | Objects with all effects ready |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| message_test | 447,638 | 342,007 | 124,374 | 217,633 | 63.63% | 6 |
| metrics_test | 641,549 | 358,184 | 128,785 | 229,399 | 64.05% | 6 |
| sampler_test | 796,003 | 329,478 | 117,979 | 211,499 | 64.19% | 6 |
| sort_test | 336,879 | 321,012 | 115,703 | 205,309 | 63.96% | 5 |
| strings_test | 337,494 | 321,012 | 115,703 | 205,309 | 63.96% | 5 |
| version_test | 340,418 | 321,012 | 115,703 | 205,309 | 63.96% | 5 |
| All | 2,899,981 | 1,992,705 | 718,247 | 1,274,458 | 63.96% | 33 |

Across active edits, which weight sampler more heavily, repeated effects
accounted for 37.79% of the 13,476,012 hashed definitions including
application archives. In 135 of 6,528 indexed object visits all hashed
effects were ready and there was at least one such effect. Every link
still validates metadata, traverses the ordinal stream and fills the
local symbol tables. Repetition counts are separate from cache hit rates
and from the share of total CPU avoided.

## Paired LoadSyms CPU

Each pair uses the same source state and executable. Values below sum
user and system milliseconds for the whole linker process during LoadSyms.
Setup includes I/O, checksums, metadata validation and binding and
is part of the corresponding total. The 24 pairs exclude seven reset
links and all skipped links.

| Edit | Links | Index CPU ms | Replay CPU ms | Index setup | Replay setup | Less CPU with replay |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sampler string | 3 | 714.6 | 1141.7 | 32.6 | 71.2 | 2 |
| Six tests | 18 | 3501.7 | 3696.5 | 217.3 | 546.7 | 10 |
| Sampler body growth | 3 | 1085.3 | 1553.1 | 130.5 | 93.7 | 1 |
| All active edits | 24 | 5301.6 | 6391.3 | 380.3 | 711.6 | 13 |

The next table gives medians of paired CPU differences in milliseconds.
Negative values mean less CPU with replay. For the last column each
sample's setup time was removed before computing the paired difference.
Medians of the components need not add to the median total.

| Binary | Pairs | Lower CPU | Total phase Δ | Setup Δ | Remaining work Δ |
| --- | ---: | ---: | ---: | ---: | ---: |
| message_test | 3 | 2 | -3.3 | +15.0 | -24.7 |
| metrics_test | 3 | 2 | -43.1 | +14.5 | -54.2 |
| sampler_test | 9 | 4 | +77.6 | +16.4 | +56.3 |
| sort_test | 3 | 3 | -7.1 | +9.9 | -21.1 |
| strings_test | 3 | 1 | +17.8 | +22.6 | -6.0 |
| version_test | 3 | 1 | +19.6 | +34.9 | -15.3 |
| All | 24 | 13 | -2.9 | +14.8 | -13.3 |

Sampler accounted for a net increase of 1,124.5 ms over nine links.
The other 15 links together saved about 34.8 ms. For the second body
edit alone, sampler took 287.8 ms with the index and 959.4 ms with
replay. Other pairs moved in the opposite direction. All observations
remain in the totals. Elapsed time in LoadSyms declined in 11 of
24 pairs. The elapsed intervals sum to 5.537 versus 7.206 seconds.
These intervals overlap across concurrent links.

## One Bazel job

We repeated the six-test edits with --jobs=1 and -benchmark=cpu, alternating
which mode ran first. Each row totals six links. The CPU columns measure
LoadSyms with getrusage. The Go SDK reports elapsed time for the larger
Loadlib phase, which includes LoadSyms.

| Edit | Index CPU ms | Replay CPU ms | Index Loadlib ms | Replay Loadlib ms |
| --- | ---: | ---: | ---: | ---: |
| Add calls | 1139.0 | 1643.6 | 1217.8 | 1720.7 |
| Change digits | 1109.8 | 2034.8 | 1172.4 | 2088.0 |
| Change digits again | 1355.3 | 1417.8 | 1364.9 | 1587.0 |

Median Loadlib allocation volume per six links changed from
291,042,584 to 309,003,240 bytes.
Median total GoLink CPU changed from 8.807 to
9.893 seconds. Three trials are insufficient for a stable
speed estimate.

## Correctness

The six executable SHA-256 digests agreed across all three modes in all
19 source states, including resets. The additional 36 executables in
the serial diagnostic matched their respective Stock outputs. All six
tests passed with sandboxed GoLink and test result caching off.
The standalone fixture verified repeatable snapshot generation,
rejection of stale metadata despite a valid file checksum, and handling
of an intervening larger owner with repeated and distinct attributes.

## Recovery through the HTTP cache

A separate experiment used Bazel's HTTP remote cache protocol on
127.0.0.1 with the disk cache disabled. After the first build we moved
the generated snapshot out of the disposable output base and changed
the sampler string. The execution log reported a remote cache hit for
GoStdlibLoadReplay. The action key and snapshot digest matched the
first build. The sampler GoLink action key changed, the linker ran and
its binary matched Stock for the same edit.

| Build | Request | Object | Bytes |
| --- | --- | --- | ---: |
| Initial | PUT | CAS snapshot | 8,291,082 |
| Initial | PUT | AC action result | 344 |
| Edited | GET | AC action result | 344 |
| Edited | GET | CAS snapshot | 8,291,082 |

The action digest was
`0edfc12661c620c825aa5c40d580db9e97e84bd01eced574a38f8c3fb43ed1c9`.
The snapshot SHA-256 was
`f07b55d4c1928a885ba2074ca309d8d7edd74d52a7db88291b9082ae0b414a07`.
The cache retained only these two entries. This establishes reuse through
the protocol on one machine. It leaves network latency, bandwidth costs
and cross-worker reuse unmeasured.

## Decision

Keep replay opt-in. The median setup increase (+14.8 ms) was comparable
to the median reduction in the remainder of LoadSyms (13.3 ms). Replay
also spent more CPU on this phase in all three single-job trials. The most
reliable saving here remains eliminating a whole link via GoLinkPlan.
Before extending replay to more packages, profile the variable sampler
cost and the cost of reading and validating the snapshot.
