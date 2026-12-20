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
# A fixed-size edit in live text changes only the payload. A dead edit
# leaves even the payload alone. A stale layout must never be accepted.
template_sample(){
 ./graphlink -rulesgo-make-template lib.a tpl.a sample.cfg tpl.cfg
 ./graphlink -o scratch -importcfg tpl.cfg -rulesgo-template tpl.a -rulesgo-layout layout.json driver.a
 ./graphlink -rulesgo-fill lib.a layout.json fill
}
template_sample
cp tpl.a first.tpl
cp layout.json first.layout
cp fill first.fill

sed -i 's/201/202/' lib.go
compile_sample
cmp shape.a original
check_sample 101
cmp projected.a baseline
template_sample
cmp first.tpl tpl.a
cmp first.layout layout.json
cmp first.fill fill
sed -i 's/101/102/' lib.go
compile_sample
cmp shape.a original
check_sample 102
template_sample
cmp first.tpl tpl.a
cmp first.layout layout.json
! cmp -s first.fill fill || exit 1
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
if ./graphlink -rulesgo-fill lib.a first.layout fill 2>error; then exit 1;fi
grep -q 'stale text layout' error
printf 'instruction template PASS\n'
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

# A cached decision must be resolved at today's byte offsets. Increase
# the first function's machine size while the later function stays dead.
cat >lib.go <<'GO'
package sample
//go:noinline
func First() int {return 101}
//go:noinline
func Spare() int {return 201}
GO
cat >driver.go <<'GO'
package main
import "sample"
func main(){println(sample.First())}
GO
cat >compact.json <<'JSON'
[{"Source":"lib.a","Shape":"sample.compact.a","Mask":"ordinal.json","Projected":"sample.project.a"}]
JSON
: > empty.skip
cp cfg sample.cfg
echo 'packagefile sample=lib.a' >>sample.cfg
./graphlink -rulesgo-map compact.json sample.cfg empty.skip shape.cfg final.cfg s.skip p.skip reach.json
compact_build(){
 "$go" tool compile -p sample -pack -o lib.a lib.go
 "$go" tool compile -p main -importcfg sample.cfg -pack -o driver.a driver.go
 ./graphlink -rulesgo-compact lib.a sample.compact.a
}
compact_reach(){
 ./graphlink -o scratch -importcfg shape.cfg -rulesgo-reach-source compact:reach.json -rulesgo-reach-out count driver.a
}
compact_check(){
 ./graphlink -rulesgo-project lib.a ordinal.json sample.project.a
 "$go" tool link -o reference -importcfg sample.cfg driver.a
 "$go" tool link -o actual -importcfg final.cfg driver.a
 cmp reference actual
 test "$(./actual 2>&1)" = "$1"
}
compact_build
compact_reach
compact_check 101
grep -Fq '"DeadIDs":[1]' ordinal.json
cp ordinal.json cached
cp lib.a initial.a
cp sample.compact.a before
sed -i 's/101/4294967297/' lib.go
compact_build
test "$(wc -c <lib.a)" != "$(wc -c <initial.a)"
cmp before sample.compact.a
compact_check 4294967297
compact_reach
cmp cached ordinal.json
sed 's/"DeadIDs":\[1\]/"DeadIDs":[1,1]/' ordinal.json >dup.json
if ./graphlink -rulesgo-project lib.a dup.json wrong 2>error; then exit 1;fi
grep -q 'invalid dead function ID' error
sed -i 's/return 4294967297/return Spare()+1/' lib.go
compact_build
if ./graphlink -rulesgo-project lib.a cached wrong 2>error; then exit 1;fi
grep -q 'stale reachability mask' error
compact_reach
compact_check 202
echo 'compact prune PASS'

# A stale importer is tolerable only for looking up reachability. Leave
# driver.a untouched and change the export data of its dependency.
echo 'func Added() int {return 1}' >>lib.go
"$go" tool compile -p sample -pack -o lib.a lib.go
./graphlink -rulesgo-compact lib.a sample.compact.a
compact_reach
./graphlink -rulesgo-project lib.a ordinal.json sample.project.a
if "$go" tool link -o invalid -importcfg final.cfg driver.a >error 2>&1; then exit 1;fi
grep -q 'fingerprint mismatch' error
echo 'final fingerprint validation PASS'

# Reuse one text template and layout across an edit confined to DWARF.
cat > const.go <<'GO'
package sample
const probe = 5000
const Negative = -800
//go:noinline
func First() int {return 101}
GO
cat > driver.go <<'GO'
package main
import "sample"
func main() {println(sample.First())}
GO
cp cfg const.cfg
echo 'packagefile sample=const.a' >>const.cfg
const_split(){
 "$go" tool compile -p sample -pack -o const.a const.go
 ./graphlink -rulesgo-split-dwarf const.a normalized.a values
}
const_split
"$go" tool compile -p main -importcfg const.cfg -pack -o driver.a driver.go
./graphlink -rulesgo-make-template normalized.a hole.a const.cfg hole.cfg const.a
./graphlink -compressdwarf=false -o scratch -importcfg hole.cfg -rulesgo-template hole.a -rulesgo-layout const.layout -rulesgo-template-dwarf driver.a
./graphlink -rulesgo-fill-dwarf values const.layout first.patch
grep -q 'sample.probe' first.patch
grep -q 'sample.Negative' first.patch
cp normalized.a orig.norm
sed -i 's/5000/5001/' const.go
const_split
cmp orig.norm normalized.a
./graphlink -rulesgo-fill-dwarf values const.layout second.patch
! cmp -s first.patch second.patch || exit 1
sed -i 's/5001/8192/' const.go
const_split
! cmp -s orig.norm normalized.a || exit 1
if ./graphlink -rulesgo-fill-dwarf values const.layout unused 2>error; then exit 1;fi
grep -q 'stale DWARF layout' error
printf 'DWARF constant template PASS\n'
# The same-width change to an exported constant must still change export data.
sed -i 's/-800/-801/' const.go
cp normalized.a exported.norm
const_split
! cmp -s exported.norm normalized.a || exit 1
printf 'exported constant invalidation PASS\n'
