"""P0-44 producer and wire contract regressions."""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from sup.tests.support.p044_owner_evidence import append_manual_owner_row
from sup.tests.support.p044_owner_evidence import assert_owner_matches_fixture
from sup.tests.support.p044_owner_evidence import prepare_owner_evidence
from sup.tests.support.p044_owner_evidence import set_telegram_only

SUP = Path(__file__).resolve().parents[1]
FIXTURE = SUP / 'tests' / 'fixtures' / 'enforce5'
OWNER_CHAIN_FILE = SUP / 'owner-ledger-chain.py'
TEST_TELEGRAM_ID = 976543210


def _chain_module():
    spec = importlib.util.spec_from_file_location('p044_chain', OWNER_CHAIN_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _decode_canonical(encoded,limit):
    if not isinstance(encoded,str):
        raise ValueError('base64 value must be text')
    raw = base64.b64decode(encoded,validate=True)
    if base64.b64encode(raw).decode('ascii') != encoded or len(raw) > limit:
        raise ValueError('noncanonical or oversized base64')
    return raw


def _validate_wire(raw):
    if len(raw) > 18 * 1024 * 1024:
        raise ValueError('wire exceeds bound')
    record = json.loads(raw.decode('utf-8',errors='strict'),object_pairs_hook=_unique_object,
                        parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    if not isinstance(record,dict) or set(record) != {'version','generation','files','owner_evidence'}:
        raise ValueError('invalid envelope fields')
    if type(record['version']) is not int or record['version'] != 1:
        raise ValueError('invalid envelope version')
    files = record['files']
    if not isinstance(files,dict):
        raise ValueError('invalid decision files')
    if len(json.dumps(files,sort_keys=True).encode('utf-8')) > 1024 * 1024:
        raise ValueError('decision manifest exceeds bound')
    decoded_files = {name:_decode_canonical(value,64 * 1024) for name,value in files.items()}
    if record['generation'] != hashlib.sha256(
            json.dumps(files,sort_keys=True).encode('utf-8')).hexdigest():
        raise ValueError('decision generation differs')
    evidence = record['owner_evidence']
    expected_fields = {'generation','ledger_b64','chain_b64','checkpoint_b64','telegram_receipts'}
    if not isinstance(evidence,dict) or set(evidence) != expected_fields:
        raise ValueError('invalid owner fields')
    ledger = _decode_canonical(evidence['ledger_b64'],4 * 1024 * 1024).decode('utf-8',errors='strict')
    chain = _decode_canonical(evidence['chain_b64'],4 * 1024 * 1024).decode('utf-8',errors='strict')
    checkpoint = _decode_canonical(evidence['checkpoint_b64'],64 * 1024)
    receipts = evidence['telegram_receipts']
    if not isinstance(receipts,dict):
        raise ValueError('invalid receipts')
    total = 0
    for key, value in receipts.items():
        if not key.isascii() or not key.isdecimal() or str(int(key)) != key:
            raise ValueError('noncanonical receipt key')
        total += len(_decode_canonical(value,1024 * 1024))
    if total > 4 * 1024 * 1024:
        raise ValueError('receipt total exceeds bound')
    marker_pattern = re.compile(
        r' TELEGRAM update_id=([0-9]+) message_id=[1-9][0-9]* from=[1-9][0-9]* '
        r'raw_sha256=([0-9a-f]{64}) question_sha256=[0-9a-f]{64}(?= Question:)')
    markers = marker_pattern.findall(ledger)
    if set(receipts) != {update_id for update_id,_ in markers}:
        raise ValueError('receipt update-id set differs')
    for update_id,digest in markers:
        archive = _decode_canonical(receipts[update_id],1024 * 1024)
        if hashlib.sha256(archive).hexdigest() != digest:
            raise ValueError('receipt digest differs')
    chain_module = _chain_module()
    rows = chain_module.inventory(ledger,chain_module.seed_plan(chain))
    checkpoint_record = json.loads(checkpoint.decode('utf-8',errors='strict'),
                                    object_pairs_hook=_unique_object)
    chain_module.verify(chain,rows,expected_head=checkpoint_record['head'])
    if evidence['generation'] != hashlib.sha256(json.dumps(
            {key:value for key,value in evidence.items() if key != 'generation'},
            sort_keys=True,separators=(',',':'),ensure_ascii=False).encode('utf-8')).hexdigest():
        raise ValueError('owner generation differs')
    return record,decoded_files,ledger,chain,checkpoint,receipts


class OwnerEvidenceTransport(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.central_state = self.root / 'central-state'
        self.central_state.mkdir()
        self.tasks = self.root / 'tasks'
        self.evidence = prepare_owner_evidence(self.tasks,self.central_state)
        (self.central_state / 'fix-round-limit').write_bytes(b'8\n')
        self.worker_state = self.root / 'worker-state'
        self.worker_state.mkdir()
        self.worker_code = self.root / 'worker-code'
        (self.worker_code / 'sup').mkdir(parents=True)
        shutil.copyfile(SUP / 'decision-sync.sh',self.worker_code / 'sup' / 'decision-sync.sh')
        shutil.copyfile(SUP / 'decision_inventory.py',self.worker_code / 'sup' / 'decision_inventory.py')
        shutil.copyfile(SUP / 'pr_lifecycle.py',self.worker_code / 'sup' / 'pr_lifecycle.py')
        for name in ('owner_channel.py','owner-ledger-chain.py','owner_record.py',
                     'plan_owner.py','plan_branches.py','plan_records.py'):
            shutil.copyfile(SUP / name,self.worker_code / 'sup' / name)
        shutil.copytree(SUP / 'owner_telegram_parts',
                        self.worker_code / 'sup' / 'owner_telegram_parts',
                        ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(SUP / 'repair_lifecycle',
                        self.worker_code / 'sup' / 'repair_lifecycle')
        self.central_root = self.root / 'central'
        self.central_code = self.central_root / 'baloot-autopilot3'
        (self.central_code / 'sup').mkdir(parents=True)
        for name in ('sync_dispatch.py','decision_inventory.py','pr_lifecycle.py','landed_entry.py'):
            source=(SUP / name).read_text(encoding='utf-8')
            source=source.replace('/home/khalid/work',str(self.central_root))
            (self.central_code / 'sup' / name).write_text(source,encoding='utf-8')
        for name in ('owner_record.py',OWNER_CHAIN_FILE.name,'owner_channel.py','cmdlink-worker.sh'):
            source=(SUP / name).read_text(encoding='utf-8')
            source=source.replace('/home/khalid/work',str(self.central_root))
            (self.central_code / 'sup' / name).write_text(source,encoding='utf-8')
        for name in ('plan_owner.py','plan_records.py','plan_branches.py'):
            source=(SUP / name).read_text(encoding='utf-8')
            source=source.replace('/home/khalid/work',str(self.central_root))
            (self.central_code / 'sup' / name).write_text(source,encoding='utf-8')
        shutil.copytree(SUP / 'owner_telegram_parts',
                        self.central_code / 'sup' / 'owner_telegram_parts',
                        ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(SUP / 'repair_lifecycle',self.central_code / 'sup' / 'repair_lifecycle')
        shutil.copytree(SUP / 'cmdlink',self.central_code / 'sup' / 'cmdlink')
        self.bindir = self.root / 'bin'
        self.bindir.mkdir()
        python = self.bindir / 'python3'
        python.write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n',encoding='utf-8')
        python.chmod(0o755)
        self.ssh = self.bindir / 'fake-ssh'
        self.ssh.write_text('''#!/bin/bash
set -eu
cmd=${!#}
case "$cmd" in
  *"sync_dispatch.py"*"decision_inventory.py' snapshot '"*) ;;
  *)
    echo 'unexpected decision sync command' >&2
    exit 2
    ;;
esac
cmd=${cmd//"$CANONICAL_CODE"/"$FIXTURE_CODE"}
cmd=${cmd//"$CANONICAL_STATE"/"$FIXTURE_STATE"}
bash -c "$cmd"
''',encoding='utf-8')
        self.ssh.chmod(0o755)
        self.helper = self.worker_code / 'sup' / 'decision-sync.sh'

    def environment(self,**extra):
        env = dict(os.environ)
        env.pop('PYTHONPATH',None)
        env.update(PATH=str(self.bindir) + os.pathsep + env['PATH'],
            PYTHONDONTWRITEBYTECODE='1', BALOOT_STATE=str(self.worker_state),
            BALOOT_HOST='sknana', KW_SSH=str(self.ssh),
            CENTRAL_CODE=str(self.central_code), CENTRAL_STATE=str(self.central_state),
            CANONICAL_CODE='/home/khalid/work/baloot-autopilot3',
            CANONICAL_STATE='/home/khalid/work/ap3-landed/runtime/baloot-state',
            FIXTURE_CODE=str(self.central_code), FIXTURE_STATE=str(self.central_state),
            PILOT_EVIDENCE_TASKS=str(self.tasks), LEDGER=str(self.evidence['ledger']),
            BALOOT_OWNER_LEDGER=str(self.evidence['ledger']),
            OWNER_CHAIN=str(self.evidence['chain']),
            OWNER_CHAIN_CHECKPOINT=str(self.evidence['checkpoint']))
        env.update(extra)
        return env

    def run_sync(self,**extra):
        return subprocess.run(['bash',str(self.helper)],env=self.environment(**extra),
            capture_output=True,text=True,timeout=30)

    def run_snapshot(self,**extra):
        return subprocess.run([sys.executable,'-B',str(SUP / 'decision_inventory.py'),
            'snapshot',str(self.central_state)],env=self.environment(**extra),
            capture_output=True,text=True,timeout=30)

    def snapshot_record(self):
        result = self.run_snapshot()
        self.assertEqual(result.returncode,0,result.stderr)
        return json.loads(result.stdout)

    def assert_refused(self,result):
        self.assertEqual(result.returncode,1,result.stdout + result.stderr)
        self.assertEqual(result.stdout,'')
        self.assertEqual(result.stderr,'REFUSE sync: owner evidence invalid\n')

    def test_real_decision_sync_transports_marker_and_matching_receipt(self):
        result = self.run_sync()
        self.assertEqual(result.returncode,0,result.stdout + result.stderr)
        self.assertTrue((self.worker_state / 'decision-inventory.json').is_file())
        record = json.loads((self.worker_state / 'decision-inventory.json').read_text())
        record['owner_evidence']=json.loads(
            (self.worker_state/'decision-owner-evidence.json').read_text())
        checked,files,ledger,chain,checkpoint,receipts = _validate_wire(
            json.dumps(record,separators=(',',':')).encode())
        self.assertEqual(checked['version'],1)
        self.assertEqual(files['fix-round-limit'],b'8\n')
        self.assertIn(f'TELEGRAM update_id={self.evidence["update_id"]}',ledger)
        self.assertEqual(set(receipts),{self.evidence['update_id']})
        self.assertEqual(base64.b64decode(receipts[self.evidence['update_id']]),
                         self.evidence['archive'])
        self.assertTrue(chain)
        self.assertTrue(checkpoint)

    def test_telegram_only_accepts_grandfathered_manual_seed_row(self):
        rows=_chain_module().decode(self.evidence['chain'].read_text(encoding='utf-8'))
        set_telegram_only(_chain_module(),self.evidence['chain'],self.central_state,len(rows)-1)
        self.snapshot_record()

    def test_telegram_only_refuses_non_grandfathered_manual_row(self):
        rows=append_manual_owner_row(_chain_module(),self.evidence)
        set_telegram_only(_chain_module(),self.evidence['chain'],self.central_state,len(rows)-1)
        self.assert_refused(self.run_snapshot())

    def test_verified_chain_extension_beyond_checkpoint_is_accepted(self):
        checkpoint=json.loads(self.evidence['checkpoint'].read_text())
        append_manual_owner_row(_chain_module(),self.evidence)
        record=self.snapshot_record()
        checked,_,_,chain,_,_=_validate_wire(json.dumps(record).encode())
        rows=_chain_module().decode(chain)
        self.assertEqual(checkpoint['head'],rows[-2][3])
        self.assertNotEqual(checkpoint['head'],rows[-1][3])

    def test_large_valid_ledger_sync_keeps_decision_view_readable(self):
        raw=self.evidence['ledger'].read_bytes()
        self.evidence['ledger'].write_bytes(raw+b'\n'*(1024*1024+1-len(raw)))
        result=self.run_sync()
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        sys.path.insert(0,str(SUP))
        from decision_inventory import read_view
        view=read_view(self.worker_state)
        self.assertEqual(view.lookup('fix-round-limit'),b'8\n')
        evidence=json.loads((self.worker_state/'decision-owner-evidence.json').read_text())
        self.assertGreater(len(base64.b64decode(evidence['ledger_b64'])),1024*1024)

    def test_split_generation_mutation_is_rejected(self):
        record = self.snapshot_record()
        other_state = self.root / 'other-state'
        other_tasks = self.root / 'other-tasks'
        other = prepare_owner_evidence(other_tasks,other_state,uid=900000002)
        (other_state / 'fix-round-limit').write_bytes(b'8\n')
        env = self.environment(PILOT_EVIDENCE_TASKS=str(other_tasks),
            LEDGER=str(other['ledger']), BALOOT_OWNER_LEDGER=str(other['ledger']),
            OWNER_CHAIN=str(other['chain']), OWNER_CHAIN_CHECKPOINT=str(other['checkpoint']))
        second = subprocess.run([sys.executable,'-B',str(SUP / 'decision_inventory.py'),
            'snapshot',str(other_state)],env=env,capture_output=True,text=True,timeout=30)
        self.assertEqual(second.returncode,0,second.stderr)
        second_record = json.loads(second.stdout)
        _validate_wire(second.stdout.encode())
        self.assertNotEqual(record['owner_evidence']['generation'],
                            second_record['owner_evidence']['generation'])
        record['owner_evidence'] = second_record['owner_evidence']
        _validate_wire(json.dumps(record).encode())
        with self.assertRaises(AssertionError):
            assert_owner_matches_fixture(self,record,self.evidence)

    def test_wire_utf8_is_strict(self):
        with self.assertRaises(UnicodeDecodeError):
            _validate_wire(b'\xff')

    def test_missing_matching_receipt_refuses(self):
        self.evidence['receipt'].unlink()
        self.assert_refused(self.run_snapshot())

    def test_changed_receipt_refuses(self):
        self.evidence['receipt'].write_bytes(self.evidence['archive'] + b' ')
        self.assert_refused(self.run_snapshot())

    def test_truncated_receipt_refuses(self):
        self.evidence['receipt'].write_bytes(self.evidence['archive'][:-1])
        self.assert_refused(self.run_snapshot())

    def test_chain_checkpoint_relation_refuses(self):
        self.evidence['chain'].write_text(self.evidence['chain'].read_text()[:-3] + 'xx\n')
        self.assert_refused(self.run_snapshot())

    def test_checkpoint_with_unverified_head_refuses(self):
        checkpoint = json.loads(self.evidence['checkpoint'].read_text())
        checkpoint['head'] = '0' * 64
        self.evidence['checkpoint'].write_text(json.dumps(checkpoint))
        self.assert_refused(self.run_snapshot())

    def test_duplicate_checkpoint_key_refuses(self):
        checkpoint = json.loads(self.evidence['checkpoint'].read_text())
        head = checkpoint['head']
        raw = ('{"head":"' + head + '","head":"' + head + '",'
               '"echo_reference":"fixture","recorded_at":"2026-11-25T00:00:00Z"}')
        self.evidence['checkpoint'].write_text(raw)
        self.assert_refused(self.run_snapshot())

    def test_bad_base64_mutation_is_rejected(self):
        record = self.snapshot_record()
        record['owner_evidence']['ledger_b64'] = '%%%'
        with self.assertRaises(ValueError):
            _validate_wire(json.dumps(record).encode())

    def test_noncanonical_base64_mutation_is_rejected(self):
        record = self.snapshot_record()
        record['files']['fix-round-limit'] = 'Zh=='
        with self.assertRaises(ValueError):
            _validate_wire(json.dumps(record).encode())

    def test_duplicate_wire_key_mutation_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'duplicate JSON key'):
            _validate_wire(b'{"version":1,"version":1}')

    def test_extra_receipt_key_mutation_is_rejected(self):
        record = self.snapshot_record()
        record['owner_evidence']['telegram_receipts']['900000002'] = base64.b64encode(b'{}').decode()
        with self.assertRaises(ValueError):
            _validate_wire(json.dumps(record).encode())

    def test_omitted_referenced_receipt_mutation_is_rejected(self):
        record = self.snapshot_record()
        del record['owner_evidence']['telegram_receipts'][self.evidence['update_id']]
        with self.assertRaises(ValueError):
            _validate_wire(json.dumps(record).encode())

    def test_each_omitted_owner_field_mutation_is_rejected(self):
        record = self.snapshot_record()
        for field in ('ledger_b64','chain_b64','checkpoint_b64','telegram_receipts'):
            mutated = json.loads(json.dumps(record))
            del mutated['owner_evidence'][field]
            with self.subTest(field=field),self.assertRaises(ValueError):
                _validate_wire(json.dumps(mutated).encode())

    def test_changed_generation_mutation_is_rejected(self):
        record = self.snapshot_record()
        record['owner_evidence']['ledger_b64'] = base64.b64encode(b'changed').decode()
        with self.assertRaises(ValueError):
            _validate_wire(json.dumps(record).encode())

    def assert_size_mutation_rejected(self,field,size):
        record = self.snapshot_record()
        encoded = base64.b64encode(b'x' * size).decode()
        if field == 'decision_file':
            record['files']['fix-round-limit'] = encoded
        elif field == 'ledger':
            record['owner_evidence']['ledger_b64'] = encoded
        elif field == 'chain':
            record['owner_evidence']['chain_b64'] = encoded
        elif field == 'checkpoint':
            record['owner_evidence']['checkpoint_b64'] = encoded
        elif field == 'telegram_archive':
            record['owner_evidence']['telegram_receipts'][self.evidence['update_id']] = encoded
        else:
            encoded = base64.b64encode(b'x' * (900 * 1024)).decode()
            record['owner_evidence']['telegram_receipts'] = {
                str(900000001 + number):encoded for number in range(5)}
        with self.assertRaises(ValueError):
            _validate_wire(json.dumps(record).encode())

    def test_decision_file_size_bound_is_enforced(self):
        self.assert_size_mutation_rejected('decision_file',64 * 1024 + 1)

    def test_ledger_size_bound_is_enforced(self):
        self.assert_size_mutation_rejected('ledger',4 * 1024 * 1024 + 1)

    def test_chain_size_bound_is_enforced(self):
        self.assert_size_mutation_rejected('chain',4 * 1024 * 1024 + 1)

    def test_checkpoint_size_bound_is_enforced(self):
        self.assert_size_mutation_rejected('checkpoint',64 * 1024 + 1)

    def test_telegram_archive_size_bound_is_enforced(self):
        self.assert_size_mutation_rejected('telegram_archive',1024 * 1024 + 1)

    def test_telegram_total_size_bound_is_enforced(self):
        self.assert_size_mutation_rejected('telegram_total',4 * 1024 * 1024 + 1)

    def test_decision_manifest_size_bound_is_enforced(self):
        record = self.snapshot_record()
        record['files'] = {f'{number:05d}-' + 'x' * 100: '' for number in range(12000)}
        with self.assertRaises(ValueError):
            _validate_wire(json.dumps(record).encode())

    def test_wire_document_size_bound_is_enforced(self):
        with self.assertRaisesRegex(ValueError,'wire exceeds bound'):
            _validate_wire(b' ' * (18 * 1024 * 1024 + 1))

    def test_missing_source_archive_never_becomes_empty_bundle(self):
        self.evidence['receipt'].unlink()
        self.assert_refused(self.run_snapshot())

    def test_empty_decision_inventory_refuses(self):
        (self.central_state / 'fix-round-limit').unlink()
        self.assert_refused(self.run_snapshot())

    def test_producer_refuses_oversized_ledger(self):
        raw=self.evidence['ledger'].read_bytes()
        self.evidence['ledger'].write_bytes(raw+b'\n'*(4*1024*1024+1-len(raw)))
        self.assert_refused(self.run_snapshot())

    def test_producer_refuses_oversized_chain(self):
        chain_module=_chain_module()
        ledger=self.evidence['ledger'].read_text(encoding='utf-8')
        padding=''.join(
            f'- 2026-11-25T00:00:00Z OWNER chat P044-PADDING-{number:05d}\n'
            for number in range(22000))
        ledger+=padding
        self.evidence['ledger'].write_text(ledger,encoding='utf-8')
        rows=chain_module.inventory(ledger,chain_module.seed_plan(
            FIXTURE.joinpath('owner-answers.chain.tsv').read_text(encoding='utf-8')))
        chain=chain_module.encode(rows)
        self.evidence['chain'].write_text(chain,encoding='utf-8')
        checkpoint=json.loads(self.evidence['checkpoint'].read_text())
        checkpoint['head']=rows[-1][3]
        self.evidence['checkpoint'].write_text(json.dumps(checkpoint),encoding='utf-8')
        self.assertGreater(len(chain.encode()),4*1024*1024)
        self.assert_refused(self.run_snapshot())

    def test_producer_refuses_oversized_checkpoint(self):
        checkpoint=json.loads(self.evidence['checkpoint'].read_text())
        checkpoint['echo_reference']='x'*(64*1024)
        self.evidence['checkpoint'].write_text(json.dumps(checkpoint),encoding='utf-8')
        self.assert_refused(self.run_snapshot())

    def test_producer_refuses_oversized_telegram_archive(self):
        prepare_owner_evidence(self.tasks,self.central_state,archive_size=1024*1024+1)
        self.assert_refused(self.run_snapshot())

    def test_producer_rejects_invalid_utf8_for_each_evidence_input(self):
        for name in ('ledger','chain','checkpoint'):
            with self.subTest(name=name):
                if name=='ledger':
                    path=self.evidence[name]
                    path.write_bytes(path.read_bytes()+b'- \xff ignored\n')
                elif name=='chain':
                    chain_module=_chain_module()
                    ledger=self.evidence['ledger'].read_text(encoding='utf-8')
                    ledger+=('- 2026-11-25T00:00:00Z OWNER chat P044-UTF8 \ufffd\n')
                    self.evidence['ledger'].write_text(ledger,encoding='utf-8')
                    seed=(FIXTURE/'owner-answers.chain.tsv').read_text(encoding='utf-8')
                    rows=chain_module.inventory(ledger,chain_module.seed_plan(seed))
                    raw=chain_module.encode(rows).encode('utf-8')
                    self.evidence['chain'].write_bytes(raw.replace(b'\xef\xbf\xbd',b'\xff',1))
                    checkpoint=json.loads(self.evidence['checkpoint'].read_text())
                    checkpoint['head']=rows[-1][3]
                    self.evidence['checkpoint'].write_text(json.dumps(checkpoint))
                else:
                    path=self.evidence[name]
                    path.write_bytes(path.read_bytes().replace(b'offline',b'off\xffline'))
                self.assert_refused(self.run_snapshot())
                self.evidence=prepare_owner_evidence(self.tasks,self.central_state)

    def test_producer_waits_for_each_required_lock(self):
        helper=("import fcntl,os,sys\n"
                "if sys.argv[2]=='dir':\n"
                " fd=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY)\n"
                "else:\n"
                " fd=os.open(sys.argv[1],os.O_CREAT|os.O_RDWR,0o600)\n"
                "fcntl.flock(fd,fcntl.LOCK_EX)\n"
                "print('locked',flush=True)\n"
                "sys.stdin.readline()\n")
        locks=((Path(str(self.evidence['ledger'])+'.owner-record.lock'),'file'),
               (self.evidence['chain'].parent,'dir'),
               (self.central_state/'.claimlock.mutex','file'))
        for path,kind in locks:
            with self.subTest(lock=str(path)):
                holder=subprocess.Popen([sys.executable,'-c',helper,str(path),kind],
                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
                self.assertEqual(holder.stdout.readline(),'locked\n')
                result=[]
                worker=threading.Thread(target=lambda:result.append(self.run_snapshot()))
                worker.start()
                time.sleep(1)
                blocked=worker.is_alive()
                holder.stdin.write('release\n')
                holder.stdin.flush()
                holder.communicate(timeout=5)
                worker.join(timeout=10)
                self.assertTrue(blocked,'capture did not contend on '+str(path))
                self.assertFalse(worker.is_alive())
                self.assertEqual(result[0].returncode,0,result[0].stderr)

    def test_producer_refuses_oversized_telegram_receipt_total(self):
        prepare_owner_evidence(self.tasks,self.central_state,receipt_count=5,
                               archive_size=900 * 1024)
        self.assert_refused(self.run_snapshot())

    def test_producer_refuses_oversized_decision_file(self):
        (self.central_state / 'fix-round-limit').write_bytes(b'x' * (64 * 1024 + 1))
        self.assert_refused(self.run_snapshot())

    def test_producer_refuses_oversized_decision_manifest(self):
        prefix='github-ci-only-' + 'x' * 90
        for number in range(12000):
            (self.central_state / f'{prefix}{number}').touch()
        self.assert_refused(self.run_snapshot())


if __name__ == '__main__':
    unittest.main()
