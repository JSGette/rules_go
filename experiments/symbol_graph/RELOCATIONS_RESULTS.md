# Deferred text relocations on Datadog Agent

Adding one call in each of six tests left 47.90% of function addresses
unchanged with the original Go layout. Reserving space increased this to
98.58%. Bazel skipped 30 of 72 GoRelocate actions in the dense layout
and 56 in the padded layout. These skips cover 45.46% and 79.56% of the
**deferred rel32 calculations**, respectively. The denominator excludes
other linker work, including applying the patches and all host relocations.

Even with the extra address stability, the first build adding those calls
took 5.173 seconds with padding and deferred writes, versus 4.671 seconds
with stock rules_go. The remaining 16 GoRelocate actions accounted for
0.035 CPU seconds out of 9.179 across the three link stages. The timing
samples do not establish an end-to-end speedup.

## Client elapsed seconds

| Scenario | Stock | Dense | Slots | Padded |
| --- | ---: | ---: | ---: | ---: |
| Cold | 106.011 | — | — | 108.433 |
| No change | 0.500 | 0.514 | 0.412 | 0.449 |
| Unused package | 1.940 | 0.500 | 0.492 | 0.477 |
| Sampler string | 2.907 | 4.396 | 2.898 | 2.547 |
| Six tests | 4.671 | 4.681 | 5.147 | 5.130 |
| Sampler body growth | 3.487 | 3.409 | 3.589 | 3.407 |

* Stock uses the Agent's rules_go 0.65.0 with its three standard patches.
* Dense adds the fork's import plan and three-stage external link.
* Slots reserves text space in a single link, with the original text
  statistics instrumentation enabled and no prior seed.
* Padded combines deferred writes and reserved space, without a seed.

All fork variants skip a relink of an unused dependency via GoLinkPlan.
The six-test median combines one new call per test with two subsequent
digit edits. Each sampler body edit adds one more conditional. The cold
runs used separate empty output bases with dependencies prepared by
batch --nobuild. The client includes server startup and analysis. We
measured cold builds once per mode and warm scenarios three times.
Warm Stock and Padded alternated order. Dense and Slots ran as separate
later series on the fork server. Tool and configuration warm-ups, resets
and all reads of the binary and relocation files were outside edit timings.

## Actual reuse on relinked executables

| Edit | Layout | Actions skipped | Reused / deferred | Reused | Individual matches |
| --- | --- | ---: | ---: | ---: | ---: |
| Sampler string | Dense | 12 / 12 | 60,798 / 60,798 | 100.00% | 100.00% |
| Sampler string | Padded | 12 / 12 | 60,798 / 60,798 | 100.00% | 100.00% |
| Add six calls | Dense | 30 / 72 | 120,238 / 264,507 | 45.46% | 50.91% |
| Add six calls | Padded | 56 / 72 | 210,434 / 264,507 | 79.56% | 98.05% |
| Edit six digits | Dense | 72 / 72 | 264,507 / 264,507 | 100.00% | 100.00% |
| Edit six digits | Padded | 72 / 72 | 264,507 / 264,507 | 100.00% | 100.00% |
| Edit six digits again | Dense | 72 / 72 | 264,507 / 264,507 | 100.00% | 100.00% |
| Edit six digits again | Padded | 72 / 72 | 264,507 / 264,507 | 100.00% | 100.00% |
| First branch | Dense | 11 / 12 | 57,851 / 60,798 | 95.15% | 96.96% |
| First branch | Padded | 11 / 12 | 56,309 / 60,798 | 92.62% | 99.99% |
| Second branch | Dense | 11 / 12 | 57,851 / 60,798 | 95.15% | 99.99% |
| Second branch | Padded | 11 / 12 | 56,309 / 60,798 | 92.62% | 99.99% |
| Third branch | Dense | 11 / 12 | 57,851 / 60,798 | 95.15% | 96.96% |
| Third branch | Padded | 11 / 12 | 56,309 / 60,798 | 92.62% | 97.59% |

Individual matches compare the tuple of section-relative site, target
and addend against the previous state. Actual reuse requires the entire
shard to match. For example, the first new sampler branch with padding
changed just seven of 60,798 records. Its shard still recomputed 4,489.
For that edit the dense layout had fewer matching records but a smaller
invalidated shard. Neither layout dominates on every edit.

The [previous slots measurement](SLOTS_RESULTS.md) counted 499,113
ordinary STEXT relocation records with nonzero size for the same six
calls. All six executable digests matched that measurement. The new path
deferred 264,507 of those calculations (53.00%) and reused 210,434
(42.16% of the broader count). The first sampler branch reused 56,309
calculations out of 111,905 STEXT records (50.32%). These figures
measure record counts. CPU costs per record vary.

## Function addresses and final bytes

