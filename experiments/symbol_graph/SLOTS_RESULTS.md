# Datadog Agent results for text reuse

Adding a call to six existing tests left 47.9% of function addresses
unchanged with the original layout and 98.6% with reserved text space.
In the latter build the overlay copied 14,523,376 bytes of intermediate
code. It avoided 229,026 already resolved writes and restored 201,567
placeholders for the host linker. The cost of validation matters. GoLink
still ran for every active edit.

## End-to-end time in seconds

| Scenario | Stock | Plan | Plain | Slots |
| --- | ---: | ---: | ---: | ---: |
| Cold including seed creation where applicable | 106.262 | — | — | 104.133 |
| No change | 0.604 | 0.572 | 0.358 | 0.473 |
| Unused package | 2.176 | 0.547 | 0.465 | 0.490 |
| Edit sampler string | 2.834 | 4.421 | 2.490 | 2.464 |
| Edit six tests | 4.544 | 4.862 | 4.506 | 3.991 |
| Grow sampler function | 2.726 | 2.687 | 2.575 | 2.575 |

Stock is rules_go 0.65.0 with Agent's normal patches. Plan uses the
fork's GoLinkPlan and the SDK linker. Plain adds a fixed seed to Plan.
Slots additionally reserves text space. The latter two read the same
source revision's snapshot in their respective layouts. Seed creation
and staging are excluded from warm timings. Plan skipped a GoLink after
each inactive edit. Neither layout nor replay gets credit for this.

## GoLink CPU seconds

| Scenario | Stock | Plan | Plain | Slots |
| --- | ---: | ---: | ---: | ---: |
| No change | 0.000 | 0.000 | 0.000 | 0.000 |
| Unused package | 1.572 | 0.000 | 0.000 | 0.000 |
| Edit sampler string | 1.842 | 2.942 | 1.797 | 1.675 |
| Edit six tests | 7.861 | 9.894 | 8.477 | 7.339 |
| Grow sampler function | 1.723 | 1.556 | 1.834 | 1.797 |

BEP user and system time summed across GoLink actions, including host
linking. Warm numbers are medians of three builds except for the one
function-growth edit. The first six-test edit inserts t.Log and the next
two change one digit. All three are compared with the same original seed.
The sampler string follows the same pattern. Restoring sources and warming
the new configuration are separate, untimed controls.

## Actual reuse inside cmd/link

| Edit | Layout | Relocations | Fully resolved hits | Host placeholders | Total hits | Copied bytes / text |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Sampler string | Either | 111,905 | 55,968 | 46,584 | 91.64% | 84.88% |
| Sampler body | Plain | 111,905 | 54,104 | 44,396 | 88.02% | 82.17% |
| Sampler body | Slots | 111,905 | 55,986 | 46,603 | 91.67% | 84.91% |
| Six new calls | Plain | 499,113 | 111,346 | 79,133 | 38.16% | 33.92% |
| Six new calls | Slots | 499,113 | 229,026 | 201,567 | 86.27% | 78.48% |

Only affected binaries enter these sums. All six links used external
linking. The host still needs to patch every placeholder. With six new
calls, 45.89% of the counted writes were fully resolved hits. These
ratios cover ordinary STEXT writes in the Go assembly phase. They do
not represent the fraction of total link time saved. The six snapshots
occupied 16,183,443 bytes in either layout.

## Final ELF comparison with the initial state

| Edit | Layout | Same function address | Matching payload at that address | Reusable 4 KiB blocks by bytes |
| --- | --- | ---: | ---: | ---: |
| Sampler string | Plain | 100% | 96.32% | 96.01% |
| Sampler string | Slots | 100% | 96.32% | 96.13% |
| Sampler body | Plain | 93.14% | 89.51% | 60.84% |
| Sampler body | Slots | 100% | 99.99% | 68.18% |
| Six new calls | Plain | 47.90% | 16.59% | 5.88% |
| Six new calls | Slots | 98.58% | 38.63% | 9.61% |

Unique named ELF functions only. The payload metric counts bytes of whole
functions matching at the original address. Changes to data references
can change instructions even if a function stays put. The block metric
compares the entire final executable, including metadata and padding.
It estimates potential transfer reuse, with no CAS transfer in these runs.
Total initial ELF size grew from 61,116,408 to 64,237,928 bytes (+5.11%).

## Diagnostic phase timings in seconds

| Mode | Loadlib | Deadcode | Asmb | Asmb2 | Hostlink | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| plan | 1.139 | 0.278 | 0.158 | 0.295 | 3.686 | 6.775 |
| plain | 1.129 | 0.282 | 0.250 | 0.265 | 3.484 | 6.295 |
| slots | 0.862 | 0.254 | 0.212 | 0.247 | 3.871 | 6.447 |

Each cell is the median of three sums of six serial cmd/link measurements
on restored sources. The three modes rotate within each round. The phase
columns omit other work. Asmb includes opening the seed, hashing, copying
and counters. Even with hits on every eligible function, Asmb took
1.34 times the Plan duration with Slots. The active-edit wall-clock
samples are too few and too sensitive to host and server variation to
establish a speedup from replay. The next experiment should
avoid re-reading every relocation on hits and isolate reusable work in the
host link.

## Protocol and checks

* Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, fork b49d222c with
  the same Agent compatibility changes, Bazelisk with Bazel 9.3.2,
  Go 1.26.10, Linux amd64, four CPUs. Targets were the tests for sort,
  strings, version, logs/message, metrics and trace/sampler.
* Separate stock and fork output bases. Cold builds used fresh servers
  after batch --nobuild, empty action caches and prefetched dependencies.
  Disk and remote caches were off. One run each cannot resolve a 2% gap.
* Warm series ran sequentially in stock, slots, plain, plan order. GoLink
  and package compilation ran locally. The diagnostic series preceded the
  warm Plan series. See [reproduction](SLOTS.md) for the harness.
* All six SHA-256 digests matched stock for each corresponding Plain and
  Plan state. Slots matched unseeded links in the same layout for the
  initial state and seven edited states. Both replay variants passed all
  six full Bazel tests with sandboxed GoLink and test result caching off.
  The standalone fixture, overlay loader tests and focused builder tests
  also passed.
