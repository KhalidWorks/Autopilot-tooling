#!/usr/bin/env python3
"""Owner-approved queue identities, outside the frozen plan; never merge grants.

Only `add`, `replace` and `replace_many` write approved-queue-tasks.tsv. Producers and consumers verify
all rows from source bytes on every call. A bad row poisons the overlay instead
of disappearing and allowing an otherwise ambiguous identity to resolve.
"""
# Direct landed CLI invocations re-attest before executing a writer.
if __name__ == '__main__':
    from pathlib import Path as _AP3Path
    if any(p.name == 'generations' for p in _AP3Path(__file__).resolve().parents):
        import sys as _ap3_sys
        _ap3_sys.path.insert(0, str(_AP3Path(__file__).resolve().parent))
        from landed_entry import fence as _ap3_fence
        _ap3_fence(__file__)
import argparse
from collections import namedtuple
import csv
import io
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile

from plan_owner import CHAIN, Owner
from plan_records import sha

NAME = 'approved-queue-tasks.tsv'
AUDIT = 'approved-queue-tasks.audit.jsonl'
DECISION_KEY = 'APPROVED-QUEUE-REGISTRY'
DECISION_REF = 'ledger:2026-11-12T06:58:41Z#L2742'
DECISION_BLOCK = ('- 2026-11-12T06:58:41Z OWNER chat APPROVED-QUEUE-REGISTRY Question: '
                  '«نسوي سجل للمهام اللي اعتمدتها من الطابور، عشان البوابات تقبل دمجها؟» Answer verbatim: «نعم»')
CODE = r'[A-Z0-9][A-Z0-9._-]*'
# Versioned, fixed-arity records use only stdlib in isolated audit replay.
Row = namedtuple('Row', 'code packet packet_sha256 owner_url owner_sha256 owner_chain_sha256 '
                       'decision_url decision_sha256 decision_chain_sha256')
HEADER = ['#approved-queue-tasks-v1', *Row._fields]


def encode(entries):
    text = io.StringIO(newline='')
    writer = csv.writer(text, delimiter='\t', lineterminator='\n')
    writer.writerow(HEADER)
    for e in entries:
        writer.writerow([e['code'], e['packet'], e['packet_sha256'],
                         *[e[k][f] for k in ('owner', 'decision')
                           for f in ('evidence_url', 'evidence_sha256', 'chain_sha256')]])
    return text.getvalue().encode()


def receipt(owner, reference):
    # Owner.block verifies the complete chain against the live ledger and seed.
    block = owner.block(reference)
    plan = owner.plan
    if 'owner_answers_chain_seed' not in plan.get('execution_policy', {}):
        plan = CHAIN.seed_plan(owner.chain())
    rows = CHAIN.inventory(owner.ledger(), plan)
    matches = [r for r in rows if json.loads(r[4]) == block and reference.endswith('#L' + r[1].split('-')[0])]
    if len(matches) != 1: raise ValueError('owner reference must name one exact chained ledger line')
    return dict(evidence_url=reference, evidence_sha256=sha(block.encode()), chain_sha256=matches[0][3])


def packet(provider, name, code):
    path = Path(name)
    if path.is_absolute() or str(path) != name or '..' in path.parts:
        raise ValueError('queue packet must be an exact state-relative path')
    root = provider.state
    if not (root/path).resolve().is_relative_to(root.resolve()): raise ValueError('queue packet escapes state')
    if any((root/Path(*path.parts[:i])).is_symlink() for i in range(1, len(path.parts)+1)):
        raise ValueError('symlinked queue packet')
    if not (len(path.parts) == 2 and path.parts[0] in ('priority-queue', 'dedicated-queue', 'deferred') and path.suffix == '.md' or
            len(path.parts) == 1 and re.fullmatch(r'priority-task(?:\.(?:taken|inflight)-[A-Za-z0-9_-]+)?\.md', name)):
        raise ValueError('not a queue or retained queue packet')
    raw = provider.file(root/path)
    text = raw.decode('utf-8')
    if re.findall(r'^TASK_CODE:[^\n]*$', text, re.M) != ['TASK_CODE: ' + code]:
        raise ValueError('packet must name exactly one exact task code')
    return raw


