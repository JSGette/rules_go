# Reusing the host linker output on Datadog Agent

[Implementation and reproduction](TEMPLATE_ELF.md)

Across three real same-width edits of maxCatalogEntries, three
DWARF-only edits in six packages, three instruction-only edits in six
packages and one loop-bound edit, GoHostLink executions fell from 40
to zero. All 40 still required GoElfFinalize. The two layout-changing
controls each required both the SDK and host linkers. This workload
deliberately selects edits that test those boundaries. It does not
estimate a hit rate for ordinary development.

## Six targets per command

Client wall time and link CPU in seconds. Delta compares the new
ELF template against the previous Go object template with deferred
DWARF constants. Host links are counts summed over all repetitions
for the previous and new modes. CPU sums the link actions in Bazel's
build event metrics, excluding tool builds.

| Edit | Stock | Previous | ELF | Delta | Stock CPU | Previous CPU | ELF CPU | Host links |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| cold | 108.267 | 124.567 | 110.402 | -11.4% | 9.319 | 10.474 | 9.788 | 6 / 6 |
| hot | 0.670 | 0.450 | 0.477 | +6.0% | 0.000 | 0.000 | 0.000 | 0 / 0 |
| limit | 2.632 | 2.102 | 1.707 | -18.8% | 1.878 | 0.563 | 0.352 | 3 / 0 |
| debug | 4.592 | 3.186 | 2.708 | -15.0% | 9.333 | 3.384 | 1.545 | 18 / 0 |
| live | 4.689 | 2.985 | 1.866 | -37.5% | 8.952 | 2.984 | 0.409 | 18 / 0 |
| width | 2.666 | 4.062 | 4.303 | +5.9% | 2.052 | 2.364 | 3.470 | 1 / 1 |
| iterations | 2.511 | 1.696 | 1.485 | -12.5% | 1.588 | 0.522 | 0.107 | 1 / 0 |
| grow | 2.456 | 3.341 | 5.017 | +50.2% | 1.660 | 1.839 | 2.514 | 1 / 1 |

Hot, limit, debug and live are medians of three trials with rotating
mode order. The remaining rows are single observations. Each cold
build followed --nobuild and bazel clean with prepared dependencies
and a running server. Hot builds executed zero link actions in all
modes. Small differences in hot timings are noise. The cold run
includes analysis, compilation and building the overlay tools.
GoElfDebug and GoElfFinalize added 1.476 CPU seconds together on
the cold run. The wall time difference between the two prototypes
cannot be attributed to reusing the host link on a cold build.

* limit increments the actual sampler limit from 5000 to 5003,
  changing both code and DWARF. Client times were 1.351, 2.148 and
  1.707 seconds against 1.433, 2.102 and 2.304 previously.
* debug increments a private unused constant added to each test
  package. All 18 GoElfDebug actions ran. Their median CPU total
  per build was 1.073 seconds. GoElfFinalize used 0.525 seconds.
* live edits the return value of an added reachable noinline helper
  in each test package. The unchanged debug sections skipped all
  18 GoElfDebug actions. Median GoElfFinalize CPU was 0.331 seconds.
  Both synthetic scenarios exclude adding the fixture itself.
* iterations edits the existing TestCatalogRegression loop bound.
  The change kept the compressed debug section reusable.
* width sets the sampler limit to 8192, crossing the signed LEB128
  width boundary. grow adds a conditional to newServiceLookup.
  Both invalidated the template and took longer than stock. On
  misses the template pays for both links and extra section work.

## Setup and checks

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, Go 1.26.10, Bazel
9.3.2 and four Linux amd64 CPUs. Stock used the Agent's rules_go
0.65.0 with three patches. Previous used 1b1d586b with
go_link_template_dwarf. The new mode used go_link_elf. Both forks
had the same Agent compatibility changes. Timed builds used local
GoLink for stock, Linux sandbox execution for the experimental
linkers, separate output bases and normal local Bazel action checks
with remote and disk caches disabled. All commands built sort_test,
strings_test, version_test, message_test, metrics_test and sampler_test
together. Output inspection and resets were outside edit timings.

For each of 20 states and six targets, both prototypes matched the
stock SHA-256 digests of the internal archive and the final ELF,
including build IDs. These 240 pairs of comparisons include unchanged
targets and repeated builds. All six original tests passed with the
new feature and uncached test results.

The six original ELF templates totalled 61,115,312 bytes, with
438 bytes of placement data and 5,474,916 bytes of compressed
.debug_info outputs. These are additional intermediate outputs
alongside the Go prelinks and final executables.

## HTTP cache probe

After a priming edit, a separate loopback cache captured the original
sampler GoHostLink result. Moving the local .host.elf aside and
changing 5000 to 5001 yielded the same action digest and a remote
cache hit. The trace showed a 544-byte action result, 13,949,032
bytes of ELF data and a 73-byte placement file uploaded and retrieved.
The change to 8192 produced a new action digest and a miss. readelf
reported 5000, 5001 and 8192 for the respective final binaries. All
three matched the stock outputs. This verifies recovery on a single
machine. A remote deployment would also pay for transfer latency and
bandwidth, which could outweigh the local savings.
