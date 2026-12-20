# Copyright 2014 The Bazel Authors. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

load(
    "@bazel_skylib//lib:collections.bzl",
    "collections",
)
load(
    "//go/private:common.bzl",
    "GO_TOOLCHAIN_LABEL",
    "count_group_matches",
    "has_shared_lib_extension",
)
load(
    "//go/private:mode.bzl",
    "LINKMODE_C_ARCHIVE",
    "LINKMODE_C_SHARED",
    "LINKMODE_NORMAL",
    "LINKMODE_PLUGIN",
    "extld_from_cc_toolchain",
    "extldflags_from_cc_toolchain",
)
load(
    "//go/private:rpath.bzl",
    "rpath",
)
load("//go/private:sdk.bzl", "parse_version")

def _format_archive(d):
    return "{}={}={}".format(d.label, d.importmap, d.file.path)

def _format_prelink_archive(d):
    return "{}={}={}".format(d.label, d.importmap, getattr(d, "_go_file", d.file).path)

def _format_native_objects(d):
    objects = getattr(d, "_cgo_objects", None)
    return "{}={}".format(d.importmap, objects.path) if objects != None else None

def _format_package_metadata(d):
    if not d._package_metadata:
        return None
    return "{}={}".format(d.importmap, d._package_metadata.path)

def _format_imports(d, main_archive_file):
    if d.file == main_archive_file:
        return None
    return "{}={}".format(d.importmap, d._imports.path)

