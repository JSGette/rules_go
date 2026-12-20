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
	paths[filepath.Join(internal, "loader/rulesgo_cpu_linux.go")] = filepath.Join(filepath.Dir(graph), "cpu_linux.go.in")
	paths[filepath.Join(internal, "loader/rulesgo_compact.go")] = filepath.Join(filepath.Dir(graph), "compact.go.in")
	paths[filepath.Join(internal, "loader/rulesgo_template.go")] = filepath.Join(filepath.Dir(graph), "template.go.in")
	paths[filepath.Join(internal, "loader/rulesgo_dwarfconst.go")] = filepath.Join(filepath.Dir(graph), "dwarfconst.go.in")
	paths[filepath.Join(internal, "loader/rulesgo_prune.go")] = filepath.Join(filepath.Dir(graph), "prune.go.in")
	paths[filepath.Join(internal, "loader/rulesgo_load.go")] = filepath.Join(filepath.Dir(graph), "load.go.in")
	paths[filepath.Join(internal, "ld/rulesgo_slots.go")] = filepath.Join(filepath.Dir(graph), "slots.go.in")
	paths[filepath.Join(internal, "ld/rulesgo_sections.go")] = filepath.Join(filepath.Dir(graph), "sections.go.in")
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
		if rel == "ld/main.go" {
			for _, name := range []string{"loadlib", "deadcode", "dwarfGenerateDebugInfo", "pclntab", "dwarfGenerateDebugSyms", "dodata", "Asmb", "Asmb2", "hostlink"} {
				mark := fmt.Sprintf("bench.Start(%q)", name)
				if strings.Count(src, mark) != 1 {
					panic("incompatible SDK phase " + name)
				}
				src = strings.Replace(src, mark, mark+"\n ctxt.loader.PrelinkPhase("+fmt.Sprintf("%q", name)+")", 1)
			}
		}
		out := filepath.Join(dir, filepath.Base(path))
		check(os.WriteFile(out, []byte(src), 0600))
		paths[path] = out
	}
	patch("loader/loader.go",
		"type oReader struct {", "type oReader struct {\n graph *objectGraph\n loadFile string\n loadOffset int64\n loadIDs []byte",
		"type loadState struct {", "type loadState struct {\n shared *loadDictionary",
		"var symSize, hashedSize, hashed64Size int", `finishLoad:=startLoad(l)
        var symSize, hashedSize, hashed64Size int`,
		"hashedSize += r.nhasheddef / 2", `if r.loadIDs!=nil { continue }
        hashedSize += r.nhasheddef / 2`,
		"st := loadState{", `st := loadState{
        shared:finishLoad.index,`,
		"var checkHash func() (symAndSize, bool)", `if st.shared!=nil {
           if id:=st.shared.class(r,li); id!=0 {
             return st.shared.install(l,r,li,osym.Siz(),id,i)
           }
         }
         var checkHash func() (symAndSize, bool)`,
		"st.preloadSyms(r, hashed64Def)\n\t\tst.preloadSyms(r, hashedDef)", `if st.shared != nil && st.shared.replay != nil && r.loadIDs != nil {
             st.shared.replay.apply(st.shared, l, r)
         } else {
             st.preloadSyms(r, hashed64Def)
             st.preloadSyms(r, hashedDef)
         }`,
		"l.nhashedsyms = len(st.hashed64Syms) + len(st.hashedSyms)", `l.nhashedsyms = len(st.hashed64Syms) + len(st.hashedSyms)
         if st.shared!=nil { l.nhashedsyms+=st.shared.unique }`,
		"l.outer = make([]Sym, l.NSym(), l.NSym()+1000)", `l.outer = make([]Sym, l.NSym(), l.NSym()+1000)
         finishLoad.write(l)`,
		"roObject, readonly, err := f.Slice", "graphOffset := f.Offset()\n roObject, readonly, err := f.Slice",
		"l.addObj(lib.Pkg, or)", "if *templateSource!=\"\" || *reachOutput!=\"\" || *loadIndexPath!=\"\" { or.loadFile=f.File().Name(); or.loadOffset=graphOffset }\n or.graph = loadGraph(f.File().Name(),graphOffset,roObject,or.NAlldef())\n l.addObj(lib.Pkg, or)",
		"// load flags of package refs", `// load flags of package refs
  if r.graph != nil {
   for _, ref := range r.graph.iface { l.SetAttrUsedInIface(l.resolve(r,ref),true) }
   return
  }`)
	// Only compact analysis objects omit import fingerprints. The
	// normal executable link uses unmodified SDK validation.
	patch("ld/lib.go",
		"trivialPath := filepath.Join(*flagTmpdir, \"trivial.c\")", `if *probeFile!="" {
            if supported,ok:=deferLinkProbe(flags,flag);ok{return supported}
        }
        trivialPath := filepath.Join(*flagTmpdir, "trivial.c")`,
		"if libfp != srcfp {", "if loader.CompactReach() && srcfp.IsZero() { return }\n if libfp != srcfp {")
	patch("ld/deadcode.go",
		"d.wq.push(symIdx)", `if !buildcfg.Experiment.FieldTrack && !*flagDumpDep && d.ldr.MarkClosed(symIdx) { return }
        d.wq.push(symIdx)`,
		"func deadcode(ctxt *Link) {", "func deadcode(ctxt *Link) {\n defer loader.WriteGraphStats()",
		"isgotype := d.ldr.IsGoType(symIdx)", "if d.ldr.MarkGraph(symIdx, d.mark) { continue }\n isgotype := d.ldr.IsGoType(symIdx)")
	patch("ld/pcln.go",
		"writePCToFunc(ctxt, sb, funcs, startLocations)", `if *pcRecipe!="" { deferPC(ctxt,s,funcs,startLocations) } else { writePCToFunc(ctxt, sb, funcs, startLocations) }`,
		"writeFindFuncTab := func(_ *Link, s loader.Sym) {", `writeFindFuncTab := func(_ *Link, s loader.Sym) {
 if *pcRecipe!="" { findSite=pcPlacement(ldr,s,size); return }`)
	patch("ld/elf.go",
		"func elfrelocsect(ctxt *Link, out *OutBuf, sect *sym.Section, syms []loader.Sym) {", `func elfrelocsect(ctxt *Link, out *OutBuf, sect *sym.Section, syms []loader.Sym) {
 var refs *debugPlans
 if len(sectionRefs)>0 && sect.Name==".debug_info" {
    refs=newDebugPlans()
    defer refs.save()
 }`,
		"rr, ok := extreloc(ctxt, ldr, s, r)", `if refs!=nil {
    if tag:=sectionTag(ldr,r);tag!=0 {refs.add(ldr,s,r,tag);continue}
 }
 rr, ok := extreloc(ctxt, ldr, s, r)`)
	patch("ld/data.go",
		"if !target.IsDarwin() {\n\t\t\t\t\tnExtReloc++", `if !target.IsDarwin() && !(len(sectionRefs)>0 && ldr.SymSect(s).Name==".debug_info" && sectionTag(ldr,r)!=0) {
 nExtReloc++`,
		"o = 0\n\t\t\tif rs != 0 {\n\t\t\t\to = ldr.SymValue(rs)", `if relocPlans != nil && siz == 4 && !weak && (rt == objabi.R_CALL || rt == objabi.R_PCREL) && rst == sym.STEXT && deferRel32(ldr,s,rs,off,r.Add()) {
             continue
            }
            o = 0
            if rs != 0 {
                o = ldr.SymValue(rs)`,
		"big := false\n\tfor _, s := range ctxt.Textp {", `big := false
 var prevText loader.Sym
 if *localSlots { localText=ctxt.loader.TemplateOwners(ctxt.Textp) }
 for _, s := range ctxt.Textp {
  if *slotLayout || *localSlots { va=reserveText(ctxt,s,prevText,va); prevText=s }`,
		"st.relocsym(s, P)\n\t\tif ldr.IsGeneratedSym(s)", `if textReuse!=nil && ldr.SymType(s)==sym.STEXT {
   textReuse.relocate(st,s,P)
  } else {st.relocsym(s,P)}
  if ldr.IsGeneratedSym(s)`)
	patch("ld/main.go",
		"deadcode(ctxt)", `deadcode(ctxt)
        exitIfErrors()
        if ctxt.loader.WriteTextMask() {
            ctxt.Out.Close()
            Exit(0)
        }`,

		"asmb(ctxt)\n\texitIfErrors()", "ctxt.loader.WriteTemplate(ctxt.Textp)\n initTextCache(ctxt)\n initRel32(ctxt)\n asmb(ctxt)\n exitIfErrors()\n finishRel32(ctxt)\n finishPC()\n finishTextCache(ctxt)")
	check(json.NewEncoder(os.Stdout).Encode(map[string]any{"Replace": paths}))
}
