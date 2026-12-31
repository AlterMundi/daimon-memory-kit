"""Safe provider failure classification and durable operational alert receipts.

This state belongs to processing, never autobiography. Delivery is invoked by the
owning launcher; the module starts no watcher, timer or model. No exception text,
response body, credential or source content is copied into a human notice.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
from pathlib import Path

from capturectl import digest, wire

ACTIONS = {
    'payment_required':'Restore provider credit, then explicitly resume the pending request.',
    'quota_exhausted':'Restore API quota or credit, then explicitly resume the pending request.',
    'authentication_failed':'Repair the configured API credential, then resume the pending request.',
    'access_denied':'Check model/account API access, then resume the pending request.',
    'rate_limited':'Wait for provider capacity, then resume the pending request.',
    'service_unavailable':'Check provider availability, then resume the pending request.',
    'timeout':'Check the recorded dispatch before retrying; remote completion is unknown.',
    'transport_error':'Check connectivity and the recorded dispatch; remote completion is unknown.',
    'invalid_request':'Correct the API request configuration before resuming.',
    'response_incomplete':'Inspect the retained response and output limit before resuming.',
    'dispatch_unresolved':'Reconcile the retained dispatch before another billable request.',
    'provider_error':'Inspect the retained provider status before resuming.',
    'observation_unreadable':'Repair the sleep input or retained checkpoint; preserve the source and running cursor.',
    'native_source_unselected':'The paired conversation continues on a native session this binding does not capture; review it and explicitly reselect the source.',
    'storage_pressure':'Restore backup storage capacity and explicitly refresh the periodic backup; ordinary committed memory is preserved.',
    'capture_stopped':'Capture stopped at one batch and nothing moves until a being acts; run the operation the alert names, or fix the cause it names.',
}


# The receiving Alerts contract (daimon-alerts/v1 IncidentInput.problem_code)
# accepts this closed list. A DMK code outside it is projected as its nearest
# accepted code; the summary and action keep the precise DMK condition.
ALERTS_PROBLEM_CODES = frozenset((
    'payment_required', 'quota_exhausted', 'authentication_failed', 'access_denied',
    'rate_limited', 'service_unavailable', 'timeout', 'transport_error', 'invalid_request',
    'response_incomplete', 'dispatch_unresolved', 'provider_error', 'worker_stopped',
    'worker_stalled', 'observation_stale', 'observation_unreadable',
    'notification_unavailable', 'storage_pressure'))
ALERTS_PROJECTED_CODES = {
    # The selected source cannot observe the paired conversation's current
    # native session: an observation coverage condition, not a provider failure.
    'native_source_unselected': 'observation_unreadable',
    # The head capture batch did not move (a DMK effect, not a provider condition).
    'capture_stopped': 'worker_stalled',
}


STOPPED_STATES = ('prepared', 'decided', 'not_prepared', 'unreadable')
SAFE_CODE = re.compile(r'[a-z][a-z0-9_]{0,63}')
SAFE_TYPE = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')
SAFE_SINCE = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ')
SAFE_FILE = re.compile(r'(capture-head|index|set-aside|batch-\d+|source-group-after-\d+|embedding(-organization)?-index)\.json')
OPERATION = re.compile(r"[^\x00-\x1f\x7f]{1,300} --sequence (\d+) --reason '<why>'")


def stopped_notice(stopped):
    """Summary (<= 280) and action (<= 500) for a stopped capture head: the one wording of the
    alert, the worker status and the night report, built only from checked fields: the batch (None
    when the head itself cannot be read), since when, the cycles, a safe reason code (and exception
    class), the state file that cannot be read, and the exact operation that works from its state.
    None when a field does not check."""
    try:
        sequence, cycles, state = stopped['sequence'], stopped['cycles'], stopped['state']
        reason, error_type, operation = stopped['reason'], stopped.get('error_type'), stopped.get('operation')
        file = stopped.get('file')
        if (not (type(sequence) is int and sequence >= 1 or sequence is None and state == 'unreadable')
                or type(cycles) is not int or cycles < 0
                or state not in STOPPED_STATES or not SAFE_CODE.fullmatch(reason or '')
                or not SAFE_SINCE.fullmatch(stopped.get('since') or '')
                or (error_type is not None and not SAFE_TYPE.fullmatch(error_type))
                or (file is not None and not SAFE_FILE.fullmatch(file)) or (file is None) != (state != 'unreadable')
                or (stopped.get('ended') is not None and not SAFE_CODE.fullmatch(stopped['ended']))
                or (operation is None) != (state != 'prepared')
                or (operation is not None and not OPERATION.fullmatch(operation))):
            return None
    except (KeyError, TypeError):
        return None
    if state == 'unreadable':
        summary = (f"Capture stopped{f' since batch {sequence} ({cycles} cycles)' if sequence else ''}: "
                   f"{file} cannot be read now (state_unreadable).")
        return summary, (f'Nothing is decided from it while it cannot be read: check {file} in the worker state '
                         'directory (disk, permissions, contents); the next cycle continues once it can be read.')
    ended = stopped.get('ended')  # with no_new_steps: how the cycle that saved nothing ended
    summary = (f"Capture stopped since batch {sequence} ({stopped['since']}; {cycles} cycles; "
               f"{reason}{' after ' + ended if ended else ''}{', ' + error_type if error_type else ''}).")
    action = (f'Set it aside (its original is kept, nothing else is lost; it cannot be reconsidered with a '
              f'command today): {operation}' if operation else
              'The next cycle finishes it once its cause is fixed.' if state == 'decided' else
              'No batch is prepared yet, so nothing can be set aside: fix the cause (the captured source, '
              'its storage or this version) and the next cycle retries.')
    return summary, action


# What waits in the session harvest, one incident per request. The codes are those every reader of the
# outbox already knows, so an older pinned observer still projects them; `harvest_notice` words them.
HARVEST_PROBLEMS = {'waiting': ('selection', 'dispatch_unresolved'), 'expired': ('selection', 'timeout'),
                    'unapplied': ('consolidation', 'response_incomplete'),
                    'edge': ('selection', 'dispatch_unresolved'),
                    'damaged': ('consolidation', 'response_incomplete'),
                    'unread': ('selection', 'service_unavailable'),
                    'no_sleep': ('selection', 'service_unavailable'),
                    'no_exchange': ('selection', 'service_unavailable'),
                    'open_checkpoint': ('selection', 'service_unavailable'),
                    'not_applied': ('selection', 'service_unavailable'),
                    # Its phase is what chooses the words for the person: the problem codes of Alerts are a closed list.
                    'retired': ('embodiment_retired', 'service_unavailable')}
NOT_APPLIED = {
    'authority_chain_rejected': 'It does not follow from the list this body has, or a signature in it is not valid. Look at which '
                                'body gave it and at the lists of both.',
    'authority_update_needs_endpoint': 'It adds a body whose address it does not bring: that address is given by hand here.',
    'authority_update_not_retained': 'It was valid and could not be kept: look at the disk and the permissions of this body.'}
HARVEST_CAUSES = {
    'unanswered': 'it has not been answered',
    'held': 'its answer or its conversation is held',
    'invalid': 'its answer has no valid harvest block, or was stopped before its end',
    'unreadable': 'its record could not be read',
    'in_core': 'its core still holds the question',
    'not_admitted': 'its admission was refused',
    'read_by_hand': 'an earlier release left it, about what its conversation lived before it moved asleep, and that is read by hand',
    'refused': 'its admission was refused or the engine-flag command failed, which writes STOP: no sleep runs until a being reviews it',
}
SAFE_REQUEST = re.compile(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')


SAFE_SOURCE = re.compile(r'[A-Za-z0-9_.:-]{1,80}')


def harvest_notice(harvest):
    """Summary (<= 280) and action (<= 500) for one harvest request, from checked fields only: the
    request, since when, why, how many sleeps or items. Never a title, a conversation or any text of
    an answer. None when a field does not check."""
    try:
        state, request, since, count = (harvest[k] for k in ('state', 'request', 'since', 'count'))
        cause = harvest.get('cause')
        if (state not in HARVEST_PROBLEMS or not SAFE_REQUEST.fullmatch(request or '')
                or not SAFE_SINCE.fullmatch(since or '') or type(count) is not int or count < 0
                or (state in ('waiting', 'expired')) != (cause in HARVEST_CAUSES)
                or state == 'unread' and not (SAFE_SOURCE.fullmatch(harvest['source'])
                                              and SAFE_TYPE.fullmatch(harvest['error']))
                or state in ('no_exchange', 'retired', 'not_applied') and not SAFE_SOURCE.fullmatch(harvest['source'])
                or state == 'not_applied' and harvest['error'] not in NOT_APPLIED):
            return None
    except (KeyError, TypeError):
        return None
    if state == 'unapplied':
        return (f'Harvest answer {request[:8]} was collected ({since}) and is not applied: {count} item(s) left.',
                'The night report names each item and why. If sueno.json sets consolidate_in_sleep, each sleep '
                'tries again. To write or decide by hand: session_harvest.py consolidate, then with --apply '
                '--sueno-config.')
    if state == 'unread':
        return (f'The sleep watcher cannot read {harvest["source"]} since {since} ({harvest["error"]}). Until it can, '
                'no sleep starts or goes on, and no Topic is asked.',
                'A person may be writing where it cannot see. Look at that store: its entry.json, core.sqlite and its -wal '
                'and -shm files, their permissions and the disk. If the entry was retired, take it out of watch.entries '
                'in sueno.json. It closes when a check reads it.')
    if state == 'no_sleep':
        return (f'A person wrote on {since} and no sleep has ended since: nothing lived after that is being learned.',
                'sueno_watch.py status says how the watcher is, and the wakes in its state directory how each sleep ended. '
                'Look whether there is a STOP in the outbox, whether the pipeline fails or is interrupted each time, and '
                'whether there is ever enough silence (watch.fallback starts one without it). It closes when a sleep ends.')
    if state == 'no_exchange':
        return (f'Since {since} this body has had no whole exchange with {harvest["source"]}, another body of the same being: '
                'what one lives does not reach the other.',
                'journalctl --user -u dmk-we-exchange.service says why the last tries failed. That body may be off, unreachable '
                'or without its credential, or one of its records is refused or too large. Nothing is lost: it closes with the '
                'next whole exchange.')
    if state == 'open_checkpoint':
        return (f'The recovery point of what other bodies of this being gave is open since {since}: it could not be closed.',
                'What arrived is written; what fails is the backup of this memory. journalctl --user -u dmk-we-exchange.service '
                f'says how it ended (operation we-{request}). It closes with the next run that can close it.')
    if state == 'retired':
        return (f'{harvest["source"]}, a body of this machine, was retired by its being (seen {since}): it signs nothing more '
                'and exchanges nothing with the other bodies.',
                'What it wrote is still on this machine. If it was meant, take it out of we.json and this closes. If it was not, '
                'who signs for the being enrols a body here again.')
    if state == 'not_applied':
        return (f'{harvest["source"]}, a body of this machine, was given a change of its being\'s list of bodies and did not '
                f'apply it ({harvest["error"]}, since {since}). Nothing changed here.',
                NOT_APPLIED[harvest['error']] + ' It closes when this body pulls again without that refusal.')
    if state == 'edge':
        until = harvest.get('until')
        if not SAFE_SINCE.fullmatch(until or ''):
            return None
        return (f'A Topic has {count} turn(s) the harvest never asked about, the first of {since}. From {until} '
                'they leave its reach.',
                'The night report names the Topic and says why it was not asked. Each sleep asks first the one '
                'that has waited longest. If it cannot be asked (no open session, too few turns), keep by hand '
                'what matters from it.')
    if state == 'damaged':
        return (f'The saved harvest answer {request[:8]} cannot be read (file of {since}).',
                f'It is left as it is and the other answers go on: answers/{request}.json in the harvest state. '
                'Restore it from a copy, or move it away: if its request is still open, the next sleep collects '
                'the answer from the core again.')
    if cause == 'read_by_hand':
        return (f'Harvest request {request[:8]} (asked {since}) is not sent again: {HARVEST_CAUSES[cause]}.',
                'Nothing failed and there is nothing to do. It expires by itself, and then its conversation is asked about what '
                'it lives since it moved.')
    look = f'session_harvest.py collect --request-id {request}'
    if state == 'waiting':
        return (f'Harvest request {request[:8]} (asked {since}) waits: {HARVEST_CAUSES[cause]}. '
                f'Later sleeps that found no usable answer: {count}.',
                f'{look} says why. Without a usable answer it expires by itself in a later sleep, and its '
                'conversation is asked again after that.')
    summary = f'Harvest request {request[:8]} (asked {since}) expired: {HARVEST_CAUSES[cause]}.'
    if cause in ('in_core', 'unreadable'):
        return (summary, 'Its conversation is not asked again until that ends. Look whether it is stopped or paused, '
                f'its account is out of quota, or its entry is down. {look} says how it is; an answer that arrives '
                'is collected by the next sleep.')
    return (summary,
            'Its range was not learned. An answer that arrives late is collected by the next sleep; without one '
            f'the conversation is asked again, once its core no longer holds this question. {look} says how it '
            'is. If it repeats, look at that conversation.')


def alerts_problem_code(code):
    """Return the Alerts-accepted problem code for one DMK alert code."""
    projected = ALERTS_PROJECTED_CODES.get(code, code)
    if code not in ACTIONS or projected not in ALERTS_PROBLEM_CODES:
        raise ValueError('unsupported operational projection')
    return projected


def classify(error):
    status = error.code if isinstance(error,urllib.error.HTTPError) else None
    code = {400:'invalid_request',401:'authentication_failed',402:'payment_required',
            403:'access_denied',410:'service_unavailable',429:'rate_limited'}.get(status,'provider_error')
    if status is not None and 500 <= status < 600:
        code='service_unavailable'
    if isinstance(error,TimeoutError):
        code='timeout'
    elif isinstance(error,urllib.error.URLError) and status is None:
        code='timeout' if isinstance(error.reason,TimeoutError) else 'transport_error'
    # Some APIs report exhausted credit as 429. Read only a bounded JSON code;
    # retain neither the response text nor arbitrary strings in public status.
    if status == 429:
        try:
            payload=json.loads(error.read(8192))
            detail=payload.get('error',{})
            if isinstance(detail,dict) and any(isinstance(detail.get(k),str) and detail[k] in {
                    'insufficient_quota','insufficient_balance','credit_balance_too_low'} for k in ('code','type')):
                code='quota_exhausted'
        except (ValueError, OSError, AttributeError):
            pass
    return dict(code=code,http_status=status,action=ACTIONS[code],
                remote_completion='rejected' if status == 410 else 'unknown')


def embedding_service_operation(provider, model):
    """A model gone from its endpoint affects every index batch in this inbox."""
    return 'embedding-service:' + digest([provider, model])


class ProviderProblem(ValueError):
    def __init__(self, provider, request_id, problem):
        if problem.get('code') not in ACTIONS:
            raise ValueError('unsupported provider problem')
        self.provider=provider
        self.request_id=request_id
        self.problem=dict(code=problem['code'],action=ACTIONS[problem['code']],
            http_status=problem.get('http_status'),remote_completion=problem.get('remote_completion','unknown'))
        super().__init__(f"{provider}: {self.problem['code']}. {self.problem['action']}")


class HarvestNotice(ProviderProblem):
    refresh = True  # the count and the cause follow the request

    def __init__(self, harvest):
        if harvest_notice(harvest) is None:
            raise ValueError('unsupported harvest notice')
        self.phase, code = HARVEST_PROBLEMS[harvest['state']]
        super().__init__('session-harvest', harvest['request'], dict(code=code))
        self.problem.update(harvest=harvest, action=harvest_notice(harvest)[1])


def tell_harvest(alerts, owner, notices):
    """Make the open harvest incidents of `owner` (one harvest state) exactly `notices`: each is
    opened or kept, and every other one is closed. A closed incident is never reopened (the alert
    service refuses it): a reason that returns opens a new one."""
    prefix = f'harvest:{digest(owner)[:16]}:'
    wanted = {f"{prefix}{notice['state']}:{notice['request']}": HarvestNotice(notice) for notice in notices}
    opened, times = {}, {}
    for row in alerts.status()['alerts']:
        if not row['operation_key'].startswith(prefix):
            continue
        reason = row['operation_key'].partition('#')[0]
        times[reason] = times.get(reason, 0) + 1
        if row['state'] == 'open':
            opened[reason] = row['operation_key']
            if reason not in wanted:
                alerts.resolve(row['operation_key'])
    for reason, failure in wanted.items():
        again = f'#{times[reason] + 1}' if reason in times else ''
        alerts.report(opened.get(reason, reason + again), failure.phase, failure)


def tell_worker(worker_profile, owner, notices):
    """`tell_harvest` in the outbox of the capture worker whose profile this is."""
    from capture_inbox import Inbox
    from sueno_watch import absolute_path
    worker = json.loads(Path(absolute_path(worker_profile, 'config alerts_worker_profile')).read_text())
    inbox = Path(absolute_path(worker['inbox'], 'worker profile inbox'))
    if not inbox.is_file():
        raise ValueError('the worker profile names no existing inbox')
    binding = json.loads(Path(absolute_path(worker['binding'], 'worker profile binding')).read_text())
    tell_harvest(Alerts(Inbox(inbox, binding)), owner, notices)


class Alerts:
    """An outbox in the bound capture journal; acknowledged delivery is explicit."""
    def __init__(self,inbox):
        self.inbox=inbox
        with inbox.connect() as con:
            con.execute('''CREATE TABLE IF NOT EXISTS operational_alerts (
                id TEXT PRIMARY KEY, operation_key TEXT NOT NULL, phase TEXT NOT NULL,
                provider TEXT NOT NULL, problem_json TEXT NOT NULL, state TEXT NOT NULL,
                delivery TEXT NOT NULL, receipt_json TEXT, created_ns INTEGER NOT NULL,
                updated_ns INTEGER NOT NULL)''')

    def report(self, operation_key, phase, failure, *, reopen=False):
        key=digest([self.inbox.binding,operation_key,phase,failure.provider,failure.request_id,failure.problem['code']])
        now=time.time_ns()
        with self.inbox.connect() as con:
            con.execute('INSERT OR IGNORE INTO operational_alerts VALUES(?,?,?,?,?,?,?,?,?,?)',
                (key,operation_key,phase,failure.provider,wire(failure.problem),'open','pending',None,now,now))
            if getattr(failure, 'refresh', False):  # an open alert follows its current state
                con.execute("UPDATE operational_alerts SET problem_json=?,updated_ns=? WHERE id=? AND state='open'",
                            (wire(failure.problem), now, key))
            if reopen:
                con.execute("UPDATE operational_alerts SET state='open',updated_ns=? "
                            "WHERE id=? AND state='resolved'", (now,key))
        return key

    def resolve(self, operation_key):
        with self.inbox.connect() as con:
            con.execute("UPDATE operational_alerts SET state='resolved',updated_ns=? WHERE operation_key=? AND state='open'",
                (time.time_ns(),operation_key))

    def status(self):
        with self.inbox.connect() as con:
            rows=[dict(r) for r in con.execute('SELECT * FROM operational_alerts ORDER BY created_ns')]
        return dict(healthy=not any(r['state']=='open' for r in rows),
            undelivered=sum(r['state']=='open' and r['delivery']!='delivered' for r in rows),alerts=rows)

    def deliver(self, send):
        """Call a bound human-notice adapter once per notice; no implicit retry.

        `send` must return an observed delivery receipt with confirmed=True.
        After a crash or transport exception, delivery stays uncertain and visible.
        The caller must reconcile that outcome rather than risking duplicate sends.
        """
        for row in self.status()['alerts']:
            if row['state']!='open' or row['delivery']!='pending':
                continue
            with self.inbox.connect() as con:
                changed=con.execute("UPDATE operational_alerts SET delivery='uncertain',updated_ns=? WHERE id=? AND delivery='pending' AND state='open'",
                    (time.time_ns(),row['id'])).rowcount
            if not changed:
                continue
            problem=json.loads(row['problem_json'])
            notice=dict(id=row['id'],phase=row['phase'],provider=row['provider'],
                code=problem['code'],action=problem['action'],work_preserved=True)
            try:
                receipt=send(notice)
                if not isinstance(receipt,dict) or receipt.get('confirmed') is not True or not receipt.get('message_id'):
                    continue
                # Persist only delivery identifiers, never arbitrary adapter data.
                safe={k:receipt[k] for k in ('message_id','destination_id') if k in receipt}
                with self.inbox.connect() as con:
                    con.execute("UPDATE operational_alerts SET delivery='delivered',receipt_json=?,updated_ns=? WHERE id=?",
                        (wire(safe),time.time_ns(),row['id']))
            except Exception:
                # Do not hide it: status remains unhealthy with an undelivered
                # uncertain notice. No source work is acknowledged by this path.
                continue
        return self.status()


def safe_projection(inbox, *, after=0, limit=100):
    """Bounded read-only Alerts projection for the independent receiving observer.

    The caller supplies a read-only, binding-checked inbox connection. This reads
    the producer's operational outbox, never canonical memory or source bytes.
    Exporters own monotonic HTTP revisions; updated_ns remains source evidence.
    Service acceptance is not recorded as Telegram delivery in this journal.
    """
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('bounded operational projection required')
    with inbox.connect() as con:
        rows=con.execute('''SELECT rowid,id,operation_key,phase,problem_json,state,
            created_ns,updated_ns FROM operational_alerts WHERE rowid>?
            ORDER BY rowid LIMIT ?''',(after,limit+1)).fetchall()
    more=len(rows)>limit
    rows=rows[:limit]
    items=[]
    for row in rows:
        problem=json.loads(row['problem_json'])
        code=problem.get('code')
        # Existing index incidents use "embedding" internally. Preserve their
        # journal history while exposing the shared receiving phase name.
        phase='index' if row['phase']=='embedding' else row['phase']
        if phase not in {'capture','selection','organization','consolidation','index','backup','embodiment_retired'}:
            raise ValueError('unsupported operational projection')
        if row['state'] not in {'open','resolved'}:
            raise ValueError('unsupported processing state')
        projected=alerts_problem_code(code)
        created=row['created_ns']//1_000_000_000
        updated=row['updated_ns']//1_000_000_000
        items.append(dict(incident_id=digest(['hmk-alert',row['id']]),
            operation_id=digest(['hmk-operation',row['operation_key']]),phase=phase,
            severity='error' if row['state']=='open' else 'info',problem_code=projected,
            summary=(f'Memory {phase} pending: {code.replace("_"," ")}.' if row['state']=='open'
                     else f'Memory {phase} completed after explicit producer recovery.'),
            action=(('Inspect the retained backup attempt and explicitly refresh protection; do not repeat memory writes.'
                    if row['state']=='open' else 'Periodic backup protection was restored; memory processing has separate receipts.')
                    if phase=='backup' else ACTIONS[code]),source_at=created,updated_at=max(created,updated),
            processing_state=row['state'],work_preserved=True))
        notice=stopped_notice(problem.get('stopped')) if code=='capture_stopped' and row['state']=='open' else None
        if notice:  # the batch, the safe reason and the exact operation reach Alerts
            items[-1].update(summary=notice[0],action=notice[1])
        notice=harvest_notice(problem['harvest']) if 'harvest' in problem and row['state']=='open' else None
        if notice:
            items[-1].update(summary=notice[0],action=notice[1])
            if problem['harvest'].get('cause')=='read_by_hand':
                items[-1].update(severity='info')
            if problem['harvest']['state']=='retired':  # the person is told too
                items[-1].update(severity='critical')
        if phase=='backup':
            items[-1]['summary']=('Periodic memory backup needs recovery; committed memory writes have separate receipts.'
                if row['state']=='open' else 'Periodic memory backup protection restored.')
    return dict(items=items,next_cursor=rows[-1]['rowid'] if more else None)
