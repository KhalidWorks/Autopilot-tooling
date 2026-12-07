"""A fake registry exercises supply-chain checks without any network access."""
import base64
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import socket
import tarfile
import tempfile
import unittest
from unittest import mock
import urllib.error

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('ci0b_install_codex', ROOT/'sup/ci/install_codex.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class RegistryResponse(io.BytesIO):
    status = 200

    def __init__(self, body, url):
        super().__init__(body)
        self.url = url

    def geturl(self):
        return self.url


class FakeRegistry:
    def __init__(self):
        self.objects = {}
        self.requests = []
        self.redirects = {}

    def open(self, url, timeout):
        self.requests.append(url)
        if url not in self.objects:
            raise urllib.error.HTTPError(url, 404, 'fixture missing metadata', {}, None)
        return RegistryResponse(self.objects[url], self.redirects.get(url, url))


def archive(version):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w:gz') as package:
        for name, content in {
            'package.json': json.dumps(dict(name='@openai/codex', version=version)).encode(),
            'bin/codex.js': b'// verified fixture launcher\n',
        }.items():
            member = tarfile.TarInfo('package/' + name)
            member.size = len(content)
            package.addfile(member, io.BytesIO(content))
    return output.getvalue()


class PinnedInstallation(unittest.TestCase):
    def setUp(self):
        # Even a regression that ignores our fake opener cannot use the network.
        self.network = mock.patch.object(socket, 'socket', side_effect=AssertionError('network forbidden'))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.temp = tempfile.TemporaryDirectory(prefix='ci0b-integrity-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pins = copy.deepcopy(installer.read_pins(ROOT/'sup/ci/codex-pins.json'))
        self.registry = FakeRegistry()
        for pin in self.pins:
            body = archive(pin['version'])
            pin['dist']['integrity'] = 'sha512-' + base64.b64encode(hashlib.sha512(body).digest()).decode()
            self.registry.objects[pin['metadata_url']] = json.dumps(pin).encode()
            self.registry.objects[pin['dist']['tarball']] = body
        self.pin_path = self.root/'pins.json'
        self.pin_path.write_text(json.dumps(dict(packages=self.pins)))

    def install(self):
        return installer.install(self.root, self.pin_path, self.registry)

    def assert_refused_before_extraction(self, pattern):
        with mock.patch.object(tarfile, 'open', side_effect=AssertionError('extracted unverified bytes')) as unpack:
            with self.assertRaisesRegex((ValueError, KeyError, OSError), pattern):
                self.install()
            unpack.assert_not_called()
        self.assertFalse((self.root/'npm').exists())

    def test_success_installs_exact_verified_tarballs_and_native_dependency(self):
        path = self.install()
        self.assertEqual(json.loads((path/'package.json').read_text())['version'], '0.172.0')
        native = path/'node_modules/@openai/codex-linux-x64/package.json'
        self.assertEqual(json.loads(native.read_text())['version'], '0.172.0-linux-x64')
        self.assertEqual(self.registry.requests, [url for pin in self.pins
            for url in (pin['metadata_url'], pin['dist']['tarball'])])
        self.assertTrue((self.root/'codex-npm-metadata-launcher.json').is_file())
        self.assertTrue((self.root/'codex-npm-metadata-linux-x64.json').is_file())

    def test_tarball_mismatch_for_either_package_prevents_all_extraction(self):
        for pin in self.pins:
            url = pin['dist']['tarball']
            original = self.registry.objects[url]
            self.registry.objects[url] = b'poisoned tarball'
            with self.subTest(package=pin['target']):
                self.assert_refused_before_extraction('SHA-512 integrity mismatch')
            self.registry.objects[url] = original

    def test_registry_cannot_replace_integrity_or_tarball_url(self):
        for pin in self.pins:
            for field in ('integrity', 'tarball'):
                metadata = copy.deepcopy(pin)
                metadata['dist'][field] += 'substitution'
                self.registry.objects[pin['metadata_url']] = json.dumps(metadata).encode()
                with self.subTest(package=pin['target'], field=field):
                    self.assert_refused_before_extraction('differs from committed')
            self.registry.objects[pin['metadata_url']] = json.dumps(pin).encode()

    def test_missing_metadata_and_fields_fail_closed(self):
        for pin in self.pins:
            url = pin['metadata_url']
            original = self.registry.objects.pop(url)
            self.assert_refused_before_extraction('missing metadata')
            for body in (b'{}', b'not json', json.dumps(dict(name=pin['name'], version=pin['version'])).encode(),
                         json.dumps(dict(name=pin['name'], version=pin['version'], dist={})).encode()):
                self.registry.objects[url] = body
                with self.subTest(package=pin['target'], body=body):
                    self.assert_refused_before_extraction('identity mismatch|Expecting value|dist|integrity')
            self.registry.objects[url] = original

    def test_missing_or_invalid_committed_pin_never_fetches(self):
        for value in ({}, {'packages': []}, {'packages': self.pins[:1]}):
            self.pin_path.write_text(json.dumps(value))
            self.assert_refused_before_extraction('packages|missing launcher')
        self.pin_path.unlink()
        self.assert_refused_before_extraction('No such file')
        self.assertEqual(self.registry.requests, [])

    def test_cli_returns_zero_for_success_and_one_for_mismatch_or_missing_metadata(self):
        original = installer.read_pins
        for case, expected in (('success', 0), ('mismatch', 1), ('missing', 1)):
            root = self.root/case
            root.mkdir()
            registry = copy.deepcopy(self.registry)
            pin = self.pins[1]
            if case == 'mismatch':
                registry.objects[pin['dist']['tarball']] = b'poisoned'
            elif case == 'missing':
                registry.objects.pop(pin['metadata_url'])
            with self.subTest(case=case), \
                    mock.patch.object(installer, 'read_pins', side_effect=lambda _: original(self.pin_path)), \
                    mock.patch.object(installer.urllib.request, 'build_opener', return_value=registry), \
                    mock.patch.object(installer.sys, 'argv', ['install_codex.py', '--root', str(root)]), \
                    mock.patch.object(installer.sys, 'stderr', new_callable=io.StringIO) as stderr:
                self.assertEqual(installer.main(), expected)
                if expected:
                    self.assertIn('failed closed', stderr.getvalue())
                    self.assertFalse((root/'npm').exists())

    def test_redirect_to_another_tarball_or_metadata_is_refused(self):
        for pin in self.pins:
            for url in (pin['metadata_url'], pin['dist']['tarball']):
                self.registry.redirects[url] = url + '?different-tarball'
                self.assert_refused_before_extraction('response URL/status differs')
                self.registry.redirects.clear()

    def test_real_http_redirect_handler_rejects_even_same_registry(self):
        with self.assertRaisesRegex(ValueError, 'registry redirect refused'):
            installer.RejectRedirects().redirect_request(None, None, 302, 'Found', {},
                self.pins[1]['dist']['tarball'])

    def test_default_transport_installs_redirect_guard_and_ignores_proxy_config(self):
        with mock.patch.object(installer.urllib.request, 'build_opener', return_value=self.registry) as build:
            installer.install(self.root, self.pin_path)
        handlers = build.call_args.args
        self.assertTrue(any(isinstance(h, installer.RejectRedirects) for h in handlers))
        proxy = next(h for h in handlers if isinstance(h, installer.urllib.request.ProxyHandler))
        self.assertEqual(proxy.proxies, {})


if __name__ == '__main__':
    unittest.main()
