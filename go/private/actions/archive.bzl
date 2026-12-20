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

load("//go/private:common.bzl", "GO_TOOLCHAIN_LABEL")
load(
    "//go/private:context.bzl",
    "validate_nogo",
)
load(
    "//go/private:mode.bzl",
    "LINKMODE_C_ARCHIVE",
    "LINKMODE_C_SHARED",
    "mode_string",
)
load(
    "//go/private:providers.bzl",
    "GoArchive",
    "GoArchiveData",
    "effective_importpath_pkgpath",
)
load(
    "//go/private/actions:compilepkg.bzl",
    "emit_compilepkg",
)
load(
    "//go/private/rules:cgo.bzl",
    "cgo_configure",
)

def emit_archive(go, source = None, _recompile_suffix = "", recompile_internal_deps = None, is_external_pkg = False):
    """See go/toolchains.rst#archive for full documentation."""

    if source == None:
        fail("source is a required parameter")

    testfilter = getattr(source, "testfilter", None)
    pre_ext = ""
    if go.mode.linkmode == LINKMODE_C_ARCHIVE:
        pre_ext = "_"  # avoid collision with go_binary output file with .a extension
    elif testfilter == "exclude":
        pre_ext = ".internal"
    elif testfilter == "only":
        pre_ext = ".external"
    if _recompile_suffix:
        pre_ext += _recompile_suffix
    out_lib = go.declare_file(go, name = source.name, ext = pre_ext + ".a")

    # store export information for compiling dependent packages separately
    out_export = go.declare_file(go, name = source.name, ext = pre_ext + ".x")

    # store the packages actually imported for determining build-info reachability
    out_imports = go.declare_file(go, name = source.name, ext = pre_ext + ".imports")

    out_cgo_export_h = None  # set if cgo used in c-shared or c-archive mode

    nogo = go.nogo

    # nogo is a FilesToRunProvider and some targets don't have it, some have it but no executable.
    if nogo != None and nogo.executable != None and not "no-nogo" in go._ctx.attr.tags:
        out_facts = go.declare_file(go, name = source.name, ext = pre_ext + ".facts")
        out_diagnostics = go.declare_directory(go, name = source.name, ext = pre_ext + "_nogo")
        if validate_nogo(go):
            out_nogo_validation = go.declare_file(go, name = source.name, ext = pre_ext + ".nogo")
        else:
            out_nogo_validation = None
    else:
        nogo = None
        out_facts = None
        out_diagnostics = None
        out_nogo_validation = None

    direct = source.deps

    files = []
    for a in direct:
        files.append(a.runfiles)
        if a.source.mode != go.mode:
            fail("Archive mode does not match {} is {} expected {}".format(a.data.label, mode_string(a.source.mode), mode_string(go.mode)))
    runfiles = source.runfiles.merge_all(files)

    importmap = "main" if source.is_main else source.importmap
    importpath, _ = effective_importpath_pkgpath(source)

    cgo_out_dir = None
    headers = depset(
        direct = [f for f in source.srcs if f.path.split(".")[-1].lower().startswith("h")],
        transitive = [a._headers for a in direct],
    )

    if source.cgo and not go.mode.pure:
        cgo_out_dir = go.declare_directory(go, path = out_lib.basename + ".cgo")

        # TODO(jayconrod): do we need to do full Bourne tokenization here?
        cppopts = [f for fs in source.cppopts for f in fs.split(" ")]
        copts = [f for fs in source.copts for f in fs.split(" ")]
        cxxopts = [f for fs in source.cxxopts for f in fs.split(" ")]
        clinkopts = [f for fs in source.clinkopts for f in fs.split(" ")]
        cgo = cgo_configure(
            go,
            srcs = source.srcs,
            cdeps = source.cdeps,
            cppopts = cppopts,
            copts = copts,
            cxxopts = cxxopts,
            clinkopts = clinkopts,
        )
        if go.mode.linkmode in (LINKMODE_C_SHARED, LINKMODE_C_ARCHIVE):
            out_cgo_export_h = go.declare_file(go, path = "_cgo_install.h")
        cgo_deps = cgo.deps
        cgo_link_inputs = cgo.link_inputs
        runfiles = runfiles.merge(cgo.runfiles)
        compiled = emit_compilepkg(
            go,
            sources = source.srcs,
            cover = source.cover,
            embedsrcs = source.embedsrcs,
            importpath = importpath,
            importmap = importmap,
            archives = direct,
            headers = headers,
            out_lib = out_lib,
            out_export = out_export,
            out_imports = out_imports,
            out_facts = out_facts,
            out_diagnostics = out_diagnostics,
            out_nogo_validation = out_nogo_validation,
            nogo = nogo,
            out_cgo_export_h = out_cgo_export_h,
            gc_goopts = source.gc_goopts,
            cgo = True,
            cgo_inputs = cgo.inputs,
            cgo_compile_inputs = cgo.compile_inputs,
            cgo_out_dir = cgo_out_dir,
            cppopts = cgo.cppopts,
            copts = cgo.copts,
            cxxopts = cgo.cxxopts,
            objcopts = cgo.objcopts,
            objcxxopts = cgo.objcxxopts,
            ldflags = cgo.ldflags,
            testfilter = testfilter,
            is_external_pkg = is_external_pkg,
        )
    else:
        cgo_deps = depset()
        cgo_link_inputs = depset()
        compiled = emit_compilepkg(
            go,
            sources = source.srcs,
            cover = source.cover,
            embedsrcs = source.embedsrcs,
            importpath = importpath,
            importmap = importmap,
            archives = direct,
            headers = headers,
            out_lib = out_lib,
            out_export = out_export,
            out_imports = out_imports,
            out_facts = out_facts,
            out_diagnostics = out_diagnostics,
            out_nogo_validation = out_nogo_validation,
            nogo = nogo,
            gc_goopts = source.gc_goopts,
            cgo = False,
            testfilter = testfilter,
            recompile_internal_deps = recompile_internal_deps,
            is_external_pkg = is_external_pkg,
        )

    # Custom implementations may keep the original no-return contract.
    go_file = getattr(compiled, "go_file", None) if compiled != None else None
    cgo_objects = getattr(compiled, "cgo_objects", None) if compiled != None else None
    graph = None
    reach = "go_link_reachability" in go._ctx.features and "go_link_reachability" not in go._ctx.disabled_features
    if ((reach or "go_symbol_graph" in go._ctx.features) and
        "go_symbol_graph" not in go._ctx.disabled_features and
        getattr(go.toolchain, "_symbol_linker", None)):
        graph = go.actions.declare_file(out_lib.basename + ".symgraph", sibling = out_lib)
        go.actions.run(
            inputs = [out_lib],
            outputs = [graph],
            executable = go.toolchain._symbol_linker,
            arguments = ["-rulesgo-index-reach" if reach else "-rulesgo-index", out_lib.path, graph.path],
            mnemonic = "GoSymbolGraph",
            toolchain = GO_TOOLCHAIN_LABEL,
        )

    # Shared across all links consuming this configured archive. No link
    # options or target-specific reachability enter the shape action.
    shape = None
    compact = "go_link_prune_compact" in go._ctx.features and "go_link_prune_compact" not in go._ctx.disabled_features
    if ((compact or ("go_link_prune_local" in go._ctx.features and "go_link_prune_local" not in go._ctx.disabled_features)) and
        getattr(go.toolchain, "_symbol_linker", None)):
        shape = go.actions.declare_file(out_lib.basename + (".compact.a" if compact else ".shape.a"), sibling = out_lib)
        go.actions.run(
            inputs = [out_lib],
            outputs = [shape],
            executable = go.toolchain._symbol_linker,
            arguments = ["-rulesgo-compact" if compact else "-rulesgo-shape", out_lib.path, shape.path],
            mnemonic = "GoLinkShape",
            toolchain = GO_TOOLCHAIN_LABEL,
        )

    data = GoArchiveData(
        # TODO(#2578): reconsider the provider API. There's a lot of redundant
        # information here. Some fields are tuples instead of lists or dicts
        # since GoArchiveData is stored in a depset, and no value in a depset
        # may be mutable. For now, new copied fields are private (named with
        # a leading underscore) since they may change in the future.

        # GoInfo fields
        name = source.name,
        label = source.label,
        importpath = source.importpath,
        importmap = source.importmap,
        importpath_aliases = source.importpath_aliases,
        pathtype = source.pathtype,
        srcs = tuple(source.srcs),
        cgo_out_dir = cgo_out_dir,
        _cover = source.cover,
        _embedsrcs = tuple(source.embedsrcs),
        _x_defs = tuple(source.x_defs.items()),
        _gc_goopts = tuple(source.gc_goopts),
        _cgo = source.cgo,
        _cdeps = tuple(source.cdeps),
        _cppopts = tuple(source.cppopts),
        _copts = tuple(source.copts),
        _cxxopts = tuple(source.cxxopts),
        _clinkopts = tuple(source.clinkopts),
        _package_metadata = getattr(source, "_package_metadata", None),
        _imports = out_imports,
        _symbol_graph = graph,
        _link_shape = shape,

        # Information on dependencies
        _dep_labels = tuple([d.data.label for d in direct]),

        # Information needed by dependents
        file = out_lib,
        # The Go archive keeps Go assembly and .syso members; only cgo native
        # objects move to the sidecar. Keep file as the compatible full archive.
        _go_file = go_file if go_file != None else out_lib,
        _cgo_objects = cgo_objects,
        export_file = out_export,
        facts_file = out_facts,
        runfiles = source.runfiles,
        _validation_output = out_nogo_validation,
        _nogo_diagnostics = out_diagnostics,
        _cgo_deps = cgo_deps,
        _cgo_link_inputs = cgo_link_inputs,
    )
    x_defs = {}
    for a in direct:
        x_defs.update(a.x_defs)
    x_defs.update(source.x_defs)

    # Ensure that the _cgo_export.h of the current target comes first when cgo_exports is iterated
    # by prepending it and specifying the order explicitly. This is required as the CcInfo attached
    # to the archive only exposes a single header rather than combining all headers.
    cgo_exports_direct = [out_cgo_export_h] if out_cgo_export_h else []
    cgo_exports = depset(direct = cgo_exports_direct, transitive = [a.cgo_exports for a in direct], order = "preorder")
    package_metadata = getattr(data, "_package_metadata", None)
    buildinfo_link_inputs = depset(
        direct = ([package_metadata] if package_metadata else []) + [data._imports],
        transitive = [getattr(a, "_buildinfo_link_inputs", depset()) for a in direct],
    )
    return GoArchive(
        source = source,
        data = data,
        direct = direct,
        libs = depset(direct = [out_lib], transitive = [a.libs for a in direct]),
        _go_libs = depset(
            direct = [data._go_file],
            transitive = [getattr(a, "_go_libs", a.libs) for a in direct],
        ),
        _cgo_object_inputs = depset(
            direct = [cgo_objects] if cgo_objects != None else [],
            transitive = [getattr(a, "_cgo_object_inputs", depset()) for a in direct],
        ),
        transitive = depset([data], transitive = [a.transitive for a in direct]),
        x_defs = x_defs,
        cgo_deps = depset(transitive = [cgo_deps] + [a.cgo_deps for a in direct]),
        cgo_link_inputs = depset(transitive = [cgo_link_inputs] + [a.cgo_link_inputs for a in direct]),
        cgo_exports = cgo_exports,
        runfiles = runfiles,
        _headers = headers,
        _buildinfo_link_inputs = buildinfo_link_inputs,
    )
