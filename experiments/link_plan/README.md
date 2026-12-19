# Reusing Go link preparation across edits

See [measured results on Datadog Agent](RESULTS.md).

Enable with `--features=go_link_plan`. This prototype handles ordinary Linux
executables and test binaries built on Linux. Race, MSan, coverage, other
build modes and the split external-link experiment keep their existing paths.

* `GoLinkPlan` reads the main package's import manifest, transitive import
  manifests, module metadata and the SDK package list. It builds the Go
  toolchain's importcfg using paths relative to the execution root. Archive
  names are arguments. The action does not read their bytes.
* `GoLink` passes that file to stock cmd/link. It reports archives absent
  from the transitive import graph via Bazel's unused_inputs_list. The main
  archive, paths shared with retained imports, toolchain inputs, stamp files
  and native inputs remain protected. Package conflicts are checked before
  discarding an entry. An import edit can reintroduce a previously omitted
  archive through the new plan.
* Both outputs are declared files. Bazel controls caching. Each executable
  owns its plan. The optimization requires no persistent worker state.

The graph contains **packages**. A change to an unused function in an
imported package can still trigger a full link. Stock cmd/link still loads
symbols, computes symbol reachability, lays out data and applies relocations.
An unchanged plan saves builder work only. An absent GoLink spawn after an
otherwise invalidating edit saves the whole link. The local unused-input
optimization does not imply remote action cache hits across different input
digests. No remote service is required for this experiment.

## Reproduce the Datadog edit loop

Use a disposable checkout of DataDog/datadog-agent at
`5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd`, Linux amd64, Python 3.11+
and Bazelisk (Bazel 9.3.2). The Agent checkout selects Go 1.26.10.
The test harness temporarily edits source and BUILD files and restores them
in a finally block. Use a separate worktree of this fork for the override.
Apply the Agent-specific [compatibility patch](https://github.com/JSGette/go-incremental/blob/8d9a25fd/experiments/backendcache/datadog/rules-go-compatibility.patch)
to that worktree, using `git apply` before building. It supplies the existing
tag, platform and resource changes to **both** variants. If context has
moved, apply the compatibility patch to the base revision a39d3b66 first
and then apply the prototype diff. No compiler patches are needed.

Add the following to the Agent checkout's gitignored user.bazelrc, replacing
the override and temporary directory with absolute local paths. Make sure
the latter exists. If needed, forward proxy variables with --repo_env.

```text
common --override_module=rules_go=/path/to/compat-worktree
common --downloader_config=
common --lockfile_mode=off
common --repo_env=TMPDIR=/path/to/tmp
common --repo_env=GOMAXPROCS=4
common --action_env=GOMAXPROCS=4
common --remote_cache=
common --remote_executor=
common --bes_backend=
common --bes_results_url=
common --disk_cache=
build --jobs=4
build --local_resources=memory=10500
build --strategy=GoCompilePkg=local
build --strategy=GoCompilePkgExternal=local
build --strategy=GoLink=local
```

From the Agent root, set `DD_BAZEL_REMOTE_CACHE=off` and run

```sh
python3 /path/to/rules_go/experiments/link_plan/datadog.py /new/output/directory
```

The driver runs the same sequence first with the feature disabled, then
enabled. It captures Bazel JSON execution logs and Go's -benchmark=cpu output.
A focused test runs in each executable at each step. The driver requires
byte-identical executables between modes for corresponding edits.

The first five builds in each mode use the original dependency declarations.
They establish a reference, repeat it, edit six source files, repeat the build,
then add logging to six tests. The last four builds are a controlled probe
using sort_test only. They add a declared dependency on util/strings without
importing it, edit the dependency, import and exercise it, then edit it again.
Keep this intentionally introduced dependency separate from natural reuse.

Compare action counts before durations. An absent local spawn and a logged
disk/remote cache hit are different observations. The driver records archive
digests by comparing paths and digests against the corresponding start action.
Archive sizes count occurrences across actions, including native toolchain and standard library
inputs. They do not measure linker reads or remote traffic. Single-pass
durations are diagnostic and include execution logging. Sums across parallel
actions are not elapsed build times.

## Real unused-dependency probe

Run a second time with a fresh output directory and `--serverless-probe`.
This builds the original `//pkg/metrics:metrics_test` in the default Linux
configuration. Its dependency on `comp/core/telemetry/impl` includes the
declared `impl/noops` dependency, but the import in `compat_serverless.go`
requires the serverless build tag. No BUILD files are changed by this probe.
Three successive edits change the response text in `noops/telemetry.go`.
The driver verifies a different archive digest at each step, identical
metrics_test executables throughout, and the number of GoLink spawns.
The probe specifically selects a known excluded dependency. It measures
the effect when this case happens, not its frequency.
