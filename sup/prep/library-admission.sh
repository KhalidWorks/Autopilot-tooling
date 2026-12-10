# LIBRARY_ADMISSION: archive validation | PyYAML@6.0.1 | yaml.safe_load |
#   PyYAML documentation, safe_load, checked 2026-11-26 | sup/prep/library-admission.sh
# LIBRARY_ADMISSION: archive digest | Python@3.12 hashlib | hashlib.sha256 |
#   Python 3.12 Library Reference, hashlib, checked 2026-11-26 | sup/prep/library-admission.sh
phase_a_identity() { # Immutable input bytes, including ignored authority and already-dirty source.
  python3 - "$W" "$@" <<'PYPURITY'
import hashlib, json, os, stat, subprocess, sys
from pathlib import Path
def git(*args):
    return subprocess.check_output(['git', '-c', 'core.fsmonitor=false', *args])
allowed = set(sys.argv[2:])
outputs = ('node_modules','build','dist','coverage','out','.next','.dart_tool','.pub-cache','.pub','.gradle')
paths = set(git('ls-files', '-z', '--cached', '--others', '--exclude-standard').split(b'\0'))
paths.update(git('ls-files', '-z', '--others', '--ignored', '--exclude-standard', '--', '.',
                 *[':(exclude,glob)**/'+d+'/**' for d in outputs],
                 ':(exclude,glob).autopilot/npm-cache/**').split(b'\0'))
inputs = [(os.fsdecode(p), Path(os.fsdecode(p))) for p in sorted(paths) if p and os.fsdecode(p) not in allowed]
for name in ('config', 'config.worktree', 'info/exclude', 'HEAD'):
    inputs.append(('git:'+name, Path(os.fsdecode(git('rev-parse', '--git-path', name).strip()))))
work = Path(sys.argv[1])
inputs.extend(('pilot:'+path.name, path) for path in sorted({*work.glob('*.md'), *work.glob('*.json')}))
inputs.append(('pilot:setup-tree', work/'setup-tree'))
rows = []
for name, path in inputs:
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode): data = os.fsencode(os.readlink(path))
        elif stat.S_ISREG(mode): data = path.read_bytes()
        else: raise ValueError('non-file input: '+name)
        rows.append((name, mode, hashlib.sha256(data).hexdigest()))
    except FileNotFoundError: rows.append((name, 'missing'))
