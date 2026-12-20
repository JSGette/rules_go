// Copyright 2017 The Bazel Authors. All rights reserved.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//    http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// link combines the results of a compile step using "go tool link". It is invoked by the
// Go rules as an action.
package main

import (
	"bufio"
	"bytes"
	"flag"
	"fmt"
	"go/build"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
)

func link(args []string) error {
	// Parse arguments.
	args, _, err := expandParamsFiles(args)
	if err != nil {
		return err
	}
	builderArgs, toolArgs := splitArgs(args)
	stamps := multiFlag{}
	xdefs := multiFlag{}
	packageMetadataFiles := multiFlag{}
	importsFiles := multiFlag{}
	buildInfoInputs := multiFlag{}
	linkInputs := multiFlag{}
	nativeObjects := multiFlag{}
	dwarfFiles := multiFlag{}
	relocFiles := multiFlag{}
	archives := archiveMultiFlag{}
	flags := flag.NewFlagSet("link", flag.ExitOnError)
	goenv := envFlags(flags)
	dwarfFused := flags.Bool("dwarf_fused", false, "Compress DWARF sections inside GoLink.")
	flags.Var(&relocFiles, "reloc_plan", "Deferred rel32 plan in shard order.")
	flags.Var(&dwarfFiles, "dwarf_section", "Uncompressed debug section output, in dwarfNames order.")
	debugSites := flags.String("debug_sites", "", "DWARF site file")
	linkProbes := flags.String("link_probes", "", "deferred GCC checks")
	var sectionFiles multiFlag
	flags.Var(&sectionFiles, "section_plan", "DWARF references, PC plan and PC placements in order.")
	templateSlots := flags.Bool("template_slots", false, "Reserve space within the test archive.")
	templateDwarf := flags.Bool("template_dwarf", false, "Defer DWARF integer constant values.")
	template := flags.String("template_archive", "", "Archive with deferred instruction bytes.")
	layout := flags.String("template_layout", "", "Placement map for live instruction bytes.")
	reachSource := flags.String("reach_source", "", "Write a dead text mask for this shape archive instead of linking.")
	main := flags.String("main", "", "Path to the main archive.")
	// The main package path populates runtime/debug.BuildInfo.Path. For example,
	// "golang.org/x/tools/cmd/stringer" identifies the executable package.
	mainPackagePath := flags.String("main_package_path", "", "Import path of the main package.")
	// The main module metadata flag instead names a package metadata JSON file,
	// for example "bazel-out/.../package-metadata.json". A PURL such as
	// "pkg:golang/golang.org/x/tools@v0.34.0" in that file populates
	// BuildInfo.Main as golang.org/x/tools@v0.34.0. The package and module paths
	// differ when the executable package is below the module root.
	mainModuleMetadata := flags.String("main_module_metadata", "", "Path to the main module's package_metadata JSON file.")
	mainImportsPath := flags.String("main_imports", "", "Path to the main archive's own imports manifest.")
	graphLinker := flags.String("graph_linker", "", "SDK linker with package graph support.")
	graphManifest := flags.String("graph_manifest", "", "Declared package graph inputs.")
	planOut := flags.String("plan_out", "", "Write a relocatable importcfg without invoking cmd/link.")
	planIn := flags.String("plan_in", "", "Read a prepared importcfg.")
	skipped := flags.String("skipped_archives", "", "Archives omitted from the planned importcfg.")
	unusedInputsPath := flags.String("unused_inputs_list", "", "Output list of inputs not read by this link action.")
	race := flags.Bool("race", false, "Whether race instrumentation is enabled.")
	msan := flags.Bool("msan", false, "Whether memory sanitizer instrumentation is enabled.")
	cover := flags.Bool("cover", false, "Whether coverage instrumentation is enabled.")
	packagePath := flags.String("p", "", "Package path of the main archive.")
	outFile := flags.String("o", "", "Path to output file.")
	prelink := flags.String("prelink", "", "Output tree for the experimental external-link handoff.")
	flags.Var(&nativeObjects, "native_objects", "Package import map and native object sidecar, separated by '=' (repeated).")
	flags.Var(&archives, "arc", "Label, package path, and file name of a dependency, separated by '='")
	flags.Var(&packageMetadataFiles, "package_metadata", "Package path and path of a package_metadata JSON file, separated by '=' (repeated).")
	flags.Var(&importsFiles, "imports", "Package path and path of an imports manifest, separated by '=' (repeated).")
	flags.Var(&buildInfoInputs, "buildinfo_input", "A candidate build-info input for unused input discovery (repeated).")
	flags.Var(&linkInputs, "link_input", "A non-build-info link input that must not be pruned (repeated).")
	packageList := flags.String("package_list", "", "The file containing the list of standard library packages")
	buildmode := flags.String("buildmode", "", "Build mode used.")
	flags.Var(&xdefs, "X", "A string variable to replace in the linked binary (repeated).")
	flags.Var(&stamps, "stamp", "The name of a file with stamping values.")
	if err := flags.Parse(builderArgs); err != nil {
		return err
	}
	if err := goenv.checkFlagsAndSetGoroot(); err != nil {
		return err
	}
	deferred := len(relocFiles) > 0
	fast := len(sectionFiles) == len(projectedTargets)+2
	if fast != (*debugSites != "") || fast != (*linkProbes != "") {
		return fmt.Errorf("inconsistent projected DWARF flags")
	}
	if len(sectionFiles) != 0 && ((!fast && len(sectionFiles) != 3 && len(sectionFiles) != len(debugTargets)+2) || !deferred || !*templateSlots) {
		return fmt.Errorf("section plans require local relocations")
	}
	shards := relocShards
	if *templateSlots {
		if !*templateDwarf {
			return fmt.Errorf("local slots require a DWARF template")
		}
		shards = localRelocShards
	}
	if deferred && (len(relocFiles) != shards || *prelink == "" || *planIn == "" || *graphLinker == "" || len(nativeObjects) != 0) {
		return fmt.Errorf("deferred relocations require a planned external link")
	}
	if *templateDwarf || *template != "" || *layout != "" {
		if *template == "" || *layout == "" || *graphLinker == "" || *planIn == "" || *prelink == "" || len(nativeObjects) != 0 || (deferred && !*templateSlots) {
			return fmt.Errorf("instruction template requires a planned external link")
		}
	}
	if *graphLinker != "" {
		for _, arg := range toolArgs {
			switch strings.SplitN(strings.TrimLeft(arg, "-"), "=", 2)[0] {
			case "rulesgo-link-probes", "rulesgo-debug-sites", "rulesgo-debug-refs", "rulesgo-pc-plan", "rulesgo-pc-sites", "rulesgo-local-slots", "rulesgo-relocs", "rulesgo-template", "rulesgo-layout", "rulesgo-template-dwarf":
				return fmt.Errorf("reserved relocation flag %q", arg)
			}
		}
	}
	if *prelink != "" {
		if err := checkPrelinkSDK(goenv); err != nil {
			return err
		}
		if (*buildmode != "" && *buildmode != "exe") || *race || *msan || *cover {
			return fmt.Errorf("split linking requires an ordinary executable without instrumentation")
		}
		if err := validatePrelinkToolArgs(toolArgs); err != nil {
			return err
		}
		*prelink = abs(*prelink)
		if err := os.MkdirAll(*prelink, 0777); err != nil {
			return err
		}
		// cmd/link removes this path before invoking the external linker. The
		// handoff never creates a binary or claims to have linked one.
		*outFile = filepath.Join(*prelink, prelinkOutputName)
	}
	go123OrLater, err := onVersion(23)
	if err != nil {
		return err
	}

	// On Windows, take the absolute path of the output file and main file.
	// This is needed on Windows because the relative path is frequently too long.
	// os.Open on Windows converts absolute paths to some other path format with
	// longer length limits. Absolute paths do not work on macOS for .dylib
	// outputs because they get baked in as the "install path".
	if runtime.GOOS != "darwin" && runtime.GOOS != "ios" {
		*outFile = abs(*outFile)
	}
	*main = abs(*main)

	// If we were given any stamp value files, read and parse them
	stampMap := map[string]string{}
	for _, stampfile := range stamps {
		stampbuf, err := os.ReadFile(stampfile)
		if err != nil {
			return fmt.Errorf("Failed reading stamp file %s: %v", stampfile, err)
		}
		scanner := bufio.NewScanner(bytes.NewReader(stampbuf))
		for scanner.Scan() {
			line := strings.SplitN(scanner.Text(), " ", 2)
			switch len(line) {
			case 0:
				// Nothing to do here
			case 1:
				// Map to the empty string
				stampMap[line[0]] = ""
			case 2:
				// Key and value
				stampMap[line[0]] = line[1]
			}
		}
	}

	// Build an importcfg file.
	modinfo := ""
	var usedBuildInfoInputs []string
	var selectedNativeObjects []string
	if *prelink != "" && !deferred && *template == "" {
		var usedImports []string
		selectedNativeObjects, usedImports, err = reachableNativeObjects(*packagePath, *mainImportsPath, importsFiles, nativeObjects)
		if err != nil {
			return err
		}
		usedBuildInfoInputs = append(usedBuildInfoInputs, usedImports...)
	}
	reachable := make(map[string]bool)
	if *planIn == "" && shouldEmitBuildInfo(*buildmode) {
		modules, usedInputs, err := collectLinkModules(*mainImportsPath, packageMetadataFiles, importsFiles, reachable)
		if err != nil {
			return err
		}
		usedBuildInfoInputs = append(usedBuildInfoInputs, usedInputs...)
		mainModule := moduleInfo{}
		if *mainModuleMetadata != "" {
			mainModules, err := modulesFromPackageMetadataFiles([]string{*mainModuleMetadata})
			if err != nil {
				return err
			}
			if len(mainModules) > 0 {
				mainModule = mainModules[0]
			}
			usedBuildInfoInputs = append(usedBuildInfoInputs, *mainModuleMetadata)
		}
		modinfo = modInfoData(
			*mainPackagePath,
			mainModule,
			buildInfoSettings(*buildmode, build.Default.BuildTags, *race, *msan, *cover, go123OrLater),
			modules,
		)
	}
	importcfgName := *planIn
	if *planOut != "" {
		if *mainImportsPath == "" || *planIn != "" || *skipped == "" {
			return fmt.Errorf("invalid link plan arguments")
		}
		root, err := os.Getwd()
		if err != nil {
			return err
		}
		plan := &linkPlan{root: root, reachable: reachable, retained: linkInputs}
		cfg, err := linkImportcfg(archives, *packageList, goenv.installSuffix, modinfo, plan)
		if err != nil {
			return err
		}
		unused, err := unusedBuildInfoInputs(plan.skipped, plan.retained, nil)
		if err != nil {
			return err
		}
		if err := os.WriteFile(*planOut, cfg, 0666); err != nil {
			return err
		}
		return writeUnusedInputs(*skipped, unused)
	}
	if importcfgName == "" {
		cfg, err := linkImportcfg(archives, *packageList, goenv.installSuffix, modinfo, nil)
		if err != nil {
			return err
		}
		importcfgName, err = writeLinkImportcfg(filepath.Dir(*outFile), cfg)
		if err != nil {
			return err
		}
		if !goenv.shouldPreserveWorkDir {
			defer os.Remove(importcfgName)
		}
	}

	// generate any additional link options we need
	goargs := goenv.goTool("link")
	if *graphLinker != "" {
		if *planIn == "" {
			return fmt.Errorf("experimental linker requires a link plan")
		}
		goargs = []string{abs(*graphLinker)}
		if *template != "" {
			goargs = append(goargs, "-rulesgo-template="+*template, "-rulesgo-layout="+*layout)
			if *templateSlots {
				goargs = append(goargs, "-rulesgo-local-slots")
			}
			if *templateDwarf {
				goargs = append(goargs, "-rulesgo-template-dwarf")
			}
		}
		if fast {
			goargs = append(goargs, "-rulesgo-debug-sites="+*debugSites, "-rulesgo-link-probes="+*linkProbes)
		}
		if len(sectionFiles) > 0 {
			n := len(sectionFiles) - 2
			for _, path := range sectionFiles[:n] {
				goargs = append(goargs, "-rulesgo-debug-refs="+path)
			}
			goargs = append(goargs, "-rulesgo-pc-plan="+sectionFiles[n], "-rulesgo-pc-sites="+sectionFiles[n+1])
		}
		for _, path := range relocFiles {
			goargs = append(goargs, "-rulesgo-relocs="+path)
		}
		if *graphManifest != "" {
			goargs = append(goargs, "-rulesgo-graphs", *graphManifest)
		}
	}
	goargs = append(goargs, "-importcfg", importcfgName)

	parseXdef := func(xdef string) (pkg, name, value string, err error) {
		eq := strings.IndexByte(xdef, '=')
		if eq < 0 {
			return "", "", "", fmt.Errorf("-X flag does not contain '=': %s", xdef)
		}
		dot := strings.LastIndexByte(xdef[:eq], '.')
		if dot < 0 {
			return "", "", "", fmt.Errorf("-X flag does not contain '.': %s", xdef)
		}
		pkg, name, value = xdef[:dot], xdef[dot+1:eq], xdef[eq+1:]
		if pkg == *packagePath {
			pkg = "main"
		}
		return pkg, name, value, nil
	}
	for _, xdef := range xdefs {
		pkg, name, value, err := parseXdef(xdef)
		if err != nil {
			return err
		}
		var missingKey bool
		value = regexp.MustCompile(`\{.+?\}`).ReplaceAllStringFunc(value, func(key string) string {
			if value, ok := stampMap[key[1:len(key)-1]]; ok {
				return value
			}
			missingKey = true
			return key
		})
		if !missingKey {
			goargs = append(goargs, "-X", fmt.Sprintf("%s.%s=%s", pkg, name, value))
		}
	}

	// Appended before toolArgs, so a -buildid in gc_linkopts still takes precedence.
	contentBuildID := *buildmode != "c-archive" && hasContentBuildID(os.Getenv("GOOS"))
	if contentBuildID {
		goargs = append(goargs, "-buildid="+buildIDPlaceholder)
	} else {
		goargs = append(goargs, "-buildid=redacted")
	}

	if *buildmode != "" {
		goargs = append(goargs, "-buildmode", *buildmode)
	}
	if *reachSource != "" {
		if *graphLinker == "" || *prelink != "" || *planIn == "" {
			return fmt.Errorf("reachability requires a planned overlay link")
		}
		dir, err := os.MkdirTemp(filepath.Dir(*outFile), "reach-")
		if err != nil {
			return err
		}
		defer os.RemoveAll(dir)
		goargs = append(goargs, "-rulesgo-reach-source", *reachSource, "-rulesgo-reach-out", *outFile, "-o", filepath.Join(dir, "unused"))
	} else {
		goargs = append(goargs, "-o", *outFile)
	}

	// substitute `builder cc` for the linker with a symlink to builder called `builder-cc`.
	// unfortunately we can't just set an environment variable to `builder cc` because
	// in `go tool link` the `linkerFlagSupported` [1][2] call sites used to determine
	// if a linker supports various flags all appear to use the first arg after splitting
	// so the `cc` would be left off of `builder cc`
	//
	//    [1]: https://cs.opensource.google/go/go/+/ad7f736d8f51ea03166b698256385c869968ae3e:src/cmd/link/internal/ld/lib.go;l=1739
	//    [2]: https://cs.opensource.google/go/go/+/master:src/cmd/link/internal/ld/lib.go;drc=c6531fae589cf3f9475f3567a5beffb4336fe1d6;l=1429?q=linkerFlagSupported&ss=go%2Fgo
	linkerCleanup, err := absCCLinker(toolArgs)
	if err != nil {
		return err
	}
	defer linkerCleanup()
	// add in the unprocess pass through options
	goargs = append(goargs, toolArgs...)
	if *prelink != "" {
		goargs = append(goargs, "-linkmode=external", "-tmpdir", *prelink)
	}
	if *dwarfFused || len(dwarfFiles) != 0 {
		if !contentBuildID || *prelink != "" || (*dwarfFused && len(dwarfFiles) != 0) {
			return fmt.Errorf("incompatible DWARF options")
		}
		goargs = append(goargs, "-compressdwarf=false")
	}
	goargs = append(goargs, *main)

	if go123OrLater {
		// Explicitly set GOROOT to a dummy value when running linker.
		// This ensures that the GOROOT written into the binary
		// is constant and thus builds are reproducible.
		oldroot := os.Getenv("GOROOT")
		os.Setenv("GOROOT", "GOROOT")
		defer os.Setenv("GOROOT", oldroot)
	}
	if *prelink != "" {
		version := 1
		if fast {
			version = 8
		} else if len(sectionFiles) > 3 {
			version = 7
		} else if len(sectionFiles) > 0 {
			version = 6
		} else if deferred && *templateSlots {
			version = 5
		} else if deferred {
			version = 2
		} else if *templateDwarf {
			version = 4
		} else if *template != "" {
			version = 3
		}
		if err := runPrelink(goenv, goargs, *prelink, selectedNativeObjects, contentBuildID, version); err != nil {
			return err
		}
	} else {
		if err := goenv.runCommand(goargs); err != nil {
			return err
		}
		if *dwarfFused || len(dwarfFiles) != 0 {
			if err := prepareDwarf(*outFile, *dwarfFused, dwarfFiles); err != nil {
				return fmt.Errorf("preparing DWARF: %w", err)
			}
		}
		// A split link gets its content ID after all section bytes are final.
		if contentBuildID && len(dwarfFiles) == 0 && *reachSource == "" {
			if err := setContentBuildID(*outFile); err != nil {
				return fmt.Errorf("error setting build ID: %v", err)
			}
		}
	}

	if *buildmode == "c-archive" {
		if err := stripArMetadata(*outFile); err != nil {
			return fmt.Errorf("error stripping archive metadata: %v", err)
		}
	}

	if *planIn != "" {
		data, err := os.ReadFile(*skipped)
		if err != nil {
			return err
		}
		if *graphManifest != "" {
			// If an archive is not read, its index is not read either. Only
			// report sidecars actually declared on this action.
			manifest, err := os.ReadFile(*graphManifest)
			if err != nil {
				return err
			}
			data = unusedGraphs(data, manifest)
		}
		return os.WriteFile(*unusedInputsPath, data, 0666)
	}
	if *unusedInputsPath != "" {
		unused, err := unusedBuildInfoInputs(buildInfoInputs, usedBuildInfoInputs, linkInputs)
		if err != nil {
			return fmt.Errorf("finding unused build-info inputs: %v", err)
		}
		return writeUnusedInputs(*unusedInputsPath, unused)
	}
	return nil
}

func unusedGraphs(skipped, manifest []byte) []byte {
	graphs := make(map[string]bool)
	for _, path := range strings.Split(string(manifest), "\n") {
		graphs[path] = true
	}
	for _, path := range strings.Split(string(skipped), "\n") {
		if graph := path + ".symgraph"; path != "" && graphs[graph] {
			skipped = append(skipped, graph+"\n"...)
		}
	}
	return skipped
}

func writeUnusedInputs(path string, unused []string) error {
	contents := ""
	if len(unused) > 0 {
		contents = strings.Join(unused, "\n") + "\n"
	}
	return os.WriteFile(path, []byte(contents), 0666)
}

func onVersion(version int) (bool, error) {
	v := runtime.Version()
	m := versionExp.FindStringSubmatch(v)
	if len(m) != 2 {
		return false, fmt.Errorf("failed to match against Go version %q", v)
	}
	mvStr := m[1]
	mv, err := strconv.Atoi(mvStr)
	if err != nil {
		return false, fmt.Errorf("convert minor version %q to int: %w", mvStr, err)
	}

	return mv >= version, nil
}