def emit_link(
        go,
        archive = None,
        test_archives = [],
        executable = None,
        gc_linkopts = [],
        version_file = None,
        info_file = None,
        exec_group = None,
        buildinfo_main_package_path = None,
        buildinfo_module_metadata = None):
    """See go/toolchains.rst#link for full documentation."""

    if archive == None:
        fail("archive is a required parameter")
    if executable == None:
        fail("executable is a required parameter")
    if buildinfo_main_package_path == None:
        buildinfo_main_package_path = archive.data.importpath
    if buildinfo_module_metadata == None:
        buildinfo_module_metadata = getattr(archive.data, "_package_metadata", None)

    # The captured external-link protocol and ELF finalization are pinned to
    # these SDKs/platform. Unsupported configurations retain ordinary GoLink.
    split_link = (
        "go_split_link" in go._ctx.features and
        "go_split_link" not in go._ctx.disabled_features and
        go.sdk.version in ["1.26.7", "1.26.10"] and
        go.sdk.goos == "linux" and go.sdk.goarch == "amd64" and
        go.mode.goos == "linux" and go.mode.goarch == "amd64" and
        go.mode.linkmode == LINKMODE_NORMAL and
        not go.mode.pure and not go.mode.race and not go.mode.msan and
        not go.coverage_enabled and not go.static_link
    )

    # Exclude -lstdc++ from link options. We don't want to link against it
    # unless we actually have some C++ code. _cgo_codegen will include it
    # in archives via CGO_LDFLAGS if it's needed.
    extldflags = [f for f in extldflags_from_cc_toolchain(go) if f not in ("-lstdc++", "-lc++", "-static")]

    if go.coverage_enabled:
        extldflags.append("--coverage")
    if go.mode.linkmode == LINKMODE_C_SHARED and go.mode.goos in ("darwin", "ios"):
        # The Go linker doesn't pass -install_name, so ld64 would use the
        # execroot-relative output path as the install name. Binaries linking
        # against the dylib record that path and fail to load it at runtime.
        # Match Bazel's C++ rules, which use @rpath/<basename> together with the
        # rpaths they add to dependents. This comes before user-provided
        # -extldflags so that those can still override it.
        # TODO: C++ toolchains already emit this flag via their
        # set_install_name feature when the runtime_solib_name variable is set,
        # but cc_common.create_link_variables doesn't allow setting it. Pass
        # variables_extension = {"runtime_solib_name": ...} instead of
        # hardcoding the flag once it does (requires Bazel 9 and
        # https://github.com/bazelbuild/rules_cc/pull/982).
        extldflags.append("-Wl,-install_name,@rpath/" + executable.basename)
    gc_linkopts = gc_linkopts + go.mode.gc_linkopts
    gc_linkopts, extldflags = _extract_extldflags(gc_linkopts, extldflags)
    builder_args = go.builder_args(go, "link")

    # Package import manifests are stable across most Go body edits. Plan
    # only ordinary Linux links. Split cgo has its own native object plan.
    graph_linker = getattr(go.toolchain, "_symbol_linker", None)
    reach = "go_link_reachability" in go._ctx.features and "go_link_reachability" not in go._ctx.disabled_features
    slots = "go_link_slots" in go._ctx.features and "go_link_slots" not in go._ctx.disabled_features
    fragments = (
        (slots or "go_link_fragments" in go._ctx.features) and
        "go_link_fragments" not in go._ctx.disabled_features and
        graph_linker != None and go.mode.goarch == "amd64"
    )
    graph_link = (
        (reach or "go_symbol_graph" in go._ctx.features) and
        "go_symbol_graph" not in go._ctx.disabled_features and
        graph_linker != None and go.mode.goarch == "amd64"
    )
    dwarf_blocks = "go_dwarf_blocks" in go._ctx.features and "go_dwarf_blocks" not in go._ctx.disabled_features
    dwarf_cache = (dwarf_blocks or "go_dwarf_cache" in go._ctx.features) and "go_dwarf_cache" not in go._ctx.disabled_features
    dwarf_fast = "go_dwarf_fast" in go._ctx.features and "go_dwarf_fast" not in go._ctx.disabled_features
    dwarf = (
        (dwarf_cache or dwarf_fast) and
        go.sdk.version == "1.26.10" and go.mode.goarch == "amd64" and
        not go.mode.pure and not go.mode.strip and not go.static_link and
        not any([opt.startswith("-compressdwarf") or opt.startswith("--compressdwarf") or opt in ["-w", "-s"] for opt in gc_linkopts])
    )
    phase = "go_link_elf_phase" in go._ctx.features and "go_link_elf_phase" not in go._ctx.disabled_features
    fast = phase or ("go_link_elf_fast" in go._ctx.features and "go_link_elf_fast" not in go._ctx.disabled_features)
    debug_shards = fast or ("go_link_elf_shards" in go._ctx.features and "go_link_elf_shards" not in go._ctx.disabled_features)
    section_tables = debug_shards or ("go_link_elf_sections" in go._ctx.features and "go_link_elf_sections" not in go._ctx.disabled_features)
    local_relocs = section_tables or ("go_link_elf_slots" in go._ctx.features and "go_link_elf_slots" not in go._ctx.disabled_features)
    local_slots = local_relocs or ("go_link_elf_pad" in go._ctx.features and "go_link_elf_pad" not in go._ctx.disabled_features)
    elf_template = local_slots or ("go_link_elf" in go._ctx.features and "go_link_elf" not in go._ctx.disabled_features)
    template_dwarf = (
        (elf_template or ("go_link_template_dwarf" in go._ctx.features and "go_link_template_dwarf" not in go._ctx.disabled_features)) and
        not go.mode.strip and not any([opt in ["-w", "-s"] for opt in gc_linkopts])
    )
    template = (template_dwarf or ("go_link_template" in go._ctx.features and "go_link_template" not in go._ctx.disabled_features)) and len(test_archives) == 1
    relocs = "go_link_relocs" in go._ctx.features and "go_link_relocs" not in go._ctx.disabled_features
    external_plan = (
        (template or relocs) and
        "go_link_plan" not in go._ctx.disabled_features and
        graph_linker != None and go.sdk.version == "1.26.10" and
        go.sdk.goos == "linux" and go.sdk.goarch == "amd64" and
        go.mode.goos == "linux" and go.mode.goarch == "amd64" and
        go.mode.linkmode == LINKMODE_NORMAL and
        not go.mode.pure and not go.mode.race and not go.mode.msan and
        not go.coverage_enabled and not go.static_link and not split_link
    )
    template = template and external_plan
    local_slots = local_slots and template and template_dwarf
    local_relocs = local_relocs and local_slots
    relocs = relocs and external_plan
    if template and relocs:
        fail("go_link_template and go_link_relocs cannot be combined")
    if external_plan and (dwarf or graph_link or getattr(go._ctx.file, "link_seed", None) or "go_link_save" in go._ctx.features):
        fail("external plans require ordinary archives without graph, DWARF or seed features")
    prelink = go.declare_directory(go, path = executable.basename + ".prelink") if split_link or external_plan else None
    replay = "go_link_replay" in go._ctx.features and "go_link_replay" not in go._ctx.disabled_features
    load_index = getattr(go.stdlib, "_replay_index" if replay else "_load_index", None)
    load_enabled = "go_link_load" in go._ctx.features and "go_link_load" not in go._ctx.disabled_features
    load_control = "go_link_load_control" in go._ctx.features and "go_link_load_control" not in go._ctx.disabled_features
    measure_load = (replay or load_enabled or load_control) and load_index != None and graph_linker != None and go.sdk.version == "1.26.10" and go.mode.goarch == "amd64"
    if template and (fragments or measure_load):
        fail("go_link_template requires ordinary text layout and object loading")
    compact = "go_link_prune_compact" in go._ctx.features and "go_link_prune_compact" not in go._ctx.disabled_features
    local_prune = compact or ("go_link_prune_local" in go._ctx.features and "go_link_prune_local" not in go._ctx.disabled_features)
    prune = (
        (local_prune or ("go_link_prune" in go._ctx.features and "go_link_prune" not in go._ctx.disabled_features)) and
        graph_linker != None and go.sdk.version == "1.26.10" and
        go.mode.goarch == "amd64" and go.sdk.goarch == "amd64" and
        not (split_link or external_plan or dwarf or graph_link or fragments or measure_load)
    )
    plan_link = (
        (prune or measure_load or external_plan or graph_link or fragments or dwarf or "go_link_plan" in go._ctx.features) and
        "go_link_plan" not in go._ctx.disabled_features and
        go.sdk.goos == "linux" and go.mode.goos == "linux" and
        go.mode.linkmode == LINKMODE_NORMAL and
        not split_link and not go.coverage_enabled and
        not go.mode.race and not go.mode.msan
    )
    sources = {}
    if prune and plan_link and local_prune:
        # Only the executable's own repository. Keep the main archive,
        # external dependencies and providers without shape support intact.
        for d in depset(test_archives, transitive = [archive.transitive]).to_list():
            if (d.file != archive.data.file and d.label.workspace_name == archive.data.label.workspace_name and
                getattr(d, "_link_shape", None)):
                sources[d.file] = d._link_shape
    elif prune and plan_link:
        # Keep the experiment bounded to one archive per consumer. A selected
        # import can be the package under test or an ordinary Go dependency.
        selected = go._ctx.var.get("rules_go_prune_import", "")
        if len(test_archives) == 1 and (not selected or test_archives[0].importmap == selected):
            sources[test_archives[0].file] = None
        elif selected:
            matches = {d.file: True for d in archive.transitive.to_list() if d.importmap == selected and d.file != archive.data.file}
            if len(matches) == 1:
                sources[matches.keys()[0]] = None
    prune = bool(sources)
    config_args = go.builder_args(go, "link") if plan_link else builder_args
    tool_args = go.tool_args(go)

    # use ar tool from cc toolchain if cc toolchain provides it
    if go.cgo_tools and go.cgo_tools.ar_path and go.cgo_tools.ar_path.endswith("ar"):
        tool_args.add("-extar", go.cgo_tools.ar_path)

    # Add in any mode specific behaviours
    if go.mode.race:
        builder_args.add("-race")
        tool_args.add("-race")
    if go.mode.msan:
        builder_args.add("-msan")
        tool_args.add("-msan")

    if go.mode.pure:
        tool_args.add("-linkmode", "internal")
    else:
        extld = extld_from_cc_toolchain(go)
        tool_args.add_all(extld)
        if extld and (split_link or external_plan or
                      go.static_link or
                      go.mode.race or
                      go.mode.linkmode != LINKMODE_NORMAL or
                      go.mode.goos == "windows" and go.mode.msan):
            # Force external linking for the following conditions:
            # * Mode is static but not pure: -static must be passed to the C
            #   linker if the binary contains cgo code. See #2168, #2216.
            # * Non-normal build mode: may not be strictly necessary, especially
            #   for modes like "pie".
            # * Race or msan build for Windows: Go linker has pairwise
            #   incompatibilities with mingw, and we get link errors in race mode.
            #   Using the C linker avoids that. Race and msan always require a
            #   a C toolchain. See #2614.
            # * Linux race builds: we get linker errors during build with Go's
            #   internal linker. For example, when using zig cc v0.10
            #   (clang-15.0.3):
            #
            #       runtime/cgo(.text): relocation target memset not defined
            tool_args.add("-linkmode", "external")

    if go.static_link:
        extldflags.append("-static")
    if go.mode.linkmode != LINKMODE_NORMAL:
        builder_args.add("-buildmode", go.mode.linkmode)
    if go.mode.linkmode == LINKMODE_PLUGIN:
        tool_args.add("-pluginpath", archive.data.importpath)

    arcs = depset(
        test_archives + ([go.coverdata.data] if go.coverage_enabled and go.coverdata else []),
        transitive = [d.transitive for d in archive.direct],
    )

    config_args.add_all(arcs, before_each = "-arc", map_each = _format_prelink_archive if split_link else _format_archive)
    all_archive_data = depset(test_archives, transitive = [archive.transitive])
    if split_link:
        builder_args.add("-prelink", prelink.path)

        # These paths describe sidecars but are deliberately not prelink input
        # files. Reachability chooses which ones the host-link plan consumes.
        builder_args.add_all(all_archive_data, before_each = "-native_objects", map_each = _format_native_objects)

    # Keep this in sync with shouldEmitBuildInfo in builders/buildinfo.go.
    # These build modes do not embed module metadata. Declaring it as a link
    # input would relink them after metadata-only changes with identical output.
    emit_buildinfo = go.mode.linkmode not in (LINKMODE_C_ARCHIVE, LINKMODE_C_SHARED, LINKMODE_PLUGIN)
    buildinfo_link_inputs = depset()
    if emit_buildinfo:
        buildinfo_link_inputs = depset(
            direct = [
                metadata
                for archive_data in test_archives
                for metadata in [getattr(archive_data, "_package_metadata", None)]
                if metadata
            ] + [archive_data._imports for archive_data in test_archives],
            transitive = [getattr(archive, "_buildinfo_link_inputs", depset())],
        )
        config_args.add_all(all_archive_data, before_each = "-package_metadata", map_each = _format_package_metadata)
        config_args.add_all(
            all_archive_data,
            before_each = "-imports",
            map_each = lambda d: _format_imports(d, archive.data.file),
            allow_closure = True,
        )
    config_args.add("-package_list", go.sdk.package_list)
    if go.coverage_enabled:
        builder_args.add("-cover")

    # Build a list of rpaths for dynamic libraries we need to find.
    # rpaths are relative paths from the binary to directories where libraries
    # are stored. Binaries that require these will only work when installed in
    # the bazel execroot. Most binaries are only dynamically linked against
    # system libraries though.
    cgo_rpaths = sorted(collections.uniq([
        f
        for d in archive.cgo_deps.to_list()
        if has_shared_lib_extension(d.basename)
        for f in rpath.flags(go, d, executable = executable)
    ]))
    extldflags.extend(cgo_rpaths)

    # Process x_defs, and record whether stamping is used.
    stamp_x_defs_volatile = False
    stamp_x_defs_stable = False
    for k, v in archive.x_defs.items():
        builder_args.add("-X", "%s=%s" % (k, v))
        if go.mode.stamp:
            stable_vars_count = (count_group_matches(v, "{STABLE_", "}") +
                                 v.count("{BUILD_EMBED_LABEL}") +
                                 v.count("{BUILD_USER}") +
                                 v.count("{BUILD_HOST}"))
            if stable_vars_count > 0:
                stamp_x_defs_stable = True
            if count_group_matches(v, "{", "}") != stable_vars_count:
                stamp_x_defs_volatile = True

    # Stamping support
    stamp_inputs = []
    if stamp_x_defs_stable:
        stamp_inputs.append(info_file)
    if stamp_x_defs_volatile:
        stamp_inputs.append(version_file)
    if stamp_inputs:
        builder_args.add_all(stamp_inputs, before_each = "-stamp")

    link_output = executable
    sections = []
    if plan_link and dwarf:
        if dwarf_cache:
            link_output = go.actions.declare_file(executable.basename + ".dwarf.elf", sibling = executable)
            for name in _DWARF_SECTIONS:
                for index in range(6 if dwarf_blocks else 1):
                    suffix = ".part" + str(index) if dwarf_blocks else ""
                    section = go.actions.declare_file(executable.basename + ".debug_" + name + suffix, sibling = executable)
                    builder_args.add("-dwarf_section", section)
                    sections.append(section)
        else:
            builder_args.add("-dwarf_fused")
    if not prune:
        builder_args.add("-o", link_output)

    # Even a generated test main records the fingerprints of its imports.
    # Give Reach its own analysis copy while keeping the real main in GoLink.
    compact_main = getattr(archive.data, "_link_shape", None) if prune and compact else None
    if not compact_main:
        builder_args.add("-main", getattr(archive.data, "_go_file", archive.data.file) if split_link else archive.data.file)
    if emit_buildinfo:
        config_args.add("-main_package_path", buildinfo_main_package_path)
        config_args.add("-main_imports", archive.data._imports)
        if buildinfo_module_metadata:
            config_args.add("-main_module_metadata", buildinfo_module_metadata)
    builder_args.add("-p", archive.data.importmap)
    tool_args.add_all(gc_linkopts)
    tool_args.add_all(go.toolchain.flags.link)

    sdk_version = parse_version(go.sdk.version)
    if go.mode.goos == "darwin" and sdk_version and sdk_version[:2] >= (1, 27) and go.macos_minimum_os:
        tool_args.add("-macos", go.macos_minimum_os)

    if go.mode.strip:
        tool_args.add("-s", "-w")
    tool_args.add_joined("-extldflags", extldflags, join_with = " ")

    inputs_direct = stamp_inputs if plan_link else stamp_inputs + [go.sdk.package_list]
    if go.coverage_enabled and go.coverdata:
        inputs_direct.append(go.coverdata.data.file)
    inputs_transitive = [
        go.cc_toolchain_files,
        go.sdk.tools,
        go.stdlib.libs,
    ]
    if split_link:
        inputs_transitive.append(depset(
            direct = [getattr(d, "_go_file", d.file) for d in test_archives],
            transitive = [getattr(archive, "_go_libs", archive.libs)],
        ))
    else:
        inputs_transitive.extend([
            archive.libs,
            archive.cgo_deps,
            archive.cgo_link_inputs,
            go.stdlib.cgo_link_inputs,
        ])
    link_inputs = depset(direct = inputs_direct, transitive = inputs_transitive)
    if emit_buildinfo and buildinfo_module_metadata:
        buildinfo_link_inputs = depset([buildinfo_module_metadata], transitive = [buildinfo_link_inputs])
    inputs = depset(transitive = [link_inputs, buildinfo_link_inputs])
    prelink_env = go.env
    table_plans = []
    debug_sites = None
    verified = []
    patches = []
    fill = None
    dwarf_patch = None
    outputs = [prelink] if prelink else [link_output] + sections
    unused_inputs_list = None
    link_args = [builder_args]
    if plan_link:
        plan = go.actions.declare_file(executable.basename + ".link.importcfg", sibling = executable)
        skipped = go.actions.declare_file(executable.basename + ".link.skipped", sibling = executable)
        config_args.add("-plan_out", plan)
        config_args.add("-skipped_archives", skipped)

        # Protect any archive that is also a native input, tool or stamp file.
        # These arguments describe paths only. No object bytes enter the plan.
        protected = depset(
            direct = [archive.data.file, go.toolchain._builder] + stamp_inputs,
            transitive = [
                go.cc_toolchain_files,
                go.sdk.tools,
                go.stdlib.libs,
                archive.cgo_deps,
                archive.cgo_link_inputs,
                go.stdlib.cgo_link_inputs,
            ],
        )
        config_args.add_all(protected, before_each = "-link_input", expand_directories = False)
        go.actions.run(
            inputs = depset([go.sdk.package_list], transitive = [buildinfo_link_inputs]),
            outputs = [plan, skipped],
            mnemonic = "GoLinkPlan",
            executable = go.toolchain._builder,
            arguments = [config_args],
            env = go.env,
            toolchain = GO_TOOLCHAIN_LABEL,
            exec_group = exec_group,
        )
        extra_inputs = [plan, skipped]
        if measure_load:
            load_stats = go.actions.declare_file(executable.basename + ".load.json", sibling = executable)
            outputs.append(load_stats)
            tool_args.add("-rulesgo-load-stats", load_stats)
            if not (graph_link or fragments or relocs):
                extra_inputs.append(graph_linker)
                builder_args.add("-graph_linker", graph_linker)
            if load_enabled or replay:
                extra_inputs.append(load_index)
                tool_args.add("-rulesgo-load-root", go.stdlib.root_file.path)
                tool_args.add("-rulesgo-load-index", load_index)
        if external_plan:
            extra_inputs.append(graph_linker)
            builder_args.add("-graph_linker", graph_linker)
            builder_args.add("-prelink", prelink.path)
        if local_slots:
            builder_args.add("-template_slots")
        if section_tables and local_relocs:
            suffixes = _DEBUG_TARGET_SUFFIXES if debug_shards else [""]
            if fast:
                suffixes = _FAST_SUFFIXES
                debug_sites = go.actions.declare_file(executable.basename + ".debug.sites", sibling = executable)
                probes = go.actions.declare_file(executable.basename + ".link.probes", sibling = executable)
                checked = go.actions.declare_file(executable.basename + ".link.checked", sibling = executable)
                builder_args.add("-debug_sites", debug_sites)
                builder_args.add("-link_probes", probes)
                outputs.extend([debug_sites, probes])
                go.actions.run(
                    inputs = depset([probes], transitive = [go.cc_toolchain_files]),
                    outputs = [checked],
                    mnemonic = "GoCheckLinkFlags",
                    executable = go.toolchain._builder,
                    arguments = ["checklinkflags", extld[1], probes.path, checked.path],
                    env = go.env,
                    toolchain = GO_TOOLCHAIN_LABEL,
                    exec_group = exec_group,
                )
                verified.append(checked)
            for suffix in [".debug.refs" + target for target in suffixes] + [".pc.plan", ".pc.sites"]:
                table = go.actions.declare_file(executable.basename + suffix, sibling = executable)
                builder_args.add("-section_plan", table)
                outputs.append(table)
                table_plans.append(table)
        if relocs or local_relocs:
            if slots:
                tool_args.add("-rulesgo-slots")
            for i in range(2 if local_relocs else 12):
                recipe = go.actions.declare_file(executable.basename + ".reloc" + str(i), sibling = executable)
                builder_args.add("-reloc_plan", recipe)
                outputs.append(recipe)
                patch = go.actions.declare_file(recipe.basename + ".patch", sibling = executable)
                go.actions.run(
                    inputs = [recipe],
                    outputs = [patch],
                    mnemonic = "GoRelocate",
                    executable = go.toolchain._builder,
                    arguments = ["relocate", recipe.path, patch.path],
                    toolchain = GO_TOOLCHAIN_LABEL,
                    exec_group = exec_group,
                )
                patches.append(patch)
        elif fragments:
            stats = go.actions.declare_file(executable.basename + ".text-stats.json", sibling = executable)
            outputs.append(stats)
            tool_args.add("-rulesgo-slot-stats", stats)
            if slots:
                tool_args.add("-rulesgo-slots")
            seed = getattr(go._ctx.file, "link_seed", None)
            if seed:
                extra_inputs.append(seed)
                tool_args.add("-rulesgo-seed", seed)
            if "go_link_save" in go._ctx.features and "go_link_save" not in go._ctx.disabled_features:
                saved = go.actions.declare_file(executable.basename + ".rgpc", sibling = executable)
                outputs.append(saved)
                tool_args.add("-rulesgo-save", saved)
            if not graph_link:
                extra_inputs.append(graph_linker)
                builder_args.add("-graph_linker", graph_linker)
        if graph_link:
            graphs = depset([d._symbol_graph for d in all_archive_data.to_list() if getattr(d, "_symbol_graph", None)])
            manifest = go.actions.declare_file(executable.basename + ".graphs", sibling = executable)
            graph_stats = go.actions.declare_file(executable.basename + ".graph-stats.json", sibling = executable)
            paths = go.actions.args()
            paths.add_all(graphs)
            paths.set_param_file_format("multiline")
            go.actions.write(manifest, paths)
            extra_inputs.extend([graph_linker, manifest])
            extra_inputs.extend(graphs.to_list())
            outputs.append(graph_stats)
            builder_args.add("-graph_linker", graph_linker)
            builder_args.add("-graph_manifest", manifest)
            tool_args.add("-rulesgo-graph-stats", graph_stats)
            std_graphs = getattr(go.stdlib, "_symbol_graphs", None)
            if reach and std_graphs:
                extra_inputs.append(std_graphs)
                tool_args.add("-rulesgo-stdlib-root", go.stdlib.root_file.path)
                tool_args.add("-rulesgo-stdlib-graphs", std_graphs.path)
        if template:
            sources[test_archives[0].file] = None
        if prune or template:
            # Remove the original from the Go archive set only. Native, tool
            # and stamp inputs remain protected even if paths overlap.
            others = depset(
                direct = [f for f in archive.libs.to_list() if f not in sources and (not compact_main or f != archive.data.file)] + stamp_inputs,
                transitive = [go.cc_toolchain_files, go.sdk.tools, go.stdlib.libs, archive.cgo_deps, archive.cgo_link_inputs, go.stdlib.cgo_link_inputs],
            )
            link_inputs = others
        if template:
            plan, shape, layout, fill, dwarf_patch = _template_text(go, executable, graph_linker, test_archives[0].file, plan, exec_group, template_dwarf)
            if dwarf_patch:
                builder_args.add("-template_dwarf")
            extra_inputs = [plan, skipped, graph_linker, shape]
            outputs.append(layout)
            builder_args.add("-template_archive", shape)
            builder_args.add("-template_layout", layout)
            if phase and local_relocs:
                prelink_env = _prelink_load(go, executable, graph_linker, archive, exec_group, outputs, extra_inputs, tool_args)
        if prune:
            plan, projected, skipped = _prune_text(go, executable, graph_linker, sources, plan, skipped, others, compact_main, builder_args, tool_args, exec_group)
            extra_inputs = [plan, skipped] + projected
            if compact_main:
                extra_inputs.append(archive.data.file)
        inputs = depset(extra_inputs, transitive = [link_inputs])
        unused_inputs_list = go.actions.declare_file(executable.basename + ".unused_archives", sibling = executable)
        outputs.append(unused_inputs_list)
        final_args = go.actions.args() if prune else builder_args
        if prune:
            if compact_main:
                final_args.add("-main", archive.data.file)
            final_args.add("-o", link_output)
            link_args.append(final_args)
        final_args.add("-plan_in", plan)
        final_args.add("-skipped_archives", skipped)
        final_args.add("-unused_inputs_list", unused_inputs_list)
    elif emit_buildinfo:
        # reachableModules reads only metadata and imports manifests reachable
        # from the main package. Keep archives, tools, and native inputs even if
        # a custom metadata provider also points at one of those files.
        unused_inputs_list = go.actions.declare_file(executable.basename + ".unused_buildinfo_inputs", sibling = executable)
        outputs.append(unused_inputs_list)
        builder_args.add("-unused_inputs_list", unused_inputs_list)
        builder_args.add_all(buildinfo_link_inputs, before_each = "-buildinfo_input", expand_directories = False)
        builder_args.add_all(link_inputs, before_each = "-link_input", expand_directories = False)
        builder_args.add("-link_input", go.toolchain._builder)

    if sections:
        _cache_dwarf(go, executable, link_output, sections, exec_group)

    go.actions.run(
        inputs = inputs,
        outputs = outputs,
        unused_inputs_list = unused_inputs_list,
        mnemonic = "GoPrelink" if prelink else "GoLink",
        executable = go.toolchain._builder,
        arguments = link_args + ["--", tool_args],
        env = prelink_env,
        toolchain = GO_TOOLCHAIN_LABEL,
        exec_group = exec_group,
    )

    if prelink:
        host_args = go.builder_args(go, "hostlink")
        host_args.add("-prelink", prelink.path)
        host_outputs = [executable]
        if elf_template and dwarf_patch:
            host_outputs = _elf_template(go, executable, fill, dwarf_patch, host_args, exec_group, patches, table_plans, debug_sites)

            # The checked displacement writes belong to GoElfFinalize only.
            patches = []
        else:
            host_args.add("-o", executable)
            host_args.add_all(patches, before_each = "-reloc_patch")
            if fill:
                host_args.add("-template_patch", fill)
                patches.append(fill)
            if dwarf_patch:
                host_args.add("-dwarf_patch", dwarf_patch)
                patches.append(dwarf_patch)
        go.actions.run(
            inputs = depset(
                direct = [prelink] + patches + verified + [
                    d._cgo_objects
                    for d in test_archives
                    if getattr(d, "_cgo_objects", None) != None
                ],
                transitive = [
                    getattr(archive, "_cgo_object_inputs", depset()),
                    archive.cgo_deps,
                    archive.cgo_link_inputs,
                    go.stdlib.cgo_link_inputs,
                    go.cc_toolchain_files,
                    go.sdk.tools,
                ],
            ),
            outputs = host_outputs,
            mnemonic = "GoHostLink",
            executable = go.toolchain._builder,
            arguments = [host_args],
            env = go.env,
            toolchain = GO_TOOLCHAIN_LABEL,
            exec_group = exec_group,
        )

