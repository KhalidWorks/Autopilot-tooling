#!/bin/bash
# Local full qualification of a low-risk baloot-pilot-tooling PR on the supervisor host, with the same steps as
# hosted pilot-qualification (provision --local, complete selftest, connected E2E) inside the repository's
# own isolation wrapper. One run at a time, low priority. Usage: local_qual.sh <PR number>
#
# Owner decision 2026-11-17 (#109): only a PR whose every changed path is a test under sup/tests/ or Markdown
# under docs/ may use this tier, and it must not touch sealed records, .github/, runtime code or units.
# Owner decision F-1: the result is published as the `pilot-gate` commit status through the dedicated App
# (sup/ci/gate_status.py) on the exact qualified head. This file must run from a clean checkout of current main.
set -uo pipefail
PR=${1:?PR number required}
[[ "$PR" =~ ^[1-9][0-9]*$ ]] || { echo "invalid PR number"; exit 2; }
REPO_SLUG=KhalidWorks/Autopilot-tooling
REPO=https://github.com/$REPO_SLUG
Q=${PILOT_QUAL_ROOT:-$HOME/work/suknana-sup-qual}
CODEX_DIR=${PILOT_QUAL_CODEX:-$Q/codex-0.172.0}
TRUSTED=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# The App key must stay under $HOME/.config, which the isolation wrapper masks from candidate tests.
unset PILOT_GATE_DIR
main_sha=$(gh api "repos/$REPO_SLUG/commits/main" --jq .sha) || exit 2
[ "$(git -C "$TRUSTED" rev-parse HEAD 2>/dev/null)" = "$main_sha" ] && [ -z "$(git -C "$TRUSTED" status --porcelain --ignored)" ] \
  || { echo "run from a clean checkout of current main ($main_sha)"; exit 2; }