| Edit | Layout | Identical address | Same function bytes at original address |
| --- | --- | ---: | ---: |
| Sampler string | Dense | 100.00% | 96.32% |
| Sampler string | Padded | 100.00% | 96.32% |
| Add six calls | Dense | 47.90% | 16.59% |
| Add six calls | Padded | 98.58% | 38.63% |
| First branch | Dense | 93.14% | 89.51% |
| First branch | Padded | 100.00% | 99.99% |

Only uniquely named ELF functions at unambiguous addresses enter the
layout analysis. The last column counts payload bytes in functions whose
entire payload still matched at its original address. The host can still
change instructions that reference moved data.

Stock and Dense each produced 61,116,408 initial executable bytes. Slots
and Padded each produced 64,237,928 (+5.11%). The first Padded build
deferred 264,465 writes. It produced 4,232,016 bytes of relocation plans
and 2,116,296 bytes of patches in addition to the prelink trees. The
cold action counts grew from 472 to 557, including 72 GoRelocate actions.

## CPU seconds for link actions

| Scenario | Stock | Dense | Slots | Padded |
| --- | ---: | ---: | ---: | ---: |
| No change | 0.000 | 0.000 | 0.000 | 0.000 |
| Unused package | 1.706 | 0.000 | 0.000 | 0.000 |
| Sampler string | 1.821 | 2.756 | 2.131 | 1.690 |
| Six tests | 7.698 | 8.459 | 9.793 | 9.179 |
| Sampler body growth | 2.188 | 2.175 | 2.268 | 2.678 |

Bazel build event user and system time summed over GoLink or GoPrelink,
GoRelocate and GoHostLink. Parallel actions overlap. The following
table separates the Padded stages for individual edits.

| Scenario | Prelink | Relocate | Host |
| --- | ---: | ---: | ---: |
| Sampler string | 1.001 | 0.000 | 0.519 |
| Add six calls | 6.374 | 0.035 | 2.770 |
| Edit six digits | 5.037 | 0.000 | 3.584 |
| Edit six digits again | 7.034 | 0.000 | 2.737 |
| First branch | 2.415 | 0.006 | 0.571 |
| Second branch | 2.105 | 0.004 | 0.569 |
| Third branch | 1.102 | 0.003 | 0.718 |

On the three body edits the time between the end of GoPrelink and the
start of GoHostLink was 137, 116 and 114 ms. The sole relocation action
took 15, 9 and 9 ms respectively. Even the three string edits with no
relocation action had gaps of 69, 192 and 79 ms. Those intervals include
scheduling and processing of action inputs and outputs. Finer sharding
would have little CPU time to save on this workload.

## Execution strategy control

The main comparison used local package compilation and ordinary GoLink,
with the three new stages in linux-sandbox. We repeated the six-test
and body edits with all link stages local. Each mode used its own
already warm output base and the order alternated.

| Edit | Stock seconds | Padded seconds | Stock CPU | Padded CPU |
| --- | ---: | ---: | ---: | ---: |
| Six tests | 5.099 | 5.725 | 9.922 | 9.191 |
| Sampler body growth | 2.894 | 3.265 | 2.217 | 2.034 |

All 96 executable observations in this control matched the corresponding
main series by SHA-256. The two timing series ran at different times,
so their difference cannot be attributed solely to sandboxing.
In the local comparison Padded took longer on every body edit. It was
faster on the first insertion of six calls and slower on both digit
changes. These results argue against enabling the feature by default.

## Correctness and cache evidence

All six executables in 19 states matched byte for byte within each
layout (Stock vs Dense and Slots vs Padded). This includes unchanged
targets. An independent Python check recomputed every patch from its
operands. Executed GoRelocate output names in the build events matched
the changed plans on every incremental build. The main and local series
used neither disk nor remote caches.

A separate three-build sampler probe used an empty Bazel disk cache.
A inserted a test log call. B restored the original source. C added the
call again with a different digit. All three executable digests differed,
and GoPrelink and GoHostLink executed with distinct keys each time.
For C, 9 plans stayed unchanged from B. The other 3 GoRelocate
actions returned from disk with the recorded action and output digests
of A. The three disk hits covered 14,578 records. The other nine groups
contained 46,227 records. All three executable hashes matched their
corresponding sampler outputs in the main series. No displacement
calculation action executed locally for C.
Remote cache transfers and latency remain unmeasured.

All six full test targets passed with test caching off and the three
link stages in linux-sandbox. Focused builder tests and the prior
standalone SDK overlay fixture also passed.

The six test binaries cover pkg/util/sort, pkg/util/strings, pkg/version,
pkg/logs/message, pkg/metrics and pkg/trace/sampler. Agent revision
5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd and rules_go 1c353d3a with
the Agent compatibility patches. Linux amd64, four CPUs, Go 1.26.10,
Bazel 9.3.2 via Bazelisk. See [protocol and scope](RELOCATIONS.md).
