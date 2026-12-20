# Caching a full SDK prelink on Datadog Agent

[Implementation and reproduction](TEMPLATE.md)

A live edit in TestCatalogRegression reused the Go object three times.
The executable digest changed on every edit. Median link CPU dropped
from 2.385 to 0.849 seconds and median client time from 3.257 to 2.472
seconds. Changing a constant in six reachable noinline functions reused
18 of 18 prelinks, while all 18 host links still ran. Link CPU fell
from 8.225 to 2.985 seconds in that synthetic workload.

## Results

Seconds per build of six tests. CPU sums the link actions within a run
before taking the median. The final column counts actual GoPrelink and
GoHostLink executions across all repetitions. The stock path ran one
GoLink per affected target.

| Change | Stock | Template | Wall delta | Stock CPU | Template CPU | Pre / host |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| cold | 121.153 | 131.744 | +8.7% | 9.246 | 10.831 | 6 / 6 |
| hot | 0.542 | 0.603 | +11.4% | 0.000 | 0.000 | 0 / 0 |
| iterations | 3.257 | 2.472 | -24.1% | 2.385 | 0.849 | 0 / 3 |
| limit | 3.449 | 4.216 | +22.2% | 2.258 | 2.805 | 3 / 3 |
| grow | 2.956 | 4.498 | +52.2% | 2.058 | 2.394 | 3 / 3 |
| live | 4.422 | 3.101 | -29.9% | 8.225 | 2.985 | 0 / 18 |
| dead | 5.178 | 2.029 | -60.8% | 9.578 | 0.110 | 0 / 0 |
| switch | 5.665 | 5.194 | -8.3% | 9.271 | 9.809 | 6 / 6 |
| reactivated | 3.972 | 2.670 | -32.8% | 8.291 | 2.974 | 0 / 6 |
| retired | 4.266 | 1.744 | -59.1% | 7.931 | 0.070 | 0 / 0 |
| capacity | 4.438 | 2.115 | -52.3% | 2.612 | 0.601 | 0 / 3 |

Cold, switch, reactivated and retired are single runs. Other rows are
medians of three alternating pairs. A cold build followed --nobuild
and bazel clean with a running server and dependencies already available.
Building the overlay linker itself cost 65.194 CPU seconds on the cold
path, included in wall time and excluded from link CPU above. Stock GoLink
ran locally. The new actions ran under linux-sandbox. Wall times varied
appreciably, including individual no-op runs over one second. Treat
the count of executed actions and exact output comparisons as stronger
evidence than these percentages.

* iterations changes the existing n in TestCatalogRegression from 100
  through 103. It changes code in the sampler test archive only.
* limit changes maxCatalogEntries from 5000 through 5003. grow adds
  one more conditional per step in newServiceLookup.
* capacity changes len(rates)+1 through len(rates)+4 in ratesByService.
  This follow-up ran separately after the main series.
* dead and live edit the unused and used noinline helpers, respectively,
  in the six [pruning fixtures](PRUNE.md). switch makes the other helper
  reachable in all six packages. reactivated edits the new live helper.
  retired edits the newly unreachable one. Both reuse patterns follow
  the new liveness after the switch.

## Checks

The Agent checkout was 5eb0455dd3bee9a8b08b4e9926fa308b49ea02cd.
We used Linux amd64 with four CPUs, Go 1.26.10, Bazel 9.3.2 and the
Agent's pinned rules_go 0.65.0 plus its normal patches for stock.
The fork used the Agent compatibility patch. The six targets were
sort_test, strings_test, version_test, message_test, metrics_test and
sampler_test. Local timing excluded output inspection and used no disk
or remote cache. Bazel's incremental action checks stayed enabled.

Across the six clean archives the fill actions emitted 207,670 live
instruction bytes in 8,343 spans, plus headers and offsets. The six
uncompressed Go objects occupied 126,461,856 bytes. These counts
describe different artifacts. They cannot be used to calculate time
saved or bytes transferred. With live helper edits the host step
dominated the remaining link work at a median 2.918 CPU seconds.
GoLinkTemplate and GoLinkFill individually took 0.028 and 0.044 CPU
seconds at the median. On growth the SDK prelink ran in addition to
these actions and the host step.

The six original tests passed with test caching disabled. We compared
the SHA-256 digests of the internal archives and ELF executables in
31 paired states (186 comparisons per artifact, including unchanged
targets and resets). The modified build-only scenarios were checked
against their corresponding stock artifacts. The standalone SDK smoke
test checks dead and live changes and stale layout rejection.

## Why two local constants behaved differently

The capacity hint in ratesByService reused all three prelinks. The first
edit took 4.407 seconds against 4.438 stock, so a hit alone need not mean
a large wall-time gain. The following two edits took 1.775 and 2.115
seconds against 3.353 and 4.697 seconds stock.

For the first limit edit, compare the sampler_test.template.a files
from 5000 and 5001. Both are 2,378,516 bytes. Exactly one byte changed
at zero-based offset 1,867,466, from 0x88 to 0x89 in the encoded value
following sampler.maxCatalogEntries. The stock ELF debug dump identifies
this as a DW_TAG_constant with DW_AT_const_value 5000. The value is
observable in debug info, so dropping that byte from the key would
produce stale output. A possible next experiment is to carry such fixed
width debug changes through to go.o before the host link, validating
both the debug record identity and its final encoding.

## Remote cache proof

The separate loopback HTTP experiment primed a different graph, built
the original sampler target and moved its local prelink tree aside.
Changing the regression loop from 100 to 101 produced the same
GoPrelink action digest. The execution log reported a remote cache
hit. The HTTP trace recorded GETs for the action result and the
29,304,144-byte go.o blob with the same digest and length as the PUT.
The live patch and executable changed. Adding a branch changed the
action digest and missed. All three binaries matched stock. The
probe tests correctness of Bazel AC/CAS reuse on one machine.
Network performance and production cache hit rates remain unmeasured.
