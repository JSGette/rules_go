#!/usr/bin/env bash
# Standalone check with SDK 1.26.10, Linux amd64. No Agent checkout or network.
set -euo pipefail
export CGO_ENABLED=0 GO111MODULE=off GOENV=off GOTOOLCHAIN=local GOTELEMETRY=off
go=${1:-go}
root=$("$go" env GOROOT)
export GOROOT="$root"
go="$root/bin/go"
test "$("$go" env GOVERSION)" = go1.26.10
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$(dirname "$0")/../../go/private/symbolgraph" && pwd)
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
cd "$d"
"$go" run "$src/overlay.go" "$root" "$src/graph.go.in" "$d" > overlay.json
"$go" build -trimpath -overlay="$d/overlay.json" -o graphlink cmd/link
cat > main.go <<'GO'
package main
import ("fmt"; "reflect")
type iface interface{ Value() int }
type T int
func(t T)Value()int{return int(t)+1}
func(t T)Name()string{return "graph"}
//go:noinline
func get(x iface)int{return x.Value()}
type node struct{ next *node; value int }
var end=node{nil, 2}
var mid=node{&end, 3}
var start=node{&mid, 4}
var values=map[int]int{2:41}
func main(){t:=T(values[start.next.next.value]);fmt.Println(get(t),reflect.ValueOf(t).MethodByName("Name").Call(nil)[0].String())}
GO
"$go" list -deps -export -f '{{if .Export}}packagefile {{.ImportPath}}={{.Export}}{{end}}' main.go > cfg
compile(){
 "$go" tool compile -p main -importcfg cfg -pack -o main.a main.go
}
compile
./graphlink -rulesgo-index main.a main.a.symgraph
./graphlink -rulesgo-index main.a repeat
cmp main.a.symgraph repeat
echo main.a.symgraph > manifest
link(){
 ./graphlink -rulesgo-graphs manifest -rulesgo-graph-stats stats.json -o cached -importcfg cfg main.a
}
"$go" tool link -o stock -importcfg cfg main.a
link
cmp stock cached
test "$(./cached)" = '42 graph'
grep -E '"FastEdges":[1-9]' stats.json
./graphlink -rulesgo-index-reach main.a main.a.symgraph
./graphlink -rulesgo-index-reach main.a repeat
cmp main.a.symgraph repeat
link
cmp stock cached
grep -E '"ClosedGroups":[1-9]' stats.json
grep -E '"ResolvedSlots":[1-9]' stats.json
"$go" tool link -dumpdep -o stock -importcfg cfg main.a >stock.deps
./graphlink -dumpdep -rulesgo-graphs manifest -o cached -importcfg cfg main.a >cached.deps
cmp stock.deps cached.deps
cmp stock cached
# Exercise actual replay with both layouts. Seeds are trusted code inputs.
textlink(){
 ./graphlink -o replay -importcfg cfg "$@" main.a
}
# Treat the fixture archive as the indexed tree. Imported objects arrive
# through the ordinary path and can still select a shared definition.
./graphlink -rulesgo-index-load . first.idx
./graphlink -rulesgo-index-load . second.idx
cmp first.idx second.idx
textlink -rulesgo-load-stats control.json
cmp stock replay
textlink -rulesgo-load-root . -rulesgo-load-index first.idx -rulesgo-load-stats indexed.json
cmp stock replay
test "$(./replay)" = '42 graph'
python3 - <<'PYTHON'
import json
a = json.load(open("control.json"))
b = json.load(open("indexed.json"))
assert b["archives"] == 1 and b["direct"] > 0
assert all(a[k] == b[k] for k in ("definitions", "hashed", "unique_hashed"))
PYTHON
./graphlink -rulesgo-index-replay . first.replay
./graphlink -rulesgo-index-replay . second.replay
cmp first.replay second.replay
textlink -rulesgo-load-root . -rulesgo-load-index first.replay -rulesgo-load-stats replay.json
cmp stock replay
test "$(./replay)" = '42 graph'
python3 - <<'PYTHON'
import json
a = json.load(open("indexed.json"))
b = json.load(open("replay.json"))
assert all(a[k] == b[k] for k in a)
assert b["events_applied"] + b["events_reused"] == b["direct"]
PYTHON
# The manifest can include duplicate paths and non-archive tree members.
printf '%s\n' main.a cfg main.a > deps.list
for kind in classes replay; do
 ./graphlink -rulesgo-index-deps "$kind" deps.list deps.idx
 textlink -rulesgo-load-root . -rulesgo-load-index deps.idx -rulesgo-load-stats partial.json
 cmp stock replay
 cmp "${kind/classes/indexed}.json" partial.json
