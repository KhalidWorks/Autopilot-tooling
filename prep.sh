#!/bin/bash
# Direct landed invocations must acquire the same runtime mounts as services.
case "$(readlink -f "${BASH_SOURCE[0]}")" in
  */generations/*/baloot-autopilot3/*)
    [ "${BASH_SOURCE[0]}" != "$0" ] || exec python3 -B "$(dirname "$(readlink -f "$0")")/sup/landed_entry.py" "$0" "$@" ;;
esac
# Capture one verified code generation before loading any helper.
_code_root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
if [ -z "${AP3_LANDED_GENERATION:-}" ] && [ -f "$_code_root/codex-tasks/.ap3-current.json" ] && [[ "$0" != */.ap3-generations/* ]]; then
  exec python3 "$(dirname -- "${BASH_SOURCE[0]}")/sup/code_generation.py" "$_code_root" prep.sh "$@"
fi
# Shadow is a nonexecuting preview until every state and cross-host writer can
# share a private root. Return before snapshots, queue claims or archive writes.
if [ "${BALOOT2_SHADOW:-1}" != 0 ]; then
  printf '%s\n' 'prep preview: live state and cross-host actions disabled'
  exit 0
fi
# Pin and syntax-check the complete explicit closure before loading any helper.
_prep_entry=$(readlink -f "${BASH_SOURCE[0]}") || exit 1
# Hold the source directory before bootstrap reads; children inherit the lease.
exec {PREP_SNAPSHOT_FD}< "$(dirname "$_prep_entry")" || exit 1
flock -s "$PREP_SNAPSHOT_FD" || exit 1
_prep_code_origin=/home/khalid/work/baloot-autopilot3
_prep_root=$(python3 -B - "$_prep_entry" "$_prep_code_origin" <<'PREP_SNAPSHOT'
import hashlib, json, sys
from pathlib import Path
try:
    entry = Path(sys.argv[1])
    manifest_raw = (entry.parent / 'sup/prep/closure.json').read_bytes()
    if hashlib.sha256(manifest_raw).hexdigest() != '9b5b7fbbc0e3382f1f61f483d94ae1d08b6687096f1a389368f1f506c51e878b':
        raise ValueError('closure manifest digest mismatch')
    name = 'sup/prep/snapshot.py'
    path = entry.parent / name
    if not path.stat().st_mode & 0o444:
        raise ValueError('unreadable snapshot bootstrap')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != json.loads(manifest_raw)['files'][name]:
        raise ValueError('snapshot bootstrap digest mismatch')
    exec(compile(raw, str(path), 'exec'))
except Exception as error:
    print('prep snapshot refused: ' + str(error), file=sys.stderr)
    sys.exit(1)
PREP_SNAPSHOT
) || exit 1
if [ "$_prep_entry" != "$_prep_root/prep.sh" ]; then
  BALOOT_SNAPSHOT="$_prep_root/prep.sh" exec bash "$_prep_root/prep.sh" "$@"
  echo 'snapshot exec failed; refusing live execution' >&2; exit 1
fi
. "$_prep_root/sup/prep/snapshot.sh"
source "$PREP_SOURCE_ROOT/sup/patch-id.sh"
. "$PREP_SOURCE_ROOT/sup/prep/runtime.sh"
. "$PREP_SOURCE_ROOT/sup/prep/guidance.sh"
. "$PREP_SOURCE_ROOT/sup/prep/primary-evidence.sh"
. "$PREP_SOURCE_ROOT/sup/prep/repair-rounds.sh"
. "$PREP_SOURCE_ROOT/sup/prep/author-selfcheck.sh"
. "$PREP_SOURCE_ROOT/sup/prep/premerge-runtime.sh"
. "$PREP_SOURCE_ROOT/sup/prep/packet-admission.sh"
. "$PREP_SOURCE_ROOT/sup/prep/packet-reservation.sh"
. "$PREP_SOURCE_ROOT/sup/prep/mirror-escalation.sh"
. "$PREP_SOURCE_ROOT/sup/prep/startup.sh"
. "$PREP_SOURCE_ROOT/sup/prep/postgres.sh"
. "$PREP_SOURCE_ROOT/sup/prep/load-admission.sh"
. "$PREP_SOURCE_ROOT/sup/prep/review.sh"
. "$PREP_SOURCE_ROOT/sup/prep/docs.sh"
. "$PREP_SOURCE_ROOT/sup/prep/incidents.sh"
. "$PREP_SOURCE_ROOT/sup/prep/writer-admission.sh"
. "$PREP_SOURCE_ROOT/sup/prep/writer-verification.sh"
. "$PREP_SOURCE_ROOT/sup/prep/repair-exit.sh"
. "$PREP_SOURCE_ROOT/sup/prep/workload-admission.sh"
. "$PREP_SOURCE_ROOT/sup/prep/publication.sh"
. "$PREP_SOURCE_ROOT/sup/prep/wake-supervisor.sh"
. "$PREP_SOURCE_ROOT/sup/prep/claims.sh"
owner_grant() { # Central claim-held owner action: operation, PR, exact head/checkpoint, allowance cap (scope uses empty bindings).
  local -a runner=(python3 -)
  local state=$S
  if [ "${BALOOT_HOST:-khalidWorks}" = sknana ]; then runner=($KW_SSH python3 -); state=$KW_S; fi
  "${runner[@]}" "$D/sup" "$state" "$R" "$1" "$2" "$3" "$4" \
    "${BALOOT_OWNER_LEDGER:-/home/khalid/work/codex-tasks/claude-ledger.md}" \
    "${OWNER_CHAIN:-/home/khalid/work/codex-tasks/owner-answers.chain.tsv}" "${CLAIM_GENERATION:-}" "${5:-}" "${6:-}" "${7:-}" <<'PYGRANT'
import fcntl, hashlib, json, os, re, sys
from pathlib import Path, PurePosixPath
sys.path.insert(0, sys.argv[1])
from plan_owner import Owner, PAIR, AFFIRM
state, repo, operation, pr, binding, cap, ledger, chain, generation, result, branch, bundle_digest = sys.argv[2:]
try:
    verify_only=operation=='verify-squash'
    if verify_only:operation='squash'
    if operation not in {'squash', 'continue', 'scope'} or not pr.isdecimal(): raise ValueError('invalid owner action')
    state = Path(state)
    marker = state / ({'squash': 'squash-', 'continue': 'owner-continue-', 'scope': 'owner-scope-'}[operation]+pr)
    with (state/'.claimlock.mutex').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if operation == 'scope' and not marker.exists() and not marker.is_symlink():
            print(json.dumps({'paths': []})); sys.exit(0)
        if marker.is_symlink() or not marker.is_file(): raise ValueError('regular grant record required')
        raw = marker.read_bytes(); record = json.loads(raw)
        if not isinstance(record, dict) or record.get('operation') != operation or record.get('repo') != repo or type(record.get('pr')) is not int or record['pr'] != int(pr):
            raise ValueError('grant repository/PR/action mismatch; migrate legacy markers through verified owner evidence')
        if operation == 'squash':
            if record.get('head') != binding or len(binding) != 40 or any(c not in '0123456789abcdef' for c in binding): raise ValueError('grant is not for the current published head')
            question = f'Squash published history for {repo} #{pr} head={binding}?'
            subject = question
            ceiling = binding
        elif operation == 'scope':
            paths = record.get('paths')
            def canonical(p):
                return (isinstance(p, str) and p not in {'', '.'} and not PurePosixPath(p).is_absolute()
                        and str(PurePosixPath(p)) == p and '..' not in PurePosixPath(p).parts
                        and not any(c in p for c in '*?[]\\') and not any(ord(c) < 32 or ord(c) == 127 for c in p))
            if repo != 'Khalid9814/baloot-platform' or not isinstance(paths, list) or not paths or not all(canonical(p) for p in paths) or len(set(paths)) != len(paths):
                raise ValueError('exact canonical repository-relative scope paths required')
            if not isinstance(record.get('evidence_url'), str) or not re.fullmatch(r'ledger:[^#]+#L[1-9][0-9]*', record['evidence_url']):
                raise ValueError('scope evidence must pin a chained owner ledger line')
            subject = f'Add to EXPECTED_FILES for {repo} #{pr}:'
            question = subject+' '+json.dumps(sorted(paths))+'?'
            ceiling = json.dumps(record)
        else:
            from owner_continuation import verify_grant
            from pr_lifecycle import load
            lifecycle=load(state,int(pr))
            identity,ceiling=verify_grant(state,int(pr),int(binding),int(cap),lifecycle.get('incident_sha256',''),repo)
            checkpoint,allowance=record['checkpoint'],record['allowance']
        if operation in {'squash','scope'}:
            owner = Owner({}, Path(ledger).read_text, Path(chain).read_text, state=state)
            blocks = [b for _, b in owner.blocks()]
            block = owner.block(record['evidence_url']); pair = PAIR.fullmatch(block)
            if not pair or pair[2] != question or pair[3].strip().rstrip('.!،').lower() not in AFFIRM: raise ValueError('no verified positive owner action')
            # A later decision bound to this PR/incident supersedes the grant.
            # Unknown wording is ambiguous authority, never permission to preserve
            # an earlier yes. Explicitly different repository/PR identities remain
            # independent; this does not depend on recognizing a cancellation verb.
            def same_action(later):
                question_part = later.split('Answer verbatim:', 1)[0]
                if subject in question_part: return True
                # Scope decisions have their own subject; unrelated actions for
                # the same PR do not retire an approved EXPECTED_FILES set.
                if operation == 'scope': return False
                if record['evidence_url'] in question_part: return True
                if operation == 'squash' and binding in question_part: return True
                if not re.search(r'#'+re.escape(pr)+r'(?![0-9])', question_part): return False
                explicit_repos = re.findall(r'([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\s+#'+re.escape(pr)+r'(?![0-9])', question_part)
                return not explicit_repos or repo in explicit_repos
            if any(same_action(later) for later in blocks[blocks.index(block)+1:]): raise ValueError('owner grant superseded')
            identity = hashlib.sha256(block.encode()).hexdigest()
        if verify_only:
            print(ceiling);sys.exit(0)
        directory = state/'owner-grants'
        if directory.is_symlink(): raise ValueError('symlink grant receipt directory')
        receipt = directory/f'{operation}-{pr}-{identity}.json'
        if receipt.is_symlink(): raise ValueError('symlink grant receipt')
        if operation=='squash' and generation:
            if (state/f'claimlock-{pr}'/'generation').read_text().strip()!=generation:raise ValueError('stale squash authorization lease')
            if result:
                import subprocess
                bundle=state/f'pending-squash-{pr}.bundle'
                if not re.fullmatch('[0-9a-f]{40}',result) or not re.fullmatch('[0-9a-f]{64}',bundle_digest) or hashlib.sha256(bundle.read_bytes()).hexdigest()!=bundle_digest:raise ValueError('exact retained squash result required')
                refs=subprocess.run(['git','bundle','list-heads',str(bundle),'refs/pilot/pending-squash'],capture_output=True,text=True,timeout=30,check=True).stdout.split()
                if refs!=[result,'refs/pilot/pending-squash']:raise ValueError('bundle does not retain the approved result')
                from pending_squash import prepare
                prepare(state,int(pr),binding,result,generation,branch,identity,dict(path=str(bundle),sha256=bundle_digest))
        if receipt.exists():
            saved = json.loads(receipt.read_bytes())
            if saved != record: raise ValueError('owner receipt changed')
            if operation=='squash':
                pending=state/f'pending-squash-{pr}.json'
                if not generation or not pending.exists():raise ValueError('owner action already reserved; no retained result to resume')
                previous=json.loads(pending.read_text())
                if previous.get('phase')!='pending' or previous.get('grant')!=identity or previous.get('old_head')!=binding:raise ValueError('squash authority already completed or differs')
        else:
            if operation == 'continue' and checkpoint != int(binding): raise ValueError('first consumption must match the actual checkpoint')
            if marker.read_bytes() != raw: raise ValueError('grant changed during verification')
            directory.mkdir(exist_ok=True)
            with receipt.open('x') as stream:
                json.dump(record, stream, sort_keys=True); stream.flush(); os.fsync(stream.fileno())
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try: os.fsync(fd)
            finally: os.close(fd)
        if operation == 'continue':
            from pr_lifecycle import apply_locked
            apply_locked(state,int(pr),'continue',grant=identity)
        # Squash marker remains pending until exact-result remote publication.
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
        print(ceiling)
except Exception as error:
    print(f'owner action refused: {error}', file=sys.stderr)
    sys.exit(1)
PYGRANT
}
. "$PREP_SOURCE_ROOT/sup/prep/owner-grants.sh"
. "$PREP_SOURCE_ROOT/sup/prep/library-admission.sh"
. "$PREP_SOURCE_ROOT/sup/prep/select-work.sh"
. "$PREP_SOURCE_ROOT/sup/prep/clone.sh"
. "$PREP_SOURCE_ROOT/sup/prep/setup.sh"
. "$PREP_SOURCE_ROOT/sup/prep/initial-publication.sh"
. "$PREP_SOURCE_ROOT/sup/prep/recover-publication.sh"
. "$PREP_SOURCE_ROOT/sup/prep/repair-existing.sh"
. "$PREP_SOURCE_ROOT/sup/prep/adopt-existing.sh"
. "$PREP_SOURCE_ROOT/sup/prep/select-task.sh"
. "$PREP_SOURCE_ROOT/sup/prep/implement-task.sh"
. "$PREP_SOURCE_ROOT/sup/prep/publish-task.sh"
