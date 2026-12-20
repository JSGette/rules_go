# DWARF action reuse on Datadog Agent

Bazel skipped all five compression actions for each edit of a sampler
string. It reran all 30 when a new t.Log call was added to six tests.
Changing a digit in those calls left all 30 compression results reusable.
GoLink and GoDwarfPack still ran once per modified executable.

## Client elapsed seconds

| Scenario | Stock | Plan | Fast | Cache |
| --- | ---: | ---: | ---: | ---: |
| Cold | 105.102 | — | — | 118.654 |
| No change | 0.415 | 0.393 | 0.501 | 0.537 |
| Unimported package | 2.096 | 0.557 | 0.811 | 0.523 |
| Sampler string | 2.686 | 2.924 | 2.340 | 2.315 |
| Six tests | 4.307 | 4.373 | 3.934 | 4.287 |
| Sampler body | 3.014 | 4.410 | 3.189 | 2.561 |

Stock uses rules_go 0.65.0 with the three Agent patches. Plan uses the
fork's GoLinkPlan and SDK compression. Fast uses Go zlib BestSpeed inside
GoLink. Cache uses the same algorithm with five independent compression
actions and one final pack action per binary. Both include GoLinkPlan.
The inactive package win comes from skipping GoLink via the existing plan.

### Six-test samples in order

| Edit | Stock | Plan | Fast | Cache |
| --- | ---: | ---: | ---: | ---: |
| Insert t.Log | 4.175 | 5.261 | 3.934 | 4.287 |
| Change digit | 4.307 | 4.373 | 3.963 | 3.832 |
| Change digit again | 4.603 | 4.087 | 3.413 | 4.719 |

## CPU seconds for link actions

| Scenario | Stock | Plan | Fast | Cache |
| --- | ---: | ---: | ---: | ---: |
| No change | 0.000 | 0.000 | 0.000 | 0.000 |
| Unimported package | 1.872 | 0.000 | 0.000 | 0.000 |
| Sampler string | 1.890 | 2.021 | 1.679 | 1.334 |
| Six tests | 7.839 | 7.818 | 6.526 | 7.336 |
| Sampler body | 1.732 | 2.831 | 1.945 | 1.977 |

Sum of BEP user and system time for GoLink, GoDwarfCompress and
GoDwarfPack. The main series interleaved Stock and Cache, then ran Fast
and Plan separately. Timings are medians of three builds except for
one cold build and one sampler body edit per measured mode. A single
cold sample per mode cannot characterize the variance. Cold builds used
separate fresh servers after batch --nobuild and empty action caches.

There is little evidence of a wall-time advantage for the extra actions
over Fast. The median for a single string edit improved compared with
Stock, but Fast got almost the same time. Cache spent 1.379 CPU seconds
on packing alone in the final six-test run. Fewer compression actions do
not remove the cost of copying files, launching processes and hashing
the assembled outputs.

## Reuse and storage

| Edit | Skipped actions on relinked targets | Raw bytes | Matching 4 KiB bytes | Matching 64 KiB bytes |
| --- | ---: | ---: | ---: | ---: |
| Sampler string | 5 / 5 | 8,688,345 | 8,688,345 | 8,688,345 |
| Add six calls | 0 / 30 | 36,501,888 | 14,266,368 | 8,650,752 |
| Six digits | 30 / 30 | 36,501,888 | 36,501,888 | 36,501,888 |
| Grow sampler function | 0 / 5 | 8,688,345 | 8,307,276 | 7,164,492 |

The block columns compare fixed-size SHA-256 blocks anywhere in the
previous version of each raw section. They measure potential reuse only.
Each cached compression action consumes the entire section. Even a small
body edit invalidated every large section, although 95.6% of bytes were in
matching 4 KiB blocks. The corresponding fraction for six new calls was
39.1%. Finer granularity would need to amortize scheduling overhead.

The initial six binaries grew from 61,116,408 to 62,812,104 bytes (+2.77%).
Intermediate compact ELFs, raw sections and compressed outputs totaled
47,796,576 + 36,499,914 + 15,015,434 bytes before any deduplication.
Remote bandwidth and remote execution were not measured.

## Checks and environment

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd and fork 248927c0 with
Agent compatibility patches. Linux amd64, four CPUs, Go 1.26.10, Bazel
9.3.2 via Bazelisk. Test targets cover pkg/util/sort, pkg/util/strings,
pkg/version, pkg/logs/message, pkg/metrics and pkg/trace/sampler.
Main measurements used local GoLink and sandboxed compression and packing.
Remote and disk caches were off for these measurements.

The 68 reference and warm builds covered 17 states per mode including
resets. Across all six outputs in every state, Fast and Cache matched
byte for byte. Plan and Stock matched byte for byte. The decompressed ELF
sections matched across variants excluding the two content ID notes.
The analyzer checked the exact compression actions that executed against
changed section inputs. All six full test targets passed with sandboxed
link, compression and pack actions and cached test results disabled.
See the [protocol and implementation](DWARF.md).

## Reusing an earlier revision via the disk cache

With a new local Bazel disk cache we added a t.Log call in sampler_test
(A), removed it (B), then restored the call with a different digit (C).
All three executable digests differed. The compression actions ran in
linux-sandbox in A and B. In C, Bazel reported **five disk cache hits**
for the five GoDwarfCompress actions. Their action keys and compressed
output digests matched A. Both GoLink and GoDwarfPack executed in C with
different keys. These were hits on earlier per-section results even though
the previous build had different debug data. No prior output was passed
through a seed attribute. This separate probe is excluded from all timing
tables. It verifies the local AC/CAS path, with no network service involved.
