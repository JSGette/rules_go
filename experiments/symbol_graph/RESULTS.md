# Symbol graph results on Datadog Agent

The Linux amd64 SDK overlay served 116,009 of 671,352 visits
(17.28%) to the dead-code work queue across the six original binaries.
It followed 199,397 indexed edges. All 21 GoLink actions for edits in
active code still ran. Cached graph coverage does not measure saved CPU
time. Global resolution, layout, relocation and native linking remain.

## Build times

Median client wall seconds for six test executables built together. Each
scenario uses the same inputs across three variants. Start runs excluded.

| Edit | Runs each | Stock | Plan | Graph | Identical indexes¹ | Index actions¹ | GoLink per run² |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| No change | 5 | 2.502 | 2.472 | 2.059 | 331 / 331 | 0 | 0 / 0 / 0 |
| Inactive noops | 3 | 5.066 | 2.148 | 2.688 | 330 / 331 | 1 | 1 / 0 / 0 |
| Active sampler | 3 | 8.911 | 7.680 | 6.996 | 330 / 331 | 1 | 1 / 1 / 1 |
| Six tests | 3 | 16.053 | 13.483 | 13.747 | 325 / 331 | 6 | 6 / 6 / 6 |

¹ Graph variant only. Medians over unique paths across all manifests.
An identical index means the same SHA-256 digest as on the preceding
build. The initial 331 indexes used 13,935,613 bytes for 1,099,918
definitions and 1,189,330 candidate edges. ² Stock / plan / graph.

Cold client times were 355.503 s (stock), 310.647 s (plan) and
339.859 s (graph). Each was one run after a repository analysis with
--nobuild, a server restart and an empty action cache. Stock and plan
cold timings come from the prior series on this machine. Graph ran one
GoGraphLinkerBuild and 331 GoSymbolGraph actions. All three builds
compiled 331 packages and linked six binaries. Large variability and
the single observations preclude a conclusion about cold-start speed.

## Does it pay for itself?

The extra graph action had mixed results. For an edit in sampler it
cut median elapsed time by 8.9% relative to the plan variant, but combined
GoLink and GoSymbolGraph CPU time fell by just 1.0%. Editing all six tests
increased median elapsed time by 2.0% and CPU time by 3.0%. Inactive archive
edits avoided linking with either variant because of GoLinkPlan.

| Edit | Stock CPU s | Plan CPU s | Graph CPU s |
| --- | ---: | ---: | ---: |
| Inactive noops | 4.406 | 0.000 | 0.013 |
| Active sampler | 5.841 | 4.385 | 4.342 |
| Six tests | 24.981 | 21.482 | 22.133 |

Each sample sums user and system time reported by BEP for GoLink and
GoSymbolGraph across all targets. The table shows medians of those sums.
There were no GoLinkPlan executions after the reference build. With three
observations per edit and substantial variability, the results do not
establish a general speedup. Keep this experiment opt-in.

## Evidence by executable

| Binary | Indexed archives used | Cached visits | Visits | Share | Indexed edges traversed |
| --- | ---: | ---: | ---: | ---: | ---: |
| message_test | 75 | 15107 | 107339 | 14.07% | 17527 |
| metrics_test | 174 | 46864 | 150020 | 31.24% | 82139 |
| sampler_test | 189 | 46306 | 152534 | 30.36% | 89813 |
| sort_test | 11 | 2617 | 84550 | 3.10% | 3422 |
| strings_test | 11 | 2476 | 92419 | 2.68% | 3161 |
| version_test | 12 | 2639 | 84490 | 3.12% | 3335 |

The table describes the original executables. Each link has its own global
symbol numbering and may visit a symbol more than once. Libraries shared
between executables occur in each of their counters. The standard library
uses the original linker path.

## Individual samples

| Edit | Stock seconds | Plan seconds | Graph seconds |
| --- | --- | --- | --- |
| hot | 2.502, 3.605, 2.423, 2.605, 1.205 | 2.558, 2.480, 2.472, 1.260, 1.357 | 4.144, 1.625, 2.220, 1.516, 2.059 |
| unused | 6.717, 4.840, 5.066 | 1.723, 3.014, 2.148 | 2.688, 3.829, 2.179 |
| single | 8.816, 11.086, 8.911 | 7.515, 8.614, 7.680 | 8.718, 6.996, 6.625 |
| all | 18.918, 16.053, 9.476 | 16.793, 13.483, 11.705 | 19.930, 13.747, 11.116 |

Bazel 9.3.2, Go 1.26.10, four CPUs and 16 GiB RAM. Agent revision
5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd. Stock uses Agent's pinned
rules_go 0.65.0 plus its three patches. Plan uses 6faa653a. Graph uses
a94fd048. Both fork variants include Agent compatibility adaptations.
The differences between stock and the fork include changes beyond
symbol graphs. The plan comparison better isolates graph overhead.

The warm series included 45 builds, with cyclic order within each edit
scenario. Across 15 input states and two comparisons against stock,
all 180 executable SHA-256 pairs matched. All 72 selected test runs
passed outside the timing intervals. These scenarios include a known
inactive dependency and do not estimate its frequency in development.
See [setup and definitions](README.md) for reproduction.

After restoring sources, all six complete Bazel test targets passed with
GoLink set to linux-sandbox and test result caching disabled. The standalone
smoke test also passed with the exact SDK version used by Agent.
