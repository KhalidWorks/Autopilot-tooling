"""Plan chooser selftest; explicit call-time context preserves public dependency seams."""

# Owner 2026-12-10 «نعم موافق على حدود الوقت»: the landed full suite takes about 6000-6740 s on
# khalidWorks. watchdog.sh gives the child 7200 s and the unit 7250 s; an attempt with no
# completion is abandoned only after both guards (7300 s). A failed run is retried after 1800 s.
# Moved bodies may not read module globals (sup/checks/function_extraction.py), so 7300 is literal.


def selftest_record(_module_context, /, state):
    path = _module_context['Path'](state)/'selftest-receipts.json'
    row = _module_context['json'].loads(path.read_text()) if path.exists() else {}
    if not isinstance(row, dict):
        raise ValueError('malformed selftest receipts')
    for key in ('attempt', 'completion', 'last_pass', 'submit_failure', 'failure'):
        if key not in row:
            continue
        item = row[key]
        if (not isinstance(item, dict) or type(item.get('at')) not in (int, float) or
                not 0 <= item['at'] <= _module_context['time'].time()+60 or
                not _module_context['re'].fullmatch('[0-9a-f]{64}', item.get('generation', ''))):
            raise ValueError('malformed selftest '+key)
        if key in ('attempt', 'completion', 'last_pass'):
            if not all(isinstance(item.get(k), str) and item[k] for k in ('id', 'log')):
                raise ValueError('malformed selftest '+key)
    return row


def selftest_due(_module_context, /, state, generation, now):
    row = _module_context['selftest_record'](state)
    attempt, done, passed = (row.get(k, {}) for k in ('attempt', 'completion', 'last_pass'))
    if attempt and attempt.get('id') != done.get('id'):
        return now-attempt['at'] >= 7300  # beyond the 7200 s child and 7250 s unit guards
    if passed and not _module_context['selftest_alerts'](state, now, generation, scheduling=True):
        return False
    latest = max((r['at'] for r in (done, row.get('submit_failure', {}))
                  if r and r['generation'] == generation), default=0)
    return not latest or now-latest >= 1800


def selftest_transition(_module_context, /, state, action, rc, now):
    import os
    from primary_evidence import tooling_generation
    from pr_lifecycle import save
    from health_parts.submitted_reports import read_regular
    state = _module_context['Path'](state); now = now if now is not None else _module_context['time'].time()
    generation = tooling_generation()
    if action in ('finish', 'submit-failed') and (type(rc) is not int or not 0 <= rc <= 255):
        raise ValueError('selftest return code required')
    row = _module_context['selftest_record'](state)
    if action == 'due':
        return 0 if _module_context['selftest_due'](state, generation, now) else 1
    if action == 'begin':
        old = row.get('attempt')
        if old and old.get('id') != row.get('completion', {}).get('id'):
            row['failure'] = dict(old, reason='abandoned attempt; log='+old['log'])
        ident = _module_context['uuid'].uuid4().hex
        logs = state/'selftest-runs'; logs.mkdir(exist_ok=True)
        row['attempt'] = dict(id=ident, at=now, generation=generation,
                              log='selftest-runs/'+ident+'.log')
        row.pop('submit_failure', None)
        save(logs/(ident+'.json'), row['attempt'], durable=True)
        save(state/'selftest-receipts.json', row, durable=True)
        print(state/row['attempt']['log'])
        return 0
    if action == 'submit-failed':
        if not _module_context['selftest_due'](state, generation, now):
            return 3
        row['submit_failure'] = dict(at=now, generation=generation, rc=rc)
        row['failure'] = dict(row['submit_failure'], reason='submission failed; retry within 30 min')
    elif action == 'finish':
        attempt = row['attempt']
        log_bytes = read_regular(os.path.realpath(state), attempt['log'], 8388608)
        if generation != attempt['generation']:
            rc = 125
        done = dict(attempt, at=now, rc=rc, log_sha256=_module_context['hashlib'].sha256(log_bytes).hexdigest())
        row['completion'] = done
        save(state/'selftest-runs'/(attempt['id']+'.json'), done, durable=True)
        if rc == 0:
            row['last_pass'] = done
            row.pop('failure', None)
        else:
            row['failure'] = dict(done, reason=f'FAILED rc={rc}; log='+attempt['log'])
    else:
        raise ValueError('unknown selftest transition')
    save(state/'selftest-receipts.json', row, durable=True)
    return rc if action == 'finish' else 0


def selftest_alerts(_module_context, /, state, now, generation, *, scheduling):
    try:
        if generation is None:
            from primary_evidence import tooling_generation
            generation = tooling_generation()
        row = _module_context['selftest_record'](state)
        attempt, done, passed = (row.get(k, {}) for k in ('attempt', 'completion', 'last_pass'))
        problem = ''
        if row.get('failure'):
            problem = row['failure']['reason']
        elif row.get('submit_failure'):
            problem = 'submission failed; retry within 30 min'
        elif attempt and attempt.get('id') != done.get('id'):
            problem = ('abandoned' if now-attempt['at'] >= 7300 else 'running; PASS pending')
        elif done and done.get('rc') != 0:
            problem = f"FAILED rc={done.get('rc')}; log={done.get('log')}"
        elif not passed:
            problem = 'no verified PASS or launch receipt'
        elif passed['generation'] != generation:
            problem = 'source generation changed since last PASS'
        elif now-passed['at'] >= 6*3600:
            problem = 'last PASS stale (over 6 hours)'
        else:
            import os
            from health_parts.submitted_reports import read_regular
            try:
                log_bytes = read_regular(os.path.realpath(state), passed['log'], 8388608)
            except FileNotFoundError:
                raise
            except (OSError, ValueError):
                problem = 'PASS log changed or missing'
            if not problem and _module_context['hashlib'].sha256(log_bytes).hexdigest() != passed['log_sha256']:
                problem = 'PASS log changed or missing'
        # A new run never clears the preceding failed/unknown-generation result.
        if problem:
            severity = 'WARN' if problem == 'running; PASS pending' and not done else 'CRIT'
            return {'selftest': (severity, 'pilot self-test '+problem+'; same-generation PASS required')}
        return {}
    except (OSError, ValueError, KeyError, TypeError) as error:
        if scheduling:
            raise
        return {'selftest': ('CRIT', 'pilot self-test observation unknown: '+str(error)[:200])}
