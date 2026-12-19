# Incremental link experiment on Datadog Agent

A change to a declared package excluded by build tags avoided three of three
otherwise redundant links. Changes in imported packages reused the complete
import plans but still required all twelve links.

## Setup

* Agent revision `5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd`, Go 1.26.10,
  Bazel 9.3.2, Linux amd64, four jobs, local execution, no disk or remote cache.
* Both variants used the same builder, based on a39d3b66 with the implementation
  in d4418ef5 and the Agent integration patch described in [README](README.md).
  The baseline disabled go_link_plan. A feature-on warm-up executed six
  GoLinkPlan actions with zero .a inputs each. Their outputs were still
  available at the start of the measured feature-on sequence.
* Two sequences of 18 and 8 builds after setup, including the reference builds.
  Each sequence ran the baseline first. All 38 corresponding binary SHA-256
  comparisons matched. Each binary ran a focused test on every observation.
  After restoring sources, all six full Bazel test targets passed with the
  feature enabled and the Linux sandbox selected for GoLink.
* Execution logs count actual spawns. No logged link cache hits occurred.
  Stock Go's -benchmark=cpu reports elapsed phase durations. Durations across
  concurrent links overlap. The two variants differ in cache warmth and system
  load. Do not infer a general speedup from these wall times.

## Six test binaries on the original dependency graph

Targets cover util/sort, util/strings, version, logs/message, metrics and
trace/sampler. Each edit step modifies all six packages at once.

| Step | Baseline GoLink | Feature GoLink | Feature GoLinkPlan | Equal plan digests vs start |
| --- | ---: | ---: | ---: | ---: |
| No change | 0 | 0 | 0 | 6/6 |
| Implementation edits | 6 | 6 | 0 | 6/6 |
| Repeat unchanged | 0 | 0 | 0 | 6/6 |
| Additional test edits | 6 | 6 | 0 | 6/6 |

For implementation edits, 2,884 of 2,897 declared .a inputs matched the
starting path and digest, counting repeated occurrences across links. These
include 324 native toolchain archives. Removing those leaves 2,560 of 2,573
matches, including 2,100 standard library occurrences. Of 132 workspace
archives, 119 matched. The remaining 341 external build outputs matched.
Across all .a inputs, 2,092,688,638 of 2,099,287,286 bytes were unchanged.
This measures input stability, not bytes read, CAS transfer savings, or CPU
reuse. Go still ran loadlib, deadcode, layout and hostlink on all six links.

## Existing serverless-only dependency

The Linux build of metrics_test declares telemetry/impl/noops transitively.
Only compat_serverless.go in telemetry/impl imports it. It was the only
excluded archive observed in the six starting plans. No BUILD edits were
required. After each of three edits to noops, both modes executed exactly one
GoCompilePkg. The archive digest changed on every edit and matched across
variants. The metrics_test binary stayed byte identical.

| Edit | Baseline build s | Feature build s | Baseline cmd/link s | Feature GoLink spawns |
| --- | ---: | ---: | ---: | ---: |
| 1 | 5.799 | 1.216 | 3.656 | 0 |
| 2 | 7.966 | 1.234 | 4.797 | 0 |
| 3 | 4.766 | 1.050 | 3.750 | 0 |

Median build time was 5.799 s vs 1.216 s in this selected case. Baseline
cmd/link invocations took 12.203 s in total. Neither GoLink nor GoLinkPlan
spawned on the three feature-on edits. This test selects a known dormant
dependency and does not estimate its frequency in normal development.

## Controlled dependency activation

With an extra declared util/strings dependency on sort_test, editing strings
before importing it triggered one baseline link and zero feature links.
Adding the import and calling the function regenerated the plan and relinked.
A second change to strings triggered a link in both modes. The new test
passed after both changes. This guards against permanently dropping an input.
