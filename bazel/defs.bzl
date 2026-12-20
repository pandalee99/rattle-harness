"""Bazel entry points for the Rattle test protocol on x86-64 Linux."""

load("@rattle//bazel:foreign.bzl", "ForeignInfo")
load("@rattle//bazel:proofs.bzl", "ProofInfo")
load("@rattle//bazel:rules.bzl", "CrateInfo", "rattle_test")

# Keep these bound to the module defining this file, even in a downstream BUILD.
_TOOLS = {
    "_engine": attr.label(default = Label("//engine:rattle_core"), executable = True, cfg = "target"),
    "_guard": attr.label(default = Label("//:rt-guard"), executable = True, cfg = "target"),
    "_host": attr.label(default = Label("//:host/rattle-test"), allow_single_file = True),
    "_modules": attr.label(default = Label("//:host_files")),
    "_template": attr.label(default = Label("//bazel:launcher.sh.tpl"), allow_single_file = True),
}

def _quote(value):
    return "'" + value.replace("'", "'\\''") + "'"

def _path(ctx, file):
    # File.short_path is relative to the main repo. When invoked from another
    # module, every file can be external and _main need not contain any tools.
    short = file.short_path
    path = short[3:] if short.startswith("../") else ctx.workspace_name + "/" + short
    return '"$root"/' + _quote(path)

def _launcher(ctx, command, inputs = [], data = [], suite = []):
    # Bazel 9.3.1 test-setup.sh passes the executable to rlocation with
    # an unquoted expansion. Encode characters subject to shell splitting
    # or globbing, including '%' itself to keep filenames distinct. The
    # public label, test log directory and suite identity stay unchanged.
    filename = ctx.label.name.replace("%", "%25").replace(" ", "%20")
    filename = filename.replace("*", "%2A").replace("?", "%3F").replace("[", "%5B")
    script = ctx.actions.declare_file(filename)
    ctx.actions.expand_template(
        template = ctx.file._template,
        output = script,
        is_executable = True,
        substitutions = {
            "@ENGINE@": _path(ctx, ctx.executable._engine),
            "@GUARD@": _path(ctx, ctx.executable._guard),
            "@HOST@": _path(ctx, ctx.file._host),
            # Last so a label containing a token is inserted literally.
            "@COMMAND@": command,
        },
    )
    tools = [ctx.executable._engine, ctx.executable._guard, ctx.file._host] + ctx.files._modules
    runfiles = ctx.runfiles(files = tools + inputs).merge_all([
        dep[DefaultInfo].default_runfiles
        for dep in [ctx.attr._engine, ctx.attr._guard] + data
    ])

    # Bazel forwards validations from the explicit harnesses but excludes
    # implicit attributes. Keep the engine's own test and library theorems.
    return [
        DefaultInfo(executable = script, runfiles = runfiles),
        OutputGroupInfo(
            _validation = ctx.attr._engine[OutputGroupInfo]._validation,
            rattle_suite = depset(suite),
        ),
    ]

def _launcher_impl(ctx):
    # `bazel run` starts inside runfiles. Resolve all tools before returning to the
    # caller so the CLI's Bazel queries, output paths and relative inputs stay local.
    return _launcher(ctx, """if [ -n "${BUILD_WORKING_DIRECTORY:-}" ]; then
    cd "$BUILD_WORKING_DIRECTORY" || fail "cannot enter $BUILD_WORKING_DIRECTORY"
fi
exec python3 "$host" "$@"
""")

rattle_launcher = rule(
    implementation = _launcher_impl,
    attrs = _TOOLS,
    executable = True,
    doc = "Runs the developer CLI from the directory where Bazel was invoked.",
)

# CrateInfo alone says neither which test library a program calls nor whether
# all its proofs were requested. Check all three labels before running tests.
_BindingInfo = provider("A Rattle source root and its direct dependencies.", fields = ["root", "deps", "processor"])

def _reject(target, reason):
    # Stable marker for the CLI when analysis stops before build events exist.
    fail("rattle-harness: proof_configuration %s %s" % (target.label, reason))

