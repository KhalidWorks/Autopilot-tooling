#!/bin/bash
# Direct landed invocations must acquire the same runtime mounts as services.
case "$(readlink -f "${BASH_SOURCE[0]}")" in
  */generations/*/baloot-autopilot3/*)
    [ "${BASH_SOURCE[0]}" != "$0" ] || exec python3 -B "$(dirname "$(readlink -f "$0")")/sup/landed_entry.py" "$0" "$@" ;;
esac
# Durable alert delivery has its own service budget. Question collectors and
# self-tests run in independent transient units, never ahead of pending alerts.
A=/home/khalid/work/baloot-autopilot3
delivery="$A/sup/watchdog_parts/notification_delivery.py"
if [ "${1:-}" = --deliver ]; then
  rc=0; python3 -B "$delivery" import "$A" "$2" || rc=1
  timeout -k 5 25 bash "$0" --telegram "$2" & telegram=$!
  timeout -k 5 25 bash "$0" --wake "$2" & wake=$!
  wait "$telegram" || rc=1; wait "$wake" || rc=1
  python3 -B "$delivery" project "$A" || rc=1
  exit "$rc"
fi
if [ "${1:-}" = --telegram ] || [ "${1:-}" = --wake ]; then
  exec python3 -B "$delivery" "${1#--}" "$A" "$2"
fi
# Selftest and detector failures use the same durable spool as all alerts.
spool="$A/baloot-state/watchdog/spool"; mkdir -p "$spool"
spool_alert() {
  local tmp
  tmp=$(mktemp "$spool/new.XXXXXX") || return 1
  python3 -B "$delivery" frame "$A" "$*" > "$tmp" && mv "$tmp" "$tmp.txt"
}
if [ "${1:-}" = --selftest ]; then
  exec 8> "$A/.watchdog-selftest.lock"; flock -n 8 || exit 0
  health="$A/sup/health_invariants.py"
  # The lifecycle receipt, not completion mtime, controls retry and PASS health.
  python3 -B "$health" --selftest due --state "$A/baloot-state"; due=$?
  [ "$due" = 1 ] && exit 0
  [ "$due" = 0 ] || { spool_alert "CRITICAL: pilot self-test scheduling unknown"; exit "$due"; }
  running="$A/baloot-state/selftest.running"
  [ ! -e "$running" ] || spool_alert "CRITICAL: pilot self-test abandoned; see baloot-state/selftest.running"
  log=$(python3 -B "$health" --selftest begin --state "$A/baloot-state"); begin_rc=$?
  [ "$begin_rc" = 0 ] || { spool_alert "CRITICAL: pilot self-test scheduling unknown"; exit "$begin_rc"; }
  date -u +%FT%TZ > "$A/baloot-state/selftest.attempt"
  cp "$A/baloot-state/selftest.attempt" "$running"
  # A landed generation is Git-free: its pinned receipt supplies the base and head
  # that qualified it (LESSONS.md D41). Unlanded callers supply TRUSTED_PR_BASE.
  selftest=(bash "$A/sup/selftest.sh")
  if [ -n "${AP3_DEPLOYMENT:-}${AP3_LANDED_GENERATION:-}${AP3_TOOLING:-}" ]; then
    selftest=(python3 -B "$A/sup/watchdog_parts/selftest_launch.py" "$A" "$A/baloot-state/selftest-source")
  fi
  rc=0
  timeout -k 5 7200 "${selftest[@]}" > "$log" 2>&1 || rc=$?
  # Archive every attempt before installing the compatibility pointers/stamps.
  cp "$log" "$A/baloot-state/selftest.last" || exit 1
  python3 -B "$health" --selftest finish --state "$A/baloot-state" --rc "$rc"; receipt_rc=$?
  [ "$receipt_rc" = 0 ] || rc=$receipt_rc
  printf '%s rc=%s log=%s\n' "$(date -u +%FT%TZ)" "$rc" "$log" > "$A/baloot-state/selftest.completed.tmp"
  mv "$A/baloot-state/selftest.completed.tmp" "$A/baloot-state/selftest.completed" || exit 1
  rm -f "$running"
  if [ "$rc" != 0 ]; then
    spool_alert "CRITICAL: pilot self-test FAILED rc=$rc; see $log" || exit 1
  fi
  exit "$rc"
fi
exec 9> "$A/.watchdog.lock"; flock -n 9 || exit 0
pending="$A/baloot-state/watchdog/pending.txt"
out="$A/baloot-state/watchdog/outbox.txt"
deliver_pending() {
  local event work=0
  if [ -L "$pending" ] || [ -e "$pending" ]; then work=1
  else
    for event in "$A/baloot-state/watchdog/delivery/events"/*; do
      if [ -L "$event" ] || [ -e "$event" ]; then work=1; break; fi
    done
  fi
  [ "$work" = 1 ] || return 0
  if ! timeout -k 5 60 bash "$0" --deliver "$pending"; then
    echo "$(date -u +%FT%TZ) [watchdog] delivery pending; retained for retry" >> "$A/baloot-log.txt"
  fi
}
handoff() {
  # The journal owns atomic source import before any subsequent producer.
  python3 -B "$delivery" import "$A" || echo "$(date -u +%FT%TZ) [watchdog] notification import retained" >> "$A/baloot-log.txt"
}
handoff
deliver_pending
# Detector guards total 379 s; 400 s adds 21 s publication/startup reserve.
# Whole wrapper configured bound: (400+5) + 2*(60+5) + 7*(5+2) = 584 s.
# Seven submission slots conservatively cover the five below. Service 590 s,
# timer 600 s. Delivery/selftest subprocesses retain their separate guards.
breaches="$A/baloot-state/watchdog/wrapper-deadlines"
started=$SECONDS
if timeout -k 5 400 python3 -B "$A/watchdog.py"; then
  rm -f "$breaches"
else
  rc=$?; duration=$((SECONDS-started))
  if [ "$rc" = 124 ] || [ "$rc" = 137 ]; then
    count=0
    if [ -e "$breaches" ]; then
      read -r count < "$breaches"
      if [[ ! "$count" =~ ^[1-3]$ ]]; then
        spool_alert "CRITICAL: watchdog wrapper deadline streak state malformed; reset"
        count=0
      fi
    fi
    count=$((count < 3 ? count+1 : 3))
    if ! { printf '%s\n' "$count" > "$breaches.tmp" && mv "$breaches.tmp" "$breaches"; }; then
      spool_alert "CRITICAL: watchdog wrapper deadline streak could not be saved"
    fi
    severity=WARNING; [ "$count" -lt 3 ] || severity=CRITICAL
    spool_alert "$severity: infrastructure watchdog detector deadline breach duration=${duration}s guard=400s consecutive=$count/3 rc=$rc; local notifications retained"
  else
    rm -f "$breaches"
    spool_alert "CRITICAL: watchdog detector failed rc=$rc duration=${duration}s; local notifications retained"
  fi
fi
handoff
deliver_pending
submit() {
  local unit=$1 budget=$2; shift 2
  # Every submit below names a reviewed Python/bash pilot entry. The manager
  # cannot inherit this process's generation/runtime mount namespace.
  shift  # interpreter; run-landed selects the interpreter for its entry
  local entry=${1#"$A/"}; shift
  local -a command=(systemd-run --user --collect --quiet --no-block --unit="baloot-watchdog-$unit"
    --property=Type=oneshot --property="TimeoutStartSec=$budget"
    /usr/bin/python3 -B "$A/sup/run-landed.py" "$entry" "$@")
  if [ "$unit" = recovery ]; then
    # Marker publication and submission share the existing five-second slot.
    # Failed launches cannot leave recovery invisible or renew startup grace.
    command=(bash -c 'python3 -B "$1/sup/health_invariants.py" --recovery-submitted --state "$1/baloot-state" || exit; shift; exec "$@"' _ "$A" "${command[@]}")
  fi
  timeout -k 2 5 "${command[@]}" >> "$A/baloot-log.txt" 2>&1
  local rc=$?
  if [ "$rc" != 0 ] && [ "$unit" = selftest ]; then
    # Six submit slots plus this bounded receipt writer fit the seven-slot
    # allowance above. A current PASS/retry window returns 3 without re-alerting.
    timeout -k 2 5 python3 -B "$A/sup/health_invariants.py" --selftest submit-failed --state "$A/baloot-state" --rc "$rc"
    local receipt_rc=$?
    if [ "$receipt_rc" != 3 ]; then
      spool_alert "CRITICAL: pilot self-test submission failed rc=$rc receipt_rc=$receipt_rc; retry within 30 min"
    fi
  fi
  return "$rc"
}
submit delivery 45 python3 "$A/sup/request-delivery.py"
submit owner-ask 300 python3 "$A/sup/owner-ask.py"
submit github-ask 300 bash "$A/sup/github-ask.sh"
submit reminders 120 python3 "$A/sup/plan-reminders.py"
submit recovery 60 python3 "$A/sup/health_invariants.py" --recover
submit selftest 7250 bash "$A/watchdog.sh" --selftest  # lesson 352: outer budget > inner 7200 s (owner 2026-12-10)
exit 0
