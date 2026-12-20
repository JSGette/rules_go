# Local archive pruning on Datadog Agent

[Implementation and reproduction](LOCAL.md) · [Earlier experiment with a manual selector](PRUNE_RESULTS.md)

Automatic selection skipped **nine of nine final links** for three
changes to the condition in (*Version).GetNumberAndPre. Median time
to build all six test binaries went from 2.411 to 0.695 s.
Changing the ParseInt base inside New in the same file ran all nine links
and took 3.336 s against 2.356 s in Stock. Both sets of edits
reused the separate reachability action on every build.

## Seconds per build

| Edit | Stock elapsed | Local elapsed | Stock link CPU | Local link CPU |
| --- | ---: | ---: | ---: | ---: |
| Cold | 110.713 | 128.993 | 9.900 | 70.779 |
| Unchanged | 0.452 | 0.868 | 0.000 | 0.000 |
| Excluded telemetry package | 2.437 | 1.057 | 1.724 | 0.004 |
| Version condition | 2.411 | 0.695 | 4.852 | 0.018 |
| Version parser | 2.356 | 3.336 | 5.125 | 4.205 |
| Message divisor | 2.454 | 2.476 | 1.407 | 1.676 |
| Sampler growth | 4.256 | 5.653 | 2.979 | 3.276 |
| Six dead helpers | 5.781 | 1.815 | 10.675 | 0.079 |
| Dead helpers plus version | 5.397 | 2.134 | 9.744 | 0.061 |
| Six live helpers | 4.477 | 6.925 | 9.223 | 12.017 |
| Switch callees | 4.845 | 7.734 | 9.944 | 13.369 |
| Newly live helpers | 4.381 | 5.758 | 8.864 | 11.560 |
| Newly dead helpers | 4.935 | 1.294 | 9.044 | 0.054 |

The cold run followed bazel clean with warm servers, downloaded dependencies
and potentially warm filesystem caches. Stock ran first. There was one
sample per mode. The extra SDK linker build accounts for 57.843 CPU
seconds. The six reachability passes used 2.271 CPU seconds. Shape, Map
and Project together used 1.361 CPU seconds.

The main warm series used three trials per scenario with alternating mode
order and reports medians. We measured the last three transitions once
each. Client elapsed time includes compilation and Bazel overhead. Link
CPU sums Bazel build event user and system times for GoLink and the
planning, shape, mapping, reachability, projection and overlay build
actions. It excludes compilation of the Agent packages.

No-change timings varied. We repeated them after restoring both builds
to clean sources, alternating the order and excluding one setup build
per mode. The median of twelve additional samples was 0.345 s (range 0.303 to 0.865)
for Stock and 0.418 s (range 0.318 to 0.750) for Local. Neither executed any measured
link action in the twelve trials.

## Executed actions across all trials for each scenario

| Edit | Stock GoLink | Local GoLink | Shape | Reach | Project |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cold | 6 | 6 | 95 | 6 | 126 |
| Unchanged | 0 | 0 | 0 | 0 | 0 |
| Excluded telemetry package | 3 | 0 | 3 | 0 | 3 |
| Version condition | 9 | 0 | 6 | 0 | 9 |
| Version parser | 9 | 9 | 6 | 0 | 9 |
| Message divisor | 3 | 3 | 3 | 3 | 3 |
| Sampler growth | 3 | 3 | 6 | 3 | 6 |
| Six dead helpers | 18 | 0 | 18 | 0 | 18 |
| Dead helpers plus version | 18 | 0 | 21 | 0 | 24 |
| Six live helpers | 18 | 18 | 18 | 0 | 18 |
| Switch callees | 6 | 6 | 6 | 6 | 6 |
| Newly live helpers | 6 | 6 | 6 | 0 | 6 |
| Newly dead helpers | 6 | 0 | 6 | 0 | 6 |

Stock is the Agent's rules_go 0.65.0 with its three standard patches.
Local is JSGette/rules_go a3398028 with the Agent compatibility changes
and go_link_prune_local. Both ran on Linux amd64 with four CPUs, Go
1.26.10, Bazel 9.3.2 and DataDog/datadog-agent
5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd. Each mode used a separate output
base. Disk and remote caches were disabled outside the HTTP probe.

