//go:build ignore

// Build the experimental linker with an overlay. Never edit the SDK on disk.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}

func main() {
	root, graph, dir := os.Args[1], os.Args[2], os.Args[3]
	internal := filepath.Join(root, "src/cmd/link/internal")
	paths := map[string]string{filepath.Join(internal, "loader/rulesgo_graph.go"): graph}
	patch := func(rel string, changes ...string) {
		path := filepath.Join(internal, rel)
		data, err := os.ReadFile(path)
		check(err)
		src := string(data)
		for i := 0; i < len(changes); i += 2 {
			if strings.Count(src, changes[i]) != 1 {
				panic(fmt.Sprintf("incompatible SDK %s at %q", path, changes[i]))
			}
			src = strings.Replace(src, changes[i], changes[i+1], 1)
		}
		out := filepath.Join(dir, filepath.Base(path))
		check(os.WriteFile(out, []byte(src), 0600))
		paths[path] = out
	}
	patch("loader/loader.go",
		"type oReader struct {", "type oReader struct {\n graph *objectGraph",
		"roObject, readonly, err := f.Slice", "graphOffset := f.Offset()\n roObject, readonly, err := f.Slice",
		"l.addObj(lib.Pkg, or)", "or.graph = loadGraph(f.File().Name(),graphOffset,roObject,or.NAlldef())\n l.addObj(lib.Pkg, or)",
		"// load flags of package refs", `// load flags of package refs
  if r.graph != nil {
   for _, ref := range r.graph.iface { l.SetAttrUsedInIface(l.resolve(r,ref),true) }
   return
  }`)
	patch("ld/deadcode.go",
		"d.wq.push(symIdx)", `if !buildcfg.Experiment.FieldTrack && !*flagDumpDep && d.ldr.MarkClosed(symIdx) { return }
        d.wq.push(symIdx)`,
		"func deadcode(ctxt *Link) {", "func deadcode(ctxt *Link) {\n defer loader.WriteGraphStats()",
		"isgotype := d.ldr.IsGoType(symIdx)", "if d.ldr.MarkGraph(symIdx, d.mark) { continue }\n isgotype := d.ldr.IsGoType(symIdx)")
	check(json.NewEncoder(os.Stdout).Encode(map[string]any{"Replace": paths}))
}
