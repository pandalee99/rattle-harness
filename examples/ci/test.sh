#!/usr/bin/env bash
# Run from the module root. An installed CLI is also sufficient.
set -euo pipefail
index=${SHARD_INDEX:-0}
count=${SHARD_COUNT:-1}
out=${ARTIFACTS_DIR:-artifacts}
cli=${RATTLE_TEST:-rattle-test}
mkdir -p "$out"
if [[ $index == 0 ]]; then
    # Include standalone antt_library targets from the same label patterns.
    "$cli" verify "${@:-//...}" --json "$out/verify.json" --junit "$out/verify.xml"
    # A successful set of jobs must cover this entire unsharded inventory.
    "$cli" list "${@:-//...}" --json "$out/plan.json" >"$out/plan.txt"
fi
exec "$cli" run "${@:-//...}" \
    --shard "$index/$count" -j "${TEST_JOBS:-4}" --seed 735 \
    --retries 1 --fail-flaky --no-state \
    --json "$out/tests-$index.json" --junit "$out/tests-$index.xml"