mkdir -p "$Q"
exec 9>"$Q/.lock"; flock -n 9 || { echo "another local qualification is running"; exit 3; }
pr_identity() { gh api "repos/$REPO_SLUG/pulls/$PR" --jq '.head.sha+" "+.base.sha+" "+.state+" "+(.draft|tostring)+" "+.base.ref'; }
info=$(pr_identity) || exit 2
read -r HEAD_SHA BASE_SHA PR_STATE PR_DRAFT BASE_REF <<<"$info"
[[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ && "$BASE_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid PR identity"; exit 2; }
[ "$PR_STATE" = open ] && [ "$PR_DRAFT" = false ] && [ "$BASE_REF" = main ] || { echo "PR #$PR must be open, ready and based on main"; exit 2; }

W=$Q/pr$PR-${HEAD_SHA:0:12}; rm -rf "$W"; mkdir -p "$W/logs"
T=$W/tree; R=$W/root
git clone -q "$REPO" "$T" && git -C "$T" fetch -q origin "pull/$PR/head" && git -C "$T" checkout -q --detach "$HEAD_SHA" \
  && git -C "$T" cat-file -e "$BASE_SHA^{commit}" && git -C "$T" cat-file -e "$main_sha^{commit}" \
  || { echo "could not check out the exact head, base and current main"; exit 2; }

# Classify the qualified head against current main (not the PR's possibly stale base), renames split into
# delete+add, so every host-side file outside the low-risk paths must equal current main (fail closed).
files=$(git -C "$T" diff --no-renames --name-only "$main_sha" "$HEAD_SHA") || exit 2
[ -n "$files" ] || { echo "empty diff"; exit 2; }
sealed=$(python3 -I -c 'import json,sys
for c in sys.argv[1:]:
    print("\n".join(json.load(open(c))["files"]))' "$TRUSTED/sup/prep/closure.json" "$TRUSTED/sup/baloot/closure.json") || exit 2
while IFS= read -r path; do
  case "$path" in
    sup/tests/runtime-entry-inventory.json) echo "not low-risk: $path is frozen"; exit 4 ;;
    sup/tests/*) ;;
    docs/*.md) ;;
    *) echo "not low-risk: $path needs hosted pilot-qualification"; exit 4 ;;
  esac
  if printf '%s\n' "$sealed" | grep -qxF -- "$path"; then echo "not low-risk: $path is sealed"; exit 4; fi
done <<<"$files"

FINAL=
post() { # bounded retry; the status is evidence only, never authority
  local i; for i in 1 2 3; do python3 -I -B "$TRUSTED/sup/ci/gate_status.py" "$HEAD_SHA" "$1" "$2" && return 0; sleep $((i * 5)); done
  return 1
}
# Once pending is published, every exit (error, signal, failed final post) leaves an `error` state, never pending.
on_exit() { [ -n "$FINAL" ] || post error "local qualification interrupted" || echo "pilot-gate error status could not be published; pending remains" >&2; }
trap on_exit EXIT; trap 'exit 130' INT TERM HUP
post pending "local qualification running on the supervisor host" || exit 5

export PYTHONDONTWRITEBYTECODE=1 TRUSTED_PR_BASE=$BASE_SHA CANDIDATE_SHA=$HEAD_SHA PILOT_SIZE_GIT_ROOT=$T
unset GIT_DIR GIT_WORK_TREE PYTHONPATH PYTHONHOME
start=$(date +%s)
rc_p=0; rc_s=-; rc_e=-
( export PATH=/usr/bin:/bin:/usr/sbin:/sbin
  bash "$T/sup/ci/provision.sh" --local "$T" "$R" "$CODEX_DIR" ) > "$W/logs/provision.log" 2>&1 || rc_p=$?
if [ "$rc_p" = 0 ]; then
  ( source "$R/env.sh"; export PILOT_TEST_LOG_DIR=$W/logs/selftest
    timeout --signal=TERM --kill-after=15s 100m bash "$PILOT_TREE/sup/selftest.sh" ) > "$W/logs/selftest.log" 2>&1; rc_s=$?
  # Enter isolation before any candidate-controlled launcher runs: sup/tests/e2e/run.sh is low-risk-editable,
  # sup/test-isolated.sh is not (sup/selftest.sh is not under sup/tests/ either and isolates itself first).
  ( source "$R/env.sh"; export PILOT_TEST_LOG_DIR=$W/logs/e2e
    bash "$PILOT_TREE/sup/test-isolated.sh" bash "$PILOT_TREE/sup/tests/e2e/run.sh" "$PILOT_TREE" ) > "$W/logs/e2e.log" 2>&1; rc_e=$?
fi
{
  echo "pr=$PR head=$HEAD_SHA base=$BASE_SHA"
  echo "provision=$rc_p selftest=$rc_s e2e=$rc_e seconds=$(( $(date +%s) - start ))"
  tail -3 "$W/logs/provision.log"
  grep -aE '^Ran [0-9]+ tests|^(OK|FAILED)|^FAIL |PASS|FAILED' "$W/logs/selftest.log" "$W/logs/e2e.log" 2>/dev/null | tail -20
} > "$W/summary.txt"
rm -rf "$R"
# The head must not have moved while it was qualified; a moved PR gets `error`, never a result.
[ "$(pr_identity | cut -d' ' -f1)" = "$HEAD_SHA" ] || { echo "PR head moved during qualification"; exit 6; }
if [ "$rc_p" = 0 ] && [ "$rc_s" = 0 ] && [ "$rc_e" = 0 ]; then
  echo "LOCAL QUALIFICATION PASS" >> "$W/summary.txt"; cat "$W/summary.txt"
  post success "local full qualification passed (selftest + E2E)" && FINAL=1
else
  echo "LOCAL QUALIFICATION FAIL" >> "$W/summary.txt"; cat "$W/summary.txt"
  post failure "local qualification failed: provision=$rc_p selftest=$rc_s e2e=$rc_e" && FINAL=1
  exit 1
fi
[ -n "$FINAL" ] || exit 5
