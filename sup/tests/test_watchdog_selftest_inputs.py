"""The scheduled self-test of a landed generation uses its pinned landing receipt."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

from sup.tests import test_polish2_b5_watchdog as shell_fixture
from sup.watchdog_parts import selftest_launch

SUP = Path(__file__).resolve().parents[1]
GENERATION = 'a' * 64
HOST = {'PILOT_CODEX_INSTALL': '/fixture/codex', 'PILOT_TEST_HOST_HOME': '/fixture/home',
        'PILOT_TEST_HOST_CONFIG': '/fixture/home/.config'}
CAPTURE = '''{
  printf 'base=%s\\n' "$TRUSTED_PR_BASE"
  printf 'root=%s\\n' "$PILOT_SIZE_GIT_ROOT"
  printf 'scope=%s\\n' "$PILOT_TEST_SCOPE"
  printf 'shard=%s\\n' "${PILOT_TEST_SHARD-unset}"
  printf 'migration=%s\\n' "$PILOT_SIZE_BOOTSTRAP_MIGRATION"
  printf 'codex=%s\\n' "$PILOT_CODEX_INSTALL"
  printf 'head=%s\\n' "$(git -C "$PILOT_SIZE_GIT_ROOT" rev-parse HEAD)"
  printf 'origin=%s\\n' "$(git -C "$PILOT_SIZE_GIT_ROOT" rev-parse origin/main)"
  printf 'tracked=%s\\n' "$(git -C "$PILOT_SIZE_GIT_ROOT" ls-files | tr '\\n' ' ')"
  printf 'second=%s\\n' "$(cat "$PILOT_SIZE_GIT_ROOT/second.txt")"
  printf 'clean=%s\\n' "$(git -C "$PILOT_SIZE_GIT_ROOT" status --porcelain | wc -l)"
  printf 'testroot=%s\\n' "${PILOT_TEST_ROOT-unset}"
} > "$SELFTEST_CAPTURE"
'''


def git(*args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')
    command = ['git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', *args]
    return subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout.strip()


class LandedInputs(unittest.TestCase):
    setUp_shell = shell_fixture.Shell.setUp
    tick = shell_fixture.Shell.tick

    def setUp(self):
        self.setUp_shell()
        base = Path(self.tmp.name)
        for name in ('pilot_git.py', 'git_worktree_guard.py'):
            shutil.copy2(SUP/name, self.root/'sup'/name)
        shutil.copytree(SUP/'scope_production', self.root/'sup/scope_production')
        (self.root/'sup/landing.py').write_text('def isolated_host_inputs():\n    return '+repr(HOST)+'\n')
        work = base/'work'
        git('init', '-q', str(work))
        (work/'first.txt').write_text('first\n')
        git('-C', str(work), 'add', '-A')
        git('-C', str(work), 'commit', '-q', '-m', 'base')
        self.base = git('-C', str(work), 'rev-parse', 'HEAD')
        (work/'second.txt').write_text('second\n')
        git('-C', str(work), 'add', '-A')
        git('-C', str(work), 'commit', '-q', '-m', 'head')
        self.head = git('-C', str(work), 'rev-parse', 'HEAD')
        self.tooling = work/'.git'
        self.deployment = base/'deploy'
        (self.deployment/'receipts').mkdir(parents=True)
        (self.deployment/'generations'/GENERATION).mkdir(parents=True)
        self.write_inputs()
        self.capture = base/'capture.txt'
        (self.root/'sup/selftest.sh').write_text(CAPTURE)
        self.env = {'PATH': self.env['PATH'], 'HOME': str(base), 'BALOOT_NOTIFY': '1',
                    'SELFTEST_CAPTURE': str(self.capture), 'AP3_DEPLOYMENT': str(self.deployment),
                    'AP3_LANDED_GENERATION': GENERATION, 'AP3_TOOLING': str(self.tooling)}

    def write_inputs(self, receipt=None, source=None):
        receipt = receipt or dict(generation=GENERATION, previous=self.base, commit=self.head)
        source = source or dict(schema=1, generation='b'*64, commit=self.head)
        (self.deployment/'receipts'/(GENERATION+'.json')).write_text(json.dumps(receipt))
        (self.deployment/'generations'/GENERATION/'generation.json').write_text(json.dumps(source))

    def captured(self):
        return dict(line.split('=', 1) for line in self.capture.read_text().splitlines())

    def environ(self):
        return {key: self.env[key] for key in ('AP3_DEPLOYMENT', 'AP3_LANDED_GENERATION', 'AP3_TOOLING')}

    def test_clean_environment_runs_selftest_with_receipt_base_and_head(self):
        source = self.root/'baloot-state/selftest-source'
        source.mkdir(parents=True)
        (source/'stale-marker').write_text('previous run\n')
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.captured()
        self.assertEqual((row['base'], row['head']), (self.base, self.head))
        self.assertEqual(row['origin'], self.base)
        self.assertEqual(row['root'], str(source))
        self.assertEqual((row['scope'], row['shard'], row['migration']), ('full', 'unset', '0'))
        self.assertEqual(row['codex'], HOST['PILOT_CODEX_INSTALL'])
        self.assertEqual(row['tracked'].split(), ['first.txt', 'second.txt'])
        self.assertEqual((row['second'], row['clean']), ('second', '0'))
        self.assertFalse((source/'stale-marker').exists())
        completion = json.loads((self.root/'baloot-state/selftest-receipts.json').read_text())
        log = (self.root/'baloot-state'/completion['last_pass']['log']).read_text()
        self.assertIn('selftest inputs: base='+self.base+' head='+self.head+' scope=full shard=none', log)

    def test_inherited_base_scope_shard_and_migration_are_replaced(self):
        self.env.update(TRUSTED_PR_BASE='f'*40, PILOT_TEST_SCOPE='scoped', PILOT_TEST_SHARD='1/2',
                        PILOT_SIZE_BOOTSTRAP_MIGRATION='1', PILOT_SIZE_GIT_ROOT='/elsewhere',
                        PILOT_TEST_ROOT='/elsewhere')
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.captured()
        self.assertEqual((row['base'], row['scope'], row['shard'], row['migration']),
                         (self.base, 'full', 'unset', '0'))
        self.assertEqual(row['root'], str(self.root/'baloot-state/selftest-source'))
        self.assertEqual(row['testroot'], 'unset')

    def test_environment_drops_qualification_inputs_and_pins_bootstrap_migration(self):
        inherited = {key: '/inherited' for key in selftest_launch.DROPPED}
        inherited.update(KEEP='kept', PILOT_SIZE_BOOTSTRAP_MIGRATION='1')
        env = selftest_launch.selftest_environment(inherited, self.base, Path('/root'), HOST)
        self.assertFalse(set(selftest_launch.DROPPED) & set(env))
        self.assertEqual(set(selftest_launch.DROPPED), {'GIT_DIR', 'GIT_WORK_TREE', 'PYTHONPATH', 'PYTHONHOME',
                                                        'PILOT_TEST_ROOT', 'PILOT_TEST_SHARD'})
        self.assertEqual((env['KEEP'], env['PILOT_SIZE_BOOTSTRAP_MIGRATION']), ('kept', '0'))
        bootstrap = selftest_launch.BOOTSTRAP_BASE
        env = selftest_launch.selftest_environment(inherited, bootstrap, Path('/root'), HOST)
        self.assertEqual((env['TRUSTED_PR_BASE'], env['PILOT_SIZE_BOOTSTRAP_MIGRATION']), (bootstrap, '1'))

    def stale_source_is_replaced(self, stale):
        source = self.root/'baloot-state/selftest-source'
        target = Path(self.tmp.name)/'outside'
        target.mkdir()
        (target/'keep').write_text('outside\n')
        source.parent.mkdir(parents=True, exist_ok=True)
        if stale == 'symlink':
            source.symlink_to(target, target_is_directory=True)
        else:
            source.write_text('stale\n')
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(source.is_dir() and not source.is_symlink())
        self.assertEqual(self.captured()['second'], 'second')
        self.assertEqual(sorted(p.name for p in target.iterdir()), ['keep'])

    def test_stale_symlink_source_root_is_replaced_without_following_it(self):
        self.stale_source_is_replaced('symlink')

    def test_stale_file_source_root_is_replaced(self):
        self.stale_source_is_replaced('file')

    def test_host_input_failure_is_a_recorded_refusal(self):
        (self.root/'sup/landing.py').write_text('def isolated_host_inputs():\n    raise KeyError("host")\n')
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.capture.exists())
        row = json.loads((self.root/'baloot-state/selftest-receipts.json').read_text())
        log = (self.root/'baloot-state'/row['completion']['log']).read_text()
        self.assertIn('REFUSE landed self-test inputs:', log)

    def test_host_input_import_failure_is_a_recorded_refusal(self):
        (self.root/'sup/landing.py').write_text('raise ImportError("fixture landing")\n')
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.capture.exists())
        row = json.loads((self.root/'baloot-state/selftest-receipts.json').read_text())
        self.assertEqual(row['completion']['rc'], 2)
        log = (self.root/'baloot-state'/row['completion']['log']).read_text()
        self.assertIn('REFUSE landed self-test inputs: fixture landing', log)

    def test_failed_selftest_start_is_a_refusal(self):
        landing = types.SimpleNamespace(isolated_host_inputs=lambda: dict(HOST))
        source = Path(self.tmp.name)/'direct-source'
        stderr = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, self.environ()))
            stack.enter_context(patch.dict(sys.modules, landing=landing))
            execvpe = stack.enter_context(patch.object(selftest_launch.os, 'execvpe', side_effect=OSError('no bash')))
            stack.enter_context(redirect_stdout(io.StringIO()))
            stack.enter_context(redirect_stderr(stderr))
            rc = selftest_launch.main([str(self.root), str(source)])
        self.assertEqual(rc, 2)
        self.assertEqual(execvpe.call_args.args[0], 'bash')
        self.assertIn('REFUSE landed self-test inputs: cannot start bash: no bash', stderr.getvalue())

    def test_deeply_nested_receipt_is_refused(self):
        (self.deployment/'receipts'/(GENERATION+'.json')).write_text('['*200000+']'*200000)
        with self.assertRaisesRegex(selftest_launch.Refused, 'cannot read .*recursion'):
            selftest_launch.landed_inputs(self.environ())

    def test_missing_receipt_is_the_recorded_selftest_failure(self):
        (self.deployment/'receipts'/(GENERATION+'.json')).unlink()
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.capture.exists())
        row = json.loads((self.root/'baloot-state/selftest-receipts.json').read_text())
        self.assertEqual(row['completion']['rc'], 2)
        self.assertNotIn('last_pass', row)
        log = (self.root/'baloot-state'/row['completion']['log']).read_text()
        self.assertIn('REFUSE landed self-test inputs: cannot read', log)
        self.assertTrue(any('FAILED rc=2' in p.read_text() for p in (self.w/'spool').glob('*.txt')))

    def test_malformed_or_inconsistent_receipt_refuses_without_default(self):
        cases = (
            ('not a JSON object', [self.base, self.head], None),
            ('different generation', dict(generation='c'*64, previous=self.base, commit=self.head), None),
            ('field previous', dict(generation=GENERATION, commit=self.head), None),
            ('field previous', dict(generation=GENERATION, previous=self.base[:12], commit=self.head), None),
            ('field commit', dict(generation=GENERATION, previous=self.base, commit='HEAD'), None),
            ('differs from the landing receipt', None, dict(schema=1, commit=self.base)),
            ('merge-base --is-ancestor', dict(generation=GENERATION, previous=self.head, commit=self.base),
             dict(schema=1, commit=self.base)),
        )
        for message, receipt, source in cases:
            with self.subTest(message=message, receipt=receipt):
                self.write_inputs(receipt, source)
                with self.assertRaisesRegex(selftest_launch.Refused, message):
                    selftest_launch.landed_inputs(self.environ())
        (self.deployment/'receipts'/(GENERATION+'.json')).write_text('{')
        with self.assertRaisesRegex(selftest_launch.Refused, 'cannot read'):
            selftest_launch.landed_inputs(self.environ())

    def test_landed_identity_inputs_must_be_explicit(self):
        self.write_inputs()
        for key, value, message in (('AP3_DEPLOYMENT', 'deploy', 'absolute'), ('AP3_TOOLING', '', 'absolute'),
                                    ('AP3_LANDED_GENERATION', 'x'*64, 'name a landed generation')):
            with self.subTest(key=key):
                environ = dict(self.environ(), **{key: value})
                with self.assertRaisesRegex(selftest_launch.Refused, message):
                    selftest_launch.landed_inputs(environ)
        self.assertEqual(selftest_launch.landed_inputs(self.environ()), (self.base, self.head, str(self.tooling)))


if __name__ == '__main__':
    unittest.main()
