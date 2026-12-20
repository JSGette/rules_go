# Reusing the final GoLink action on Datadog Agent

[Implementation and reproduction](PRUNE.md) · [Earlier loader replay](REPLAY_RESULTS.md)

Three edits to the real GetNumberAndPre method triggered **nine links in
Stock and zero with pkg/version selected**. The aggregate build of six
test binaries took a median 2.593 s in Stock and 0.561 s with selection.
Selection ran in a separate follow-up. The strongest evidence is the
action counts and identical binaries. This is a narrow optimization for
edits that preserve the structure of the object file.

## Client elapsed seconds

| Edit | Stock | Plan | Prune |
| --- | ---: | ---: | ---: |
| Cold | 127.313 | 117.577 | 112.555 |
| No change | 0.465 | 0.412 | 0.527 |
| Excluded package | 2.534 | 0.671 | 0.544 |
| GetNumberAndPre | 2.593 | 2.711 | 3.413 |
| GetTimestampUnixMilli | 2.510 | 2.274 | 2.499 |
| Sampler body growth | 3.051 | 3.011 | 3.796 |
| Six dead helpers | 4.933 | 4.690 | 1.778 |
| Six live helpers | 5.809 | 4.849 | 5.351 |
| Change call targets | 4.780 | 5.013 | 6.941 |
| Edit newly live helpers | 4.670 | 4.428 | 5.143 |
| Edit newly dead helpers | 4.718 | 4.251 | 1.923 |

* Stock uses the Agent's rules_go 0.65.0 and three standard patches.
* Plan uses just go_link_plan on the fork.
* Prune uses go_link_prune on the fork. The main series selects each
  test's internal archive. The separate experiment below selects a
  single import across its consumers.

All rows cover one invocation building sort_test, strings_test, version_test,
message_test, metrics_test and sampler_test. We used Agent
5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd and JSGette/rules_go cf1fcc81
with Agent compatibility changes, Bazel 9.3.2, Go 1.26.10, Linux amd64
and four CPUs. We used separate output bases with remote and disk caches
disabled. Each cold run followed bazel clean with warm servers, downloaded
dependencies and potentially warm OS caches. We measured cold once each in
Stock, Prune, Plan order. Some fixture work overlapped startup. The cold
times are descriptive only. Building the additional SDK linker cost
51.771 CPU seconds on the cold Prune build. Reachability added 2.030 CPU
seconds across the six binaries, shape and projection another 0.090.

Warm rows show medians over three trials with rotating mode order, except
the final three diagnostic transitions which ran once each. The 87 main
builds include setup and reset steps. SHA-256 hashes of both the original
test archives and executables agreed across all three modes for every
one of the 174 target and source combinations. The cold outputs also
matched. We ran all six unmodified test suites with cached test results
disabled and sandboxed GoLink in both selection modes. All passed.

## Executed actions summed over trials

| Edit | Stock GoLink | Plan GoLink | Prune GoLink | Shape | Reach | Project |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| No change | 0 | 0 | 0 | 0 | 0 | 0 |
| Excluded package | 3 | 0 | 0 | 0 | 0 | 0 |
| GetNumberAndPre | 9 | 9 | 6 | 3 | 6 | 3 |
| GetTimestampUnixMilli | 3 | 3 | 3 | 3 | 3 | 3 |
| Sampler body growth | 3 | 3 | 3 | 3 | 3 | 3 |
| Six dead helpers | 18 | 18 | 0 | 18 | 0 | 18 |
| Six live helpers | 18 | 18 | 18 | 18 | 0 | 18 |
| Change call targets | 6 | 6 | 6 | 6 | 6 | 6 |
| Edit newly live helpers | 6 | 6 | 6 | 6 | 0 | 6 |
| Edit newly dead helpers | 6 | 6 | 0 | 6 | 0 | 6 |

Shape, Reach and Project are the three extra Prune actions. A skipped
GoLink saves the whole link. Reusing the Reach action alone does not save
the deadcode pass inside a fresh GoLink. The excluded telemetry package
already benefits from Plan. No symbol-level benefit is attributed to it.

