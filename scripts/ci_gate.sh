#!/usr/bin/env bash
# Benchmark <baseline-ref> against this checkout and apply perf-policy.json.
#
#   scripts/ci_gate.sh <baseline-ref> <name>
#
# Waivers: only the files under perf-waivers/ that this checkout adds or changes
# since <baseline-ref>. A waiver belongs to the change that introduces it.
# Exit code is perflab's: 0 PASS, 1 FAIL, 2 invalid waiver, 3 INCONCLUSIVE, 4 WARN.
# INCONCLUSIVE (runner too noisy) is retried up to three times.
set -uo pipefail
base="$1"
name="$2"
dir="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/baseline-$name"

git worktree add --detach "$dir" "$base" >/dev/null || exit 2

waivers=()
while IFS= read -r f; do
  [ -n "$f" ] && waivers+=(--waiver "$f")
done < <(git diff --name-only --diff-filter=AM "$base" HEAD -- 'perf-waivers/*.json')
echo "baseline: $base ($(git rev-parse --short "$base")); waivers: ${waivers[*]:-none}"

for attempt in 1 2 3; do
  code=0
  perflab compare \
    --baseline-src "$dir" \
    --budgets perf-budgets.ci.json --policy perf-policy.json \
    --rounds 3 --concurrency 8 --seed "$attempt" \
    ${waivers[@]+"${waivers[@]}"} \
    --json "results/ci-$name.json" --md "results/ci-$name.md" \
    --raw "results/ci-$name-raw.json.gz" || code=$?
  [ "$code" -ne 3 ] && exit "$code"
  echo "::warning::runner too noisy to decide (attempt $attempt), re-running"
done
exit 3
