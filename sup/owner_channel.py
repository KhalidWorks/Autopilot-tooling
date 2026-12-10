"""Read-only Telegram receipt and approval-mode enforcement for every Owner gate."""
# Direct landed CLI invocations re-attest before executing a writer.
if __name__ == '__main__':
    from pathlib import Path as _AP3Path
    if any(p.name == 'generations' for p in _AP3Path(__file__).resolve().parents):
        import sys as _ap3_sys
        _ap3_sys.path.insert(0, str(_AP3Path(__file__).resolve().parent))
        from landed_entry import fence as _ap3_fence
        _ap3_fence(__file__)
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat

MARKER = re.compile(r' TELEGRAM update_id=([0-9]+) message_id=([1-9][0-9]*) from=([1-9][0-9]*) raw_sha256=([0-9a-f]{64}) question_sha256=([0-9a-f]{64})(?= Question:)')
TEXT_REPLY_HINT = 'رُدّ على هذه الرسالة بنص جوابك'
MAX_TEXT_ANSWER = 2000
_MISSING = object()
_ARCHIVE_LIMIT = 1024 * 1024


def _read_archive(path):
    from repair_lifecycle.records import read as read_record
    try:
        data = read_record(path, _ARCHIVE_LIMIT)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ValueError('regular bounded repair record required: ' + path.name) from error
        raise
    if data is None:
        raise FileNotFoundError(path)
    try:
        data.decode('utf-8')
    except UnicodeDecodeError as error:
        raise ValueError('Telegram archive is not valid UTF-8') from error
    return data


def _row_origin(row):
    if not isinstance(row, (list, tuple)):
        raise ValueError('invalid owner chain row')
    if len(row) == 5:
        return 'legacy'
    if len(row) != 6 or row[5] not in ('central', 'worker'):
        raise ValueError('invalid owner chain row')
    return row[5]


_AUTHORITY_ANSWERS = {'a': 'اعتمد', 'r': 'لا'}
_CALLBACK_ANSWER_REGISTRY = (
    (re.compile(r'Choose packet for [A-Za-z0-9][A-Za-z0-9._-]*: A \(Codex\) or B \(Claude\)\?'),
     {'A': 'A', 'B': 'B'}),
    (re.compile(r'توافق على تعديل \.github في #[1-9][0-9]* head=[0-9a-f]{12} diff=[0-9a-f]{12}؟'),
     _AUTHORITY_ANSWERS),
    (re.compile(r'Squash published history for [A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]* '
                r'#[1-9][0-9]* head=[0-9a-f]{40}\?'), _AUTHORITY_ANSWERS),
    (re.compile(r'Approve .+[?؟]'), _AUTHORITY_ANSWERS),
    (re.compile(r'Authorize .+[?؟]'), _AUTHORITY_ANSWERS),
    (re.compile(r'Add to EXPECTED_FILES for .+[?؟]'), _AUTHORITY_ANSWERS),
    (re.compile(r'Continue repairs for .+[?؟]'), _AUTHORITY_ANSWERS),
    (re.compile(r'Merge #.+[?؟]'), _AUTHORITY_ANSWERS),
    (re.compile(r'تدمج #.+[?؟]'), _AUTHORITY_ANSWERS),
    (re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]* (?:approve|authorize action)\?'), _AUTHORITY_ANSWERS),
    (re.compile(r'.*؟ \(نعم / لا\)', re.DOTALL), _AUTHORITY_ANSWERS),
)


# Historical button answers to free-text questions. Each entry is bound to one
# exact archived receipt (raw_sha256) and its question (question_sha256); no
# pattern, so no other receipt or question can use it. Owner decision 2026-12-09
# (ledger line 3001, LR119-F0 receipt 219656006).
_HISTORICAL_CALLBACK_RECEIPTS = {
    ('8d7286205e3052f8e41646ed44baf59251dc50733cb2c7b3daa6985b5d7d8019',
     '7daf93e1c50c50c9bded505ad71dae0c2bc70a14852223ed002111f7a1fa1914'): {'a': 'اعتمد'},
}


def callback_answers(question):
    for pattern, answers in _CALLBACK_ANSWER_REGISTRY:
        if pattern.fullmatch(question):
            return dict(answers)
    return {}


def question_message_matches(question, text):
    # Pre-upgrade free-text requests were sent without the hint (with buttons).
    if not isinstance(question, str) or not question: return False
    return text == question or (not callback_answers(question) and text == question+'\n\n'+TEXT_REPLY_HINT)