def dependencies(text, plan):
    result = []
    for field in ('GATE-MERGED', 'GATE-TASK-MERGED'):
        values = re.findall('^' + field + r':([^\n]*)$', text, re.M)
        if len(values) > 1: raise ValueError('duplicate queue dependency field')
        for value in values[0].split() if values else []:
            if field == 'GATE-MERGED':
                if not re.fullmatch(r'[1-9][0-9]*', value): raise ValueError('invalid queue PR dependency')
                result.append('merged:#' + value)
            else:
                if not re.fullmatch(CODE, value): raise ValueError('invalid queue task dependency')
                result.append(value if value in {s['slice_id'] for s in plan['slices']} else 'EXT:' + value)
    return result


def scope(provider, entry, raw, required=False):
    from plan_evidence import Provider
    from plan_pr import exact_scope
    text = raw.decode()
    paths = Provider.packet_paths(provider, entry['code'], packet_raw=raw)
    citations = re.findall(r'^SCOPE_OWNER_APPROVAL:([^\n]*)$', text, re.M)
    if required or citations:
        if citations != [' ' + entry['owner']['evidence_url']]:
            raise ValueError('packet must cite exactly its scope owner approval')
        if len(re.findall(r'^EXPECTED_FILES:', text, re.M)) != 1:
            raise ValueError('packet must have exactly one EXPECTED_FILES field')
        if not exact_scope(paths): raise ValueError('replacement needs an exact nonempty EXPECTED_FILES JSON list')
        provider.owner.approved(entry['code'], dict(entry['owner'], kind='QUEUE-SCOPE', expected_files=paths))
    else:
        provider.owner.approved(entry['code'], entry['owner'])
    return paths


def verify(provider, data):
    result = {}
    adopted = {s['slice_id'] for s in provider.plan['slices']} | set(provider.plan.get('ext_sources', {}))
    for entry in data:
        code = entry['code']
        if not re.fullmatch(CODE, code): raise ValueError('invalid queue task code')
        if code in result or code in adopted: raise ValueError('duplicate queue task identity: ' + code)
        raw = packet(provider, entry['packet'], code)
        if sha(raw) != entry['packet_sha256']: raise ValueError('queue packet sha256 mismatch: ' + code)
        for field in ('owner', 'decision'):
            if receipt(provider.owner, entry[field]['evidence_url']) != entry[field]:
                raise ValueError('queue ' + field + ' chain receipt mismatch')
        paths = scope(provider, entry, raw)
        decision = provider.owner.block(entry['decision']['evidence_url'], entry['decision']['evidence_sha256'])
        if decision != DECISION_BLOCK: raise ValueError('missing exact registry owner decision')
        provider.owner.current(DECISION_KEY, entry['decision'], decision, {})
        result[code] = dict(slice_id=code, objective=code, depends_on=dependencies(raw.decode(), provider.plan),
                            expected_files=paths, queue_registered=True)
    return result


def load(provider):
    raw = provider.file(provider.state/NAME, missing=encode([]))
    try:
        rows = csv.reader(io.StringIO(raw.decode('utf-8'), newline=''), delimiter='\t', strict=True)
        if next(rows, None) != HEADER: raise ValueError('invalid queue registry header/version')
        result = []
        for cells in rows:
            r = Row._make(cells)
            result.append(dict(code=r.code, packet=r.packet, packet_sha256=r.packet_sha256,
                               owner=dict(evidence_url=r.owner_url, evidence_sha256=r.owner_sha256,
                                          chain_sha256=r.owner_chain_sha256),
                               decision=dict(evidence_url=r.decision_url, evidence_sha256=r.decision_sha256,
                                             chain_sha256=r.decision_chain_sha256)))
        return result
    except (csv.Error, TypeError) as exc:
        raise ValueError('malformed queue registry record: ' + str(exc)) from exc


