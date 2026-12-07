"""Provision the reviewed candidate and companions; no installed-tool fallback."""
import argparse
import ctypes
import importlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid

from install_node import check_system_executable, check_toolchain, read_pin, system_destination

CODEX_VERSION = '0.172.0'
PACKAGE_METADATA_MAX_BYTES = 65536
_records_spec = importlib.util.spec_from_file_location(
    'ci_prepare_records', Path(__file__).resolve().parents[1]/'repair_lifecycle'/'records.py')
_records = importlib.util.module_from_spec(_records_spec)
_records_spec.loader.exec_module(_records)


def _fsync_path(path, directory=False):
    flags = os.O_RDONLY | (getattr(os, 'O_DIRECTORY', 0) if directory else 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publish_metadata(root, environment, pin, local):
    generation_id = uuid.uuid4().hex
    staged = Path(tempfile.mkdtemp(prefix='.provision-', dir=root))
    pointer = root/('.current-' + generation_id)
    switched = False
    try:
        env_text = ('unset GIT_DIR GIT_WORK_TREE PILOT_TEST_ROOT PILOT_NODE_INSTALL\n' +
            'export PILOT_PROVISION_GENERATION=' + shlex.quote(generation_id) + '\n' +
            ''.join('export ' + key + '=' + shlex.quote(value) + '\n'
                    for key, value in environment.items()))
        provision = dict(generation_id=generation_id, codex_version=CODEX_VERSION,
            node_version=pin['version'],
            mode='local-existing-package' if local else 'official-npm-install',
            environment=environment)
        env_path, json_path = staged/'env.sh', staged/'provision.json'
        env_path.write_text(env_text)
        json_path.write_text(json.dumps(provision, indent=2) + '\n')
        _fsync_path(env_path)
        _fsync_path(json_path)
        _fsync_path(staged, directory=True)
        for name in ('env.sh', 'provision.json'):
            alias = root/name
            if not os.path.lexists(alias):
                alias.symlink_to(Path('current')/name)
        _fsync_path(root, directory=True)
        pointer.symlink_to(staged.name)
        os.replace(pointer, root/'current')
        switched = True
        _fsync_path(root, directory=True)
    except BaseException:
        if not switched:
            pointer.unlink(missing_ok=True)
            shutil.rmtree(staged, ignore_errors=True)
        raise


def check_dependencies():
    for name in ('bash', 'bwrap', 'git', 'jq', 'curl', 'strace', 'socat', 'ip', 'ss',
                 'python3', 'awk', 'grep', 'sed', 'find', 'xargs', 'diff', 'cmp',
                 'flock', 'findmnt', 'setsid', 'ps', 'pgrep', 'timeout', 'readlink', 'realpath',
                 'sha256sum', 'sha512sum', 'mktemp', 'cp', 'mv', 'rm', 'mkdir',
                 'chmod', 'ln', 'cat', 'touch', 'head', 'tail', 'cut', 'sort', 'uniq',
                 'wc', 'tr', 'tee', 'stat', 'date', 'sleep', 'env', 'dirname', 'basename'):
        if shutil.which(name) is None:
            raise ValueError('missing qualification tool: ' + name)
    for name in ('yaml', 'jsonschema', 'pyparsing', 'psutil', 'markdown_it'):
        importlib.import_module(name)
    ctypes.CDLL('libseccomp.so.2')


def physical_directory(value):
    path = Path(value)
    if not path.is_absolute() or path.is_symlink() or not path.is_dir():
        raise ValueError('expected physical absolute directory: ' + str(path))
    return path.resolve(strict=True)


def prepare(tree, root, codex, local):
    tree, root, codex = map(physical_directory, (tree, root, codex))
    home = physical_directory(os.environ['HOME'])
    if root.is_relative_to(tree) or tree.is_relative_to(root):
        raise ValueError('provisioning root and candidate must be disjoint')
    package_path = codex/'package.json'
    package_data = _records.read(package_path, PACKAGE_METADATA_MAX_BYTES, missing=package_path)
    if package_data is package_path:
        raise FileNotFoundError(2, 'No such file or directory', str(package_path))
    metadata = json.loads(package_data.decode('utf-8'))
    if metadata.get('name') != '@openai/codex' or metadata.get('version') != CODEX_VERSION:
        raise ValueError('expected exact @openai/codex@' + CODEX_VERSION)
    if not (codex/'bin/codex.js').is_file():
        raise ValueError('Codex executable metadata missing')
    pin = read_pin()
    check_toolchain(pin)
    # Tests and the production isolation launcher hardcode this path.
    check_system_executable()
    check_system_executable('/usr/bin/npm')
    check_toolchain(pin, '/usr/bin/node', '/usr/bin/npm',
                    env=dict(os.environ, PATH='/usr/bin:/bin'))
    node_environment = {}
    if not local:
        node = physical_directory(os.environ['PILOT_NODE_INSTALL'])
        if (node != system_destination(pin) or
                not (node/'bin/node').samefile('/usr/bin/node') or
                not (node/'bin/npm').samefile('/usr/bin/npm')):
            raise ValueError('/usr/bin/node and /usr/bin/npm must resolve to the provisioned Node distribution')
        check_toolchain(pin, node/'bin/node', node/'bin/npm')
        node_environment = dict(PILOT_NODE_INSTALL=str(node), PATH=os.environ['PATH'])
    if local:
        target = root/'npm/lib/node_modules/@openai/codex'
        # Real package and platform dependencies, never a synthetic CLI stub.
        shutil.copytree(codex, target)
        codex = target
    version = subprocess.run(['node', str(codex/'bin/codex.js'), '--version'],
                             capture_output=True, text=True, check=True, timeout=30)
    if version.stdout.strip() != 'codex-cli ' + CODEX_VERSION:
        raise ValueError('Codex binary version differs from pinned package')
    check_dependencies()
    config = home/'.config'
    if config.is_symlink():
        raise ValueError('host .config must be physical')
    config.mkdir(exist_ok=True)
    sys.path.insert(0, str(tree/'sup'))
    import landing
    generation = root/'generation'
    pilot = landing.assemble_candidate(tree, generation)
    tools = generation/'codex-tasks'
    # Retain source modes: bootstrap fixtures copy this tree into private writable
    # hosts. The wrapper enforces read-only custody with kernel bind mounts.
    for base in (tools, codex):
        for path in [*base.rglob('*'), base]:
            if path.is_symlink():
                raise ValueError('provisioned dependency symlink: ' + str(path))
    environment = dict(PILOT_TREE=str(pilot), PILOT_TEST_TOOLS_ROOT=str(tools),
                       PILOT_CODEX_INSTALL=str(codex), PILOT_TEST_HOST_HOME=str(home),
                       PILOT_TEST_HOST_CONFIG=str(config), PYTHONDONTWRITEBYTECODE='1',
                       **node_environment)
    # Mandatory nested wrappers in both modes, including their write-boundary probes.
    subprocess.run(['bash', str(pilot/'sup/test-isolated.sh'),
                    'bash', str(pilot/'sup/test-isolated.sh'), '/bin/true'],
                   env={**os.environ, **environment}, check=True)
    _publish_metadata(root, environment, pin, local)
    print('Provisioned; source ' + str(root/'env.sh'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('tree', 'root', 'codex'):
        parser.add_argument('--' + name, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--local', action='store_true')
    mode.add_argument('--install', action='store_true')
    args = parser.parse_args()
    try:
        prepare(args.tree, args.root, args.codex, args.local)
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as error:
        print('runner provisioning failed closed: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