def _extract_extldflags(gc_linkopts, extldflags):
    """Extracts -extldflags from gc_linkopts and combines them into a single list.

    Args:
      gc_linkopts: a list of flags passed in through the gc_linkopts attributes.
        ctx.expand_make_variables should have already been applied. -extldflags
        may appear multiple times in this list.
      extldflags: a list of flags to be passed to the external linker.

    Return:
      A tuple containing the filtered gc_linkopts with external flags removed,
      and a combined list of external flags. Each string in the returned
      extldflags list may contain multiple flags, separated by whitespace.
    """
    filtered_gc_linkopts = []
    is_extldflags = False
    skip_next = False

    for i, opt in enumerate(gc_linkopts):
        if skip_next:
            skip_next = False
            continue

        if is_extldflags:
            if opt == "-Wl" and i + 1 < len(gc_linkopts):
                # Merge '-Wl,' and next value
                extldflags.append("-Wl," + gc_linkopts[i + 1])
                skip_next = True
            else:
                extldflags.append(opt)
            is_extldflags = False
        elif opt == "-extldflags":
            is_extldflags = True
        else:
            filtered_gc_linkopts.append(opt)
    return filtered_gc_linkopts, extldflags

# Also used as the positional interface to the builder's dwarfpack command.
_DWARF_SECTIONS = ["info", "line", "frame", "loclists", "rnglists"]