def tasks(provider):
    return verify(provider, load(provider))


def add(provider, code, packet_path, owner_reference, decision_reference=DECISION_REF):
    """Append only verified entries; no owner-ledger writes and no plan mutation."""
    return publish(provider, code, packet_path, owner_reference, decision_reference, replacing=False)


def replace(provider, code, packet_path, owner_reference, decision_reference=DECISION_REF):
    """Replace one row using a NEW retained scope-approved packet; audit first."""
    return publish(provider, code, packet_path, owner_reference, decision_reference, replacing=True)


def publish(provider, code, packet_path, owner_reference, decision_reference, replacing):
    root = provider.state
    # Serialize producers and atomically publish complete registry bytes.
    fd = os.open(root/'.approved-queue-tasks.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = Path(packet_path).absolute().relative_to(root.absolute())
        raw = packet(provider, str(path), code)
        entry = dict(code=code, packet=str(path), packet_sha256=sha(raw),
                     owner=receipt(provider.owner, owner_reference), decision=receipt(provider.owner, decision_reference))
        data = load(provider)
        old = None
        if replacing:
            matches = [i for i, row in enumerate(data) if row['code'] == code]
            if len(matches) != 1: raise ValueError('replace needs exactly one existing registry row')
            index = matches[0]; old = data[index]
            if old['packet'] == str(path) or not re.fullmatch(r'priority-task\.taken-[A-Za-z0-9_-]+\.md', str(path)):
                raise ValueError('replacement must use a new retained taken packet')
            # The old owner's receipt is normally superseded by scope approval.
            # Retire that row verbatim; all other rows must still verify fully.
            verify(provider, data[:index] + data[index+1:])
            scope(provider, entry, raw, required=True)
            data[index] = entry
        else:
            verify(provider, data)
            data.append(entry)
        verify(provider, data)
        if replacing:
            # An intent may survive a failed/crashed publish. The registry bytes
            # decide whether it took effect; old/new rows and digests are retained.
            audit = dict(action='replace-intent', old=old, new=entry,
                         old_registry_sha256=sha(provider.file(root/NAME)), new_registry_sha256=sha(encode(data)))
            audit_fd = os.open(root/AUDIT, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(audit_fd, 'a') as f:
                f.write(json.dumps(audit, sort_keys=True) + '\n'); f.flush(); os.fsync(f.fileno())
        with tempfile.NamedTemporaryFile(dir=root, prefix='.queue-registry-', delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(encode(data)); f.flush(); os.fsync(f.fileno())
                tmp.replace(root/NAME)
            finally: tmp.unlink(missing_ok=True)
    return entry


def replace_many(provider, items, decision_reference=DECISION_REF):
    """Replace several rows in one locked publish with one audited intent.

    Each item is (code, packet_path, owner_reference) and follows the same rules
    as `replace`. Rows that block one another can only be fixed together.
    """
    items = list(items)
    codes = [item[0] for item in items]
    if not codes:
        raise ValueError('replace-set needs at least one row')
    if len(set(codes)) != len(codes):
        raise ValueError('replace-set codes must be distinct')
    root = provider.state
    fd = os.open(root/'.approved-queue-tasks.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        decision = receipt(provider.owner, decision_reference)
        data = load(provider)
        changes = []
        for code, packet_path, owner_reference in items:
            changes.append(replacement(provider, data, code, packet_path, owner_reference, decision))
        replaced = {change[0] for change in changes}
        # Retire every replaced row verbatim; all other rows must still verify fully.
        verify(provider, [row for i, row in enumerate(data) if i not in replaced])
        for index, _old, entry, raw in changes:
            scope(provider, entry, raw, required=True)
            data[index] = entry
        verify(provider, data)
        # As for `replace`, the registry bytes decide whether a retained intent took effect.
        audit = dict(action='replace-set-intent', old=[change[1] for change in changes],
                     new=[change[2] for change in changes],
                     old_registry_sha256=sha(provider.file(root/NAME)), new_registry_sha256=sha(encode(data)))
        append_audit(root, audit)
        write_registry(root, encode(data))
    return [change[2] for change in changes]


def replacement(provider, data, code, packet_path, owner_reference, decision):
    """Return (index, old row, new row, packet bytes) for one replace-set item."""
    path = Path(packet_path).absolute().relative_to(provider.state.absolute())
    raw = packet(provider, str(path), code)
    entry = dict(code=code, packet=str(path), packet_sha256=sha(raw),
                 owner=receipt(provider.owner, owner_reference), decision=dict(decision))
    matches = [i for i, row in enumerate(data) if row['code'] == code]
    if len(matches) != 1:
        raise ValueError('replace needs exactly one existing registry row: ' + code)
    old = data[matches[0]]
    taken = re.fullmatch(r'priority-task\.taken-[A-Za-z0-9_-]+\.md', str(path))
    if old['packet'] == str(path) or not taken:
        raise ValueError('replacement must use a new retained taken packet: ' + code)
    return matches[0], old, entry, raw


def append_audit(root, record):
    audit_fd = os.open(root/AUDIT, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(audit_fd, 'a') as f:
        f.write(json.dumps(record, sort_keys=True) + '\n')
        f.flush()
        os.fsync(f.fileno())


def write_registry(root, raw):
    with tempfile.NamedTemporaryFile(dir=root, prefix='.queue-registry-', delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            tmp.replace(root/NAME)
        finally:
            tmp.unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('command', choices=['add', 'replace', 'replace-set'])
    ap.add_argument('--state', required=True)
    # replace-set takes repeated --code/--packet/--owner triples, matched in order.
    ap.add_argument('--code', required=True, action='append')
    ap.add_argument('--packet', required=True, action='append')
    ap.add_argument('--owner', required=True, action='append',
                    help='exact ledger:UTC#Lline task approval; must name the code')
    ap.add_argument('--decision', default=DECISION_REF)
    ap.add_argument('--plan', default='/home/khalid/work/codex-tasks/master-plan.json')
    ap.add_argument('--tasks', default='/home/khalid/work/codex-tasks', help='existing owner ledger/chain directory')
    a = ap.parse_args()
    from plan_evidence import Provider
    p = Provider.__new__(Provider); p.state = Path(a.state); p.inputs = {}
    try:
        p.plan = json.loads(Path(a.plan).read_text())
        p.owner = Owner(p.plan, lambda: p.file(Path(a.tasks)/'claude-ledger.md').decode(),
                        lambda: p.file(Path(a.tasks)/'owner-answers.chain.tsv').decode(),
                        expected_head=lambda: CHAIN.checkpoint_head(CHAIN.checkpoint_path(Path(a.tasks)/'owner-answers.chain.tsv'),p.file),
                        state=p.state,read_file=p.file)
        if not len(a.code) == len(a.packet) == len(a.owner):
            raise ValueError('--code, --packet and --owner must be given the same number of times')
        if a.command == 'replace-set':
            result = replace_many(p, zip(a.code, a.packet, a.owner), a.decision)
        elif len(a.code) != 1:
            raise ValueError(a.command + ' takes exactly one --code, --packet and --owner')
        else:
            operation = replace if a.command == 'replace' else add
            result = operation(p, a.code[0], a.packet[0], a.owner[0], a.decision)
        print(json.dumps(result, sort_keys=True))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        ap.exit(1, 'queue registration refused: ' + str(exc) + '\n')


if __name__ == '__main__': main()
