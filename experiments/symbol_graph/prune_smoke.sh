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

# Two packages at similar object offsets, with opposite liveness. The
# third mapping is excluded by the plan and has no shape on disk.
cat > other.go <<'GO'
package other
//go:noinline
func First() int {return 301}
//go:noinline
func Spare() int {return 401}
GO
cat > driver.go <<'GO'
package main
import ("sample"; "other")
func main() {println(sample.First(),other.Spare())}
GO
sed -i 's/First()+1/203/' lib.go
echo 'packagefile other=second.a' >>sample.cfg
echo absent.a > skipped
cat > files.json <<'JSON'
[
 {"Source":"lib.a","Shape":"first.shape","Mask":"first.mask","Projected":"first.project"},
 {"Source":"second.a","Shape":"second.shape","Mask":"second.mask","Projected":"second.project"},
 {"Source":"absent.a","Shape":"absent.shape","Mask":"absent.mask","Projected":"absent.project"}
]
JSON
./graphlink -rulesgo-map files.json sample.cfg skipped shape.cfg final.cfg s.skip p.skip reach.json
grep -qx absent.shape s.skip
grep -qx absent.project p.skip
check_pair(){
 "$go" tool compile -p sample -pack -o lib.a lib.go
 "$go" tool compile -p other -pack -o second.a other.go
 "$go" tool compile -p main -importcfg sample.cfg -pack -o driver.a driver.go
 ./graphlink -rulesgo-shape lib.a first.shape
 ./graphlink -rulesgo-shape second.a second.shape
 ./graphlink -o scratch -importcfg shape.cfg -rulesgo-reach-source manifest:reach.json -rulesgo-reach-out count driver.a
 grep -qx 2 count
 ./graphlink -rulesgo-project lib.a first.mask first.project
 ./graphlink -rulesgo-project second.a second.mask second.project
 ./graphlink -rulesgo-project absent.a absent.mask absent.project
 test ! -s absent.project
 "$go" tool link -o reference -importcfg sample.cfg driver.a
 "$go" tool link -o actual -importcfg final.cfg driver.a
 cmp reference actual
 test "$(./actual 2>&1)" = "$1"
}
check_pair "102 401"
cp first.project one
cp second.project two
sed -i 's/203/204/' lib.go
sed -i 's/301/302/' other.go
check_pair "102 401"
cmp one first.project
cmp two second.project
sed -i 's/sample.First(),other.Spare()/sample.Spare(),other.First()/' driver.go
check_pair "204 302"
if ./graphlink -rulesgo-project lib.a second.mask wrong 2>error; then exit 1;fi
grep -q 'stale reachability mask' error
echo lib.a > bad.skip
if ./graphlink -rulesgo-map files.json sample.cfg bad.skip s p a b m 2>error; then exit 1;fi
grep -q 'active archive marked unused' error
echo 'multi prune PASS'
