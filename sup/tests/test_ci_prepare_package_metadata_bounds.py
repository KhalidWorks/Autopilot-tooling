"""Provisioned Codex package metadata is bounded before parsing."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PREPARE = ROOT/'sup/ci/prepare.py'
VERSION = '0.172.0'
LIMIT = 65536


class PackageMetadataBounds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='prepare-package-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.tree = self.base/'tree'
        self.root = self.base/'provision'
        self.codex = self.base/'codex'
        self.home = self.base/'home'
        for path in (self.tree, self.root, self.codex, self.home):
            path.mkdir()

    def run_prepare(self):
        return subprocess.run(
            [sys.executable, '-B', str(PREPARE), '--tree', str(self.tree), '--root', str(self.root),
             '--codex', str(self.codex), '--local'],
            env=dict(os.environ, HOME=str(self.home), PYTHONDONTWRITEBYTECODE='1'),
            capture_output=True, text=True, timeout=30)

    def write_manifest(self, raw):
        (self.codex/'package.json').write_bytes(raw)

    def assert_refusal(self, expected):
        result = self.run_prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr, 'runner provisioning failed closed: ' + expected + '\n')
        self.assertEqual(result.stdout, '')

    def test_limit_plus_one_valid_manifest_refuses_before_identity_and_toolchain_checks(self):
        valid = json.dumps(dict(name='@openai/codex', version=VERSION)).encode('utf-8')
        self.write_manifest(valid + b' '*(LIMIT + 1 - len(valid)))
        self.assertEqual((self.codex/'package.json').stat().st_size, LIMIT + 1)
        self.assert_refusal('regular bounded repair record required: package.json')

    def test_exact_cap_manifest_reaches_the_real_executable_check(self):
        valid = json.dumps(dict(name='@openai/codex', version=VERSION)).encode('utf-8')
        self.write_manifest(valid + b' '*(LIMIT - len(valid)))
        self.assertEqual((self.codex/'package.json').stat().st_size, LIMIT)
        self.assert_refusal('Codex executable metadata missing')

    def test_wrong_package_identity_keeps_exact_refusal(self):
        self.write_manifest(json.dumps(dict(name='wrong', version=VERSION)).encode('utf-8'))
        self.assert_refusal('expected exact @openai/codex@' + VERSION)

    def test_missing_manifest_keeps_exact_file_not_found_refusal(self):
        path = self.codex/'package.json'
        self.assert_refusal("[Errno 2] No such file or directory: '" + str(path) + "'")

    def test_utf16_manifest_refuses_with_exact_decode_error(self):
        raw = json.dumps(dict(name='@openai/codex', version=VERSION)).encode('utf-16')
        self.write_manifest(raw)
        self.assert_refusal("'utf-8' codec can't decode byte 0xff in position 0: invalid start byte")


if __name__ == '__main__':
    unittest.main()
