# DWARF blocks on six Datadog Agent test binaries

When newServiceLookup grew by one branch, 17 of 30 compression actions
were skipped. They covered 4,734,976 of 8,688,345 raw bytes. The earlier
whole-section cache had to recompress every large section for this edit.
Adding the next two branches saved 16 and 14 actions respectively.

The improvement in reuse did not reliably translate to end-to-end speed.
Across those three edits the median was 2.799 seconds with blocks and
2.792 with stock rules_go. The median CPU time spent in link and compression
actions fell from 1.904 to 1.581 seconds. These timings include other
changes relative to stock, in particular the choice of compression level.

## Client elapsed seconds

| Scenario | Stock | Fast | Sections | Blocks |
| --- | ---: | ---: | ---: | ---: |
| Cold | 109.889 | — | — | 109.765 |
| No change | 0.506 | 0.454 | 0.887 | 0.438 |
| Unimported package | 2.416 | 0.493 | 0.892 | 0.797 |
| Sampler string | 2.861 | 2.686 | 3.142 | 2.763 |
| Six tests | 4.339 | 4.465 | 4.498 | 3.885 |
| Sampler body growth | 2.792 | 3.814 | 3.150 | 2.799 |

Stock is rules_go 0.65.0 with Agent's three standard patches. Fast uses Go
zlib BestSpeed inside GoLink, Sections compresses one section per action,
and Blocks creates six actions per large section. All fork modes use
GoLinkPlan. The plan already avoids a link for an unused dependency.

## Actual reuse on relinked targets

| Edit | Sections skipped | Raw bytes reused | Blocks skipped | Raw bytes reused | Stock seconds | Blocks seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sampler string | 5 / 5 | 100.00% | 30 / 30 | 100.00% | 3.062 | 2.764 |
| Add t.Log | 0 / 30 | 0.00% | 27 / 180 | 13.87% | 4.326 | 4.909 |
| Change a digit | 30 / 30 | 100.00% | 180 / 180 | 100.00% | 4.423 | 3.856 |
| Change another digit | 30 / 30 | 100.00% | 180 / 180 | 100.00% | 4.339 | 3.885 |
| One branch | 0 / 5 | 0.00% | 17 / 30 | 54.50% | 2.671 | 2.446 |
| Two branches | 0 / 5 | 0.00% | 16 / 30 | 36.25% | 2.792 | 2.799 |
| Three branches | 0 / 5 | 0.00% | 14 / 30 | 35.07% | 2.967 | 2.800 |

The six-test median combines one new call per target with two edits
to the added string. The first edit was slower with Blocks, the next
two faster. The 153 compression actions after adding the calls took
2.720 seconds summed across concurrent actions. Only 277 ms elapsed
between the last GoLink finishing and the final packed output. For the
three body edits this interval was 189, 424 and 205 ms. This interval
includes scheduling and file assembly. It excludes any compression
overlapping a still-running GoLink.

## CPU seconds

| Scenario | Stock | Fast | Sections | Blocks |
| --- | ---: | ---: | ---: | ---: |
| No change | 0.000 | 0.000 | 0.000 | 0.000 |
| Unimported package | 2.045 | 0.000 | 0.000 | 0.000 |
| Sampler string | 1.969 | 1.777 | 1.722 | 1.393 |
| Six tests | 8.238 | 7.001 | 7.095 | 6.694 |
| Sampler body growth | 1.904 | 1.974 | 2.119 | 1.581 |

Sum of BEP user and system time for GoLink, GoDwarfCompress and
GoDwarfPack. The three body edits build on one another and change the
function each time. The distributions are small and noisy. Blocks and
Stock were interleaved. Sections and Fast ran in subsequent series on
the fork server. Single cold measurements used separate empty output
bases after batch --nobuild. No general speedup follows from these runs.

## Size and checks

The six initial binaries occupy 61,116,408 bytes with Stock, 62,812,104
with Sections and 62,838,224 with Blocks. The extra fragment boundaries
cost 26,120 bytes compared with whole-section compression. The cold action
count was 472 for Stock and 664 for Blocks, including 180 compressors.
GoLink still regenerates the debug information and GoDwarfPack still
assembles the final ELF.

The 76 reference and warm builds cover 19 states per mode. Each state
includes six outputs, including unchanged targets. All logical ELF
sections matched Stock after decompression, excluding the two build ID
notes and physical file layout. Fast and Sections matched byte for byte.
Executed compression actions matched the set of changed raw inputs.
The harness checks section bytes independently with Python zlib.

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd and rules_go 300882a5 with
Agent compatibility patches. Linux amd64, four CPUs, Go 1.26.10, Bazel
9.3.2 via Bazelisk. Test targets cover pkg/util/sort, pkg/util/strings,
pkg/version, pkg/logs/message, pkg/metrics and pkg/trace/sampler.
Main measurements used local GoLink, sandboxed compression and packing,
with disk and remote caches disabled. See [protocol](BLOCKS.md) for
the heuristics, sampling order and limitations.

All six test targets passed with test result caching disabled and the
three link-related actions running in linux-sandbox. For each of the
twelve cold binaries we looked up runtime.main and a test function.
Go debug/dwarf resolved the same source file and line in all twelve
stock vs. block comparisons. GNU addr2line 2.44 resolved the function
names but reported an unknown line on both builds.

## Disk cache probe

A separate three-build sampler experiment started with an empty local
Bazel disk cache. Build A inserted two branches. B restored the source.
C inserted the same two branches with different comparison constants.
All three executable digests differed. The decompressed debug sections
of A and C matched, while B had different debug data.

In C, 14 of 30 compression inputs were unchanged from B. Bazel skipped
those actions. The other 16 entries were disk cache hits with the same
action and output digests as A. No compressor process ran for the target.
GoLink and GoDwarfPack executed in all three builds with distinct action
keys. These counts come from the sampler execution records. They exclude
unrelated hits in the build summary. Remote cache latency and transfers
were not measured.
