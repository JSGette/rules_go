# Deferred DWARF constants on Datadog Agent

[Implementation and reproduction](TEMPLATE_CONSTANTS.md)

Changing maxCatalogEntries in pkg/trace/sampler/catalog.go now reuses
the complete Go prelink at constant encoding width. In the previous
instruction template a single DWARF byte invalidated it. The new
path still changes the instruction patch, the constant patch and
the final binary. Median link CPU fell from 1.942 to 0.619 seconds.
The three client times were 2.767, 2.738 and 1.817 seconds, against
4.356, 4.380 and 3.342 with the previous template.

## Six targets per command

Seconds for stock, the previous template and the template with deferred
constants. Delta compares the two templates. The last column counts
GoPrelink executions across repetitions for the previous and new paths.
CPU sums all link actions per run, excluding the build of the tools.

| Edit | Stock | Previous | New | Delta | Stock CPU | Previous CPU | New CPU | Prelinks |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| cold | 114.617 | 132.898 | 152.978 | +15.1% | 9.077 | 10.326 | 11.029 | 6 / 6 |
| hot | 0.702 | 0.617 | 0.762 | +23.6% | 0.000 | 0.000 | 0.000 | 0 / 0 |
| limit | 3.428 | 4.356 | 2.737 | -37.1% | 2.930 | 1.942 | 0.619 | 3 / 0 |
| debug | 5.348 | 5.638 | 2.908 | -48.4% | 10.100 | 9.076 | 3.117 | 18 / 0 |
| width | 4.884 | 5.103 | 3.902 | -23.5% | 2.777 | 2.973 | 2.097 | 1 / 1 |
| iterations | 6.352 | 3.210 | 2.857 | -11.0% | 4.550 | 0.621 | 1.156 | 0 / 0 |
| grow | 3.870 | 3.740 | 3.377 | -9.7% | 2.068 | 2.274 | 2.939 | 1 / 1 |

Hot, limit and debug are medians of three repetitions with rotating
build order. All other rows are single observations. Each cold build
followed --nobuild and bazel clean with prepared dependencies and a
running server. The stock GoLink used local execution. The experimental
actions ran in Linux sandboxes. Timings include compilation, analysis
and the client. Output inspection and resets were outside edit timings.

* limit increments the actual sampler limit from 5000 through 5003.
  width then changes it to 8192, crossing the two-byte signed LEB128
  boundary. Both templates correctly ran one full SDK prelink on width.
* debug changes an unused private integer constant added to each of
  six test packages. The initial addition is excluded. These edits
  isolate the effect of DWARF from that of machine instructions.
* iterations edits the existing TestCatalogRegression loop bound once.
  grow adds a conditional in newServiceLookup. The single-run controls
  check invalidation, with no claim of a stable performance difference.

The new cold build was slower. GoDwarfSplit plus GoDwarfFill used
0.091 CPU seconds across six targets on that build. The overlay tool
build by itself consumed 66.396 CPU seconds, up from 63.412 in the
previous template. Bazel started executing actions 27.705 seconds
into the new build and 22.144 into the previous one. These figures
do not isolate the cause of the full wall-time difference. No link
actions ran on hot builds. Small timing differences there are noisy.

## Setup

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, Go 1.26.10, Bazel
9.3.2 and four Linux amd64 CPUs. Stock used the Agent's rules_go
0.65.0 and three patches. Previous used b87a7539 and go_link_template.
The new mode uses go_link_template_dwarf. Both forks used the same
Agent compatibility patch. All commands built sort_test, strings_test,
version_test, message_test, metrics_test and sampler_test together.
Timed builds used no disk or remote cache. The normal incremental
Bazel action checks were enabled.

## What was reused

For debug, all 18 previous prelinks became cacheable and the new
path also skipped all 18 GoLinkTemplate and GoLinkFill executions.
GoDwarfSplit, GoDwarfFill and GoHostLink each ran 18 times. Their
individual median CPU totals per build were 0.033, 0.026 and 3.060
seconds. On iterations the instruction patch changed while the
DWARF fill action stayed cached. The tested actions separate these
edits in both directions.

The original sampler's 23 integer values occupy 54 bytes. The JSON
patch including names and offsets is 2,480 bytes. It still travels
with the entire Go object to the host action. In particular a cached
prelink does not imply a small download to a fresh worker.

Each of the two experimental paths matched the SHA-256 digests of
the stock internal archive and executable for all six targets in 16
states, including unchanged targets and resets. The six unmodified
tests passed with test caching disabled. We built and compared modified
variants without running their tests. The standalone SDK test also
covers a negative constant, width changes, rejection of a stale
placement map and preservation of export data.

## HTTP recovery

In an isolated loopback HTTP cache we built sampler_test with the
original limit and moved its prelink tree out of the output base.
Changing 5000 to 5001 preserved the GoPrelink action digest. The
execution log reported a remote cache hit. The HTTP trace confirmed
retrieval of the action result and the 29,304,144-byte go.o blob.
Changing the limit to 8192 changed the digest and missed. GNU readelf
reported DW_AT_const_value 5000, 5001 and 8192 in order. All three
executable digests matched their stock builds. The experiment checks
cache correctness on one machine. Real network latency remains untested.