done
echo ./main.a > invalid.list
if ./graphlink -rulesgo-index-deps classes invalid.list deps.idx 2>err; then exit 1; fi
grep -q 'invalid dependency archive' err
# A valid checksum on a snapshot from an incompatible object must not
# bypass the metadata check, even when the ordinal count is unchanged.
python3 - <<'PYTHON'
import hashlib, struct
b = bytearray(open("second.replay", "rb").read())
read = lambda i: struct.unpack_from("<I", b, i)[0]
i = 15 + read(7) * 17 + read(11) * 4
i += 4 + read(i) * 13
b[i + 16 + read(i)] ^= 1
b[-32:] = hashlib.sha256(b[:-32]).digest()
open("second.replay", "wb").write(b)
PYTHON
if textlink -rulesgo-load-root . -rulesgo-load-index second.replay 2> error; then echo 'stale replay accepted' >&2; exit 1; fi
grep -q 'stale load replay' error
printf x >>second.idx
if textlink -rulesgo-load-root . -rulesgo-load-index second.idx 2> error; then echo 'corrupt index accepted' >&2; exit 1; fi
grep -q 'invalid rules_go load index' error
textlink -rulesgo-save dense.rgpc
cmp stock replay
textlink -rulesgo-slots -rulesgo-save first.rgpc
cp replay padded
textlink -rulesgo-slots -rulesgo-save second.rgpc -rulesgo-seed first.rgpc -rulesgo-slot-stats text.json
cmp first.rgpc second.rgpc
cmp padded replay
test "$(./replay)" = '42 graph'
python3 - <<'PYTHON'
import json
s = json.load(open('text.json'))
assert s['Hits'] == s['Eligible'] > 0
assert s['Relocs'] >= s['ReusedRelocs'] == s['EligibleRelocs'] > 0
assert s['ForwardedHits'] == 0
PYTHON
cp first.rgpc corrupt.rgpc
printf x >>corrupt.rgpc
if textlink -rulesgo-seed corrupt.rgpc 2> error; then echo 'corrupt seed accepted' >&2; exit 1; fi
grep -q 'seed checksum mismatch' error
sed -i 's/2:41/2:42/' main.go
compile
if link 2> error; then echo 'stale graph accepted' >&2; exit 1; fi
grep -q 'object/graph mismatch' error
./graphlink -rulesgo-index-reach main.a main.a.symgraph
link
test "$(./cached)" = '43 graph'
"$go" tool link -o stock -importcfg cfg main.a
cmp stock cached
textlink -rulesgo-seed dense.rgpc
cmp stock replay
# Grow a function and insert a new callee. Check the original seed is
# still safe to consume and no layout change invalidates the whole cache.
sed -i 's/func main(){/\/\/go:noinline\nfunc show(){fmt.Println("new")}\nfunc main(){show();/' main.go
compile
textlink -rulesgo-slots -rulesgo-save reference.rgpc
cp replay reference
textlink -rulesgo-slots -rulesgo-seed first.rgpc -rulesgo-save updated.rgpc -rulesgo-slot-stats text.json
cmp reference replay
cmp reference.rgpc updated.rgpc
grep -Eq '"Hits":[1-9]' text.json
test "$(./replay)" = $'new\n43 graph'
"$go" tool link -o stock -importcfg cfg main.a
textlink -rulesgo-seed first.rgpc
cmp stock replay
python3 - "$root" "$here" <<'PYTHON'
import json, pathlib, sys
data = json.loads(pathlib.Path("overlay.json").read_text())
key = pathlib.Path(sys.argv[1]) / "src/cmd/link/internal/loader/rulesgo_reach_test.go"
data["Replace"][str(key)] = str(pathlib.Path(sys.argv[2]) / "reach_test.go.in")
pathlib.Path("tests.json").write_text(json.dumps(data))
PYTHON
GRAPH_TEST_ARCHIVE="$d/main.a" "$go" test -vet=off -count=1 -overlay="$d/tests.json" -run '^TestRulesGo(Reachability|LoadIndex|LoadReplay)$' cmd/link/internal/loader
bash "$here/prune_smoke.sh" "$go"
printf 'PASS\n'