def _inspect_impl(target, ctx):
    attrs = ctx.rule.attr
    if ctx.rule.kind in ["_conditional_binary", "_hosted_binary"]:
        _reject(target, "has a foreign image or conditional verdict. Use rattle-test run --suite for separately trusted artifacts.")
    if ctx.rule.kind not in ["_library", "_binary"]:
        _reject(target, "must be an upstream Rattle library or executable")
    if attrs.shims or (ForeignInfo in target and target[ForeignInfo].shims):
        _reject(target, "depends on foreign code with assumed contracts")
    if attrs.axioms:
        _reject(target, "declares additional axioms. Use rattle-test run --suite for separately trusted artifacts.")
    if not attrs.proved or attrs.unproved or attrs.sliced:
        _reject(target, "does not request a complete proof")
    if not attrs.proves_on_build or (ctx.rule.kind == "_library" and ProofInfo not in target):
        _reject(target, "must check its proofs on build")
    return [_BindingInfo(root = attrs.root.label, deps = [dep.label for dep in attrs.deps], processor = attrs.processor)]

# Each executable's own .tests library can also omit proofs via unproved_tests.
# Transitive libraries such as std use slicing, checked by the program verdict.
_inspect = aspect(implementation = _inspect_impl, attr_aspects = ["with_tests"])

def _check(crate, binary, root):
    info = binary[_BindingInfo]
    if info.root != root or crate.label not in info.deps:
        _reject(binary, "does not run %s with %s. Check crate and native_test" % (crate.label, root))

def _test_impl(ctx):
    crate = ctx.attr.crate
    _check(crate, ctx.attr.harness, Label("@rattle//bazel/harness:plain.rt"))
    _check(crate, ctx.attr.io_harness, Label("@rattle//bazel/harness:with_io.rt"))

    # An IO harness can be a zero-byte file. Its presence is part of the protocol.
    suite = [crate[CrateInfo].test_list, ctx.executable.harness, ctx.executable.io_harness]
    repo = "@@" + ctx.label.repo_name if ctx.label.repo_name else ""
    name = "%s//%s:%s" % (repo, ctx.label.package, ctx.label.name)
    args = [_quote(name)] + [_path(ctx, file) for file in suite]
    processor = ctx.attr.harness[_BindingInfo].processor
    if processor != ctx.attr.io_harness[_BindingInfo].processor:
        _reject(crate, "has different plain and I/O processor requirements")
    command = 'RT_BAZEL_PROCESSOR=%s exec python3 "$host" run --suite %s "$@"' % (_quote(processor), " ".join(args))
    return _launcher(ctx, command, suite + ctx.files.data, ctx.attr.data, suite) + [
        RunEnvironmentInfo(environment = ctx.attr.env, inherited_environment = ctx.attr.env_inherit),
    ]

_rattle_harness_test = rule(
    implementation = _test_impl,
    attrs = _TOOLS | {
        "crate": attr.label(mandatory = True, providers = [CrateInfo], aspects = [_inspect]),
        "data": attr.label_list(allow_files = True),
        "env": attr.string_dict(),
        "env_inherit": attr.string_list(),
        "harness": attr.label(mandatory = True, executable = True, cfg = "target", aspects = [_inspect]),
        "io_harness": attr.label(mandatory = True, executable = True, cfg = "target", aspects = [_inspect]),
    },
    test = True,
)

def rattle_harness_test(name, crate, native_test = None, tags = [], **kwargs):
    """Run a proved crate's #[test] functions under the Rattle harness.

    Args:
      name: Bazel test name.
      crate: A rattle_library or rattle_binary label, without the .tests suffix.
      native_test: Reuse the two executables of this existing rattle_test. Omit
        to generate a manual upstream target with its default proof settings.
      tags: Tags of the public test.
      **kwargs: Bazel test attributes including args, data, env, size, timeout,
        shard_count, flaky, visibility and target_compatible_with.
    """
    base = native.package_relative_label(crate)
    if native_test == None:
        # Bazel allows punctuation and leading digits. The generated harness
        # crate must have an ASCII identifier, even for these target names.
        stem = name
        if name[0].isdigit() or not name.replace("_", "").isalnum():
            stem = "rh_" + str(hash(name)).replace("-", "n")
        native_test = stem + "_native"
        rattle_test(
            name = native_test,
            crate = base,
            tags = ["manual", "rattle-harness-internal"],
            testonly = True,
        )
    test = native.package_relative_label(native_test)
    prefix = test.name.replace(".", "_")
    _rattle_harness_test(
        name = name,
        crate = base.same_package_label(base.name + ".tests"),
        harness = test.same_package_label(prefix + "_harness"),
        io_harness = test.same_package_label(prefix + "_io_harness"),
        tags = depset(["runs_program"] + tags).to_list(),
        **kwargs
    )