On the cold inputs, **207 of 687** eligible definitions were dead,
covering 36,177 instruction bytes. This ratio says nothing about the
frequency of edits to such definitions. Each projection keeps the size
of the original archive. Both intermediate archives add potential CAS
traffic on misses.

## Following pkg/version across targets

The follow-up used the import selector added after cf1fcc81. We repeated
the three condition edits to (*Version).GetNumberAndPre. The internal
archive changed for version_test. The regular package archive changed
for both message_test and metrics_test. In the main series only version_test
could skip the link. The other two had to repeat both Reach and GoLink.

| Scenario | Client seconds | Shape | Reach | Project | GoLink |
| --- | ---: | ---: | ---: | ---: | ---: |
| version1 | 0.7704 | 3 | 0 | 3 | 0 |
| version2 | 0.5608 | 3 | 0 | 3 | 0 |
| version3 | 0.5151 | 3 | 0 | 3 | 0 |
| reset-version | 0.4667 | 3 | 0 | 3 | 0 |
| live-version | 2.0927 | 3 | 0 | 3 | 3 |

With selection, all three binaries kept the same shape, mask and projected
input through the edits and reset. The median CPU for the link pipeline
fell from 4.791 s in Stock to 0.027 s. The selector was fixed before
measurement. Changing --define itself can discard Bazel analysis.
For a positive control we changed the ParseInt base inside New from 10
to 11. All three projections and binaries changed. All six executables
still matched a fresh Stock reference. That reference also reset unrelated
fixture edits, so its timing is excluded.

## Controlled edits and limitations

We added two noinline helpers to each test package and called one. Changing
an immediate in the unused helper skipped 18 of 18 final links. Changing
the called helper reran 18 of 18. Both cases reused Reach. Changing which
helper was called forced six new Reach actions and six final links, taking
6.941 s against 4.780 s in Stock. Editing the newly live helper then
changed all six binaries. Editing the newly dead helper skipped all six
links.

Changing a divisor in Message.GetTimestampUnixMilli changed the shape
on all three edits even though the final binaries did not change.
Growing newServiceLookup in sampler changed both the shape and the final
binary. These misses and the extra work on graph changes argue for keeping
selection opt-in. The benchmark does not estimate a general hit rate.

## CPU seconds per build

Bazel build event user and system times summed over GoLink, GoLinkPlan,
GoLinkShape, GoLinkReach, GoLinkProject and GoGraphLinkerBuild. The same
trial aggregation as the elapsed table applies. Compilation is excluded.

| Edit | Stock | Plan | Prune |
| --- | ---: | ---: | ---: |
| No change | 0.000 | 0.000 | 0.000 |
| Excluded package | 1.855 | 0.000 | 0.000 |
| GetNumberAndPre | 4.791 | 4.311 | 4.199 |
| GetTimestampUnixMilli | 1.939 | 1.214 | 1.668 |
| Sampler body growth | 1.627 | 1.771 | 2.689 |
| Six dead helpers | 9.487 | 9.095 | 0.065 |
| Six live helpers | 9.448 | 8.544 | 9.981 |
| Change call targets | 9.360 | 9.654 | 11.068 |
| Edit newly live helpers | 7.778 | 8.590 | 7.721 |
| Edit newly dead helpers | 9.151 | 7.945 | 0.067 |

## Recovery from the HTTP cache

On sort_test we populated an isolated loopback HTTP cache, moved the
executable out of the output tree and changed only the dead helper. The
raw archive changed. The projected input and GoLink action key stayed
constant. Bazel recorded a remote cache hit and fetched the action result
(519 bytes) and executable (7,636,344 bytes).
We verified PUT and GET sizes, action digests, the projected archive input
and the restored executable against Stock. Changing the live helper then
changed the action key and ran GoLink. This tests cache correctness on
one target. Network performance and the cost of a shared cache are unmeasured.

* GoLink action digest `c52de36dbc6544d3ce099315aee6978e924dfe3b2b751645f4ce6138060520f9`
* Executable SHA-256 `b2d4255f56bcaeecc0cecc20cc998dbfbfc3fd25e6998ab4b0c7ed39c53ba488`
