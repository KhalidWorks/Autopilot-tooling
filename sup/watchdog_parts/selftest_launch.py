"""Scheduled self-test inputs for a landed generation (LESSONS.md D41).

A landed generation carries no Git metadata. Its pinned landing receipt names the
reviewed parent (`previous`) and the qualified `commit`, and generation.json repeats
that commit. The self-test receives exactly the base and head that qualification
used, with full test scope and no shard. A missing, malformed or inconsistent input
refuses before any test runs; there is no default or fallback base.

Usage: selftest_launch.py PILOT_ROOT SOURCE_ROOT
SOURCE_ROOT is recreated on each run: a detached checkout of the head commit whose
objects come from AP3_TOOLING. The size and format guards and the tests that read
source files from PILOT_SIZE_GIT_ROOT need both the Git metadata and the files.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

SUP = Path(__file__).resolve().parent.parent
if str(SUP) not in sys.path:
    sys.path.insert(0, str(SUP))
READ_LIMIT = 32 * 1024 * 1024
REFUSED_RC = 2
# Qualification drops these inherited inputs; a shard would narrow the full suite.
DROPPED = ('GIT_DIR', 'GIT_WORK_TREE', 'PYTHONPATH', 'PYTHONHOME', 'PILOT_TEST_ROOT', 'PILOT_TEST_SHARD')
# Landing qualification pins size-guard migration to this one bootstrap base (landing_parts/qualification.py).
BOOTSTRAP_BASE = '42563356326b50907dee6d05d4112430666d5923'


class Refused(ValueError):
    """The pinned landing inputs are missing, malformed or inconsistent."""


def full_commit(row, key, where):
    value = row.get(key)
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{40}', value):
        raise Refused(where + ' has no full commit in field ' + key)
    return value


def read_object(path):
    from scope_production.storage import read_regular
    try:
        row = json.loads(read_regular(path, READ_LIMIT))
    except (OSError, ValueError, RecursionError) as error:
        raise Refused('cannot read ' + str(path) + ': ' + str(error)) from error
    if not isinstance(row, dict):
        raise Refused(str(path) + ' is not a JSON object')
    return row


def git(*args):
    from pilot_git import environment
    try:
        result = subprocess.run(['git', *args], env=environment(), capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as error:
        raise Refused('git ' + ' '.join(args[:3]) + ' failed: ' + str(error)) from error
    if result.returncode:
        raise Refused('git ' + ' '.join(args[:3]) + ' refused: ' + result.stderr.strip()[:300])
    return result.stdout.strip()


def landed_inputs(environ):
    """Return (base, head, tooling) from the pinned receipt of the running generation."""
    deployment = environ.get('AP3_DEPLOYMENT', '')
    generation = environ.get('AP3_LANDED_GENERATION', '')
    tooling = environ.get('AP3_TOOLING', '')
    if not os.path.isabs(deployment) or not os.path.isabs(tooling):
        raise Refused('AP3_DEPLOYMENT and AP3_TOOLING must be absolute landed paths')
    if not re.fullmatch('[0-9a-f]{64}', generation):
        raise Refused('AP3_LANDED_GENERATION must name a landed generation')
    receipt = read_object(Path(deployment, 'receipts', generation + '.json'))
    if receipt.get('generation') != generation:
        raise Refused('landing receipt names a different generation')
    base = full_commit(receipt, 'previous', 'landing receipt')
    head = full_commit(receipt, 'commit', 'landing receipt')
    source = read_object(Path(deployment, 'generations', generation, 'generation.json'))
    if full_commit(source, 'commit', 'generation.json') != head:
        raise Refused('generation.json commit differs from the landing receipt')
    git('--git-dir=' + tooling, 'merge-base', '--is-ancestor', base, head)
    return base, head, tooling


def source_root(directory, tooling, head, base):
    """Recreate a detached checkout of head that borrows the tooling objects."""
    directory = Path(directory)
    if directory.is_symlink() or directory.is_file():
        directory.unlink()
    elif directory.exists():
        shutil.rmtree(directory)
    objects = git('--git-dir=' + tooling, 'rev-parse', '--path-format=absolute', '--git-path', 'objects')
    git('init', '-q', str(directory))
    (directory / '.git/objects/info/alternates').write_text(objects + '\n')
    git('-C', str(directory), 'checkout', '-q', '--detach', head)
    # Qualification Git roots carry origin/main at the reviewed base; suite tests read it.
    git('-C', str(directory), 'update-ref', 'refs/remotes/origin/main', base)
    return directory


def selftest_environment(environ, base, root, host):
    env = {key: value for key, value in environ.items() if key not in DROPPED}
    env.update(host)
    migration = '1' if base == BOOTSTRAP_BASE else '0'
    env.update(TRUSTED_PR_BASE=base, PILOT_SIZE_GIT_ROOT=str(root), PILOT_TEST_SCOPE='full',
               PILOT_SIZE_BOOTSTRAP_MIGRATION=migration)
    return env


def main(argv):
    if len(argv) != 2:
        print('usage: selftest_launch.py PILOT_ROOT SOURCE_ROOT', file=sys.stderr)
        return REFUSED_RC
    pilot, directory = argv
    try:
        base, head, tooling = landed_inputs(os.environ)
        root = source_root(directory, tooling, head, base)
        # The same host isolation inputs that landing qualification derives.
        from landing import isolated_host_inputs
        env = selftest_environment(os.environ, base, root, isolated_host_inputs())
    except (ImportError, KeyError, OSError, ValueError) as error:
        print('REFUSE landed self-test inputs: ' + str(error), file=sys.stderr)
        return REFUSED_RC
    print('selftest inputs: base=' + base + ' head=' + head + ' scope=full shard=none', flush=True)
    try:
        os.execvpe('bash', ['bash', str(Path(pilot, 'sup/selftest.sh'))], env)
    except OSError as error:
        print('REFUSE landed self-test inputs: cannot start bash: ' + str(error), file=sys.stderr)
        return REFUSED_RC


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