rows.append(('refs', os.fsdecode(git('show-ref', '--head'))))
rows.append(('index', os.fsdecode(git('ls-files', '--stage', '-z')), os.fsdecode(git('ls-files', '-v', '-z'))))
print(hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest())
PYPURITY
}
LA_ARCH=${LA_ARCH:-/home/khalid/work/codex-tasks/libadmit-archive}
la_put() { # <local file> <path relative to LA_ARCH>: the archive always lands on khalidWorks (sknana writes over KW_SSH, like mirror_esc)
  if [ "${BALOOT_HOST:-khalidWorks}" = sknana ]; then
    $KW_SSH "mkdir -p '$LA_ARCH/${2%/*}' && cat > '$LA_ARCH/$2.tmp' && mv -f '$LA_ARCH/$2.tmp' '$LA_ARCH/$2'" < "$1"
  else
    mkdir -p "$LA_ARCH/${2%/*}" && cp "$1" "$LA_ARCH/$2.tmp" && mv -f "$LA_ARCH/$2.tmp" "$LA_ARCH/$2"
  fi
}
la_get() { # 44 = established absent record; all observation/transport errors retain their nonzero status.
  local file="$LA_ARCH/$1"
  if [ "${BALOOT_HOST:-khalidWorks}" = sknana ]; then
    $KW_SSH "test -r '${file%/*}' && test -x '${file%/*}' || exit 1
      if [ ! -e '$file' ] && [ ! -L '$file' ]; then
        exit 44
      fi
      test -f '$file' || exit 45
      cat '$file'" 2>/dev/null
  else
    [ -r "${file%/*}" ] && [ -x "${file%/*}" ] || return 1
    [ -e "$file" ] || [ -L "$file" ] || return 44
    [ -f "$file" ] || return 45
    cat "$file" 2>/dev/null
  fi
}
la_load_pr() { # Establish legacy eligibility explicitly, otherwise retrieve and validate the modern archive.
  local pr=$1 created legacy tc lookup_rc
  LA_TC=""
  LA_LOAD_RESULT=transport-error
  created=$(GH_NOCACHE=1 gh pr view "$pr" -R "$R" --json createdAt --jq .createdAt) || return 1
  legacy=$(python3 - "$created" <<'PYLEGACY'
from datetime import datetime, timezone
import sys
try:
    created = datetime.fromisoformat(sys.argv[1].replace('Z', '+00:00'))
    if created.tzinfo is None:
        raise ValueError('missing timezone')
    print(int(created < datetime(2026, 11, 10, 22, 39, 34, tzinfo=timezone.utc)))
except ValueError:
    sys.exit(1)
PYLEGACY
) || {
    LA_LOAD_RESULT=authority-invalid
    return 1
  }
  la_get "by-pr/$pr" > "$W/libadmit-legacy-mapping"; lookup_rc=$?
  if [ "$legacy" = 1 ] && [ "$lookup_rc" = 44 ]; then
    printf '%s %s pre-lesson-209\n' "$pr" "$created" > "$W/admission-legacy-$pr" || return 1
    LA_LOAD_RESULT=legacy
    return 0
  fi
  if [ "$lookup_rc" = 44 ]; then
    LA_LOAD_RESULT=authority-missing
    return 1
  fi
  if [ "$lookup_rc" = 45 ]; then
    LA_LOAD_RESULT=authority-invalid
    return 1
  fi
  [ "$lookup_rc" = 0 ] || return 1
  tc=$(cat "$W/libadmit-legacy-mapping") || return 1
  if ! [[ "$tc" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
    LA_LOAD_RESULT=authority-invalid
    return 1
  fi
  la_get "$tc/latest.md" > "$W/libadmit-retrieved.md"
  lookup_rc=$?
  if [ "$lookup_rc" = 44 ]; then
    LA_LOAD_RESULT=authority-missing
    return 1
  fi
  if [ "$lookup_rc" = 45 ]; then
    LA_LOAD_RESULT=authority-invalid
    return 1
  fi
  [ "$lookup_rc" = 0 ] || return 1
  la_get "$tc/latest.meta" > "$W/libadmit-retrieved.meta"
  lookup_rc=$?
  if [ "$lookup_rc" = 44 ]; then
    LA_LOAD_RESULT=authority-missing
    return 1
  fi
  if [ "$lookup_rc" = 45 ]; then
    LA_LOAD_RESULT=authority-invalid
    return 1
  fi
  [ "$lookup_rc" = 0 ] || return 1
  python3 - "$tc" "$W/libadmit-retrieved.md" "$W/libadmit-retrieved.meta" <<'PYADMISSION'
import hashlib, sys, yaml
from pathlib import Path
try:
    data = Path(sys.argv[2]).read_bytes()
    meta = yaml.safe_load(Path(sys.argv[3]).read_text())
    if not data or not isinstance(meta, dict) or meta.get('task_code') != sys.argv[1] or meta.get('sha256') != hashlib.sha256(data).hexdigest():
        raise ValueError('admission identity/digest mismatch')
except (OSError, ValueError, yaml.YAMLError):
    sys.exit(1)
PYADMISSION
  if [ "$?" != 0 ]; then
    LA_LOAD_RESULT=authority-invalid
    return 1
  fi
  if ! cp "$W/libadmit-retrieved.md" ".autopilot/$tc-libadmit.md"; then
    return 1
  fi
  LA_TC=$tc
  LA_LOAD_RESULT=modern
}
la_transition_pr() { # Explicit initial admission for adopted or already-verified legacy work.
  local pr=$1 mode=$2 lookup before tc
  LA_TRANSITION_NEW=""
  la_get "by-pr/$pr" > "$W/transition-mapping"; lookup=$?
  if [ "$lookup" = 0 ]; then
    la_load_pr "$pr" || return 1
    if ! cp ".autopilot/$LA_TC-libadmit.md" "$W/libadmit-frozen.md"; then
      LA_LOAD_RESULT=transport-error
      return 1
    fi
    return 0
  fi
  [ "$lookup" = 44 ] || return 1
  case "$mode" in
    adoption) [ "${adopt:-}" = "$pr" ] || return 1 ;;
    legacy) [ -s "$W/admission-legacy-$pr" ] || return 1 ;;
    *) return 1 ;;
  esac
  if [ ! -s .autopilot/task-packet.md ]; then
    # gh refuses --slurp together with --jq; slurp the pages and flatten them here.
    gh api "repos/$R/pulls/$pr/files?per_page=100" --paginate --slurp > "$W/transition-files.json" || return 1
    python3 - "$W/transition-files.json" > .autopilot/task-packet.md <<'PYTRANSITION'