def correction_message_matches(root, pair, uid, mid, sender, text, block, read_file=None):
    """Accept only the consumed correction bound to this exact Telegram receipt."""
    path = root/'owner-telegram-state.json'
    try:
        if read_file is None:
            if path.is_symlink(): return False
            data = path.read_bytes()
        else:
            data = read_file(path)
        state = json.loads(data)
        from owner_telegram_parts.correction import INSTRUCTION
        key = pair[1].split(' TELEGRAM ', 1)[0]
        for q in state.get('questions', {}).values():
            bound = q.get('correction_binding', {})
            if (q.get('correction_used') is True and q.get('key') == key and
                    q.get('question') == pair[2] and q.get('message_id') == int(mid) and
                    q.get('chat_id') == int(sender) and bound.get('id') == q.get('id') and
                    bound.get('key') == key and bound.get('question_sha256') == q.get('question_sha256') and
                    bound.get('message_id') == int(mid) and bound.get('chat_id') == int(sender) and
                    q.get('correction_text_sha256') == bound.get('correction_text_sha256') and
                    hashlib.sha256(text.encode()).hexdigest() == bound.get('correction_text_sha256') and
                    INSTRUCTION in text and q.get('pending', {}).get('update_id') == int(uid) and
                    q.get('receipt', {}).get('block') == block):
                return True
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return False


def text_answer(key, question, answer):
    from owner_record import safe_fields
    if callback_answers(question): raise ValueError('typed authority/choice answer refused')
    safe_fields(key, question, answer)
    # Acknowledgements are not substantive answers to a domain question. All
    # affirmative authority must use the exact callback contract shown with it.
    from plan_owner import AFFIRM
    non_substantive = AFFIRM | {'لا', 'no', 'nope', 'ok', 'okay', 'sure', 'fine', 'got it',
                                'sounds good', 'تمام', 'حسنا', 'حسنًا', 'اوكي', 'أوكي',
                                'لا بأس', 'لا شكرا', 'لا شكرًا', 'ماشي', 'بالضبط'}
    if answer.strip().rstrip('.!؟،').casefold() in non_substantive:
        raise ValueError('typed conversational answer refused')
    if len(answer.encode('utf-16-le'))//2 > MAX_TEXT_ANSWER:
        raise ValueError('typed answer too long')
    return answer


def state_root(state=None):
    return Path(state if state is not None else os.environ.get('OWNER_APPROVAL_STATE', Path(__file__).resolve().parent.parent/'baloot-state'))


def read(path):
    if path.is_symlink(): raise ValueError('symlinked owner channel evidence')
    return path.read_bytes()


