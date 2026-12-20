#!/bin/sh
# Bazel's Linux runfiles tree contains files from the main and external modules.
set -eu

fail() {
    printf 'rattle-test: %s\n' "$*" >&2
    exit 3
}

if [ -n "${TEST_SRCDIR:-}" ]; then
    tree=$TEST_SRCDIR
elif [ -d "$0.runfiles" ]; then
    tree=$0.runfiles
elif [ -n "${RUNFILES_DIR:-}" ]; then
    tree=$RUNFILES_DIR
else
    fail 'missing Bazel runfiles directory'
fi

root=$(CDPATH='' cd "$tree" && pwd -P) || fail "cannot read runfiles at $tree"
export RT_ENGINE=@ENGINE@
export RT_GUARD=@GUARD@
export PYTHONDONTWRITEBYTECODE=1
host=@HOST@
command -v python3 >/dev/null 2>&1 || fail 'python3 is required on PATH'
[ -r "$host" ] || fail "missing CLI at $host"
[ -x "$RT_ENGINE" ] || fail "missing engine at $RT_ENGINE"
[ -x "$RT_GUARD" ] || fail "missing guard at $RT_GUARD"
@COMMAND@