def _cache_dwarf(go, executable, compact, sections, exec_group):
    blocks = len(sections) > len(_DWARF_SECTIONS)
    compressed = []
    for section in sections:
        part = go.actions.declare_file(section.basename + (".deflate" if blocks else ".zlib"), sibling = executable)
        go.actions.run(
            inputs = [section],
            outputs = [part],
            executable = go.toolchain._builder,
            arguments = ["dwarfdeflate" if blocks else "dwarfcompress", section.path, part.path],
            mnemonic = "GoDwarfCompress",
            toolchain = GO_TOOLCHAIN_LABEL,
            exec_group = exec_group,
        )
        compressed.append(part)
    go.actions.run(
        inputs = [compact] + compressed,
        outputs = [executable],
        executable = go.toolchain._builder,
        arguments = ["dwarfpack", compact.path, executable.path] + [f.path for f in compressed],
        mnemonic = "GoDwarfPack",
        toolchain = GO_TOOLCHAIN_LABEL,
        exec_group = exec_group,
    )

def _prune_text(go, exe, linker, sources, plan, skipped, others, compact_main, common, tool_args, exec_group):
    """Run one reachability pass, then project each archive independently."""

    def output(suffix):
        return go.actions.declare_file(exe.basename + suffix, sibling = exe)

    shape_plan = output(".shape.importcfg")
    final_plan = output(".project.importcfg")
    unused = output(".reach.unused")
    shapes = []
    masks = []
    projects = []
    rows = []
    multi = sources.values()[0] != None
    for i, (src, shape) in enumerate(sources.items()):
        prefix = ".prune/" + str(i) if multi else ""
        projected = output(prefix + ".project.a")
        mask = output(prefix + ".dead.json")
        if multi:
            rows.append(dict(Source = src.path, Shape = shape.path, Mask = mask.path, Projected = projected.path))
        else:
            shape = output(".shape.a")
            go.actions.run(
                inputs = [src, plan],
                outputs = [shape, shape_plan, final_plan],
                mnemonic = "GoLinkShape",
                executable = linker,
                arguments = ["-rulesgo-shape", src.path, shape.path, plan.path, shape_plan.path, projected.path, final_plan.path],
                toolchain = GO_TOOLCHAIN_LABEL,
                exec_group = exec_group,
            )
        shapes.append(shape)
        masks.append(mask)
        projects.append(projected)
        go.actions.run(
            inputs = [src, mask],
            outputs = [projected],
            mnemonic = "GoLinkProject",
            executable = linker,
            arguments = ["-rulesgo-project", src.path, mask.path, projected.path],
            toolchain = GO_TOOLCHAIN_LABEL,
            exec_group = exec_group,
        )

    if multi:
        spec = output(".archives.json")
        manifest = output(".reach.json")
        shape_skip = output(".shape.skipped")
        final_skip = output(".project.skipped")
        go.actions.write(spec, json.encode(rows))
        go.actions.run(
            inputs = [spec, plan, skipped],
            outputs = [shape_plan, final_plan, shape_skip, final_skip, manifest],
            mnemonic = "GoLinkMap",
            executable = linker,
            arguments = ["-rulesgo-map", spec.path, plan.path, skipped.path, shape_plan.path, final_plan.path, shape_skip.path, final_skip.path, manifest.path],
            toolchain = GO_TOOLCHAIN_LABEL,
            exec_group = exec_group,
        )
        source = ("compact:" if any([s.path.endswith(".compact.a") for s in shapes]) else "manifest:") + manifest.path
        shapes.append(manifest)
        summary = output(".reach.count")
        masks.append(summary)
    else:
        source = shapes[0].path
        summary = masks[0]
        shape_skip = skipped
        final_skip = skipped

    reach = go.actions.args()
    if compact_main:
        shapes.append(compact_main)
        reach.add("-main", compact_main)
    reach.add("-o", summary)
    reach.add("-graph_linker", linker)
    reach.add("-reach_source", source)
    reach.add("-plan_in", shape_plan)
    reach.add("-skipped_archives", shape_skip)
    reach.add("-unused_inputs_list", unused)
    go.actions.run(
        inputs = depset([linker, shape_plan, shape_skip] + shapes, transitive = [others]),
        outputs = masks + [unused],
        unused_inputs_list = unused,
        mnemonic = "GoLinkReach",
        executable = go.toolchain._builder,
        arguments = [common, reach, "--", tool_args],
        env = go.env,
        toolchain = GO_TOOLCHAIN_LABEL,
        exec_group = exec_group,
    )
    return final_plan, projects, final_skip

