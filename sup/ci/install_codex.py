"""Install only the reviewed npm tarballs, with no dependency resolution."""
import argparse
import base64
import hashlib
import hmac
import json
from pathlib import Path
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request

VERSION = '0.172.0'
REGISTRY = 'https://registry.npmjs.org/'
MAX_PACKAGE_JSON_BYTES = 65_536


def read_package_metadata(path):
    with Path(path).open('rb') as source:
        contents = source.read(MAX_PACKAGE_JSON_BYTES + 1)
    if len(contents) > MAX_PACKAGE_JSON_BYTES:
        raise ValueError('extracted package.json exceeds 65536 bytes')
    return json.loads(contents)


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('registry redirect refused: ' + newurl)


def read_pins(path):
    pins = json.loads(Path(path).read_text())['packages']
    if len(pins) != 2:
        raise ValueError('missing launcher or native package pin')
    for pin, target, version in zip(pins, ('launcher', 'linux-x64'),
                                    (VERSION, VERSION + '-linux-x64')):
        if (pin['name'], pin['target'], pin['version']) != ('@openai/codex', target, version):
            raise ValueError('unexpected Codex package pin')
        if pin['metadata_url'] != REGISTRY + '@openai%2fcodex/' + version:
            raise ValueError('unexpected metadata URL')
        if pin['dist']['tarball'] != REGISTRY + '@openai/codex/-/codex-' + version + '.tgz':
            raise ValueError('unexpected tarball URL')
        integrity = pin['dist']['integrity']
        if not integrity.startswith('sha512-'):
            raise ValueError('missing SHA-512 integrity pin')
        digest = base64.b64decode(integrity[7:], validate=True)
        if len(digest) != 64 or base64.b64encode(digest).decode() != integrity[7:]:
            raise ValueError('invalid SHA-512 integrity pin')
    return pins


def response(opener, url):
    result = opener.open(url, timeout=60)
    if result.geturl() != url or result.status != 200:
        result.close()
        raise ValueError('registry response URL/status differs from request')
    return result


def install(root, pins_path, opener=None):
    if (sys.platform, platform.machine()) != ('linux', 'x86_64'):
        raise ValueError('only Ubuntu Linux x86_64 has reviewed native pins')
    pins = read_pins(pins_path)
    root = Path(root)
    destination = root/'npm/lib/node_modules/@openai/codex'
    if destination.exists():
        raise ValueError('Codex destination already exists')
    if opener is None:
        # No operator proxy configuration, credentials, or redirect following.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), RejectRedirects())
    with tempfile.TemporaryDirectory(prefix='codex-verified-', dir=root) as temp:
        staging = Path(temp)
        archives = []
        for pin in pins:
            with response(opener, pin['metadata_url']) as source:
                metadata = json.load(source)
            if (metadata.get('name'), metadata.get('version')) != (pin['name'], pin['version']):
                raise ValueError('registry metadata identity mismatch')
            dist = metadata['dist']
            if any(dist[key] != pin['dist'][key] for key in ('integrity', 'tarball')):
                raise ValueError('registry metadata differs from committed integrity/tarball')
            (root/('codex-npm-metadata-' + pin['target'] + '.json')).write_text(
                json.dumps(metadata, indent=2) + '\n')
            archive = staging/(pin['target'] + '.tgz')
            with response(opener, pin['dist']['tarball']) as source, archive.open('wb') as output:
                shutil.copyfileobj(source, output)
            with archive.open('rb') as source:
                digest = hashlib.file_digest(source, 'sha512').digest()
            expected = base64.b64decode(pin['dist']['integrity'][7:], validate=True)
            if not hmac.compare_digest(digest, expected):
                raise ValueError('tarball SHA-512 integrity mismatch: ' + pin['target'])
            archives.append(archive)
        # Verify BOTH packages before opening/extracting ANY archive. Use the
        # stdlib data filter, rather than implementing archive safety rules.
        for pin, archive in zip(pins, archives):
            unpacked = staging/pin['target']
            with tarfile.open(archive, 'r:gz') as package:
                package.extractall(unpacked, filter='data')
            metadata = read_package_metadata(unpacked/'package/package.json')
            if (metadata.get('name'), metadata.get('version')) != (pin['name'], pin['version']):
                raise ValueError('extracted package identity mismatch')
        launcher = staging/'launcher/package'
        native = launcher/'node_modules/@openai/codex-linux-x64'
        native.parent.mkdir(parents=True)
        shutil.move(staging/'linux-x64/package', native)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(launcher, destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    args = parser.parse_args()
    try:
        install(args.root, Path(__file__).with_name('codex-pins.json'))
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError) as error:
        print('Codex installation failed closed: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
