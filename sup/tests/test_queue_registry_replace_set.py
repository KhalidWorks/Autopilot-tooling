"""Rows that block each other's single replacement are replaced together, atomically."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from sup.tests import test_queue_registry as queue_fixtures

CHAIN = queue_fixtures.CHAIN
sha = queue_fixtures.sha
SUP = queue_fixtures.SUP
DECISION = 'ledger:2026-11-12T06:58:41Z#L2312'
CHAOS = 'CI-READY-2-P1B3-CHAOS'
SIGPIPE = 'FIX-MAIN-SECSCANS-SIGPIPE'


class QueueRegistryReplaceSet(unittest.TestCase):
    base_setup = queue_fixtures.QueueRegistry.setUp
    load = queue_fixtures.QueueRegistry.load
    write = queue_fixtures.QueueRegistry.write

    def setUp(self):
        self.base_setup()
        self.refs = {}
        for number, code in enumerate((CHAOS, SIGPIPE)):
            stamp = f'2026-11-12T08:0{number}:00Z'
            question = f'Approve queue scope for {code} EXPECTED_FILES: ["{code.lower()}.txt"]?'
            self.ledger += f'- {stamp} OWNER chat {code} Question: «{question}» Answer verbatim: «نعم»\n'
            self.refs[code] = f'ledger:{stamp}#L{2314 + number}'
        self.chain = CHAIN.encode(CHAIN.inventory(self.ledger, self.plan))
        self.old_paths = {CHAOS: self.scope_file(CHAOS, 'priority-task.taken-g002c-scope-1700.md', copies=2),
                          SIGPIPE: self.scope_file(SIGPIPE, 'priority-task.taken-sigpipe-scope-1701.md', copies=2)}
        self.old_rows = [self.row(code, path) for code, path in self.old_paths.items()]
        self.write(self.old_rows)
        self.new_paths = {CHAOS: self.scope_file(CHAOS, 'priority-task.taken-g002c-scope-1727.md'),
                          SIGPIPE: self.scope_file(SIGPIPE, 'priority-task.taken-sigpipe-scope-1728.md')}

    def scope_file(self, code, name, copies=1, citation=True, extra=''):
        text = f'TASK_CODE: {code}\n' + f'EXPECTED_FILES: ["{code.lower()}.txt"]\n' * copies
        if citation:
            text += f'SCOPE_OWNER_APPROVAL: {self.refs[code]}\n'
        (self.state/name).write_text(text + extra)
        return self.state/name

    def row(self, code, path):
        from queue_registry import receipt
        return dict(code=code, packet=path.name, packet_sha256=sha(path.read_bytes()),
                    owner=receipt(self.p.owner, self.refs[code]), decision=receipt(self.p.owner, DECISION))

    def items(self, chaos=None, sigpipe=None):
        return [(CHAOS, chaos or self.new_paths[CHAOS], self.refs[CHAOS]),
                (SIGPIPE, sigpipe or self.new_paths[SIGPIPE], self.refs[SIGPIPE])]

    def replace_many(self, items):
        from queue_registry import replace_many
        return replace_many(self.p, items, DECISION)

    def snapshot(self):
        from queue_registry import AUDIT, NAME
        audit = self.state/AUDIT
        return (self.state/NAME).read_bytes(), audit.read_bytes() if audit.exists() else None

    def assert_refused(self, items, error=ValueError):
        before = self.snapshot()
        with self.assertRaises(error):
            self.replace_many(items)
        self.assertEqual(self.snapshot(), before)

    def test_rows_blocking_single_replace_are_fixed_together_with_one_audit(self):
        from queue_registry import AUDIT, replace
        with self.assertRaises(ValueError):
            self.p.queue_tasks()
        original = self.snapshot()
        self.assertIsNone(original[1])
        for code, path, owner in self.items():
            with self.subTest(code=code):
                with self.assertRaises(ValueError):
                    replace(self.p, code, path, owner, DECISION)
                self.assertEqual(self.snapshot(), original)
        old_packets = {code: path.read_bytes() for code, path in self.old_paths.items()}
        entries = self.replace_many(self.items())
        self.assertEqual(self.load(), entries)
        self.assertEqual([e['packet'] for e in entries], [self.new_paths[CHAOS].name, self.new_paths[SIGPIPE].name])
        tasks = self.p.queue_tasks()
        self.assertEqual(tasks[CHAOS]['expected_files'], [CHAOS.lower() + '.txt'])
        self.assertEqual(tasks[SIGPIPE]['expected_files'], [SIGPIPE.lower() + '.txt'])
        self.assertEqual({code: path.read_bytes() for code, path in self.old_paths.items()}, old_packets)
        lines = (self.state/AUDIT).read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), dict(action='replace-set-intent', old=self.old_rows, new=entries,
                                                    old_registry_sha256=sha(original[0]),
                                                    new_registry_sha256=sha(self.snapshot()[0])))
        # The now-valid registry still refuses an empty set and a reused packet.
        self.assert_refused([])
        self.assert_refused(self.items()[:1])

    def test_refuses_duplicate_missing_and_non_taken_or_reused_packets(self):
        inflight = self.scope_file(CHAOS, 'priority-task.inflight-g002c-scope.md')
        queued = self.state/'priority-queue'
        queued.mkdir()
        queue_packet = self.scope_file(CHAOS, 'priority-queue/g002c-scope.md')
        cases = dict(duplicate=[self.items()[0], *self.items()],
                     missing=[*self.items(), (self.code, self.packet, self.owner_ref)],
                     inflight=self.items(chaos=inflight),
                     queue=self.items(chaos=queue_packet),
                     reused=self.items(chaos=self.old_paths[CHAOS]))
        for name, items in cases.items():
            with self.subTest(case=name):
                self.assert_refused(items)
        good = self.row(CHAOS, self.new_paths[CHAOS])
        self.write([good, good, self.old_rows[1]])
        spare = self.scope_file(CHAOS, 'priority-task.taken-g002c-scope-1729.md')
        self.assert_refused(self.items(chaos=spare))

    def test_one_bad_item_or_retained_row_writes_nothing(self):
        bad = dict(duplicate_heading=dict(copies=2), uncited=dict(citation=False),
                   bad_dependency=dict(extra='GATE-TASK-MERGED: invalid/code\n'))
        for name, options in bad.items():
            with self.subTest(case=name):
                sigpipe = self.scope_file(SIGPIPE, 'priority-task.taken-sigpipe-bad.md', **options)
                self.assert_refused(self.items(sigpipe=sigpipe))
        wrong_owner = [self.items()[0], (SIGPIPE, self.new_paths[SIGPIPE], self.refs[CHAOS])]
        self.assert_refused(wrong_owner)
        self.write([*self.old_rows, dict(self.row(CHAOS, self.new_paths[CHAOS]), code='OTHER')])
        self.assert_refused(self.items())

    def test_generic_owner_approval_cannot_replace_scope(self):
        generic = f'Question: «Approve {CHAOS}?» Answer verbatim: «نعم»'
        self.ledger += f'- 2026-11-12T08:05:00Z OWNER chat {CHAOS} {generic}\n'
        self.chain = CHAIN.encode(CHAIN.inventory(self.ledger, self.plan))
        uncited = self.scope_file(CHAOS, 'priority-task.taken-g002c-generic.md', citation=False)
        items = self.items(chaos=uncited)
        items[0] = (CHAOS, uncited, 'ledger:2026-11-12T08:05:00Z#L2316')
        self.assert_refused(items)

    def test_same_lock_failed_audit_and_crash_after_intent(self):
        import fcntl
        import queue_registry as registry
        original = self.snapshot()
        (self.state/registry.AUDIT).symlink_to(self.root/'outside-audit')
        self.assert_refused(self.items(), OSError)
        self.assertFalse((self.root/'outside-audit').exists())
        (self.state/registry.AUDIT).unlink()
        # A crash after the intent keeps the old registry bytes and no temporary file.
        with patch.object(registry.Path, 'replace', side_effect=OSError('crash')):
            with self.assertRaises(OSError):
                self.replace_many(self.items())
        registry_bytes, audit = self.snapshot()
        self.assertEqual(registry_bytes, original[0])
        self.assertEqual(json.loads(audit)['action'], 'replace-set-intent')
        self.assertEqual(list(self.state.glob('.queue-registry-*')), [])
        real_flock = fcntl.flock
        locks = []

        def observed(fd, operation):
            number = fd if isinstance(fd, int) else fd.fileno()
            locks.append((Path('/proc/self/fd', str(number)).resolve().name, operation))
            return real_flock(fd, operation)
        with patch.object(registry.fcntl, 'flock', side_effect=observed):
            entries = self.replace_many(self.items())
        self.assertEqual(locks, [('.approved-queue-tasks.lock', fcntl.LOCK_EX)])
        self.assertEqual(self.load(), entries)
        self.assertEqual(len(self.snapshot()[1].splitlines()), 2)

    def cli(self, command, *triples):
        tasks = self.root/'tasks'
        tasks.mkdir(exist_ok=True)
        (tasks/'claude-ledger.md').write_text(self.ledger)
        (tasks/'owner-answers.chain.tsv').write_text(self.chain)
        CHAIN.record_checkpoint(tasks/'owner-answers.chain.tsv.checkpoint.json',
                                CHAIN.inventory(self.ledger, self.plan)[-1][3], 'chat:offline-queue-set-fixture')
        plan = self.root/'plan.json'
        plan.write_text(json.dumps(self.plan))
        argv = [sys.executable, str(SUP/'queue_registry.py'), command, '--state', str(self.state),
                '--decision', DECISION, '--tasks', str(tasks), '--plan', str(plan)]
        for flag, value in triples:
            argv += ['--' + flag, str(value)]
        return subprocess.run(argv, capture_output=True, text=True)

    def test_real_cli_replace_set_and_ambiguous_triples(self):
        triples = [(flag, value) for item in self.items() for flag, value in zip(('code', 'packet', 'owner'), item)]
        r = self.cli('replace-set', *triples)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([e['code'] for e in json.loads(r.stdout)], [CHAOS, SIGPIPE])
        self.assertEqual(sorted(self.p.queue_tasks()), [CHAOS, SIGPIPE])
        spare = self.scope_file(CHAOS, 'priority-task.taken-g002c-scope-1729.md')
        before = self.snapshot()
        mismatched = [('code', CHAOS), ('code', SIGPIPE), ('packet', spare), ('owner', self.refs[CHAOS])]
        two = [('code', CHAOS), ('packet', spare), ('owner', self.refs[CHAOS]), *triples[3:]]
        for command, argv in (('replace-set', mismatched), ('replace', two)):
            with self.subTest(command=command):
                r = self.cli(command, *argv)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn('queue registration refused', r.stderr)
                self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
