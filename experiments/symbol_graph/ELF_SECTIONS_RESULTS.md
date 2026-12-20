# PC lookup and DWARF section reuse on Datadog Agent

[Implementation and reproduction](ELF_SECTIONS.md)

All three successive additions of a branch to newServiceLookup reused
both runtime PC indexes. The first addition also reused all 254,649
deferred DWARF references. Later additions invalidated the DWARF plan.
Every growing executable still ran GoPrelink and GoHostLink.

## Six targets per command

Seconds for stock, local text slots (9f0f4b29) and the new section
actions. Link CPU sums user and system times from the build event
metrics, excluding tool builds.

| Edit | Stock | Slots | Sections | Stock CPU | Slots CPU | Sections CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| hot | 0.414 | 0.450 | 0.506 | 0.000 | 0.000 | 0.000 |
| limit | 3.696 | 1.880 | 1.996 | 2.242 | 0.326 | 0.338 |
| iterations | 3.085 | 1.981 | 1.839 | 2.308 | 0.107 | 0.102 |
| grow | 3.054 | 4.205 | 3.436 | 1.839 | 2.372 | 2.508 |
| calls | 5.369 | 6.697 | 7.247 | 9.842 | 10.326 | 12.363 |

* hot is the median of three no-op builds with zero link actions.
* limit changes maxCatalogEntries from 5000 to 5001. iterations edits
  the TestCatalogRegression loop bound. These are single observations.
  Both prototypes skipped GoPrelink and GoHostLink in both cases.
* grow is the median of three edits adding one, two and three branches
  in sampler. Sections took 3.436, 3.999 and 2.870 seconds versus
  4.205, 4.260 and 3.708 with Slots. Total host link CPU across these
  steps fell from 1.950 to 1.423 seconds, while GoPrelink CPU rose
  from 3.945 to 4.160 seconds. The median link CPU also rose.
* calls adds one more t.Log to each of six tests on each step. Sections
  took 7.247, 5.913 and 7.440 seconds versus 7.652, 6.447 and 6.697
  with Slots. Total host CPU fell from 9.621 to 8.035 seconds but
  GoPrelink grew from 18.841 to 21.734 seconds. The median client
  time regressed. Neither growth series establishes a general speedup.

Only Sections was measured cold in this series. The client took
120.163 seconds after --nobuild and bazel clean with prepared
dependencies and a running server. The previous cold samples were
127.567 seconds for Slots and 108.267 for stock. Each was run once.

## What was cached

Only edited targets enter the denominators. Each row gives the
skipped actions and their coverage in DWARF records or PC entries.
These counts do not measure linker CPU saved.

| Edit | DWARF hits | References reused | PC hits | Functions covered |
| --- | ---: | ---: | ---: | ---: |
| grow1 | 1/1 | 254,649 / 254,649 | 1/1 | 10,445 / 10,445 |
| grow2 | 0/1 | 0 / 254,649 | 1/1 | 10,445 / 10,445 |
| grow3 | 0/1 | 0 / 254,649 | 1/1 | 10,445 / 10,445 |
| calls1 | 0/6 | 0 / 1,125,962 | 0/6 | 0 / 44,147 |
| calls2 | 0/6 | 0 / 1,125,964 | 3/6 | 20,962 / 44,147 |
| calls3 | 0/6 | 0 / 1,125,964 | 3/6 | 23,185 / 44,147 |

In the original six objects, .rela.debug_info shrank from 27,305,664
to 283,728 bytes. This removed 1,125,914 24-byte ELF relocations from
the host link. The six go.o files shrank from 126,539,680 to 99,517,744
bytes. The six new side files per target took 19,941,455 bytes combined,
leaving a net reduction of 7,080,481 bytes across these objects and
side files. These are logical file sizes before CAS deduplication or
compression. The new actions still require SDK traversal and applying
the cached writes when their consumers run.

## Setup and checks

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, Go 1.26.10, Bazel
9.3.2 and four Linux amd64 CPUs. Targets were sort_test, strings_test,
version_test, message_test, metrics_test and sampler_test. Stock used
Agent's rules_go 0.65.0 with three patches. Both forks used identical
Agent compatibility changes. Separate output bases, local stock GoLink,
sandboxed experimental linkers, ordinary action checks, remote and disk
caches off. The order of modes rotated. Inspection and source resets
were outside edit timings. Each growth step edits a different source
state. Variation between runs limits timing precision.

All 90 final ELF digests matched Slots, including unchanged targets
and repeated builds. All internal archive digests matched stock. The
harness independently checked resolved DWARF offsets in the final
executable and each PC subbucket against a binary search. Original
and edited sources passed all six tests with test result caching off.
The Go 1.26.10 overlay smoke test and builder unit tests also passed.

## HTTP recovery and the next cache boundary

A separate loopback HTTP cache retained both initial results. We moved
the two generated patches aside before each build. The first branch
caused two remote AC hits and CAS downloads of 2,037,196 bytes for
DWARF and 104,567 bytes for PC lookup. Across all three edits the trace
contains one AC GET per action, one DWARF CAS GET and three PC CAS GETs.
The last two PC recoveries had no new spawn in the execution log.
The verifier counts AC hits and blob downloads separately. These
observations do not measure performance over a production network.

At the second and third additions only 314 out of 254,649 ordered
reference records changed relative to the preceding build. Every
changed record targeted .debug_line. The section bases remained stable.
Partitioning the plan by destination section could isolate this churn.
It would still require reapplying writes and compressing .debug_info.
