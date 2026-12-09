"""A historical button answer to a free-text question is accepted only for its exact receipt."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import owner_channel

SENDER = 976543210
UID = 900000101
MID = 20
QUESTION = 'LR-FIXTURE: what measurable acceptance establishes completion of this objective?'
REAL_RECEIPT = '8d7286205e3052f8e41646ed44baf59251dc50733cb2c7b3daa6985b5d7d8019'
REAL_QUESTION = '7daf93e1c50c50c9bded505ad71dae0c2bc70a14852223ed002111f7a1fa1914'


class HistoricalCallback(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        (self.state / 'owner-telegram').mkdir()

    def archive(self, button='a', question=QUESTION):
        update = {
            'update_id': UID,
            'callback_query': {
                'from': {'id': SENDER},
                'data': 'ot:' + '0' * 32 + ':' + button,
                'message': {'message_id': MID, 'chat': {'id': SENDER}, 'text': question},
            },
        }
        data = json.dumps(update, ensure_ascii=False, separators=(',', ':')).encode()
        path = self.state / 'owner-telegram' / f'{UID}.json'
        path.write_bytes(data)
        path.chmod(0o600)
        return hashlib.sha256(data).hexdigest()

    def block(self, digest, answer='اعتمد', question=QUESTION):
        qhash = hashlib.sha256(question.encode()).hexdigest()
        return (f'- 2026-11-12T21:39:40Z OWNER chat AGREEMENT-INPUTS LR-FIXTURE question={qhash} '
                f'TELEGRAM update_id={UID} message_id={MID} from={SENDER} raw_sha256={digest} '
                f'question_sha256={qhash} Question: «{question}» Answer verbatim: «{answer}»\n')

    def require(self, block, table):
        with mock.patch.object(owner_channel, '_HISTORICAL_CALLBACK_RECEIPTS', table):
            owner_channel.require(block, [], state=self.state)

    def entry(self, digest, question=QUESTION):
        return {(digest, hashlib.sha256(question.encode()).hexdigest()): {'a': 'اعتمد'}}

    def test_exact_receipt_entry_accepts_its_button_answer(self):
        digest = self.archive()
        self.assertEqual(owner_channel.callback_answers(QUESTION), {})
        self.require(self.block(digest), self.entry(digest))

    def test_without_entry_the_button_answer_is_refused(self):
        digest = self.archive()
        with self.assertRaisesRegex(ValueError, 'answer mismatch'):
            self.require(self.block(digest), {})

    def test_entry_for_another_receipt_is_refused(self):
        digest = self.archive()
        with self.assertRaisesRegex(ValueError, 'answer mismatch'):
            self.require(self.block(digest), self.entry('f' * 64))

    def test_entry_for_another_question_is_refused(self):
        digest = self.archive()
        with self.assertRaisesRegex(ValueError, 'answer mismatch'):
            self.require(self.block(digest), self.entry(digest, question=QUESTION + ' '))

    def test_other_button_is_refused(self):
        digest = self.archive(button='r')
        with self.assertRaisesRegex(ValueError, 'answer mismatch'):
            self.require(self.block(digest), self.entry(digest))

    def test_other_recorded_answer_is_refused(self):
        digest = self.archive()
        with self.assertRaisesRegex(ValueError, 'answer mismatch'):
            self.require(self.block(digest, answer='لا'), self.entry(digest))

    def test_changed_receipt_bytes_are_refused_before_the_entry(self):
        digest = self.archive()
        path = self.state / 'owner-telegram' / f'{UID}.json'
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'sha256 mismatch'):
            self.require(self.block(digest), self.entry(digest))

    def test_registry_question_keeps_its_registry_answers(self):
        question = 'Approve the fixture action?'
        digest = self.archive(question=question)
        table = {(digest, hashlib.sha256(question.encode()).hexdigest()): {'a': 'لا'}}
        self.require(self.block(digest, question=question), table)

    def test_entry_never_offers_buttons_for_the_question(self):
        with mock.patch.object(owner_channel, '_HISTORICAL_CALLBACK_RECEIPTS', self.entry('a' * 64)):
            self.assertEqual(owner_channel.callback_answers(QUESTION), {})
            self.assertTrue(owner_channel.question_message_matches(QUESTION, QUESTION))

    def test_table_holds_only_the_recorded_owner_receipt(self):
        self.assertEqual(owner_channel._HISTORICAL_CALLBACK_RECEIPTS,
                         {(REAL_RECEIPT, REAL_QUESTION): {'a': 'اعتمد'}})


if __name__ == '__main__':
    unittest.main()