def _template_text(go, exe, linker, src, plan, exec_group, template_dwarf):
    """Replace the package under test by a template, then pack its live bytes."""

    def output(suffix):
        return go.actions.declare_file(exe.basename + suffix, sibling = exe)

    shape = output(".template.a")
    mapped = output(".template.importcfg")
    layout = output(".layout.json")
    fill = output(".instructions")
    dwarf_patch = None
    original = []
    if template_dwarf:
        # Keep the raw archive out of both the SDK and the instruction
        # action. Its original path is solely a key in the import plan.
        original = [src.path]
        normalized = output(".normalized.a")
        values = output(".dwarf.values")
        dwarf_patch = output(".dwarf.patch")
        go.actions.run(
            inputs = [src],
            outputs = [normalized, values],
            mnemonic = "GoDwarfSplit",
            executable = linker,
            arguments = ["-rulesgo-split-dwarf", src.path, normalized.path, values.path],
            toolchain = GO_TOOLCHAIN_LABEL,
            exec_group = exec_group,
        )
        go.actions.run(
            inputs = [values, layout],
            outputs = [dwarf_patch],
            mnemonic = "GoDwarfFill",
            executable = linker,
            arguments = ["-rulesgo-fill-dwarf", values.path, layout.path, dwarf_patch.path],
            toolchain = GO_TOOLCHAIN_LABEL,
            exec_group = exec_group,
        )
        src = normalized
    go.actions.run(
        inputs = [src, plan],
        outputs = [shape, mapped],
        mnemonic = "GoLinkTemplate",
        executable = linker,
        arguments = ["-rulesgo-make-template", src.path, shape.path, plan.path, mapped.path] + original,
        toolchain = GO_TOOLCHAIN_LABEL,
        exec_group = exec_group,
    )
    go.actions.run(
        inputs = [src, layout],
        outputs = [fill],
        mnemonic = "GoLinkFill",
        executable = linker,
        arguments = ["-rulesgo-fill", src.path, layout.path, fill.path],
        toolchain = GO_TOOLCHAIN_LABEL,
        exec_group = exec_group,
    )
    return mapped, shape, layout, fill, dwarf_patch

