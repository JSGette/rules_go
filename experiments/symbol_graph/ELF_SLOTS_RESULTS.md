# Local text slots on Datadog Agent

[Implementation and reproduction](ELF_SLOTS.md)

Adding one conditional per edit in sampler kept all 10,514 common
uniquely named text symbols at their previous addresses for three
successive builds. Bazel reused 59,091 of 60,798 deferred displacements
on each build. Both GoPrelink and GoHostLink still executed each time.

## Client elapsed and link CPU seconds

All commands built the same six tests. ELF is ad491b33 with
go_link_elf. Local uses go_link_elf_slots. Stock uses the Agent's
rules_go 0.65.0 and three patches. CPU sums the executed link actions
in the build event metrics, excluding tool builds.

| Edit | Stock | ELF | Local | Stock CPU | ELF CPU | Local CPU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| hot | 0.540 | 0.525 | 0.609 | 0.000 | 0.000 | 0.000 |
| limit | 3.793 | 2.287 | 2.267 | 2.950 | 1.408 | 1.043 |
| iterations | 3.276 | 1.558 | 1.573 | 3.657 | 0.088 | 0.247 |
| grow | 2.986 | 4.683 | 4.162 | 1.670 | 2.595 | 2.444 |
| calls | 4.855 | 6.528 | 6.501 | 8.755 | 10.817 | 10.524 |

* hot is the median of three no-op builds. No link actions ran.
* limit changes maxCatalogEntries from 5000 to 5001, affecting DWARF
  and live code. iterations changes the TestCatalogRegression loop
  bound. These single observations check that both template paths
  still skip GoPrelink and GoHostLink. Local also skips both rel32 actions.
* grow is the median of three edits adding one, two and three branches
  to newServiceLookup. Local took 4.106, 4.591 and 4.162 seconds.
  ELF took 5.104, 4.030 and 4.683. The stock median remained lower.
* calls is the median of three successive edits adding one more t.Log
  to each of six tests. The 27 ms difference between Local and ELF
  is small relative to the run-to-run variation.

The initial build for Local after bazel clean took 127.567 seconds
with a running server and prepared dependencies. The [previous cold
runs](TEMPLATE_ELF_RESULTS.md) used the same setup and took 108.267
seconds for stock and 110.402 for ELF. Only Local was measured cold in
this series. Each is a single sample. Six original executables totalled
61,193,904 bytes with local slots and 61,116,408 without (+0.13%).

## Reuse by edit

Address stability uses nm text symbols with unique names in both
successive versions of each edited executable. The last two columns
count displacement calculations in skipped GoRelocate actions divided
by all eligible calculations on the edited targets. They exclude SDK
traversal, native relocations and the actual writes to the final ELF.

| Edit | ELF addresses | Local addresses | Skipped actions | Reused / eligible | Reused |
| --- | ---: | ---: | ---: | ---: | ---: |
| grow1 | 93.10% | 100.00% | 1/2 | 59,091 / 60,798 | 97.19% |
| grow2 | 100.00% | 100.00% | 1/2 | 59,091 / 60,798 | 97.19% |
| grow3 | 93.10% | 100.00% | 1/2 | 59,091 / 60,798 | 97.19% |
| calls1 | 47.93% | 69.17% | 0/12 | 0 / 264,507 | 0.00% |
| calls2 | 92.14% | 99.68% | 6/12 | 259,424 / 264,513 | 98.08% |
| calls3 | 92.14% | 99.67% | 6/12 | 259,424 / 264,519 | 98.07% |

The first logging edit added six non-local relocations per executable.
In sampler the added reachable text symbol was testing.(*common).Log.
Subsequent calls reused the non-local plan in every target. Across all
three logging edits 518,848 of 793,539 writes were covered by skipped
actions (65.38%). All 18 SDK prelinks and 18 host links still ran.

Across the six growth steps Local used 40.086 link CPU seconds, including
22.398 for GoPrelink, 10.334 for GoHostLink and 0.139 for executed
GoRelocate actions. Even very high reuse of the arithmetic only removes
a small part of total work. The measurements do not support enabling
this feature by default.

## Method

Agent 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd, Go 1.26.10, Bazel
9.3.2 and four Linux amd64 CPUs. Targets were sort_test, strings_test,
version_test, message_test, metrics_test and sampler_test. Both forks
had identical Agent compatibility changes. Separate output bases,
local GoLink on stock, sandboxed experimental link actions, normal
Bazel action checks, remote and disk caches off. The order of the
three timed modes rotated. All warm runs requested full action events.
Source resets and inspection were outside edit timings. The three
growth steps use different source states, without repeated identical
trials. The results describe this workload only.

## Correctness

The deferred ELF matched the SHA-256 digest of the padded SDK control
for all six executables in 15 states. This includes repeated source
states and unchanged targets. Dense ELF matched stock in the same 90
comparisons. All internal archive digests agreed. The harness independently
evaluated each deferred displacement and read its bytes from the final
ELF. Internal archive equality does not imply identical executable bytes
between the two layouts.

All six tests passed with uncached results on the original sources and
again with three new calls per test and three new sampler conditions.
The standalone Go 1.26.10 overlay smoke test and builder unit tests
also passed.

## HTTP recovery and the remaining invalidation

We removed the generated non-local sampler patch before adding the
first branch. The loopback HTTP cache returned the same GoRelocate
action result (369 bytes) and the 472,736-byte patch from CAS. The
execution log recorded a remote cache hit. Both executables matched
the corresponding normal local builds. No network speedup is inferred.

In this edit the unfilled go.o .text stayed at 4,299,281 bytes but
changed contents. The .gopclntab section shrank from 3,473,323 to
3,473,307 bytes. The .go.module, .rela.go.module, .symtab, .rela.text
and five debug sections also changed. The .rodata and .rela.debug_info
sections remained byte-identical. Stable function addresses alone
cannot keep the full GoHostLink input stable.
