"""Prove decision sync keeps worker and landed code/state roots separate."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SUP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SUP))
import code_generation
from sup.tests.test_p0_44_owner_evidence_transport import prepare_owner_evidence

CANONICAL_CODE = '/home/khalid/work/baloot-autopilot3'
CANONICAL_STATE = '/home/khalid/work/ap3-landed/runtime/baloot-state'


class DecisionSyncRootsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.worker = self.root / 'worker'
        self.central = self.root / 'central'
        self.worker_state = self.root / 'worker-state'
        self.central_state = self.root / 'landed-state'
        for path in (self.worker_state, self.central_state):
            path.mkdir()
        self.worker_state.joinpath('fix-round-limit').write_text('worker\n')
        self.central_state.joinpath('fix-round-limit').write_text('central\n')
        self.tasks = self.central / 'codex-tasks'
        self.owner_evidence = prepare_owner_evidence(self.tasks,self.central_state)
        self.central_code = self.central / 'baloot-autopilot3'
        (self.central_code / 'sup').mkdir(parents=True)
        for name in ('sync_dispatch.py', 'decision_inventory.py', 'pr_lifecycle.py',
                     'landed_entry.py', 'cmdlink-worker.sh'):
            raw = (SUP / name).read_text()
            raw = raw.replace('/home/khalid/work', str(self.central))
            (self.central_code / 'sup' / name).write_text(raw)
        for name in ('owner_record.py','owner-ledger-chain.py','owner_channel.py'):
            shutil.copyfile(SUP / name,self.central_code / 'sup' / name)
        for name in ('plan_owner.py','plan_records.py','plan_branches.py'):
            shutil.copyfile(SUP / name,self.central_code / 'sup' / name)
        shutil.copytree(SUP / 'owner_telegram_parts',
                        self.central_code / 'sup' / 'owner_telegram_parts',
                        ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(SUP / 'repair_lifecycle',self.central_code / 'sup' / 'repair_lifecycle')
        (self.central_code / 'sup' / 'cmdlink').mkdir()
        shutil.copytree(SUP / 'cmdlink', self.central_code / 'sup' / 'cmdlink', dirs_exist_ok=True)
        self.bindir = self.root / 'bin'
        self.bindir.mkdir()
        python = self.bindir / 'python3'
        python.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$LOCAL_PYTHON_LOG"\n'
                          + 'exec ' + sys.executable + ' "$@"\n')
        python.chmod(0o755)
        self.ssh = self.bindir / 'fake-ssh'
        self.ssh.write_text('''#!/bin/bash
set -eu
cmd=${!#}
printf '%s\\n' "$cmd" > "$REMOTE_COMMAND_LOG"
cmd=${cmd//"$CANONICAL_CODE"/"$FIXTURE_CODE"}
cmd=${cmd//"$CANONICAL_STATE"/"$FIXTURE_STATE"}
bash -c "$cmd"
''')
        self.ssh.chmod(0o755)

    def materialized_helper(self, *, local=False):
        raw = (SUP / 'decision-sync.sh').read_bytes()
        if local:
            raw = raw.replace(b'/home/khalid/work', str(self.root).encode())
        contents = {'baloot-autopilot3/sup/decision-sync.sh': raw}
        for name in ('decision_inventory.py', 'pr_lifecycle.py', 'owner_channel.py',
                     'owner-ledger-chain.py', 'owner_record.py', 'plan_owner.py',
                     'plan_branches.py', 'plan_records.py'):
            contents['baloot-autopilot3/sup/' + name] = (SUP / name).read_bytes()
        contents['baloot-autopilot3/sup/owner_telegram_parts/correction.py'] = (
            SUP / 'owner_telegram_parts' / 'correction.py').read_bytes()
        for name in ('__init__.py', 'records.py'):
            contents['baloot-autopilot3/sup/repair_lifecycle/' + name] = (
                SUP / 'repair_lifecycle' / name).read_bytes()
        generation = code_generation.materialize(
            self.worker, contents, '0123456789abcdef0123456789abcdef01234567')
        return generation / 'baloot-autopilot3/sup/decision-sync.sh'

    def environment(self, **extra):
        env = dict(os.environ)
        env.pop('PYTHONPATH', None)
        env.update(PATH=str(self.bindir) + os.pathsep + env['PATH'],
                   PYTHONDONTWRITEBYTECODE='1',
                   BALOOT_STATE=str(self.worker_state),
                   KW_SSH=str(self.ssh),
                   REMOTE_COMMAND_LOG=str(self.root / 'remote-command'),
                   LOCAL_PYTHON_LOG=str(self.root / 'local-python'),
                   CANONICAL_CODE=CANONICAL_CODE,
                   CANONICAL_STATE=CANONICAL_STATE,
                   FIXTURE_CODE=str(self.central_code),
                   FIXTURE_STATE=str(self.central_state),
                   PILOT_EVIDENCE_TASKS=str(self.tasks),
                   LEDGER=str(self.owner_evidence['ledger']),
                   BALOOT_OWNER_LEDGER=str(self.owner_evidence['ledger']),
                   OWNER_CHAIN=str(self.owner_evidence['chain']),
                   OWNER_CHAIN_CHECKPOINT=str(self.owner_evidence['checkpoint']))
        env.update(extra)
        return env

    def run_helper(self, helper, **extra):
        return subprocess.run(['bash', str(helper)], env=self.environment(**extra),
                              capture_output=True, text=True, timeout=20)

    def test_worker_generation_uses_central_landed_helper_and_preserves_state_root(self):
        helper = self.materialized_helper()
        text = helper.read_text()
        self.assertIn('W=/home/khalid/work\nCENTRAL_CODE_ROOT=$W/baloot-autopilot3', text)
        self.assertNotIn('/.ap3-generations/', text.split('CENTRAL_CODE_ROOT=', 1)[1].splitlines()[0])
        result = self.run_helper(helper, BALOOT_HOST='sknana')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        command = (self.root / 'remote-command').read_text().strip()
        self.assertIn("python3 '/home/khalid/work/baloot-autopilot3/sup/sync_dispatch.py'", command)
        self.assertIn("snapshot '/home/khalid/work/ap3-landed/runtime/baloot-state'", command)
        self.assertNotIn(str(self.worker_state), command)
        calls = (self.root / 'local-python').read_text()
        self.assertIn('decision_inventory.py reconcile ' + str(self.worker_state), calls)
        self.assertTrue((self.worker_state / 'decision-inventory.json').is_file())
        self.assertEqual((self.worker_state / 'fix-round-limit').read_text(), 'central\n')
        self.assertFalse(any(p.name in ('.ap3-generations', 'generations')
                             for p in self.central.rglob('*') if p.is_dir()))

    def test_local_publish_current_keeps_local_roots(self):
        helper = self.materialized_helper(local=True)
        result = self.run_helper(helper, BALOOT_HOST='khalidWorks')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.worker_state / 'decision-inventory.json').is_file())
        self.assertEqual((self.worker_state / 'fix-round-limit').read_text(), 'worker\n')
        calls = (self.root / 'local-python').read_text()
        self.assertIn('decision_inventory.py publish-current ' + str(self.worker_state), calls)
        self.assertFalse((self.root / 'remote-command').exists())
        self.assertFalse((self.central_state / 'decision-inventory.json').exists())


if __name__ == '__main__':
    unittest.main()
