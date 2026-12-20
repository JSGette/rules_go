#!/usr/bin/env bash
set -euo pipefail
cd "$AGENT"
mode=$1
shift
flags=(--override_module=rules_go="$FORK")
targets=(//pkg/util/sort:sort_test //pkg/util/strings:strings_test //pkg/version:version_test
 //pkg/logs/message:message_test //pkg/metrics:metrics_test //pkg/trace/sampler:sampler_test)
case "$mode" in
stock) flags=(); base=rp-stock ;;
local|test|http) flags+=(--features=go_link_elf_slots); base=rp-replay ;;
pad) flags+=(--features=go_link_elf_pad); base=rp-replay ;;
elf) flags=(--override_module=rules_go="$ELF_FORK" --features=go_link_elf); base=rp-load ;;
*) exit 2 ;;
esac
cmd=(build)
if [[ $mode == http ]];then targets=(//pkg/trace/sampler:sampler_test);fi
if [[ $mode == test ]];then
 cmd=(test --nocache_test_results --test_output=errors --strategy=GoLink=linux-sandbox --strategy=GoPrelink=linux-sandbox --strategy=GoHostLink=linux-sandbox)
fi
if [[ ${1:-} == clean ]];then
 shift
 cmd=(clean)
 flags=()
 targets=()
fi
exec bazelisk --output_base="$BASES/ob-$base" \
    --host_jvm_args=-XX:ActiveProcessorCount=4 --host_jvm_args=-Xmx3500m \
    "${cmd[@]}" "${flags[@]}" "$@" "${targets[@]}"
