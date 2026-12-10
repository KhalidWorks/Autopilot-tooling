"""B5 unit 1: durable health, positive recovery and shell disposition consumers."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SUP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SUP))
import health_invariants as health
import merge_slot as slot
import primary_evidence
from sup.tests import test_audit8_b3_p1 as watchdog_fixture
from sup.tests import test_polish2_b5_watchdog as shell_fixture
from sup.tests import test_polish3_b2_slot as disposition_fixture

H = 'a'*40


class SelftestReceipts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.generation = self.enterContext(patch.object(primary_evidence, 'tooling_generation', return_value='1'*64))
        self.now = time.time()-10000

    def transition(self, action, rc=None, offset=0):
        with redirect_stdout(io.StringIO()):
            return health.selftest_transition(self.state, action, rc, self.now+offset)

    def begin(self, offset=0):
        self.transition('begin', offset=offset)
        row = health.selftest_record(self.state)
        (self.state/row['attempt']['log']).write_text('nested suite failure detail\n')

    def alerts(self, offset=0):
        return health.selftest_alerts(self.state, self.now+offset, self.generation.return_value)

    def test_failure_retries_after_30_minutes_and_only_pass_resolves(self):
        self.begin(); self.assertEqual(self.transition('finish', 17, 1), 17)
        self.assertIn('FAILED rc=17', self.alerts(2)['selftest'][1])
        self.assertEqual(self.transition('due', offset=100), 1)
        self.assertEqual(self.transition('due', offset=1801), 0)
        self.begin(1802)
        self.assertEqual(self.alerts(1803)['selftest'][0], 'CRIT')
        self.transition('finish', 0, 1804)
        self.assertEqual(self.alerts(1805), {})
        self.assertEqual(len(list((self.state/'selftest-runs').glob('*.log'))), 2)
        self.assertEqual(self.transition('due', offset=1805), 1)

    def test_killed_attempt_and_missing_launch_stay_actionable(self):
        self.assertEqual(self.alerts()['selftest'][0], 'CRIT')
        self.begin()
        self.assertIn('abandoned', self.alerts(7301)['selftest'][1])
        self.assertEqual(self.transition('due', offset=7301), 0)
        self.begin(7302)
        self.assertEqual(self.alerts(7303)['selftest'][0], 'CRIT')
        self.assertIn('abandoned', self.alerts(7303)['selftest'][1])

    def test_running_attempt_is_abandoned_only_at_the_7300_second_limit(self):
        self.begin()
        self.assertIn('running; PASS pending', self.alerts(7299)['selftest'][1])
        self.assertEqual(self.transition('due', offset=7299), 1)
        self.assertIn('abandoned', self.alerts(7300)['selftest'][1])
        self.assertEqual(self.transition('due', offset=7300), 0)

    def test_failed_submission_has_bounded_retry_and_health(self):
        self.transition('submit-failed', 1)
        self.assertIn('submission failed', self.alerts(1)['selftest'][1])
        self.assertEqual(self.transition('due', offset=1799), 1)
        self.assertEqual(self.transition('due', offset=1800), 0)
        self.assertEqual(self.transition('submit-failed', 1, 1), 3)

    def test_stale_pass_generation_change_and_changed_log_fail_closed(self):
        self.begin(); self.transition('finish', 0, 1)
        self.assertEqual(self.alerts(2), {})
        self.assertIn('stale', self.alerts(21602)['selftest'][1])
        self.generation.return_value = '2'*64
        self.assertIn('generation changed', self.alerts(2)['selftest'][1])
        self.assertEqual(self.transition('due', offset=2), 0)
        self.generation.return_value = '1'*64
        row = health.selftest_record(self.state)
        (self.state/row['last_pass']['log']).write_text('tampered')
        self.assertIn('log changed', self.alerts(2)['selftest'][1])

    def test_generation_change_during_run_cannot_publish_pass(self):
        self.begin(); self.generation.return_value = '2'*64
        self.assertEqual(self.transition('finish', 0, 1), 125)
        self.assertNotIn('last_pass', health.selftest_record(self.state))


class SelftestShell(unittest.TestCase):
    setUp = shell_fixture.Shell.setUp
    tick = shell_fixture.Shell.tick

    def test_corrupt_receipts_and_malformed_attempts_return_unknown_and_spool(self):
        receipt = self.root/'baloot-state/selftest-receipts.json'
        for raw in ('{', '{"attempt":'+'['*1100+'0'+']'*1100+'}',
                    json.dumps({'attempt': []}),
                    json.dumps({'attempt': None}),
                    json.dumps({'attempt': {'at': float('nan'), 'generation': '1'*64,
                                           'id': 'bad-time', 'log': 'selftest-runs/bad.log'}}),
                    json.dumps({'attempt': {'at': time.time(), 'generation': '1'*64}})):
            with self.subTest(receipt=raw):
                receipt.write_text(raw)
                for action in ('due', 'begin'):
                    result = subprocess.run([sys.executable, '-B', str(self.root/'sup/health_invariants.py'),
                        '--selftest', action, '--state', str(receipt.parent)], env=self.env,
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn('scheduling unknown', result.stderr)
                    self.assertNotIn('Traceback', result.stderr)
                    self.assertEqual(receipt.read_text(), raw)
                result = self.tick('--selftest')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(any('scheduling unknown' in p.read_text()
                    for p in (self.w/'spool').glob('*.txt')))
                for p in (self.w/'spool').glob('*.txt'):
                    p.unlink()
        self.assertFalse((self.root/'baloot-state/selftest.attempt').exists())

    def test_receipt_read_error_is_unknown_for_due_and_begin(self):
        receipt = self.root/'baloot-state/selftest-receipts.json'
        receipt.mkdir()
        for action in ('due', 'begin'):
            result = subprocess.run([sys.executable, '-B', str(self.root/'sup/health_invariants.py'),
                '--selftest', action, '--state', str(receipt.parent)], env=self.env,
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('scheduling unknown', result.stderr)

    def test_begin_failure_after_due_enters_scheduling_unknown_spool(self):
        # Corrupt the receipt between the real due and begin commands.
        shim = self.root/'bin/python3'
        shim.write_text('#!/bin/bash\ncase "$*" in *"--selftest begin"*) '
            'printf "{" > "$TEST_RECEIPT";; esac\nexec '+sys.executable+' "$@"\n')
        shim.chmod(0o755)
        self.env['TEST_RECEIPT'] = str(self.root/'baloot-state/selftest-receipts.json')
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertTrue(any('scheduling unknown' in p.read_text()
            for p in (self.w/'spool').glob('*.txt')))
        self.assertFalse((self.root/'baloot-state/selftest.attempt').exists())

    def test_unreadable_pass_log_cannot_look_like_not_due(self):
        (self.root/'sup/selftest.sh').write_text('exit 0\n')
        self.assertEqual(self.tick('--selftest').returncode, 0)
        row = health.selftest_record(self.root/'baloot-state')
        (self.root/'baloot-state'/row['last_pass']['log']).unlink()
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertTrue(any('scheduling unknown' in p.read_text()
            for p in (self.w/'spool').glob('*.txt')))

    def test_child_timeout_and_unit_budget_stay_inside_the_abandonment_limit(self):
        # Owner 2026-12-10: child 7200 s, unit 7250 s, abandonment 7300 s (selftest_due).
        calls = self.root/'calls.txt'
        self.env['TEST_CALLS'] = str(calls)
        timeout = self.root/'bin/timeout'
        timeout.write_text('#!/bin/bash\necho "timeout $*" >> "$TEST_CALLS"\nshift 3\nexec "$@"\n')
        timeout.chmod(0o755)
        (self.root/'bin/systemd-run').write_text('#!/bin/bash\necho "systemd-run $*" >> "$TEST_CALLS"\n')
        (self.root/'sup/selftest.sh').write_text('exit 0\n')
        self.assertEqual(self.tick('--selftest').returncode, 0)
        child = 'timeout -k 5 7200 bash '+str(self.root/'sup/selftest.sh')
        self.assertIn(child, calls.read_text().splitlines())
        (self.root/'watchdog.py').write_text('pass\n')
        self.assertEqual(self.tick().returncode, 0)
        unit = [line for line in calls.read_text().splitlines()
                if line.startswith('systemd-run ') and '--unit=baloot-watchdog-selftest ' in line]
        self.assertEqual(len(unit), 1)
        self.assertIn(' --property=TimeoutStartSec=7250 ', unit[0])

    def test_failed_child_returns_failure_and_archives_details(self):
        (self.root/'sup/selftest.sh').write_text('echo retained nested detail\nexit 17\n')
        result = self.tick('--selftest')
        self.assertEqual(result.returncode, 17, result.stderr)
        row = health.selftest_record(self.root/'baloot-state')
        self.assertEqual(row['completion']['rc'], 17)
        self.assertIn('retained nested detail', (self.root/'baloot-state'/row['completion']['log']).read_text())
        self.assertEqual(self.tick('--selftest').returncode, 0)
        self.assertEqual(len(list((self.root/'baloot-state/selftest-runs').glob('*.log'))), 1)

    def test_recent_pass_does_not_become_failed_submission_or_spool_noise(self):
        (self.root/'sup/selftest.sh').write_text('exit 0\n')
        self.assertEqual(self.tick('--selftest').returncode, 0)
        (self.root/'bin/systemd-run').write_text('#!/bin/bash\nexit 9\n')
        (self.root/'watchdog.py').write_text('pass\n')
        self.tick()
        row = health.selftest_record(self.root/'baloot-state')
        self.assertNotIn('submit_failure', row)
        self.assertFalse(list((self.w/'spool').glob('*.txt')))

    def test_failed_transient_submission_is_durable(self):
        (self.root/'bin/systemd-run').write_text('#!/bin/bash\nexit 9\n')
        (self.root/'watchdog.py').write_text('pass\n')
        self.tick()
        row = health.selftest_record(self.root/'baloot-state')
        self.assertEqual(row['submit_failure']['rc'], 9)
        self.assertIn('submission failed', health.selftest_alerts(self.root/'baloot-state', time.time(), '1'*64)['selftest'][1])


class PositiveObservations(watchdog_fixture.WatchdogFixture):
    def setUp(self):
        super().setUp()
        (self.root/'commands').mkdir(); (self.root/'autoreview').mkdir()
        (self.root/'autoreview/autoreview.log').touch()

    def test_whole_health_observer_timeout_never_resolves_existing_critical(self):
        module = self.root/'sup/health_invariants.py'
        module.write_text("def check(now): return {'plan-start-override':('CRIT','still unsafe')}\n")
        self.run_watchdog()
        module.write_text("def check(now): raise TimeoutError('current head takes over 3 seconds')\n")
        self.run_watchdog()
        self.assertIn('plan-start-override', (self.state/'ALERTS.open').read_text())
        self.assertNotIn('RESOLVED plan-start-override', (self.state/'ALERTS.log').read_text())
        module.write_text('def check(now): return {}\n')
        self.run_watchdog()
        self.assertIn('RESOLVED plan-start-override', (self.state/'ALERTS.log').read_text())

    def test_corrupt_plan_action_observation_preserves_prior_incident(self):
        action = self.state/'plan-next-action.json'
        action.write_text(json.dumps(dict(identity='a'*64, reason='unsafe action')))
        self.run_watchdog()
        action.write_text('{')
        self.run_watchdog()
        self.assertIn('plan-next-action-'+('a'*12), (self.state/'ALERTS.open').read_text())
        self.assertNotIn('RESOLVED plan-next-action-'+('a'*12), (self.state/'ALERTS.log').read_text())
        action.unlink(); self.run_watchdog()
        self.assertIn('RESOLVED plan-next-action-'+('a'*12), (self.state/'ALERTS.log').read_text())

    def test_outage_inhibits_no_merge_gap_without_recovery(self):
        progress = self.state/'watchdog/progress.json'
        progress.write_text(json.dumps(dict(observed_since='2026-01-01T00:00:00Z', prs={})))
        self.run_watchdog()
        original = self.command
        def outage(cmd, **kw):
            if isinstance(cmd, list) and any(str(x).endswith('/gh-status.sh') for x in cmd):
                return subprocess.CompletedProcess(cmd, 0, 'OUTAGE fixture', '')
            return original(cmd, **kw)
        self.command = outage; self.run_watchdog()
        self.assertIn('no-merges', (self.state/'ALERTS.open').read_text())
        self.assertNotIn('RESOLVED no-merges', (self.state/'ALERTS.log').read_text())

    def test_held_escalation_reports_once_without_mutating_pr(self):
        self.prs = [dict(number=7, headRefOid=H, labels=[dict(name='autopilot:hold', description='owner-approved pause')])]
        alert = self.state/'ESCALATE-7'; alert.write_text('7 deliberate held work')
        os.utime(alert, (time.time()-7200,)*2)
        self.run_watchdog(); self.run_watchdog()
        text = (self.state/'ALERTS.open').read_text()
        self.assertIn('HELD escalation 7: owner-approved pause', text)
        self.assertNotIn('unhandled-esc-7', text)
        state = self.state/'watchdog/state.json'; rows = json.loads(state.read_text())
        rows['held-esc-7']['sent'] = '2026-01-01T00:00:00Z'; state.write_text(json.dumps(rows))
        self.run_watchdog()
        self.assertEqual((self.state/'watchdog/outbox.txt').read_text().count('HELD escalation 7'), 1)
        self.assertFalse(any('gh pr edit' in str(c) for c, _ in self.commands))
        self.assertEqual(alert.read_text(), '7 deliberate held work')

    def test_failed_hold_inventory_keeps_unhandled_escalation_critical(self):
        alert = self.state/'ESCALATE-7'; alert.write_text('7 real unhandled work')
        os.utime(alert, (time.time()-7200,)*2)
        self.run_watchdog()
        original = self.command
        def failed_inventory(cmd, **kw):
            if isinstance(cmd, str) and 'gh pr list' in cmd:
                return subprocess.CompletedProcess(cmd, 1, '', 'inventory unavailable')
            return original(cmd, **kw)
        self.command = failed_inventory
        alerts = self.run_watchdog()['alerts']
        self.assertEqual(alerts['unhandled-esc-7'][0], 'CRIT')
        self.assertIn('hold unknown', alerts['unhandled-esc-7'][1])
        self.assertNotIn('RESOLVED unhandled-esc-7', (self.state/'ALERTS.log').read_text())
        # Unknown holds must also preserve the age and awaiting-owner rules.
        owner = self.state/'awaiting-owner-7'; owner.write_text('pending owner decision')
        self.assertNotIn('unhandled-esc-7', self.run_watchdog()['alerts'])
        os.utime(owner, (time.time()-7*3600,)*2)
        alerts = self.run_watchdog()['alerts']
        self.assertEqual(alerts['awaiting-owner-7'][0], 'WARN')
        self.assertIn('hold unknown', alerts['awaiting-owner-7'][1])
        owner.unlink(); os.utime(alert, (time.time(),)*2)
        self.assertNotIn('unhandled-esc-7', self.run_watchdog()['alerts'])

    def test_review_wait_retains_original_24_hour_cap(self):
        import datetime as dt
        now = dt.datetime.now(dt.timezone.utc)
        rows = [(76, 7), (1439, 8), (1440, 9), (1441, 10), (74, 11)]
        (self.root/'baloot-log.txt').write_text(''.join(
            f'{(now-dt.timedelta(minutes=age)).strftime("%Y-%m-%dT%H:%M:%SZ")} '
            f'PR #{pr} waits for the auto-review PASS on {H}\n' for age, pr in rows))
        alerts = self.run_watchdog()['alerts']
        self.assertIn('review-wait-7', alerts)
        self.assertIn('review-wait-8', alerts)
        self.assertNotIn('review-wait-9', alerts)
        self.assertNotIn('review-wait-10', alerts)
        self.assertNotIn('review-wait-11', alerts)


class LocalHealth(unittest.TestCase):
    def test_partial_reader_failure_keeps_critical_and_publishes_independent_sources(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            for name in ('lessons_alerts','ledger_alerts','results_alerts','nochange_alerts','selftest_alerts'):
                stack.enter_context(patch.object(health, name, return_value={}))
            stack.enter_context(patch('agreement_producer.wait_alerts', return_value={}))
            stack.enter_context(patch.object(health.subprocess, 'run', return_value=subprocess.CompletedProcess([],0,'','')))
            stack.enter_context(patch.object(health, 'deps_alerts', return_value={}))
            with patch.object(health,'plan_alerts',return_value={'enforcement-merge-record':('CRIT','unsafe')}):
                health.check(state=tmp)
            with patch.object(health,'plan_alerts',side_effect=health.ObservationDeadline('slow recovery')), \
                 patch.object(health,'results_alerts',return_value={'unread-results':('WARN','independent')}):
                result = health.check(state=tmp)
            self.assertEqual(result['enforcement-merge-record'][0], 'CRIT')
            self.assertEqual(result.outcomes['enforcement-health'], 'unknown')
            self.assertIn('unread-results', result)
            with patch.object(health,'plan_alerts',return_value={}):
                self.assertNotIn('enforcement-merge-record', health.check(state=tmp))

    def test_local_plan_observation_does_not_reconcile_or_read_current_head(self):
        with tempfile.TemporaryDirectory() as tmp, patch('isolation_escalations.reconcile') as isolation, \
             patch.object(primary_evidence,'reconcile') as recovery:
            health.plan_alerts(tmp, Path(tmp)/'absent-plan')
            isolation.assert_not_called(); recovery.assert_not_called()


class RecoveryObservation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('AP3_DEPLOYMENT', None)
        os.environ.pop('AP3_LANDED_GENERATION', None)
        self.now = time.time()
        self.marker = self.state/'health-recovery-submitted.json'

    def alerts(self, elapsed=0):
        with patch.object(health.time, 'time', return_value=self.now+elapsed):
            return health.plan_alerts(self.state, self.state/'absent-plan')

    def submit(self):
        with patch.object(health.time, 'time', return_value=self.now):
            health.recovery_submitted(self.state)

    def test_never_published_within_grace_is_warning(self):
        self.submit()
        self.assertFalse((self.state/'health-recovery.json').exists())
        row = self.alerts(health.RECOVERY_STARTUP_GRACE_S-1)['health-recovery']
        self.assertEqual(row[0], 'WARN')
        self.assertIn('recovery not yet observed', row[1])

    def test_never_published_after_grace_is_critical_and_retries_do_not_reset(self):
        self.submit(); original = self.marker.read_bytes()
        with patch.object(health.time, 'time', return_value=self.now+600):
            health.recovery_submitted(self.state)
        self.assertEqual(self.marker.read_bytes(), original)
        for elapsed in (health.RECOVERY_STARTUP_GRACE_S, 3600, 86400):
            self.assertEqual(self.alerts(elapsed)['health-recovery'][0], 'CRIT')

    def test_missing_corrupt_and_unreadable_marker_are_critical(self):
        self.assertEqual(self.alerts()['health-recovery'][0], 'CRIT')
        for raw in ('{', '{}', 'null', '{"submitted_at":true}',
                    '{"submitted_at":NaN}', '{"submitted_at":Infinity}',
                    json.dumps({'submitted_at': self.now+1}),
                    '{"submitted_at":0}'):
            with self.subTest(marker=raw):
                self.marker.write_text(raw)
                self.submit()  # A retry must retain even corrupt marker bytes.
                self.assertEqual(self.marker.read_text(), raw)
                self.assertEqual(self.alerts()['health-recovery'][0], 'CRIT')
        self.marker.unlink(); self.marker.mkdir()
        self.assertEqual(self.alerts()['health-recovery'][0], 'CRIT')
        self.marker.rmdir(); self.marker.symlink_to(self.state/'missing')
        self.assertEqual(self.alerts()['health-recovery'][0], 'CRIT')

    def test_normal_receipt_clears_alert_without_startup_marker(self):
        self.assertEqual(self.alerts()['health-recovery'][0], 'CRIT')
        (self.state/'health-recovery.json').write_text(json.dumps(
            dict(observed=self.now, alerts={})))
        self.assertNotIn('health-recovery', self.alerts())

    def test_existing_install_marker_is_reused_and_invalid_install_fails_closed(self):
        generation = 'a'*64
        deployment = self.state/'deployment'
        receipts = deployment/'receipts'; receipts.mkdir(parents=True)
        os.environ.update(AP3_DEPLOYMENT=str(deployment), AP3_LANDED_GENERATION=generation)
        installed = receipts/(generation+'.json')
        installed.write_text(json.dumps(dict(landed_at=self.now)))
        self.submit()
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.alerts(299)['health-recovery'][0], 'WARN')
        self.assertEqual(self.alerts(300)['health-recovery'][0], 'CRIT')
        installed.unlink()
        self.assertEqual(self.alerts()['health-recovery'][0], 'CRIT')
        installed.write_text('{')
        self.assertEqual(self.alerts()['health-recovery'][0], 'CRIT')


class RecoverySubmissionShell(unittest.TestCase):
    setUp = shell_fixture.Shell.setUp
    tick = shell_fixture.Shell.tick

    def test_failed_submission_records_marker_before_manager_and_never_renews_it(self):
        self.env.pop('AP3_DEPLOYMENT', None)
        self.env.pop('AP3_LANDED_GENERATION', None)
        (self.root/'watchdog.py').write_text('pass\n')
        manager = self.root/'bin/systemd-run'
        manager.write_text('''#!/bin/bash
case "$*" in *--unit=baloot-watchdog-recovery*)
  test -s "$MARKER" || exit 42
  cp "$MARKER" "$CAPTURE"
  exit 9;;
esac
exit 0
''')
        marker = self.root/'baloot-state/health-recovery-submitted.json'
        capture = self.root/'captured-marker'
        self.env.update(MARKER=str(marker), CAPTURE=str(capture))
        self.assertEqual(self.tick().returncode, 0)
        original = marker.read_bytes()
        self.assertEqual(capture.read_bytes(), original)
        self.assertGreater(json.loads(original)['submitted_at'], 0)
        self.assertFalse((self.root/'baloot-state/health-recovery.json').exists())
        self.assertEqual(self.tick().returncode, 0)
        self.assertEqual(marker.read_bytes(), original)


class Blockers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def test_failed_ordering_with_empty_slot_is_alerted_with_age_and_recovers(self):
        with patch.object(slot,'collect',side_effect=ValueError('required contexts unreadable')):
            self.assertEqual(slot.main(['order','--state',str(self.state)]), 1)
        rows = json.loads((self.state/'merge-blockers.json').read_text())['order']
        first = rows[0]['first_seen']
        alerts = health.blocker_alerts(self.state, first+301)
        self.assertIn('ordering-observation-failed', next(iter(alerts.values()))[1])
        self.assertFalse((self.state/'current').exists())
        slot.write_blockers(self.state,'order',[], first+302)
        self.assertEqual(health.blocker_alerts(self.state, first+303), {})

    def test_filtered_only_queue_retains_reason_first_seen_and_new_head_identity(self):
        row = dict(number=7,head=H,prepared=True,held=True)
        slot.write_blockers(self.state,'order',slot.row_blockers([row]),1000)
        slot.write_blockers(self.state,'order',slot.row_blockers([row]),1400)
        recorded = json.loads((self.state/'merge-blockers.json').read_text())['order'][0]
        self.assertEqual(recorded['first_seen'],1000)
        self.assertEqual(next(iter(health.blocker_alerts(self.state,4000).values()))[0],'WARN')
        self.assertIn('policy-held', next(iter(health.blocker_alerts(self.state,1401).values()))[1])
        row['head']='b'*40
        slot.write_blockers(self.state,'order',slot.row_blockers([row]),1500)
        self.assertEqual(json.loads((self.state/'merge-blockers.json').read_text())['order'][0]['first_seen'],1500)

    def test_full_fresh_closed_inventory_retires_admission_blocker(self):
        slot.write_blockers(self.state,'admission-7',[dict(pr=7,head=H,reason_code='owner-readiness-wait',
            dependency='approval',status='retry')],1000)
        slot.observe_order(self.state,[dict(number=7,head=H,state='CLOSED',prepared=False,held=False)])
        saved=json.loads((self.state/'merge-blockers.json').read_text())
        self.assertEqual(saved['admission-7'],[])

    def test_unknown_candidate_inventory_retains_admission_blocker(self):
        blocker=dict(pr=7,head=H,reason_code='owner-readiness-wait',dependency='approval',status='retry')
        slot.write_blockers(self.state,'admission-7',[blocker.copy()],1000)
        slot.observe_order(self.state,[dict(number=7,head=H,state='UNKNOWN',prepared=False,held=False,
            collection_error='GitHub read unavailable')])
        saved=json.loads((self.state/'merge-blockers.json').read_text())
        self.assertEqual(saved['admission-7'][0]['reason_code'],'owner-readiness-wait')

    def test_nonfreezing_codeql_classification_does_not_conceal_other_failures(self):
        health_row = dict(head=H, scheduled=['CodeQL / Analyze [check 123]'])
        alert = self.state/('ESCALATE-nightly-'+H[:8])
        alert.write_text(f"scheduled run red on main {H}: CodeQL / Analyze [check 123] (detection only, lesson 136)\n")
        self.assertEqual(slot.classify_scheduled(self.state,health_row),[])
        self.assertFalse(alert.exists())
        self.assertTrue(alert.with_name(alert.name+'.handled-codeql-nonfreezing').exists())
        health_row['scheduled'].append('Security audit [check 456]')
        self.assertEqual(slot.classify_scheduled(self.state,health_row),['Security audit [check 456]'])
        self.assertEqual(slot.classify_scheduled(self.state,dict(head=H,scheduled=[])),[])


class LateBotDisposition(unittest.TestCase):
    setUp = disposition_fixture.Disposition.setUp

    def call_gate(self, fail=''):
        source = (SUP.parent/'mergegate.sh').read_text()
        gate = 'merge_gate() {'+source.split('merge_gate() {',1)[1].split('\n}\n',1)[0]+'\n}\n'
        (self.root/'merge-gate-github-authoritative').write_text('fixture owner decision')
        (self.root/'repo').mkdir(exist_ok=True)
        code = disposition_fixture.function('send_back')+gate+'''
S=$FIXTURE; D=$FIXTURE; W=$FIXTURE; R=fixture/repo; pr=7
log(){ echo "$*" >> "$S/log"; }
git(){
  case "$*" in *'diff --name-only'*) echo src/real.ts;; *'rev-parse origin/main'*) echo '''+'b'*40+''';; *rev-parse*) echo '''+H+''';; *diff*) return 0;; esac
}
python3(){ case "$*" in *merge_enforcement.py*) return 0;; *) command python3 "$@";; esac; }
/usr/bin/true
bot_state(){ echo findings; }
gh(){
  case "$*" in
    *'--json headRefName,headRefOid'*) echo 'topic '''+H+'''';;
    *'--json headRefOid'*) echo "'''+H+'''";;
    *'--json isDraft --jq'*) [ -e "$S/draft" ] && echo true || echo false;;
    *'--json isDraft,headRefOid,labels'*) [ -e "$S/draft" ] && [ -e "$S/label" ] && echo true || echo false;;
    'pr ready '*) touch "$S/draft";;
    'pr edit '*) [ "$FAIL" != label ] || return 1; touch "$S/label";;
    api*) return 0;;
  esac
}
merge_gate 7 topic
'''
        # The overlap transport is the only absolute external helper before bot
        # disposition. Substitute its output, retaining the whole merge_gate body.
        code = code.replace('/usr/bin/python3 /home/khalid/work/codex-tasks/devtools/overlapcheck.py', 'overlap_fixture')
        code = 'overlap_fixture(){ echo RESULT: CLEAR; }\n'+code
        return subprocess.run(['bash','-c',code],env=dict(os.environ,FIXTURE=str(self.root),FAIL=fail,
            PATH=str(self.root/'bin')+os.pathsep+os.environ['PATH']),text=True,capture_output=True,timeout=10)

    def test_actual_gate_seals_judged_head_and_releases_verified_disposition(self):
        result = self.call_gate()
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertFalse((self.root/'current').exists())
        primary_evidence.verify(self.root/'evidence-7.md',7,H)
        self.assertTrue((self.root/'draft').exists());self.assertTrue((self.root/'label').exists())

    def test_failed_label_propagates_failure_and_retains_retry_intent(self):
        result = self.call_gate('label')
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertTrue((self.root/'current').exists())
        self.assertEqual((self.root/'slot-disposition-7/head').read_text().strip(),H)
        result = self.call_gate()
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertFalse((self.root/'current').exists())
