"""Real-CLI checks for complete, durable provisioning publication."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CODEX_VERSION = '0.172.0'


class PreparePublication(unittest.TestCase):
    def setUp(self):
        required = ('bwrap', 'strace')
        missing = [name for name in required if shutil.which(name) is None]
        if missing:
            self.fail('qualification prerequisites missing: ' + ', '.join(missing))
        self.codex = Path(os.environ.get('PILOT_TEST_CODEX_PACKAGE',
            os.environ.get('PILOT_CODEX_INSTALL',
            '/home/khalid/.npm-global/lib/node_modules/@openai/codex')))
        if not self.codex.is_dir():
            self.fail('pinned Codex package unavailable; set PILOT_TEST_CODEX_PACKAGE')
        package = json.loads((self.codex/'package.json').read_text())
        if package.get('name') != '@openai/codex' or package.get('version') != CODEX_VERSION:
            self.fail('test requires the real pinned @openai/codex@' + CODEX_VERSION)
        self.temp = tempfile.TemporaryDirectory(prefix='ci-prepare-publication-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.home = self.base/'home'
        self.home.mkdir()
        self.tree = self.base/'tree'
        shutil.copytree(ROOT, self.tree, ignore=shutil.ignore_patterns('.git', '__pycache__'))
        git_env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR'):
            git_env.pop(key, None)
        subprocess.run(['git', 'init', '-q', str(self.tree)], check=True, env=git_env)
        identity = ['git', '-C', str(self.tree), '-c', 'user.name=Pilot Test',
                    '-c', 'user.email=pilot-test@example.invalid']
        subprocess.run(identity + ['add', '-f', '-A'], check=True, env=git_env)
        subprocess.run(identity + ['commit', '-q', '-m', 'private provisioning fixture'],
                       check=True, env=dict(git_env, GIT_AUTHOR_DATE='2000-01-01T00:00:00Z',
                                            GIT_COMMITTER_DATE='2000-01-01T00:00:00Z'))

    def invoke(self, name, inject=False):
        root = self.base/name
        root.mkdir()
        trace = self.base/(name + '.trace')
        command = ['strace', '-f', '-yy', '-e', 'trace=rename,fsync', '-o', str(trace)]
        if inject:
            command = ['strace', '-f', '-e', 'inject=rename:error=EIO:when=2',
                       '-yy', '-e', 'trace=rename,fsync', '-o', str(trace)]
        command += [sys.executable, '-B', str(ROOT/'sup/ci/prepare.py'), '--tree', str(self.tree),
                    '--root', str(root), '--codex', str(self.codex), '--local']
        command = ['bwrap', '--unshare-user', '--unshare-pid', '--ro-bind', '/', '/',
                   '--bind', '/tmp', '/tmp', '--dev', '/dev', '--proc', '/proc',
                   '--bind', str(self.base), str(self.base), '--tmpfs', '/run', '--', *command]
        env = dict(os.environ, HOME=str(self.home), PYTHONDONTWRITEBYTECODE='1')
        inherited_test_context = {'GIT_DIR', 'GIT_WORK_TREE', 'PILOT_NODE_INSTALL',
            'PILOT_TREE', 'PILOT_CODEX_INSTALL', 'PILOT_READONLY_ROOT',
            'CODEX_TASKS_DEVTOOLS', 'BALOOT_STATE', 'BALOOT_HOST', 'TMPDIR',
            'CODEX_HOME', 'CLAUDE_CONFIG_DIR'}
        for key in tuple(env):
            if key.startswith('PILOT_TEST_') or key in inherited_test_context:
                env.pop(key)
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=240)
        return root, trace, result

    def test_cli_publishes_matching_complete_generation(self):
        root, trace, result = self.invoke('success')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Provisioned; source ', result.stdout)
        for path in (root/'env.sh', root/'provision.json', root/'current'):
            self.assertTrue(os.path.lexists(path), path)
        self.assertTrue((root/'env.sh').is_symlink())
        self.assertTrue((root/'provision.json').is_symlink())
        self.assertEqual(os.readlink(root/'env.sh'), 'current/env.sh')
        self.assertEqual(os.readlink(root/'provision.json'), 'current/provision.json')
        env = root/'env.sh'
        metadata = json.loads((root/'provision.json').read_text())
        self.assertEqual(metadata['generation_id'], subprocess.check_output(
            ['/bin/bash', '-c', '. "$1"; printf %s "$PILOT_PROVISION_GENERATION"',
             'source-generation', str(env)], text=True))
        sourced = subprocess.check_output(['/bin/bash', '-c', '. "$1"; env -0',
            'source-environment', str(env)])
        exported = dict(item.split(b'=', 1) for item in sourced.split(b'\0') if b'=' in item)
        for key, value in metadata['environment'].items():
            self.assertEqual(exported[key.encode()], value.encode(), key)
        self.assertEqual(metadata['mode'], 'local-existing-package')
        self.assertEqual(metadata['codex_version'], CODEX_VERSION)
        self.assertEqual(metadata['node_version'], '24.21.0')
        self.assertEqual(set(metadata['environment']), {
            'PILOT_TREE', 'PILOT_TEST_TOOLS_ROOT', 'PILOT_CODEX_INSTALL',
            'PILOT_TEST_HOST_HOME', 'PILOT_TEST_HOST_CONFIG', 'PYTHONDONTWRITEBYTECODE'})
        self.assertIn('rename(', trace.read_text())

    def test_failure_before_pointer_switch_never_exposes_current_setup(self):
        root, trace, result = self.invoke('injected-failure', inject=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn('Provisioned;', result.stdout)
        records = trace.read_text()
        self.assertRegex(records, r'rename\(.*current.*\) = -1 EIO')
        self.assertTrue(os.path.lexists(root/'env.sh'))
        self.assertTrue(os.path.lexists(root/'provision.json'))
        self.assertFalse(os.path.lexists(root/'current'))
        sourced = subprocess.run(['/bin/bash', '-c', '. "$1"', 'source-failure',
                                  str(root/'env.sh')], capture_output=True, text=True)
        self.assertNotEqual(sourced.returncode, 0)

    def test_files_and_directory_are_flushed_before_activation(self):
        root, trace, result = self.invoke('flush-order')
        self.assertEqual(result.returncode, 0, result.stderr)
        records = trace.read_text().splitlines()
        switch = next(i for i, line in enumerate(records)
                      if 'rename(' in line and 'current' in line and ') = 0' in line)
        staged_name = Path(os.readlink(root/'current')).name
        staged = str(root/staged_name)
        file_syncs = []
        for filename in ('env.sh', 'provision.json'):
            pattern = re.compile(r'fsync\(\d+<' + re.escape(staged + '/' + filename) +
                                 r'>\) = 0')
            index = next((i for i, line in enumerate(records[:switch])
                          if pattern.search(line)), None)
            self.assertIsNotNone(index, f'missing fsync for staged {filename}')
            file_syncs.append(index)
        directory_pattern = re.compile(r'fsync\(\d+<' + re.escape(staged) + r'>\) = 0')
        directory_sync = next((i for i, line in enumerate(records[:switch])
                                if directory_pattern.search(line)), None)
        self.assertIsNotNone(directory_sync, 'missing fsync for staged directory')
        self.assertLess(max(file_syncs), directory_sync,
                        'staged directory must be fsynced after both staged files')
        self.assertLess(directory_sync, switch,
                        'staged directory must be fsynced before pointer switch')
        post = '\n'.join(records[switch+1:])
        self.assertRegex(post, r'fsync\(.*' + re.escape(str(root)) + r'.*\) = 0')


if __name__ == '__main__':
    unittest.main()
