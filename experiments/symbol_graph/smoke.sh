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
sed -i 's/2:41/2:42/' main.go
compile
if link 2> error; then echo 'stale graph accepted' >&2; exit 1; fi
grep -q 'object/graph mismatch' error
./graphlink -rulesgo-index-reach main.a main.a.symgraph
link
test "$(./cached)" = '43 graph'
"$go" tool link -o stock -importcfg cfg main.a
cmp stock cached
python3 - "$root" "$here" <<'PYTHON'
import json, pathlib, sys
data = json.loads(pathlib.Path("overlay.json").read_text())
key = pathlib.Path(sys.argv[1]) / "src/cmd/link/internal/loader/rulesgo_reach_test.go"
data["Replace"][str(key)] = str(pathlib.Path(sys.argv[2]) / "reach_test.go.in")
pathlib.Path("tests.json").write_text(json.dumps(data))
PYTHON
GRAPH_TEST_ARCHIVE="$d/main.a" "$go" test -vet=off -count=1 -overlay="$d/tests.json" -run '^TestRulesGoReachability$' cmd/link/internal/loader
printf 'PASS\n'
