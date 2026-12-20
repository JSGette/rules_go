# Reusing the host link in Bazel

`--features=go_link_elf` opts into the [Go template with deferred
DWARF constants](TEMPLATE_CONSTANTS.md) and moves both patches past
the external link. See the [Datadog Agent results](TEMPLATE_ELF_RESULTS.md).

## Action boundaries

* GoHostLink consumes the unfilled SDK prelink and the C toolchain.
  It emits a private ELF template plus section-relative offsets and
  lengths for the contributions of go.o to .text and .debug_info.
  A temporary GNU link map provides these placements. The action
  checks section sizes and reproduces the original GNU build ID before
  exporting the template. The map and its paths stay in the action.
* GoElfDebug reads the template, offsets and GoDwarfFill patch. It
  inflates .debug_info and checks the constant records within the Go
  contribution before patching them. It uses the toolchain's objcopy to
  compress the updated section in the same format as the linker. The
  compressed bytes can change length even for a fixed-width value.
  An instruction-only edit can skip this entire action.
* GoElfFinalize applies GoLinkFill's checked instruction patch inside
  the Go text range. It inserts the compressed section, realigns the
  trailing sections, rewrites the section offsets and updates the
  GNU build ID before the existing FIPS and Go content ID steps.
  Only this action produces the requested test executable.

All dependencies are declared Bazel inputs. There is no mutable seed
binary or in-process cache. A local hit avoids running the host linker.
A remote hit may need to download the whole template. An edit that
changes section layout or relocation inputs can still invalidate both
links. Finalization still reads and writes a full executable.

## Scope

Tested on Go 1.26.10, Linux amd64, a single internal test archive,
unstripped external cgo executables, GNU BFD 2.40 with a SHA-1 build
ID, and zlib-compressed .debug_info. Use the same binutils for linking
and compression. The implementation assumes the host linker preserves
the patched instruction locations and DWARF records within go.o.
The existing Go template restrictions still apply. Unsupported map
formats, inconsistent placements, unsupported section layouts and
incompatible build IDs can fail the action. Leave the feature off for
other toolchains. See GNU binutils 2.40
[elf_checksum_contents](https://github.com/RTEMS/sourceware-mirror-binutils-gdb/blob/binutils-2_40-branch/bfd/elfcode.h)
and [write_build_id](https://github.com/RTEMS/sourceware-mirror-binutils-gdb/blob/binutils-2_40-branch/ld/ldelf.c)
for the checksum format.

## Reproduction

Follow the [Agent setup](LOCAL.md#reproduction) with the compatibility
patch, Bazelisk and disposable checkouts. Use absolute paths for AGENT,
FORK, RESULTS and BASES. Point CONST_FORK at 1b1d586b with the same
compatibility patch for the previous prototype. Set RUNNER to the absolute
path of template_elf_runner.sh. Use an empty results directory and
three dedicated output bases on one filesystem. The scripts temporarily
edit tracked files, restore them in a finally block and move a generated
ELF template aside for the HTTP check. Use Bash, Python 3.11+, readelf and
DD_BAZEL_REMOTE_CACHE=off. Run from experiments/symbol_graph.

```bash
set -e
mkdir -p "$RESULTS" "$BASES"
export LC_NUMERIC=C
TIMEFORMAT="%R"
for mode in stock const elf; do
    out="$RESULTS/$mode"
    mkdir "$out"
    "$RUNNER" "$mode" --nobuild >"$out/pre.log" 2>&1
    "$RUNNER" "$mode" clean >"$out/clean.log" 2>&1
    { time "$RUNNER" "$mode" --build_event_json_file="$out/cold.bep" >"$out/cold.log" 2>&1; } 2>"$out/cold.wall"
done
python3 template_elf.py --cold
python3 template_elf.py
python3 template_elf.py --analyze
"$RUNNER" test
mkdir "$RESULTS/probe"
RESULTS="$RESULTS/probe" python3 template_http.py --elf
```

The HTTP fixture uses a temporary loopback cache. It retains the
measured action result and the outputs needed for recovery.
The probe compares execution digests and readelf output for the original
sampler, a same-width edit and a width change. Keep raw logs private.

For a build ID round trip against BFD, set ELF_TEMPLATE_FIXTURE to
an unmodified .host.elf output and pass it to the builder dwarf_test
via --test_env and a path readable by the test.
