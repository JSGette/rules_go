#!/usr/bin/env bash
# Run from smoke.sh in its disposable directory, using the same SDK overlay.
set -euo pipefail
go=$1
cat > lib.go <<'GO'
package sample
//go:noinline
func First() int {return 101}
//go:noinline
func Spare() int {return 201}
GO
cat > driver.go <<'GO'
package main
import "sample"
func main() {println(sample.First())}
GO
cp cfg sample.cfg
echo 'packagefile sample=lib.a' >>sample.cfg
compile_sample(){
 "$go" tool compile -p sample -pack -o lib.a lib.go
 "$go" tool compile -p main -importcfg sample.cfg -pack -o driver.a driver.go
 ./graphlink -rulesgo-shape lib.a shape.a sample.cfg shape.cfg projected.a final.cfg
}
reach_sample(){
 ./graphlink -o scratch -importcfg shape.cfg -rulesgo-reach-source shape.a -rulesgo-reach-out mask.json driver.a
}
check_sample(){
 ./graphlink -rulesgo-project lib.a mask.json projected.a
 "$go" tool link -o reference -importcfg sample.cfg driver.a
 "$go" tool link -o actual -importcfg final.cfg driver.a
 cmp reference actual
 test "$(./actual 2>&1)" = "$1"
}
compile_sample
reach_sample
check_sample 101
cp projected.a baseline
cp shape.a original
cp mask.json oldmask
sed -i 's/201/202/' lib.go
compile_sample
cmp shape.a original
check_sample 101
cmp projected.a baseline
sed -i 's/101/102/' lib.go
compile_sample
cmp shape.a original
check_sample 102
! cmp -s projected.a baseline || exit 1
# A new caller makes the previously dead function live.
sed -i 's/sample.First/sample.Spare/' driver.go
compile_sample
reach_sample
! cmp -s mask.json oldmask || exit 1
check_sample 202
sed -i 's/return 202/return First()+1/' lib.go
compile_sample
if ./graphlink -rulesgo-project lib.a mask.json projected.a 2>error; then exit 1;fi
grep -q 'stale reachability mask' error
reach_sample
check_sample 103
printf 'prune PASS\n'
