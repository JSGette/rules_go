# Compact reachability on Datadog Agent

[Implementation and reproduction](COMPACT.md) · [Earlier local pruning](LOCAL_RESULTS.md)

The SDK reachability pass ran **zero times instead of six** over three
changes to a timestamp divisor and three edits growing a sampler function.
The full version spent 3.276 CPU seconds in those six passes. All
six edits still ran the final link. For sampler growth the six-target
build took a median 3.829 s with compact inputs, 5.529 s with full
inputs and 3.814 s in Stock.

## Elapsed seconds for the six targets

| Scenario | Stock | Full | Compact |
| --- | ---: | ---: | ---: |
| Cold | 134.358 | — | 120.854 |
| Unchanged | 0.468 | 1.138 | 0.620 |
| Version condition | 2.469 | 0.530 | 0.543 |
| Message divisor | 2.532 | 3.449 | 2.596 |
| Sampler growth | 3.814 | 5.529 | 3.829 |
| Six dead helpers | 5.102 | 1.705 | 1.569 |
| Six live helpers | 5.012 | 4.959 | 4.939 |
| Switch callees | 4.791 | 5.706 | 6.289 |

* Stock uses the Agent's rules_go 0.65.0 with its three standard patches.
* Full is the previous go_link_prune_local at a08c0ccd.
* Compact uses go_link_prune_compact at e659c0e0. Both fork modes include
  the same Agent compatibility changes.

Each mode used its own Bazel output base. The main series had disk and
remote caches off. All builds targeted sort_test, strings_test, version_test,
message_test, metrics_test and sampler_test. The machine had four CPUs
and ran Linux amd64 with Go 1.26.10, Bazel 9.3.2 and Agent revision
5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd.

Cold is one build after bazel clean with warm servers, downloaded
dependencies and potentially warm filesystem caches. We measured Stock
and the final Compact implementation separately. A preliminary Compact
build exposed a dependency on generated main archives. We fixed the
input list and repeated the cold Compact measurement and the entire
warm series. Only the corrected runs are reported. The overlay tool
build took 53.473 CPU seconds on the cold path.
There is no cold Full sample in this comparison.

Warm times are medians of three trials per scenario, rotating mode order.
Switching callees is one diagnostic run. Source edits are deliberately
chosen to test cache boundaries. Timings are descriptive for these runs.

## Executed actions summed over trials

| Scenario | Stock links | Full links | Compact links | Full Reach | Compact Reach |
| --- | ---: | ---: | ---: | ---: | ---: |
| Unchanged | 0 | 0 | 0 | 0 | 0 |
| Version condition | 9 | 0 | 0 | 0 | 0 |
| Message divisor | 3 | 3 | 3 | 3 | 0 |
| Sampler growth | 3 | 3 | 3 | 3 | 0 |
| Six dead helpers | 18 | 0 | 0 | 0 | 0 |
| Six live helpers | 18 | 18 | 18 | 0 | 0 |
| Switch callees | 6 | 6 | 6 | 6 | 6 |

The default test main imports the tested package. Its generated code can
stay unchanged even as the embedded import fingerprint changes. Giving
Reach the unmodified main as an input kept invalidating its key. Compact
now runs GoLinkShape on the main too. The final linker always receives
the original main. The standalone fixture verifies that the final linker
still rejects stale import fingerprints.

The sampler edit adds one, two and three branches to newServiceLookup.
The internal and external archives changed. The compact analysis shapes
and their masks stayed stable. The projection step resolved cached IDs
at the new offsets and produced changed final link inputs. The message
edit changes the divisor in GetTimestampUnixMilli. Its executable stayed
identical, but the projected object changed and the link ran again.

The version condition is in GetNumberAndPre. The synthetic trials add
two noinline helpers to each package, edit an immediate in the unused
or called helper and then change the call target. Both fork variants
skip the same final links on these edits. Switching callees invalidated
all six reachability actions. Skipping Reach saves one preliminary pass.
The SDK repeats deadcode in every executed GoLink.

## Link pipeline CPU seconds per build

| Scenario | Stock | Full | Compact |
| --- | ---: | ---: | ---: |
| Unchanged | 0.000 | 0.000 | 0.000 |
| Version condition | 5.049 | 0.014 | 0.013 |
| Message divisor | 1.493 | 2.226 | 1.694 |
| Sampler growth | 2.873 | 3.556 | 2.652 |
| Six dead helpers | 10.943 | 0.069 | 0.093 |
| Six live helpers | 8.052 | 9.025 | 9.280 |
| Switch callees | 9.012 | 10.030 | 11.566 |

Bazel build event user and system times summed over GoLink, GoLinkPlan,
GoLinkMap, GoLinkShape, GoLinkReach, GoLinkProject and GoGraphLinkerBuild.
These numbers exclude Agent compilation and do not measure end-to-end
latency. Compact adds work to reconstruct the analysis digest inside
GoLinkProject. A lower Reach count cannot guarantee a lower wall time.

## Size and correctness

| Artifact | Full bytes | Compact bytes | Reduction |
| --- | ---: | ---: | ---: |
| 94 distinct active dependencies | 40,662,068 | 33,500,774 | 17.6% |
| Six main inputs to Reach | 1,452,286 | 1,316,744 | 9.3% |
| 125 active masks | 214,039 | 28,183 | 86.8% |

Count each configured dependency once and masks per consumer. One skipped
package is outside the active totals. Projections are still full-sized.
These sizes exclude standard library and external dependency inputs,
and are not measurements of network traffic.

The 72 warm builds cover 24 source states, including setup and reset
steps. All 144 sets of executable and internal archive SHA-256 hashes
matched across the three modes. Cold outputs also matched. An independent
Python reader decoded each compact mask against the original Go object.
All 3,000 active archive projections matched the earlier implementation.
The six unmodified test suites passed with test caching disabled and
sandboxed GoLink.

## Restoring a mask over HTTP

A loopback Bazel HTTP cache retained the sampler reachability result.
We moved the local internal-package mask aside, grew the function and
rebuilt. The GoLinkReach action key and its 19 compact archive inputs
were identical. Bazel logged a remote cache hit. The trace confirmed
PUT and GET for the AC record (3,844 bytes) and the
internal-package mask (408 bytes). The resulting
executable changed and agreed with Stock. Switching to a fixture with
a different call graph changed the key and missed. This probe measures
cache behavior on one target. It makes no prediction about network latency.

* GoLinkReach action digest `b0f7ac78a0196862a10378958a6e6c2182b2152dc0cbfeb44cc6ffdbcb261e84`
* Internal mask SHA-256 `ac203b6c77f83e9430fd9205556a2cdb5aa7d74fa3f3500ffabb1d209ad0bfc8`
