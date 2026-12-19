#!/usr/bin/env bash
# Standalone check with SDK 1.26.10, Linux amd64. No Agent checkout or network.
set -euo pipefail
export CGO_ENABLED=0 GO111MODULE=off GOENV=off GOTOOLCHAIN=local GOTELEMETRY=off
go=${1:-go}
root=$("$go" env GOROOT)
export GOROOT="$root"
go="$root/bin/go"
test "$("$go" env GOVERSION)" = go1.26.10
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
var values=map[int]int{2:41}
func main(){t:=T(values[2]);fmt.Println(get(t),reflect.ValueOf(t).MethodByName("Name").Call(nil)[0].String())}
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
sed -i 's/2:41/2:42/' main.go
compile
if link 2> error; then echo 'stale graph accepted' >&2; exit 1; fi
grep -q 'object/graph mismatch' error
./graphlink -rulesgo-index main.a main.a.symgraph
link
test "$(./cached)" = '43 graph'
"$go" tool link -o stock -importcfg cfg main.a
cmp stock cached
printf 'PASS\n'