All 222 executable hashes and internal compiler archive hashes matched
Stock across 37 source states, including setup and reset steps. Cold
outputs matched too. The harness independently replayed every dead range
on the original archives and checked the projected bytes and the archive
paths in both import configurations. The six suites passed on unmodified
sources with test caching disabled and sandboxed GoLink.

## Sharing between consumers

| Target | Active archives | Candidates | Dead | Dead instruction bytes |
| --- | ---: | ---: | ---: | ---: |
| message_test | 41 | 1,685 | 1,222 | 415,030 |
| metrics_test | 60 | 2,142 | 1,460 | 489,801 |
| sampler_test | 18 | 1,537 | 1,182 | 599,183 |
| sort_test | 2 | 8 | 2 | 731 |
| strings_test | 2 | 5 | 0 | 0 |
| version_test | 2 | 13 | 3 | 802 |

There were 95 shape actions for 126 archive and consumer pairs. One
archive was omitted by the package plan. The remaining 125 pairs used
94 distinct configured archives. Thirty-one were shared between two
executables. For **29 of 31** the projected bytes were identical, so a
content-addressed store can deduplicate 9,008,770 bytes of projection
outputs. These are potential storage savings. Separate action executions
and network transfers may still occur.

For pkg/config/nodetreemodel the SDK reported 160 dead functions for
message_test and 154 for metrics_test. For pkg/config/basic it reported
three and one. The two projections differed in each case. This is why
the implementation shares the shape and computes a fresh mask per link.
On the original inputs, active shapes occupied 40,662,068 bytes and active
projections occupied 52,075,266 bytes before any deduplication.

## One package with two different consumers

In a separate experiment we changed the reflect.Pointer comparison in
pkg/config/basic.validate to Uintptr, Float32 and Float64 in sequence.
These are temporary code generation probes. All three builds in each mode
requested the same six tests. The baseline and reset are excluded from
the medians below.

| Mode | GoLink executions | Median elapsed | Median link CPU |
| --- | ---: | ---: | ---: |
| Stock | 6 | 2.1565 s | 3.084 s |
| Local | 3 | 2.0576 s | 1.607 s |

Both consumers shared one changed archive and one shape action on each
edit. Their reachability masks stayed unchanged. Only the metrics_test
projection changed. Its executable changed each time. The message_test
projection and executable remained identical. Stock linked both consumers
each time, while Local linked just metrics_test. Link pipeline CPU fell by
47.9%. Elapsed time fell by only 4.6%. All 30 pairs of executable hashes
matched across the five states, including the baseline and reset.

## Interpretation

The version edits changed two archives, one shared and one compiled with
tests. Each edit ran two shape actions and three projections. All three
projections retained the same digest for the dead edit. All three changed
for the live control. The mixed scenario combines changes to six unused
noinline helpers with the same version condition edits.
All 18 final links were skipped for those mixed edits. Changing the
callee in all six packages ran all six Reach actions, yet just six
of the 126 projections needed to execute again. This still cost
7.734 s against 4.845 s in Stock. A cached Reach does not eliminate
the final SDK linker’s own deadcode pass on a miss.

The package plan alone already skips links for the excluded telemetry
package. The message divisor and growing sampler body exercise changes
that also invalidate shape bytes. Switching the called helper requires a
fresh reachability pass. These cases limit the benefit of automatic
selection. The edited functions are deliberately chosen controls and
cannot establish the hit rate for everyday development.

## HTTP action and content caches

We built message_test with a loopback HTTP cache, removed the generated
executable from its output tree and changed only GetNumberAndPre.
The version archive changed. The projected dependency and final action
key stayed identical. Bazel recorded a remote cache hit and fetched the
action result (537 bytes) and executable (9,800,608
bytes). The execution log showed all 41 projections and none of their
raw source archives in the final action. The live ParseInt edit changed
the key and ran the linker. The restored and rebuilt binaries agreed
with the matching Stock builds. This check covers cache semantics on
one test, without measuring remote network performance.

* GoLink action digest `f8f8e0ef33f4666c90ac2989a7e8d507dd36f8c32ab4918ef6f84877ef32bc4c`
* Executable SHA-256 `5fc6a6aeb277afeeb4c958c36569f5eb2282e3cc074388ad5ee5829dbe6f3422`