# In sectionTag order in the SDK overlay. Only references from .debug_info.
_DEBUG_TARGET_SUFFIXES = [".info", ".abbrev", ".line", ".rnglists", ".loclists", ".addr"]

_FAST_SUFFIXES = _DEBUG_TARGET_SUFFIXES + [".info.prefix", ".rnglists.prefix", ".loclists.prefix"]

def _elf_template(go, exe, instructions, constants, host_args, exec_group, patches, table_plans, debug_sites):
    """Keep both changing payloads out of the system linker action."""

    def output(suffix):
        return go.actions.declare_file(exe.basename + suffix, sibling = exe)

    binary = output(".host.elf")
    layout = output(".host.layout")
    debug = output(".host.debug")
    host_args.add("-o", binary)
    host_args.add("-elf_layout", layout)
    host_outputs = [binary, layout]
    refs = []
    if table_plans:
        pc_plan, sites = table_plans[-2:]
        pc_patch = output(".pc.tables")
        actions = [("GoPCTables", "pctables", [pc_plan], pc_patch)]
        suffixes = [""] if len(table_plans) == 3 else _DEBUG_TARGET_SUFFIXES
        if debug_sites:
            refs.append(debug_sites)
            suffixes = _FAST_SUFFIXES
        for suffix, plan in zip(suffixes, table_plans[:-2]):
            bases = output(".debug.bases" + suffix)
            host_outputs.append(bases)
            host_args.add("-debug_bases", bases)
            patch = output(".debug.reloc" + suffix)
            refs.append(patch)
            actions.append(("GoDwarfRelocate", "dwarfrelocate", [plan, bases], patch))
        for mnemonic, command, inputs, result in actions:
            go.actions.run(
                inputs = inputs,
                outputs = [result],
                mnemonic = mnemonic,
                executable = go.toolchain._builder,
                arguments = [command] + [f.path for f in inputs] + [result.path],
                toolchain = GO_TOOLCHAIN_LABEL,
                exec_group = exec_group,
            )
        patches = patches + [sites, pc_patch]
    objcopy = go.cgo_tools.cc_toolchain.objcopy_executable
    go.actions.run(
        inputs = depset([binary, layout, constants] + refs, transitive = [go.cc_toolchain_files]),
        outputs = [debug],
        mnemonic = "GoElfDebug",
        executable = go.toolchain._builder,
        arguments = ["elfdebug", binary.path, layout.path, constants.path, objcopy, debug.path] + [p.path for p in refs],
        env = go.env,
        toolchain = GO_TOOLCHAIN_LABEL,
        exec_group = exec_group,
    )
    go.actions.run(
        inputs = [binary, layout, instructions, debug] + patches,
        outputs = [exe],
        mnemonic = "GoElfFinalize",
        executable = go.toolchain._builder,
        arguments = ["elffinalize", binary.path, layout.path, instructions.path, debug.path, exe.path] + [p.path for p in patches],
        toolchain = GO_TOOLCHAIN_LABEL,
        exec_group = exec_group,
    )
    return host_outputs

