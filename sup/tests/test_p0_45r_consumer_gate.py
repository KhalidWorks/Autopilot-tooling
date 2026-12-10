"""Worker decision inventories distinguish an absent empty record from a present one."""
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

SUP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SUP))

from sup.tests.support.p044_owner_evidence import prepare_owner_evidence


class EmptyWorkerDecisionFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.state = root / 'state'
        self.state.mkdir()
        tasks = root / 'tasks'
        self.fixture = prepare_owner_evidence(tasks, self.state)
        (self.state / 'fix-round-limit').write_bytes(b'8\n')
        (self.state / 'no-light-gate-codes').write_bytes(b'')

        import decision_inventory
        files = decision_inventory.snapshot(self.state)['files']
        evidence = {
            'ledger_b64': base64.b64encode(self.fixture['ledger'].read_bytes()).decode(),
            'chain_b64': base64.b64encode(self.fixture['chain'].read_bytes()).decode(),
            'checkpoint_b64': base64.b64encode(
                self.fixture['checkpoint'].read_bytes()).decode(),
            'telegram_receipts': {
                uid: base64.b64encode(path.read_bytes()).decode()
                for uid, path in self.fixture['receipts'].items()},
        }
        evidence['generation'] = self._digest(evidence)
        self.record = {
            'version': 1,
            'generation': decision_inventory.snapshot_digest(files),
            'files': files,
            'owner_evidence': evidence,
        }
        self._write_published_records(decision_inventory)
        self.rows = self._worker_rows()

    @staticmethod
    def _digest(value):
        raw = json.dumps(value, sort_keys=True, separators=(',', ':'),
                         ensure_ascii=False).encode('utf-8')
        return hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _json(value):
        return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()

    def _write_published_records(self, decision_inventory):
        inventory = {
            'version': 1,
            'generation': self.record['generation'],
            'files': self.record['files'],
        }
        inventory_raw = self._json(inventory)
        evidence_raw = self._json(self.record['owner_evidence'])
        (self.state / 'decision-inventory.json').write_bytes(inventory_raw)
        (self.state / 'decision-owner-evidence.json').write_bytes(evidence_raw)
        binding = {
            'inventory_sha256': hashlib.sha256(inventory_raw).hexdigest(),
            'evidence_sha256': hashlib.sha256(evidence_raw).hexdigest(),
        }
        (self.state / 'decision-owner-evidence.binding.json').write_bytes(
            self._json(binding))

    def _worker_rows(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'empty_decision_chain', SUP / 'owner-ledger-chain.py')
        chain = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(chain)
        rows = [list(row) for row in chain.decode(self.fixture['chain'].read_text())]
        from owner_channel import MARKER
        target = next(row for row in rows if MARKER.search(row[4]))
        self.block = json.loads(target[4])
        self.span = target[1]
        target.append('worker')
        return rows

    def _provider(self, path, missing=None):
        from repair_lifecycle.records import read
        return read(path, missing=missing)

    def test_deleted_empty_worker_decision_file_refuses(self):
        import owner_channel
        (self.state / 'no-light-gate-codes').unlink()
        with self.assertRaisesRegex(ValueError, '^worker owner evidence invalid$'):
            owner_channel.require(self.block, self.rows, state=self.state,
                                  read_file=self._provider, selected_span=self.span)

    def test_present_empty_worker_decision_file_is_accepted(self):
        import owner_channel
        self.assertEqual(self.record['files']['no-light-gate-codes'], '')
        owner_channel.require(self.block, self.rows, state=self.state,
                              read_file=self._provider, selected_span=self.span)

    def test_legacy_rows_still_validate_published_worker_evidence(self):
        import owner_channel
        self.fixture['receipt'].chmod(0o600)
        rows = [list(row[:5]) for row in self.rows]
        rows[-1][1] = '1-1'
        with self.assertRaises(ValueError) as caught:
            owner_channel.require(self.block, rows, state=self.state,
                                  selected_span=self.span)
        self.assertEqual(str(caught.exception), 'worker owner evidence invalid')


class ConsumerGateTests(unittest.TestCase):
    def test_row_origin_preserves_legacy_and_explicit_origins(self):
        import owner_channel
        prefix = ['1', '1-1', '0' * 64, '1' * 64, '{}']
        self.assertEqual(owner_channel._row_origin(prefix), 'legacy')
        self.assertEqual(owner_channel._row_origin(prefix + ['central']), 'central')
        self.assertEqual(owner_channel._row_origin(prefix + ['worker']), 'worker')

    def test_row_origin_refuses_bad_width_or_value(self):
        import owner_channel
        prefix = ['1', '1-1', '0' * 64, '1' * 64, '{}']
        for row in (prefix[:4], prefix + ['central', 'extra'], prefix + ['host']):
            with self.subTest(row=row):
                with self.assertRaisesRegex(ValueError, '^invalid owner chain row$'):
                    owner_channel._row_origin(row)

if __name__ == '__main__':
    unittest.main()