import json, sys
from pathlib import Path
pages = json.loads(Path(sys.argv[1]).read_text())
if not isinstance(pages, list) or any(not isinstance(page, list) for page in pages):
    sys.exit(1)
if any(not isinstance(item, dict) for page in pages for item in page):
    sys.exit(1)
files = [item.get('filename') for page in pages for item in page]
if not isinstance(files, list) or not files or any(not isinstance(p, str) or not p for p in files): sys.exit(1)
print('EXPECTED_FILES: '+json.dumps(files))
print('SAFETY_CHECK: same PR preparation, no edits outside EXPECTED_FILES; focused verification; keep draft.')
PYTRANSITION
    [ "$?" = 0 ] || return 1
  fi
  gh pr view "$pr" -R "$R" --json body --jq .body > .autopilot/pr-body-current.md || return 1
  tc="ADOPT-PR-$pr"; LA_TC=$tc; LA_RB=$(git rev-parse HEAD) || return 1
  printf 'PHASE A: establish admission for future %s work on PR #%s. Read AGENTS.md, .autopilot/task-packet.md, the current body and code. Write ONLY .autopilot/%s-libadmit.md: LIBRARY_ADMISSION entries for the preparation/repair APIs, NONE: with a specific reason, or STATE: DEPENDENCY_REQUEST. No other edits, body updates or commits. This transition does not attest that legacy commits had pre-code admission.\n' "$mode" "$pr" "$tc" > "$W/transition.md"
  before=$(phase_a_identity ".autopilot/$tc-libadmit.md") || return 1
  ISOLATION_FLOW=prep-library EFFORT=medium codex_run "$W/repo" "$W/transition.md" "$W/transition.out"
  [ "$(phase_a_identity ".autopilot/$tc-libadmit.md")" = "$before" ] && [ -s ".autopilot/$tc-libadmit.md" ] || return 1
  ! grep -qE '^\**STATE:|^\**(SCOPE_UPDATE_REQUIRED|LIBRARY_ADMISSION_MISSING):' "$W/transition.out" || return 1
  grep -qE '^(LIBRARY_ADMISSION:|NONE:).+' ".autopilot/$tc-libadmit.md" && ! grep -qE '^STATE:' ".autopilot/$tc-libadmit.md" || return 1
  la_archive "$tc" "$mode-transition" "$pr" || return 1
  printf '%s\n' "$tc" > "$W/transition-mapping"
  la_put "$W/transition-mapping" "by-pr/$pr" || return 1
  cp "$W/libadmit-snap.md" "$W/libadmit-frozen.md" || return 1
  LA_TRANSITION_NEW=1
}
la_transition_hold() { # Failed adoption/legacy migration needs a repairable, per-PR disposition.
  local pr=$1
  { echo "# PR #$pr admission transition failed before implementation"
    echo "Inspect $W/transition.out and the archive/mapping; source work has not been authorized."
    cat "$W/transition.out" 2>/dev/null; } > "$S/repair-notes-$pr.md"
  printf '%s admission-transition %s\n' "$pr" "$S/repair-notes-$pr.md" > "$S/ESCALATE-$pr"
  gh pr edit "$pr" -R "$R" --remove-label autopilot:preparing --add-label autopilot:escalated > /dev/null
  mirror_esc "$pr"; wake_sup "admission-$pr" "PR #$pr needs admission transition recovery: $S/repair-notes-$pr.md"
  log "PR #$pr: admission transition held for recovery; no implementation writer"
  exit 0
}
la_tc() { # TASK_CODE of the claimed item, reduced to a safe path component
  local tc
  tc=$(sed -n 's/^TASK_CODE: *//p' .autopilot/task-packet.md 2>/dev/null | head -1)
  [ -n "$tc" ] || tc=$(sed -n 's/^TASK_CODE: *//p' "${PRIO_TAKEN:-/dev/null}" 2>/dev/null | head -1)
  [ -n "$tc" ] || tc=$(head -1 .autopilot/chosen-item.txt 2>/dev/null | sed 's/^# *//')
  tc=$(printf '%s' "$tc" | tr -c 'A-Za-z0-9._-' '_' | sed 's/^[._]*//; s/_*$//' | cut -c1-80)
  printf '%s' "${tc:-task-$(date -u +%m%d%H%M%S)-s$SLOT}"
}
la_archive() { # <tc> <phase label> [pr]: snapshot .autopilot/<tc>-libadmit.md to the archive; sets LA_SHA LA_AT LA_EPOCH LA_REL
  local snap="$W/libadmit-snap.md"
  cp ".autopilot/$1-libadmit.md" "$snap" || return 1
  LA_EPOCH=$(date +%s); LA_AT=$(date -u -d "@$LA_EPOCH" +%FT%TZ)
  LA_SHA=$(sha256sum "$snap" | cut -d' ' -f1)
  LA_REL="$1/$(date -u -d "@$LA_EPOCH" +%Y%m%dT%H%M%SZ)-libadmit.md"
  printf 'task_code: %s\nphase: %s\nsha256: %s\narchived_utc: %s\narchived_epoch: %s\nhost: %s\nslot: %s\nbranch: %s\nhead_at_archive: %s\npr: %s\n' \
    "$1" "$2" "$LA_SHA" "$LA_AT" "$LA_EPOCH" "${BALOOT_HOST:-khalidWorks}" "$SLOT" "$(git branch --show-current)" "$(git rev-parse HEAD)" "${3:-}" > "$W/libadmit-snap.meta"
  la_put "$snap" "$LA_REL" && la_put "$W/libadmit-snap.meta" "$LA_REL.meta" || return 1
  # read the stored copy back: the archive must hold exactly the bytes whose sha256 is published
  [ "$(la_get "$LA_REL" | sha256sum | cut -d' ' -f1)" = "$LA_SHA" ] || return 1
  la_put "$snap" "$1/latest.md" && la_put "$W/libadmit-snap.meta" "$1/latest.meta"
}
la_publish() { # <pr> <rev before the phase> <scope text> [note]: post the archived record + ordering proof as a PR comment
  local pr=$1 base=$2 fc fce verdict body="$W/libadmit-comment.md"
  git fetch -q origin main 2>/dev/null
  # first commit made after the archive: on the branch, not on main, not before the phase started
  fc=$(git log --reverse --format='%H %cI %ct' HEAD --not "$base" origin/main 2>/dev/null | head -1)
  fce=${fc##* }
  if [ -n "$fc" ] && [ "$LA_EPOCH" -lt "$fce" ]; then verdict="PROVEN: archive time $LA_AT < first commit time $(echo "$fc" | cut -d' ' -f2)"
  else verdict="NOT PROVEN (no later commit found or commit time not after the archive time); treat this record as unverified"; fi
  { echo "## LIBRARY_ADMISSION (pilot-archived before implementation)"
    echo
    echo "Scope: $3. Task code: \`${LA_TC}\`. The pilot ran phase A (write only this artifact), checked that no other file changed, archived it, and only then started the implementation phase."
    echo
    echo "- archive: \`khalidWorks:$LA_ARCH/$LA_REL\` (sidecar \`.meta\`)"
    echo "- sha256: \`$LA_SHA\`"
    echo "- archived (UTC): $LA_AT"
    echo "- first commit after the archive: \`$(echo "$fc" | cut -d' ' -f1)\` committed $(echo "$fc" | cut -d' ' -f2)"
    echo "- ordering: $verdict"
    [ -n "${4:-}" ] && { echo; echo "$4"; }
    echo
    echo '````text'; head -c 60000 "$W/libadmit-snap.md"; echo; echo '````'
    echo; echo '---'; echo '_Generated by [Claude Code](https://claude.ai/code)_'; } > "$body"
  if [ -n "${INITIAL_JOB:-}" ]; then
    # The same task/hash identifies a lost comment response across prep ticks.
    printf '\n<!-- initial-admission:%s:%s -->\n' "$LA_TC" "$LA_SHA" >> "$body"
    gh api "repos/$R/issues/$pr/comments?per_page=100" --paginate --slurp > "$W/libadmit-comments.json" || return 1
    local existing
    existing=$(python3 - "$W/libadmit-comments.json" "$body" <<'PYADMISSION'
import json,sys
from pathlib import Path
body=Path(sys.argv[2]).read_text();marker=body.splitlines()[-1]
matches=[c for page in json.loads(Path(sys.argv[1]).read_text()) for c in page if marker in c['body']]
if len(matches)>1 or any(c['body']!=body for c in matches):sys.exit(1)
print('present' if matches else '')
PYADMISSION
    ) || return 1
    [ "$existing" != present ] || return 0
    # An uncertain POST is reconciled on the next bounded attempt, never reposted here.
    lease_publish gh pr comment "$pr" -R "$R" --body-file "$body"
    return $?
  fi
  if lease_publish gh pr comment "$pr" -R "$R" --body-file "$body" > /dev/null 2>&1 || { sleep 20; lease_publish gh pr comment "$pr" -R "$R" --body-file "$body" > /dev/null 2>&1; }; then
    log "PR #$pr: LIBRARY_ADMISSION record published ($3; sha256 ${LA_SHA:0:12}; $verdict)"
  else
    log "PR #$pr: publishing the LIBRARY_ADMISSION comment FAILED; archive $LA_ARCH/$LA_REL"
  fi
}
la_stop() { # <reason>: phase A broke its rule -> no code; a priority task goes back to its queue (max 2), else to the supervisor
  local src=${PRIO_TAKEN:-${PRIO_FILE:-}} rq ev="$S/libadmit-stop-$(date -u +%m%d%H%M%S)-s$SLOT.md"
  { echo "# Phase A (LIBRARY_ADMISSION) stopped, $(date -u +%FT%TZ), slot $SLOT, task ${LA_TC:-?}"; echo "$1"; echo; git status --porcelain --untracked-files=all | head -40; } > "$ev"
  log "library admission phase A failed for ${LA_TC:-?}: $1; no code written (evidence $ev)"
  if [ -n "$src" ] && [ -s "$src" ]; then
    rq=$(packet_control "$src" | sed -n 's/^REQUEUED: *\([0-9]*\).*/\1/p' | head -1); rq=${rq:-0}
    if [ "$rq" -lt 2 ]; then
      { head -1 "$src"; echo "REQUEUED: $((rq + 1))"; tail -n +2 "$src" | grep -v '^REQUEUED:'; } | queue_publish "$(rq_dir "$src")/00-requeued-$(date -u +%m%d%H%M%S)-s$SLOT.md"
      log "priority task re-queued after the phase A failure (attempt $((rq + 1)) of 2)"
    else
      { cat "$src"; echo; cat "$ev"; } > "$S/ESCALATE-notask-$(date -u +%m%d%H%M%S)-s$SLOT"; log "phase A failed again for this priority task; escalated to supervisor"
    fi
  fi
  exit 0
}