def _prelink_load(go, exe, linker, archive, exec_group, outputs, inputs, args):
    """Factor stable hash-class assignment out of the SDK prelink."""
    setting = go._ctx.var.get("GO_PRELINK", "deps-classes:4:100")
    parts = setting.split(":")
    if len(parts) != 3 or parts[0] not in ["sdk", "std-classes", "std-replay", "deps-classes", "deps-replay"] or parts[1] not in ["1", "4"] or parts[2] not in ["100", "400"]:
        fail("unsupported GO_PRELINK setting: " + setting)
    strategy, procs, gc = parts
    stats = go.actions.declare_file(exe.basename + ".preload.json", sibling = exe)
    args.add("-rulesgo-load-stats", stats)
    outputs.append(stats)
    if strategy.startswith("deps-"):
        kind = strategy[5:]
        index = go.actions.declare_file(exe.basename + ".preload." + kind, sibling = exe)
        listing = go.actions.declare_file(exe.basename + ".preload.inputs", sibling = exe)

        # The go_test rule produces the internal, external and main
        # archives. Any of them can change after a test package edit.
        deps = depset(
            direct = [f for f in archive.libs.to_list() if f.owner != archive.data.file.owner],
            transitive = [go.stdlib.libs],
        )
        manifest = go.actions.args()
        manifest.add_all(deps)
        manifest.set_param_file_format("multiline")
        go.actions.write(listing, manifest)
        go.actions.run(
            inputs = depset(direct = [listing], transitive = [deps]),
            outputs = [index],
            mnemonic = "GoPrelinkIndex",
            executable = linker,
            arguments = ["-rulesgo-index-deps", kind, listing.path, index.path],
            toolchain = GO_TOOLCHAIN_LABEL,
            exec_group = exec_group,
        )
        args.add("-rulesgo-load-root", ".")
    elif strategy.startswith("std-"):
        index = go.stdlib._replay_index if strategy == "std-replay" else go.stdlib._load_index
        args.add("-rulesgo-load-root", go.stdlib.root_file.path)
    else:
        index = None
    if index:
        inputs.append(index)
        args.add("-rulesgo-load-index", index)
    return dict(go.env, GOMAXPROCS = procs, GOGC = gc)