def require(block, rows, state=None, read_file=None, selected_span=None):
    root = state_root(state)
    # Provider readers include mode, cutover and archives in admission snapshots.
    def raw(path, missing=_MISSING):
        if read_file is not None:
            return read_file(path, missing=None if missing is _MISSING else missing)
        if path.is_symlink(): raise ValueError('symlinked owner channel evidence')
        if not path.exists() and missing is not _MISSING:
            return missing
        return read(path)
    selected_origin = 'legacy'
    matching_origins = []
    for row in rows:
        origin = _row_origin(row)
        if (selected_span is None or row[1] == selected_span) and json.loads(row[4]) == block:
            matching_origins.append(origin)
            if selected_span is not None:
                break
    if matching_origins:
        selected_origin = ('worker' if 'worker' in matching_origins
                           else matching_origins[0])
    evidence_reader = read_file
    validated = None
    worker_publication = selected_origin == 'worker'
    sidecar_path = root / 'decision-owner-evidence.json'
    binding_path = root / 'decision-owner-evidence.binding.json'
    if read_file is None and selected_origin == 'legacy':
        worker_publication = worker_publication or any(
            path.exists() or path.is_symlink() for path in (sidecar_path, binding_path))
    if worker_publication:
        try:
            inventory_path = root / 'decision-inventory.json'
            inventory_raw = raw(inventory_path, missing=b'')
            sidecar_raw = raw(sidecar_path, missing=b'')
            binding_raw = raw(binding_path, missing=b'')
            if (not all(isinstance(value, bytes) for value in
                        (inventory_raw, sidecar_raw, binding_raw)) or
                    len(inventory_raw) > 1024 * 1024 or len(sidecar_raw) > 18 * 1024 * 1024 or
                    len(binding_raw) > 4096):
                raise ValueError('worker owner evidence invalid')
            from decision_inventory import _unique_json_object, _reject_json_constant
            from jsonschema import Draft202012Validator
            binding = json.loads(binding_raw, object_pairs_hook=_unique_json_object,
                                 parse_constant=_reject_json_constant)
            binding_schema = {
                'type': 'object',
                'required': ['inventory_sha256', 'evidence_sha256'],
                'additionalProperties': False,
                'properties': {
                    'inventory_sha256': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
                    'evidence_sha256': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
                },
            }
            errors = Draft202012Validator(binding_schema).iter_errors(binding)
            if list(errors):
                raise ValueError('worker owner evidence invalid')
            if (binding['inventory_sha256'] != hashlib.sha256(inventory_raw).hexdigest() or
                    binding['evidence_sha256'] != hashlib.sha256(sidecar_raw).hexdigest()):
                raise ValueError('worker owner evidence invalid')
            inventory = json.loads(inventory_raw, object_pairs_hook=_unique_json_object,
                                   parse_constant=_reject_json_constant)
            evidence = json.loads(sidecar_raw, object_pairs_hook=_unique_json_object,
                                  parse_constant=_reject_json_constant)
            record = {
                'version': inventory.get('version'),
                'generation': inventory.get('generation'),
                'files': inventory.get('files'),
                'owner_evidence': evidence,
            }
            from decision_inventory import read_worker_evidence
            validated = read_worker_evidence(root, record, read_file=read_file)
            evidence_rows = validated['chain_rows']
            if (len(evidence_rows) != len(rows) or any(
                    list(expected[:5]) != list(actual[:5]) or
                    (len(expected) == 6 and len(actual) == 6 and
                     expected[5] != actual[5])
                    for expected, actual in zip(evidence_rows, rows))):
                raise ValueError('worker owner evidence invalid')
            receipts = validated['receipts']

            def evidence_reader(path, missing=b''):
                if path.parent.name == 'owner-telegram':
                    actual = (_read_archive(path) if read_file is None else
                              raw(path, missing=b''))
                    expected = receipts.get(path.stem, b'')
                    if not isinstance(actual, bytes) or actual != expected:
                        raise ValueError('worker owner evidence invalid')
                    return actual
                return raw(path, missing=missing)
        except (ImportError, OSError, ValueError, TypeError, KeyError,
                AttributeError, RecursionError) as error:
            raise ValueError('worker owner evidence invalid') from error
    mode = raw(root/'owner-approval-mode', b'both\n').decode().strip()
    if mode not in ('both', 'telegram-only'): raise ValueError('invalid owner approval mode')
    grandfathered = False
    if mode == 'telegram-only':
        boundary = json.loads(raw(root/'owner-approval-cutover.json'))
        n = boundary['rows']
        if type(n) is not int or n < 14 or n > len(rows) or rows[n-1][3] != boundary['head']:
            raise ValueError('invalid owner approval cutover anchor')
        grandfathered = any(r[1] == selected_span and json.loads(r[4]) == block for r in rows[:n])
    marker = MARKER.search(block)
    if not marker:
        if selected_origin == 'worker':
            raise ValueError('worker owner evidence invalid')
        if ' TELEGRAM ' in block.split(' Question:', 1)[0]: raise ValueError('malformed TELEGRAM marker')
        if mode == 'telegram-only' and not grandfathered: raise ValueError('new owner block requires TELEGRAM channel')
        return
    uid, mid, sender, digest, qhash = marker.groups()
    path = root/'owner-telegram'/f'{uid}.json'
    if read_file is None and path.parent.is_symlink():
        raise ValueError('symlinked Telegram archive directory')
    data = evidence_reader(path) if validated is not None else (
        _read_archive(path) if read_file is None else raw(path))
    if read_file is not None and len(data) > _ARCHIVE_LIMIT:
        raise ValueError('Telegram archive exceeds byte limit')
    if (read_file is None and
            (stat.S_IMODE(path.stat().st_mode) != 0o600 or path.stat().st_uid != os.getuid())):
        raise ValueError('unsafe Telegram archive permissions/owner')
    if hashlib.sha256(data).hexdigest() != digest: raise ValueError('Telegram archive sha256 mismatch')
    try:
        update = json.loads(data)
    except RecursionError as error:
        raise ValueError('Telegram archive is not valid JSON') from error
    typed = 'callback_query' not in update
    c = update['message'] if typed else update['callback_query']
    message = c['reply_to_message'] if typed else c['message']
    if (type(update['update_id']) is not int or update['update_id'] != int(uid) or
        type(c['from']['id']) is not int or c['from']['id'] != int(sender) or
        (typed and (type(c['chat']['id']) is not int or c['chat']['id'] != int(sender) or
                    type(c['message_id']) is not int or c['message_id'] <= int(mid))) or
        type(message['chat']['id']) is not int or message['chat']['id'] != int(sender) or
        type(message['message_id']) is not int or message['message_id'] != int(mid)):
        raise ValueError('Telegram archive identity mismatch')
    from plan_owner import PAIR
    pair = PAIR.fullmatch(block)
    question_ok = pair and question_message_matches(pair[2], message.get('text'))
    correction_ok = (pair and typed and correction_message_matches(
        root, pair, uid, mid, sender, message.get('text'), block, read_file=read_file))
    if not pair or hashlib.sha256(pair[2].encode()).hexdigest() != qhash or not (question_ok or correction_ok):
        raise ValueError('Telegram archived question mismatch')
    if typed:
        answer = text_answer(pair[1].split(' TELEGRAM ', 1)[0], pair[2], c['text'])
        if pair[3] != answer: raise ValueError('Telegram archived answer mismatch')
        return
    callback = re.fullmatch(r'ot:([0-9a-f]{32}):([arAB])', c['data'])
    answers = callback_answers(pair[2])
    if not answers:
        answers = _HISTORICAL_CALLBACK_RECEIPTS.get((digest, qhash), {})
    if not callback or callback[2] not in answers or pair[3] != answers[callback[2]]:
        raise ValueError('Telegram archived answer mismatch')
