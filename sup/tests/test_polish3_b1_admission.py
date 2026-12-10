"""Legacy/adopted admission transitions carry evidence into the real self-check."""
import os
from pathlib import Path
import subprocess
import unittest

from sup.tests.test_polish3_b1_prep import ROOT, Prep, function


class Admission(Prep):
    def setUp(self):
        super().setUp()
        (self.root/'archive/by-pr').mkdir(parents=True)
        # JSON serialization avoids shell/JSON quoting tricks in a size-check fixture.
        import json
        (self.repo/'package.json').write_text(json.dumps({'scripts': {'verify:file-size': 'node -e "process.exit(0)"'}}))
        self.git('add', 'package.json'); self.git('commit', '-qm', 'size fixture')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')

    def transition(self, mode='adoption', mutation=''):
        functions = '\n'.join(function(name) for name in ('phase_a_identity', 'la_get', 'la_put', 'la_archive', 'la_load_pr', 'la_transition_pr'))
        return self.sh(functions+'''
LA_ARCH="$CASE/archive"; adopt=7
[ "MODE" != legacy ] || echo '7 verified pre-rollout eligibility' > "$W/admission-legacy-7"
gh(){
  case "$*" in
    *--slurp*--jq*) return 1 ;;
    *files*) echo '[[{"filename":"source"}]]' ;;
    *createdAt*) echo '2026-11-09T00:00:00Z' ;;
    *body*) echo 'Original generated Dependabot body' ;;
  esac
}
codex_run(){ echo 'NONE: this preparation only updates evidence with existing helpers' > .autopilot/ADOPT-PR-7-libadmit.md; MUTATION; }
la_transition_pr 7 MODE
'''.replace('MODE', mode).replace('MUTATION', mutation or ':'))

    def selfcheck(self, body):
        return subprocess.run(['python3', '-B', str(ROOT/'sup/author_selfcheck.py'), str(self.repo),
                               str(self.repo/'.autopilot/task-packet.md'), str(body),
                               str(self.root/'work/libadmit-frozen.md'), str(self.repo/'.autopilot/guidance.md')],
                              env=dict(os.environ, CODEX_TASKS_DEVTOOLS=str(Path(os.environ.get('PILOT_TEST_TOOLS_ROOT', '/home/khalid/work/codex-tasks'))/'devtools')),
                              text=True, capture_output=True, timeout=20)

    def test_G014_ordinary_adopted_body_can_repair_through_a_real_archived_record(self):
        p = self.transition()
        self.assertEqual(p.returncode, 0, p.stderr)
        original = self.repo/'.autopilot/pr-body-current.md'
        self.assertNotIn('NONE:', original.read_text())
        self.assertNotEqual(self.selfcheck(original).returncode, 0)
        updated = self.repo/'.autopilot/pr-body-update.md'
        updated.write_text(original.read_text()+'\nLIBRARY_ADMISSION\n'+(self.root/'work/libadmit-frozen.md').read_text())
        p = self.selfcheck(updated)
        self.assertEqual(p.returncode, 0, p.stdout+p.stderr)
        self.assertEqual((self.root/'archive/by-pr/7').read_text(), 'ADOPT-PR-7\n')
        self.assertTrue((self.root/'archive/ADOPT-PR-7/latest.meta').exists())

    def test_G014_verified_legacy_transition_and_impure_transition_refusal(self):
        p = self.transition('legacy')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue((self.root/'work/libadmit-frozen.md').exists())

    def test_G014_transition_cannot_archive_authority_edits_or_continue_after_an_outage(self):
        p = self.transition(mutation="echo widened > .autopilot/task-packet.md")
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse((self.root/'archive/by-pr/7').exists())
        (self.root/'archive/by-pr').rmdir()
        self.assertNotEqual(self.transition().returncode, 0)
        self.assertFalse((self.root/'archive/ADOPT-PR-7/latest.meta').exists())

    def test_G014_failed_transition_leaves_actionable_recovery_before_a_writer(self):
        original = self.root/'state/evidence-7.md'
        original.write_text('sealed original evidence')
        p = self.sh(function('la_transition_hold')+'\nla_transition_hold 7\necho WRITER')
        self.assertNotIn('WRITER', p.stdout)
        self.assertIn('admission-transition', (self.root/'state/ESCALATE-7').read_text())
        self.assertIn('before implementation', (self.root/'state/repair-notes-7.md').read_text())
        self.assertEqual(original.read_text(), 'sealed original evidence')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Admission(name) for name in loader.getTestCaseNames(Admission) if name.startswith('test_G014_'))


if __name__ == '__main__':
    unittest.main()
