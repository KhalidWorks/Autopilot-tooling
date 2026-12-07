"""Runner inputs fail closed and retain the real kernel write boundary."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class RunnerIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='ci0b-inputs-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root/'home'
        (self.home/'.config').mkdir(parents=True)
        tools = self.root/'tools'
        tools.mkdir()
        cli = self.root/'cli'
        (cli/'bin').mkdir(parents=True)
        (cli/'package.json').write_text(json.dumps(dict(name='@openai/codex', version='0.172.0')))
        (cli/'bin/codex.js').write_text('// wrapper metadata fixture; never executed\n')
        self.env = dict(os.environ, HOME=str(self.home), PILOT_TREE=str(ROOT),
            PILOT_TEST_TOOLS_ROOT=str(tools), PILOT_CODEX_INSTALL=str(cli),
            PILOT_TEST_HOST_HOME=str(self.home), PILOT_TEST_HOST_CONFIG=str(self.home/'.config'))
        self.env.pop('PILOT_TEST_ROOT', None)
        self.env.pop('PILOT_TEST_LOG_DIR', None)
        self.env.pop('PILOT_TEST_CONTEXT', None)
        self.env.pop('GIT_DIR', None)
        self.env.pop('GIT_WORK_TREE', None)

    def run_wrapper(self, *command):
        invocation = ['bash', str(ROOT/'sup/test-isolated.sh'), *command]
        if Path('/run/pilot-test-isolation.json').exists():
            # These are outer-input fixtures. When the suite itself is isolated,
            # give them a fresh /run; the genuine outer host mask stays mounted.
            invocation = [shutil.which('bwrap'), '--unshare-user', '--ro-bind', '/', '/', '--dev', '/dev',
                          '--proc', '/proc', '--bind', '/tmp', '/tmp', '--tmpfs', '/run',
                          '--', *invocation]
        return subprocess.run(invocation,
            env=self.env, text=True, capture_output=True, timeout=30)

    def test_missing_explicit_inputs_never_execute_payload(self):
        for variable in ('PILOT_CODEX_INSTALL', 'PILOT_TEST_TOOLS_ROOT',
                         'PILOT_TEST_HOST_HOME', 'PILOT_TEST_HOST_CONFIG'):
            with self.subTest(variable=variable):
                value = self.env.pop(variable)
                result = self.run_wrapper('/bin/echo', 'PAYLOAD_EXECUTED')
                self.env[variable] = value
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(variable, result.stderr)
                self.assertNotIn('PAYLOAD_EXECUTED', result.stdout)

    def test_relative_missing_and_overbroad_masks_fail_closed(self):
        for value in ('relative', str(self.root/'missing'), '/', str(self.home)):
            with self.subTest(value=value):
                self.env['PILOT_TEST_HOST_CONFIG'] = value
                result = self.run_wrapper('/bin/echo', 'PAYLOAD_EXECUTED')
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('PAYLOAD_EXECUTED', result.stdout)

    def test_decoy_home_and_config_refused_before_payload(self):
        decoy = self.root/'decoy'
        (decoy/'.config').mkdir(parents=True)
        self.env.update(PILOT_TEST_HOST_HOME=str(decoy),
                        PILOT_TEST_HOST_CONFIG=str(decoy/'.config'))
        result = self.run_wrapper('/bin/echo', 'PAYLOAD_EXECUTED')
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn('PILOT_TEST_HOST_HOME must resolve to the invoking HOME', result.stderr)
        self.assertNotIn('PAYLOAD_EXECUTED', result.stdout)

    def test_normal_invoking_home_accepted(self):
        result = self.run_wrapper('/bin/echo', 'NORMAL_HOME_OK')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'NORMAL_HOME_OK')

    def test_forged_nested_environment_refused_before_payload(self):
        for token in ('', 'forged-token', str(self.root/'forged.json')):
            with self.subTest(token=token):
                (self.root/'forged.json').write_text(json.dumps(dict(token=token)))
                self.env['PILOT_TEST_CONTEXT'] = token
                result = self.run_wrapper('/bin/echo', 'PAYLOAD_EXECUTED')
                self.assertEqual(result.returncode, 125, result.stderr)
                self.assertIn('token without wrapper context', result.stderr)
                self.assertNotIn('PAYLOAD_EXECUTED', result.stdout)

    def test_nested_wrapper_retains_genuine_home_mask_and_readonly_context(self):
        (self.home/'.config/sentinel').write_text('private fixture')
        probe = r'''
import errno, json, os
from pathlib import Path
record = Path('/run/pilot-test-isolation.json')
saved = json.loads(record.read_text())
assert saved['host']['path'] == os.environ['PILOT_TEST_HOST_HOME']
assert saved['home']['path'] == os.environ['HOME']
host = Path(os.environ['PILOT_TEST_HOST_HOME'])
assert host.stat().st_ino == saved['host']['inode']
assert not (host/'.config/sentinel').exists()
try:
    record.write_text('{}')
    raise AssertionError('context was writable')
except OSError as error:
    assert error.errno == errno.EROFS, error
assert not list(Path('/tmp').glob('pilot-context.*'))
print('NESTED_MASK_OK')
'''
        # check_companions() removes PILOT_TEST_ROOT, so nesting must not rely on it.
        nested = ['env', '-u', 'PILOT_TEST_ROOT', 'bash', str(ROOT/'sup/test-isolated.sh')]
        result = self.run_wrapper(*nested, *nested, 'python3', '-B', '-c', probe)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'NESTED_MASK_OK')
        self.assertEqual((self.home/'.config/sentinel').read_text(), 'private fixture')

    def test_nested_decoy_home_private_home_and_token_tampering_refused(self):
        probe = r'''
import os, subprocess
from pathlib import Path
home = Path(os.environ['HOME'])
decoy = home/'decoy'
(decoy/'.config').mkdir(parents=True)
for changes in (
    dict(PILOT_TEST_HOST_HOME=str(decoy), PILOT_TEST_HOST_CONFIG=str(decoy/'.config')),
    dict(HOME=str(decoy)),
    dict(HOME=str(decoy), PILOT_TEST_HOST_HOME=str(decoy),
         PILOT_TEST_HOST_CONFIG=str(decoy/'.config')),
    dict(PILOT_TEST_CONTEXT='forged-token'),
    dict(PILOT_TEST_CONTEXT=''),
):
    result = subprocess.run(['bash', os.environ['PILOT_TREE']+'/sup/test-isolated.sh',
                             '/bin/echo', 'PAYLOAD_EXECUTED'],
                            env=dict(os.environ, **changes), text=True, capture_output=True)
    assert result.returncode == 125, (changes, result.stderr)
    assert 'PAYLOAD_EXECUTED' not in result.stdout
    assert 'nested' in result.stderr, result.stderr
env = dict(os.environ)
env.pop('PILOT_TEST_CONTEXT')
result = subprocess.run(['bash', os.environ['PILOT_TREE']+'/sup/test-isolated.sh',
                         '/bin/echo', 'PAYLOAD_EXECUTED'],
                        env=env, text=True, capture_output=True)
assert result.returncode == 125, result.stderr
assert 'invalid nested context token' in result.stderr
assert 'PAYLOAD_EXECUTED' not in result.stdout
# An arbitrary directory mounted over the host mask must not pass as that mask.
result = subprocess.run(['bwrap', '--ro-bind', '/', '/', '--ro-bind', str(decoy),
                         os.environ['PILOT_TEST_HOST_CONFIG'], '--', 'bash',
                         os.environ['PILOT_TREE']+'/sup/test-isolated.sh',
                         '/bin/echo', 'PAYLOAD_EXECUTED'],
                        text=True, capture_output=True)
assert result.returncode == 125, result.stderr
assert 'nested host config mask is missing' in result.stderr, result.stderr
assert 'PAYLOAD_EXECUTED' not in result.stdout
print('NESTED_TAMPERING_REFUSED')
'''
        result = self.run_wrapper('python3', '-B', '-c', probe)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'NESTED_TAMPERING_REFUSED')

    def test_symlinked_invoking_home_and_inputs_resolve_to_physical_mask(self):
        alias = self.root/'home-link'
        alias.symlink_to(self.home, target_is_directory=True)
        (self.home/'.config/sentinel').write_text('private fixture')
        self.env.update(HOME=str(alias), PILOT_TEST_HOST_HOME=str(alias),
                        PILOT_TEST_HOST_CONFIG=str(alias/'.config'))
        probe = 'test ! -e "$1/.config/sentinel" && echo SYMLINK_HOME_OK'
        result = self.run_wrapper('/bin/sh', '-c', probe, '_', str(self.home))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'SYMLINK_HOME_OK')
        self.assertEqual((self.home/'.config/sentinel').read_text(), 'private fixture')

    def test_invalid_cli_metadata_refused_even_with_python_optimization(self):
        cli = self.root/'invalid-cli'
        (cli/'bin').mkdir(parents=True)
        (cli/'bin/codex.js').write_text('// invalid package fixture; never executed\n')
        (cli/'package.json').write_text(json.dumps(dict(name='wrong-package', version='0.172.0')))
        self.env.update(PILOT_CODEX_INSTALL=str(cli), PYTHONOPTIMIZE='1')
        result = self.run_wrapper('/bin/echo', 'PAYLOAD_EXECUTED')
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn('invalid Codex package metadata', result.stderr)
        self.assertNotIn('PAYLOAD_EXECUTED', result.stdout)

    def test_namespace_denial_is_failure_without_fallback(self):
        binary = self.root/'bin'
        binary.mkdir()
        bwrap = binary/'bwrap'
        bwrap.write_text('#!/bin/sh\necho namespace-denied-fixture >&2\nexit 1\n')
        bwrap.chmod(0o755)
        self.env['PATH'] = str(binary)+':'+os.environ['PATH']
        result = self.run_wrapper('/bin/echo', 'PAYLOAD_EXECUTED')
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn('unprivileged user namespaces', result.stderr)
        self.assertNotIn('PAYLOAD_EXECUTED', result.stdout)

    def test_real_boundary_readonly_trees_mask_and_private_writes(self):
        (self.home/'.config/sentinel').write_text('private fixture')
        probe = r'''
import errno, os
from pathlib import Path
for root in (os.environ['PILOT_TREE'], os.environ['PILOT_TEST_TOOLS_ROOT']):
    try:
        (Path(root)/'.ci0b-write-probe').touch()
        raise AssertionError('readonly tree was writable')
    except OSError as error:
        assert error.errno == errno.EROFS, error
assert not (Path(os.environ['PILOT_TEST_HOST_CONFIG'])/'sentinel').exists()
assert Path(os.environ['CODEX_HOME'], 'auth.json').read_text() == '{}\n'
assert os.environ['PYTHONDONTWRITEBYTECODE'] == '1'
assert 'PYTHONPYCACHEPREFIX' not in os.environ
assert 'GIT_DIR' not in os.environ and 'GIT_WORK_TREE' not in os.environ
assert all(name not in os.environ for name in ('GH_TOKEN', 'GITHUB_TOKEN', 'TELEGRAM_BOT_TOKEN'))
assert Path(os.environ['PILOT_CODEX_INSTALL'], 'package.json').is_file()
Path(os.environ['HOME'], 'private-write').touch()
Path(os.environ['BALOOT_STATE'], 'private-write').touch()
print('BOUNDARY_OK')
'''
        self.env.update(GH_TOKEN='fixture', GITHUB_TOKEN='fixture', TELEGRAM_BOT_TOKEN='fixture')
        result = self.run_wrapper('python3', '-B', '-c', probe)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'BOUNDARY_OK')
        self.assertEqual((self.home/'.config/sentinel').read_text(), 'private fixture')
        self.assertFalse((self.home/'private-write').exists())

    def test_pin_and_provision_contract(self):
        # Local mode's pin rejection is exercised without invoking apt/network.
        cli = self.root/'wrong-cli'
        cli.mkdir()
        (cli/'package.json').write_text(json.dumps(dict(name='@openai/codex', version='0.0.0')))
        result = subprocess.run(['bash', str(ROOT/'sup/ci/provision.sh'), '--local',
            str(ROOT), str(self.root/'provision'), str(cli)],
            env=self.env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('expected exact @openai/codex@0.172.0', result.stderr)
        self.assertFalse((self.root/'provision/env.sh').exists())

    def test_system_node_needs_no_extra_bind_and_is_readonly(self):
        node = self.root/'node'
        node.mkdir()
        (node/'sentinel').write_text('must stay hidden')
        self.env['PILOT_NODE_INSTALL'] = str(node)
        probe = r'''
import os, subprocess
from pathlib import Path
root = Path(os.environ['PILOT_NODE_INSTALL'])
assert not (root/'sentinel').exists()
node = Path('/usr/bin/node').resolve(strict=True)
assert node.is_file()
assert os.statvfs(node).f_flag & os.ST_RDONLY
subprocess.run(['/usr/bin/node', '--test-isolation=none', '--version'],
               check=True, stdout=subprocess.DEVNULL)
subprocess.run(['/usr/bin/npm', '--version'], env=dict(os.environ, PATH='/usr/bin:/bin'),
               check=True, stdout=subprocess.DEVNULL)
print('NODE_BOUNDARY_OK')
'''
        result = self.run_wrapper('python3', '-B', '-c', probe)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'NODE_BOUNDARY_OK')
        self.assertFalse((node/'outside-write').exists())


if __name__ == '__main__':
    unittest.main()
