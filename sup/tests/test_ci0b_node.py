"""Node pin and provisioning failures use only fake archives and executables."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
with mock.patch.object(sys, 'path', [str(ROOT/'sup/ci'), *sys.path]):
    spec = importlib.util.spec_from_file_location('ci0b_install_node', ROOT/'sup/ci/install_node.py')
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)


class Response(io.BytesIO):
    status = 200

    def __init__(self, body, url):
        super().__init__(body)
        self.url = url

    def geturl(self):
        return self.url


class NodeInstallation(unittest.TestCase):
    def setUp(self):
        network = mock.patch.object(socket, 'socket', side_effect=AssertionError('network forbidden'))
        network.start()
        self.addCleanup(network.stop)
        temp = tempfile.TemporaryDirectory(prefix='ci0b-node-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pin = installer.read_pin()
        self.pin_path = self.root/'pin.json'
        self.opener = mock.Mock()

    def archive(self, version=None, npm=True, flag=True):
        version = version or self.pin['version']
        node = '#!/bin/sh\n'
        if not flag:
            node += 'if [ "$1" = --test-isolation=none ]; then exit 9; fi\n'
        node += "printf 'v" + version + "\\n'\n"
        files = {'bin/node': node.encode()}
        if npm:
            files['lib/node_modules/npm/bin/npm-cli.js'] = b'#!/bin/sh\nprintf "11.0.0\\n"\n'
        output = io.BytesIO()
        prefix = 'node-v' + self.pin['version'] + '-linux-x64/'
        with tarfile.open(fileobj=output, mode='w:gz') as package:
            for name, body in files.items():
                member = tarfile.TarInfo(prefix + name)
                member.size, member.mode = len(body), 0o755
                package.addfile(member, io.BytesIO(body))
            if npm:
                member = tarfile.TarInfo(prefix + 'bin/npm')
                member.type, member.linkname = tarfile.SYMTYPE, '../lib/node_modules/npm/bin/npm-cli.js'
                package.addfile(member)
        body = output.getvalue()
        self.pin['sha256'] = hashlib.sha256(body).hexdigest()
        self.pin_path.write_text(json.dumps(self.pin))
        self.opener.open.side_effect = lambda url, timeout: Response(body, url)

    def install(self):
        return installer.install(self.root, self.pin_path, self.opener)

    def test_committed_pin_matches_official_source_and_exact_release(self):
        self.assertEqual(self.pin['version'], '24.21.0')
        self.assertEqual(self.pin['sha256'], '6e1db87ef58b8819e5d5402eff1536491b18edd8eb7bee5ef7897876e88dc5ff')
        self.assertEqual(self.pin['version_source'], 'baloot-platform/.baloot-node-version')

    def test_pin_parsing_rejects_missing_malformed_and_nonofficial_values_before_fetch(self):
        bad = [{}, dict(self.pin, version='24'), dict(self.pin, version='v24.21.0'),
               dict(self.pin, version='18.20.0'), dict(self.pin, target='linux-arm64'),
               dict(self.pin, sha256=''), dict(self.pin, sha256='z'*64),
               dict(self.pin, tarball_url='https://example.invalid/node.tar.gz'),
               dict(self.pin, checksums_url='https://example.invalid/SHASUMS256.txt')]
        for value in bad:
            self.pin_path.write_text(json.dumps(value))
            with self.subTest(value=value), self.assertRaises((ValueError, KeyError)):
                self.install()
        self.pin_path.write_text('not json')
        with self.assertRaises(ValueError):
            self.install()
        self.pin_path.unlink()
        with self.assertRaises(OSError):
            self.install()
        self.opener.open.assert_not_called()

    def test_success_keeps_bundled_npm_symlink_and_checks_runtime(self):
        self.archive()
        path = self.install()
        self.assertTrue((path/'bin/npm').is_symlink())
        installer.check_toolchain(self.pin, path/'bin/node', path/'bin/npm')
        self.opener.open.assert_called_once_with(self.pin['tarball_url'], timeout=60)

    def test_checksum_mismatch_refused_before_archive_open(self):
        self.archive()
        self.pin['sha256'] = '0'*64
        self.pin_path.write_text(json.dumps(self.pin))
        with mock.patch.object(tarfile, 'open', side_effect=AssertionError('unverified extraction')) as unpack:
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                self.install()
            unpack.assert_not_called()
        self.assertFalse((self.root/'node').exists())

    def test_missing_bundled_npm_refused(self):
        self.archive(npm=False)
        with self.assertRaises(FileNotFoundError):
            self.install()
        self.assertFalse((self.root/'node').exists())

    def test_wrong_node_version_refused(self):
        self.archive(version='18.20.0')
        with self.assertRaisesRegex(ValueError, 'expected v24.21.0'):
            self.install()
        self.assertFalse((self.root/'node').exists())

    def test_required_flag_and_empty_npm_output_refused(self):
        self.archive(flag=False)
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        self.archive()
        path = self.install()
        (path/'bin/npm').resolve().write_text('#!/bin/sh\nexit 0\n')
        with self.assertRaisesRegex(ValueError, 'toolchain check failed'):
            installer.check_toolchain(self.pin, path/'bin/node', path/'bin/npm')

    def test_local_provision_failure_never_publishes_environment(self):
        # Exercise the real shell + prepare entrypoint without apt, sudo or HTTP.
        cli = self.root/'cli'
        (cli/'bin').mkdir(parents=True)
        (cli/'package.json').write_text(json.dumps(dict(name='@openai/codex', version='0.172.0')))
        (cli/'bin/codex.js').write_text('// fixture; never executed')
        binaries = self.root/'bin'
        binaries.mkdir()
        (binaries/'python3').symlink_to(sys.executable)
        (binaries/'mkdir').symlink_to('/bin/mkdir')
        node = binaries/'node'
        node.write_text('#!/bin/sh\nprintf "v24.21.0\\n"\n')
        node.chmod(0o755)
        env = dict(os.environ, PATH=str(binaries), HOME=str(self.root), PYTHONDONTWRITEBYTECODE='1')
        for name in ('GIT_DIR', 'GIT_WORK_TREE'):
            env.pop(name, None)
        for case in ('missing-npm', 'wrong-node', 'unsupported-flag'):
            if case == 'wrong-node':
                node.write_text('#!/bin/sh\nprintf "v18.20.0\\n"\n')
            elif case == 'unsupported-flag':
                node.write_text('#!/bin/sh\n[ "$1" != --test-isolation=none ] || exit 9\nprintf "v24.21.0\\n"\n')
                (binaries/'npm').symlink_to(node)
            destination = self.root/case
            result = subprocess.run(['/bin/bash', str(ROOT/'sup/ci/provision.sh'), '--local',
                str(ROOT), str(destination), str(cli)], env=env, capture_output=True, text=True, timeout=30)
            with self.subTest(case=case):
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('failed closed', result.stderr)
                self.assertFalse((destination/'env.sh').exists())
                self.assertNotIn('Provisioned;', result.stdout)

    def test_redirect_and_default_transport_guard(self):
        self.archive()
        with mock.patch.object(installer.urllib.request, 'build_opener', return_value=self.opener) as build:
            installer.install(self.root, self.pin_path)
        self.assertTrue(any(isinstance(h, installer.RejectRedirects) for h in build.call_args.args))
        self.assertEqual(next(h for h in build.call_args.args
            if isinstance(h, installer.urllib.request.ProxyHandler)).proxies, {})

    def test_tmp_node_and_dangling_system_link_are_refused(self):
        self.archive()
        installed = self.install()
        for tool in ('node', 'npm'):
            with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, 'isolation_policy.SYSTEM_TREES'):
                installer.check_system_executable(installed/'bin'/tool)
        node = installed/'bin/node'
        link = self.root/'system-node'
        link.symlink_to(node)
        with self.assertRaisesRegex(ValueError, 'isolation_policy.SYSTEM_TREES'):
            installer.check_system_executable(link)
        node.unlink()
        with self.assertRaises(FileNotFoundError):
            installer.check_system_executable(link)

    def test_usr_local_install_is_accepted_only_if_resolved_file_exists(self):
        # Model the privileged publication without writing host system files.
        node = Path('/usr/local/lib/node-' + self.pin['version'] + '/bin/node')
        with mock.patch.object(Path, 'resolve', return_value=node), \
                mock.patch.object(Path, 'is_file', return_value=True):
            self.assertEqual(installer.check_system_executable(), node)
        with mock.patch.object(Path, 'resolve', return_value=node), \
                mock.patch.object(Path, 'is_file', return_value=False):
            with self.assertRaisesRegex(ValueError, 'real file'):
                installer.check_system_executable()

    def test_policy_module_owns_mounts_and_destination_selection(self):
        self.archive()
        node = self.install()/'bin/node'
        self.assertEqual(Path(installer.isolation_policy.__file__).resolve(),
                         ROOT/'sup/isolation_policy.py')
        self.assertEqual(installer.system_destination(self.pin),
                         Path('/usr/local/lib/node-' + self.pin['version']))
        # A changed production policy changes admission immediately, with no
        # parallel mount allowlist in provisioning.
        with mock.patch.object(installer.isolation_policy, 'SYSTEM_TREES', (str(self.root),)):
            self.assertEqual(installer.check_system_executable(node), node)
            with self.assertRaisesRegex(ValueError, 'no Node installation location'):
                installer.system_destination(self.pin)
        with mock.patch.object(installer.isolation_policy, 'SYSTEM_TREES', ('/usr/lib',)):
            self.assertEqual(installer.system_destination(self.pin),
                             Path('/usr/lib/node-pinned-' + self.pin['version']))

    def test_unmounted_node_prevents_environment_publication(self):
        with mock.patch.object(sys, 'path', [str(ROOT/'sup/ci'), *sys.path]):
            spec = importlib.util.spec_from_file_location('ci0b_prepare_node', ROOT/'sup/ci/prepare.py')
            prepare = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(prepare)
        self.archive()
        node = self.install()/'bin/node'
        cli = self.root/'cli'
        (cli/'bin').mkdir(parents=True)
        (cli/'package.json').write_text(json.dumps(dict(name='@openai/codex', version='0.172.0')))
        (cli/'bin/codex.js').touch()
        provision = self.root/'provision'
        provision.mkdir()
        with mock.patch.object(prepare, 'check_toolchain'), \
                mock.patch.object(prepare, 'check_system_executable',
                                  side_effect=lambda: installer.check_system_executable(node)), \
                mock.patch.dict(os.environ, HOME=str(self.root)):
            with self.assertRaisesRegex(ValueError, 'isolation_policy.SYSTEM_TREES'):
                prepare.prepare(ROOT, provision, cli, local=True)
        self.assertFalse((provision/'env.sh').exists())
        self.assertFalse((provision/'provision.json').exists())


class ProductionNodeResolution(unittest.TestCase):
    # npm enables Node's compile cache in private /tmp. Contents alone say
    # nothing about isolation: require tmpfs and hide a fresh outside marker.
    probe = '''
const fs = require('fs');
const resolved = fs.realpathSync('/usr/bin/node');
if (!fs.statSync(resolved).isFile()) throw Error('Node target missing');
const npm = fs.realpathSync('/usr/bin/npm');
if (!fs.statSync(npm).isFile()) throw Error('npm target missing');
if (fs.existsSync(process.argv[1])) throw Error('outside /tmp marker is visible');
if (fs.statfsSync('/tmp').type !== 0x01021994) throw Error('/tmp is not tmpfs');
console.log('NODE_SANDBOX_OK ' + resolved + ' ' + process.version);
'''

    def probe_command(self, marker):
        # Shell launches npm before the assertions, including on hosts that
        # return EPERM for Node's child_process.spawnSync.
        return ['/bin/sh', '-c', '/usr/bin/npm --version >/dev/null && '
                'exec /usr/bin/node -e "$1" "$2"', '_', self.probe, str(marker)]

    def check_namespace_denial(self, run):
        if run.returncode and run.stderr.startswith('bwrap:') and (
                'Operation not permitted' in run.stderr or
                'No permissions to create new namespace' in run.stderr):
            reason = 'host denies production namespaces: ' + run.stderr.strip()
            if os.environ.get('PILOT_TEST_ROOT'):
                self.fail(reason + ' (isolated qualification must fail closed)')
            self.skipTest(reason)

    def assert_probe_success(self, run):
        self.check_namespace_denial(run)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), 'NODE_SANDBOX_OK ' +
            str(installer.check_system_executable()) + ' v' + installer.read_pin()['version'])

    def test_namespace_denial_fails_under_wrapper_and_skips_only_outside(self):
        denied = subprocess.CompletedProcess([], 1, '',
            'bwrap: No permissions to create new namespace: Operation not permitted')
        with mock.patch.dict(os.environ, PILOT_TEST_ROOT='/private/qualification'):
            with self.assertRaisesRegex(AssertionError, 'must fail closed'):
                self.assert_probe_success(denied)
        outside = dict(os.environ)
        outside.pop('PILOT_TEST_ROOT', None)
        with mock.patch.dict(os.environ, outside, clear=True):
            with self.assertRaisesRegex(unittest.SkipTest, 'host denies production namespaces'):
                self.assert_probe_success(denied)

    def test_tmp_probe_accepts_private_tmpfs_and_rejects_host_tmp(self):
        # Run the very same post-npm probe with actual mounts even on hosts
        # that deny the production network namespace. This filesystem-only
        # sensitivity check does not replace the full production test below.
        with tempfile.NamedTemporaryFile(prefix='ci0b-host-tmp-', dir='/tmp') as marker:
            command = ['bwrap', '--unshare-user', '--unshare-pid', '--ro-bind', '/', '/',
                       '--dev', '/dev', '--proc', '/proc', '--clearenv',
                       '--setenv', 'HOME', '/home/agent', '--setenv', 'TMPDIR', '/tmp',
                       '--setenv', 'PATH', '/usr/bin:/bin',
                       '--setenv', 'NPM_CONFIG_CACHE', '/tmp/npm', '--chdir', '/']
            private = subprocess.run([*command, '--tmpfs', '/tmp', '--',
                *self.probe_command(marker.name)], capture_output=True, text=True, timeout=30)
            self.assert_probe_success(private)
            # Read-only avoids writing npm's cache into the outside /tmp.
            # Disable its cache only for this deliberately broken mount.
            exposed = subprocess.run([*command, '--ro-bind', '/tmp', '/tmp',
                '--setenv', 'NODE_DISABLE_COMPILE_CACHE', '1', '--',
                *self.probe_command(marker.name)], capture_output=True, text=True, timeout=30)
            self.check_namespace_denial(exposed)
            self.assertNotEqual(exposed.returncode, 0)
            self.assertIn('outside /tmp marker is visible', exposed.stderr)
            self.assertNotIn('NODE_SANDBOX_OK', exposed.stdout)
            # An empty-of-marker directory on the system filesystem also
            # fails: hiding the marker alone is insufficient.
            non_tmpfs = subprocess.run([*command, '--ro-bind', '/usr', '/tmp',
                '--setenv', 'NODE_DISABLE_COMPILE_CACHE', '1', '--',
                *self.probe_command(marker.name)], capture_output=True, text=True, timeout=30)
            self.check_namespace_denial(non_tmpfs)
            self.assertNotEqual(non_tmpfs.returncode, 0)
            self.assertIn('/tmp is not tmpfs', non_tmpfs.stderr)
            self.assertNotIn('NODE_SANDBOX_OK', non_tmpfs.stdout)

    def test_node_resolves_inside_production_sandbox(self):
        # Reuse the production sandbox and existing fixture helper. Synthetic
        # login files and socket placeholders only; no model or network calls.
        from sup.tests.test_isolation import fixture_config
        from isolation_policy import sandbox, surface, SYSTEM_TREES, SYSTEM_FILES
        with tempfile.TemporaryDirectory(prefix='ci0b-node-sandbox-') as temp, \
                tempfile.NamedTemporaryFile(prefix='ci0b-host-tmp-', dir='/tmp') as marker:
            root = Path(temp)
            (root/'task').mkdir()
            result = root/'result'
            result.mkdir()
            socket_path = root/'socket'
            socket_path.touch()
            (root/'empty-start-marker').touch()
            login = root/'login'
            login.mkdir()
            for name in ('auth.json', 'config.toml'):
                (login/name).write_text('{}\n')
            config = fixture_config(root)
            config['login'] = [str(login/name) for name in ('auth.json', 'config.toml')]
            config['ro'] = [path for path in (*SYSTEM_TREES, *SYSTEM_FILES) if Path(path).exists()]
            config.update(surface(config))
            command = sandbox(config, str(socket_path), str(result), [])
            command = command[:command.index('/bin/sh')] + self.probe_command(marker.name)
            run = subprocess.run(command, capture_output=True, text=True, timeout=30)
            self.assert_probe_success(run)


if __name__ == '__main__':
    unittest.main()
