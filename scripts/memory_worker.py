"""Finite foreground owner of capture, organization and selected index work.

The receiving launcher supplies the reviewed organization adapter and provider
client. This module starts no timer, detached process or inference on import.
Status is a small receiving projection; source journals remain private.
"""
from __future__ import annotations

import fcntl
import json
from pathlib import Path
import time

from capturectl import digest
from codex_coordinator import checkpoint
from consolidationctl import reconciliation_plan
from portable_producer import (process_once, maintain_index_once, head_operation, set_aside_view,
                               read_state, saved_steps, StateUnreadable, ABSENT, HEAD)
from provider_status import ACTIONS, Alerts, ProviderProblem, stopped_notice
from sqlite_snapshot import verified_snapshot
from snapshot_store import SnapshotCapacityError

SCHEMA = 'hmk.worker-status/v1'
PHASES = ('capture','organization','index')


def observe(state_dir):
    """Read the last observation, without treating absent/stale data as healthy.

    An observer must compare updated_ns with its own receiving supervision policy.
    A running receipt does not prove the process still exists. No source names,
    exception text, credentials or private paths are exposed by this projection.
    """
    value = read_state(Path(state_dir)/'worker-status.json')  # unknown is not absent: unreadable raises
    if value is ABSENT:
        return dict(schema=SCHEMA,state='unobserved',observed=False)
    if value.get('schema') != SCHEMA or value.get('phase') not in (*PHASES,None):
        raise ValueError('unsupported worker status projection')
    return value


class CaptureStopped(ProviderProblem):
    """The head capture batch did not move: the alert carries the batch, since when, the cycles
    started with it, a safe reason (a code and an exception class, never raw text) and the
    operation that gets it out of the state it stands in."""
    refresh = True

    def __init__(self, stopped):
        super().__init__('capture', f"batch-{stopped['sequence']}", dict(code='capture_stopped'))
        self.problem['stopped'] = stopped
        self.problem['action'] = (stopped_notice(stopped) or (None, ACTIONS['capture_stopped']))[1]


def _head_sequence(state_dir):
    """The head batch: one past the cursor. A cursor that cannot be read raises StateUnreadable."""
    index = read_state(Path(state_dir)/'index.json')
    return (0 if index is ABSENT else index['sequence']) + 1


def _stop(memory, inbox, state_dir, head, reason, error_type, notice_sender, owner, command, *, unreadable=None,
          ended=None):
    """Raise (or refresh) the stopped-capture alert for the head batch and keep it in the head record.
    `head` is None when the head itself cannot be read: the alert says which file, and no head
    record is written over the one that cannot be read."""
    if unreadable:
        state, operation = 'unreadable', None
    elif head and head['sequence']:
        state, operation = head_operation(memory, state_dir, head['sequence'], command)
        if state == 'unreadable':
            unreadable = f"batch-{head['sequence']}.json"
    else:
        state, operation = 'not_prepared', None
    stopped = dict(sequence=head['sequence'] if head else None,
                   since=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime((head['since_ns'] if head else time.time_ns()) / 1e9)),
                   cycles=head['cycles'] if head else 0, reason='state_unreadable' if unreadable else reason,
                   error_type=None if unreadable else error_type, state=state, operation=operation,
                   **({'file': unreadable} if unreadable else {}),
                   **({'ended': ended} if ended and not unreadable else {}))
    alerts = Alerts(inbox)
    # A head that cannot be read has its own alert, withdrawn once the head reads again.
    alerts.report('capture-head:'+owner+(':unreadable' if head is None else ''), 'capture', CaptureStopped(stopped))
    if notice_sender is not None:
        alerts.deliver(notice_sender)
    if head is not None:
        head['stopped'] = stopped
        checkpoint(Path(state_dir)/HEAD, head)
    return stopped


# The causes of a stop: corrections spent or the batch's total step limit (alerted in the same
# cycle; only a being gets it out), a cycle that saved no new consultation step (alerted at the
# start of the next), and a state file that cannot be read (at once; unknown is not absent).
SPENT = ('corrections_exhausted', 'step_limit_reached')
AT_ONCE = SPENT + ('state_unreadable',)


def _enter_head(state_dir, inbox, owner, prior, *, new_cycle=False):
    """Record the head batch before it is worked on. The same head still waiting keeps its count
    (one more at the start of a cycle); a new head starts at one and withdraws the alert of the one
    before. A cursor that cannot be read raises StateUnreadable (unknown is not absent)."""
    sequence = _head_sequence(state_dir)
    same = prior is not ABSENT and prior['sequence'] == sequence and prior['waiting']
    if same and not new_cycle:
        return prior
    if prior is not ABSENT and not same:
        Alerts(inbox).resolve('capture-head:'+owner)
    # The consultation steps the batch has saved as this cycle starts with it: the next cycle's
    # start compares against this count (progress is durable state, never this process's memory).
    head = dict(sequence=sequence, cycles=prior['cycles']+1 if same else 1,
                since_ns=prior['since_ns'] if same else time.time_ns(), waiting=True, reason='cycle_interrupted',
                steps=saved_steps(state_dir, sequence))
    checkpoint(Path(state_dir)/HEAD, head)
    return head


# One start (the daily timer) goes on with the same batch while it advances: another capture run
# begins at once, with the same per-run step budget, as long as the run before ended only because
# that budget ran out and saved new consultation steps (or moved the head). Only capture continues:
# organization, index and everything after the worker run once per start. A provider refusal, a
# spent batch or any other ending ends the start. The bounds of a start are its runs and its time:
# at most MAX_RUNS_PER_START runs (one batch's whole step limit at 8 steps per run), and another run
# begins only if a whole worst-case run (navigation steps x the native turn deadline) fits in what is
# left of the start's own time budget, which stays below the unit's TimeoutStartSec. No daily call
# cap bounds capture: the host's `daily_cap` belongs to the Decisions pool used by sleep triage, not
# to capture's native dispatch.
MAX_RUNS_PER_START = 8
START_SECONDS = 1500        # the generated unit allows 30 minutes; the rest is for backup and triage
TURN_SECONDS = 300          # the native turn deadline by default (generation.timeout_seconds)


def _position(state_dir):
    """The head batch and the consultation steps it has saved; None when it cannot be read."""
    try:
        sequence = _head_sequence(state_dir)
        return sequence, saved_steps(state_dir, sequence)
    except StateUnreadable:
        return None


def run(memory, inbox, state_dir, proposer, context, *, start_seconds=START_SECONDS, worst_run_seconds=None,
        **settings):
    """One start of the worker: a run over the phases (see run_once), then capture alone again at
    once while it advances and a whole worst-case run fits in the start's time. The runs after the
    first continue the same cycle: the head keeps the step count it had when the start began, so
    the next start compares against that, and ending for time or runs after progress is a normal
    end. The result is the start's: every phase's latest receipt and every hold of all its runs."""
    began = time.monotonic()
    if worst_run_seconds is None:
        worst_run_seconds = settings.get('navigation_steps', 4) * TURN_SECONDS
    before = _position(state_dir)
    result = run_once(memory, inbox, state_dir, proposer, context, **settings)
    count = 1
    while count < MAX_RUNS_PER_START:
        capture = result['status']['phases'].get('capture', {})
        after = _position(state_dir)
        if (capture.get('reason_code') != 'navigation_budget_exhausted' or before is None or after is None
                or after == before or (after[0] == before[0] and after[1] < before[1])
                or time.monotonic() - began + worst_run_seconds > start_seconds):
            break
        before = after
        result = run_once(memory, inbox, state_dir, proposer, context, _run=count + 1,
                          _carry=result['status'], **settings)
        count += 1
    return result


def run_once(memory, inbox, state_dir, proposer, context, *, organize=None, max_steps=6,
        source_budget_bytes=64000, source_max_bytes=None, source_page_bytes=None,
        navigation_steps=4, retrieval='hybrid',
        capture_limit=32, index_limit=32, notice_sender=None, snapshot_policy=None, set_aside_command=None,
        _run=1, _carry=None):
    """Invoke finite phases under one launcher lock, preserving each phase journal.

    `organize()` must return idle/complete/pending/deferred and own resumable,
    source-verified consolidation receipts. No configured adapter is an explicit
    unfinished phase, not a claim that accounts are current. A pending phase is
    not retried in this invocation. Other already-committed work may progress.
    """
    if type(max_steps) is not int or max_steps < 1:
        raise ValueError('positive worker step budget required')
    for value in (capture_limit,index_limit):
        if type(value) is not int or value < 1:
            raise ValueError('positive phase work budget required')
    state_dir=Path(state_dir).absolute()
    if any(p.is_symlink() for p in [state_dir,*state_dir.parents]):
        raise ValueError('worker directory cannot contain symlinks')
    binding=json.loads(inbox.binding)
    if any(context.get(k)!=binding.get(k) for k in ('subject','source_instance')):
        raise ValueError('worker context differs from capture binding')
    state_dir.mkdir(parents=True,exist_ok=True,mode=0o700)
    owner=digest(dict(database=str(Path(memory.DB_PATH).resolve()),
                      inbox=str(inbox.path.resolve()),state_dir=str(state_dir),context=context))
    # The lock is adjacent to the inbox: a second caller cannot bypass it by
    # selecting another status directory. Existing producer locks still protect
    # individual APIs invoked independently of this foreground coordinator.
    with open(str(inbox.path)+'.worker.lock','a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        with inbox.connect() as con:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='producer_owner'").fetchone():
                producer=con.execute('SELECT value FROM producer_owner').fetchone()
                if producer:
                    selected=json.loads(producer[0])
                    if (selected['database']!=str(Path(memory.DB_PATH).resolve())
                            or selected['state_dir']!=str(state_dir)
                            or selected['context']!=context):
                        raise ValueError('worker conflicts with established producer destination')
            exists=con.execute("SELECT 1 FROM sqlite_master WHERE name='worker_owner'").fetchone()
        if not exists:
            verified_snapshot(inbox.path,state_dir/'capture-before-worker.sqlite')
        with inbox.connect() as con:
            con.execute('BEGIN IMMEDIATE')
            con.execute('CREATE TABLE IF NOT EXISTS worker_owner(value TEXT NOT NULL)')
            prior=con.execute('SELECT value FROM worker_owner').fetchone()
            if prior and prior[0]!=owner:
                raise ValueError('worker destination changed; explicit reconciliation required')
            if not prior:
                con.execute('INSERT INTO worker_owner VALUES(?)',(owner,))
        started=time.time_ns()
        status=dict(schema=SCHEMA,owner=owner,state='running',observed=True,run=_run,
                    started_ns=started,updated_ns=started,phase=None,steps=0,phases={},
                    observation='Last foreground receipt, not proof of current process liveness.')
        if _carry is not None:
            # A run that continues the start: the start's receipts so far are kept (every phase's
            # latest receipt, every hold, once each), and its start time stays the start's.
            status.update(started_ns=_carry['started_ns'],phases=dict(_carry.get('phases',{})))
            if _carry.get('held_from_dmk'):
                status['held_from_dmk']=json.loads(json.dumps(_carry['held_from_dmk']))
        path=state_dir/'worker-status.json'
        checkpoint(path,status)
        # Before any work, and again before every capture step: the head batch and how many cycles
        # have started with it. Each new head is recorded where the head changes, before it is
        # worked on, so a cycle cut short (even by SystemExit) during any batch leaves it behind.
        head_path=state_dir/HEAD
        held=set() if _carry is None else set(PHASES)-{'capture'}  # only capture continues a start
        unreadable_now=None
        try:
            prior=read_state(head_path)
            # A run that continues this start keeps the cycle: same count, same step baseline.
            head=_enter_head(state_dir,inbox,owner,prior,new_cycle=_run==1)
            Alerts(inbox).resolve('capture-head:'+owner+':unreadable')
        except StateUnreadable as error:
            # The head or the cursor cannot be read: capture stops in place, alerting at once, and no
            # head record is written over the one that cannot be read.
            head=None
            held.add('capture')
            status['phases']['capture']=dict(state='pending',reason_code='state_unreadable')
            status['stopped']=_stop(memory,inbox,state_dir,None,'state_unreadable',None,notice_sender,owner,
                                    set_aside_command,unreadable=error.name)
        # Stopped means no progress: the same head, and no consultation step saved since the start of
        # the previous cycle (a cut, an error or a cycle without new steps all count). A head
        # recorded before this count existed has no baseline: this cycle sets it.
        if _run>1:
            pass  # only the first run of a start compares against the previous start
        elif (head and head['cycles']>=2 and type(prior.get('steps')) is int
                and head['steps']<=prior['steps']):
            spent=prior['reason'] in SPENT
            status['stopped']=_stop(memory,inbox,state_dir,head,prior['reason'] if spent else 'no_new_steps',
                                    prior.get('error_type'),notice_sender,owner,set_aside_command,
                                    ended=None if spent else prior['reason'])
        elif head and head['cycles']>=2 and prior.get('stopped'):
            if prior['stopped'].get('reason') in SPENT:
                head['stopped']=prior['stopped']  # spent in the cycle that saved its last steps: stays
            else:
                Alerts(inbox).resolve('capture-head:'+owner)  # it advanced since the last cycle began
        outcomes=[]
        cursor=0
        # A continuing run takes one capture step: it goes on with the batch, never begins the next.
        steps_here=1 if _carry is not None else max_steps
        while len(outcomes)<steps_here and len(held)<len(PHASES):
            phase=PHASES[cursor%len(PHASES)]
            cursor+=1
            if phase in held:
                continue
            status.update(phase=phase,updated_ns=time.time_ns())
            checkpoint(path,status)
            operation='worker:'+owner+':'+phase
            try:
                if phase=='capture':
                    head=_enter_head(state_dir,inbox,owner,head)
                    if 'stopped' not in head:
                        status.pop('stopped',None)
                    result=process_once(memory,inbox,state_dir,proposer,context,
                        limit=capture_limit,
                        navigation_steps=navigation_steps,retrieval=retrieval,
                        source_budget_bytes=source_budget_bytes,source_max_bytes=source_max_bytes,
                        source_page_bytes=source_page_bytes,
                        notice_sender=notice_sender,snapshot_policy=snapshot_policy)
                    if result.get('reason_code') in AT_ONCE:  # only a being gets it out: alert in this cycle
                        status['stopped']=_stop(memory,inbox,state_dir,head,result['reason_code'],None,
                                                notice_sender,owner,set_aside_command)
                elif phase=='organization':
                    if organize:
                        result=organize()
                    else:
                        backlog=reconciliation_plan(memory,limit=1)
                        result=dict(state='pending',reason_code='organization_adapter_unconfigured',
                                    ready_accounts=backlog['ready_count'],blocked_accounts=backlog['blocked_count'])
                else:
                    result=maintain_index_once(memory,inbox,state_dir,limit=index_limit,
                                               notice_sender=notice_sender,snapshot_policy=snapshot_policy)
                    if result['state']=='idle':
                        capture_cursor=result.get('indexed_through')
                        result=maintain_index_once(memory,inbox,state_dir,limit=index_limit,
                            notice_sender=notice_sender,kind='organization',snapshot_policy=snapshot_policy)
                        result=dict(result,organization_indexed_through=result.get('indexed_through'),
                                    indexed_through=capture_cursor)
                if not isinstance(result,dict) or result.get('state') not in {'idle','complete','pending','deferred'}:
                    raise ValueError('phase returned an unsupported progress receipt')
            except ProviderProblem as failure:
                alerts=Alerts(inbox)
                alert_id=alerts.report(operation,phase,failure)
                if notice_sender is not None:
                    alerts.deliver(notice_sender)
                result=dict(state='pending',alert_id=alert_id,reason_code=failure.problem['code'])
            except StateUnreadable as error:
                # Unknown is not absent: nothing was decided from it. Capture stops in place and alerts.
                result=dict(state='pending',reason_code='state_unreadable')
                if phase=='capture':
                    unreadable_now=error.name
                    status['stopped']=_stop(memory,inbox,state_dir,None if error.name=='index.json' else head,
                                            'state_unreadable',None,notice_sender,owner,set_aside_command,
                                            unreadable=error.name)
            except SnapshotCapacityError as error:
                result=dict(state='pending',reason_code='snapshot_capacity_exceeded',error_type='SnapshotCapacityError',capacity=error.capacity)
            except Exception as error:
                # The phase's own journal, rather than arbitrary exception text,
                # establishes whether any transaction or remote request committed.
                result=dict(state='pending',reason_code='phase_failed',error_type=type(error).__name__)
            if result['state'] in {'idle','complete'}:
                Alerts(inbox).resolve(operation)
            outcomes.append(dict(phase=phase,result=result))
            safe={k:result[k] for k in ('state','reason_code','error_type','alert_id','capacity',
                'processed_through','indexed_through','source_group_complete',
                'minimum_required_bytes','source_max_bytes','processed','proposer_invoked',
                'ready_accounts','blocked_accounts','organized_through','organization_indexed_through',
                'held_from_dmk') if k in result}
            problem=result.get('provider_problem',{})
            code=problem.get('code') or result.get('reason_code')
            if code in ACTIONS:
                safe.update(reason_code=code,action=ACTIONS[code])
            elif result.get('minimum_required_bytes'):
                safe['reason_code']='source_context_budget_exceeded'
            elif result.get('reason') in {'navigation invocation budget reached','index work remains','capture event is not committed'}:
                safe['reason_code']={
                    'navigation invocation budget reached':'navigation_budget_exhausted',
                    'index work remains':'index_budget_exhausted',
                    'capture event is not committed':'waiting_for_capture',
                }[result['reason']]
            elif result['state'] in {'pending','deferred'} and not safe.get('reason_code'):
                safe['reason_code']='inspect_retained_phase_work'
            status['phases'][phase]=safe
            if result.get('held_from_dmk'):
                # The run's report keeps what DMK's scope held, across later idle steps: a count
                # and the receipt (ledger event key) that holds each reason. One event counts once,
                # however often a replay reports it.
                event_key=result.get('event_key') or (result.get('receipt') or {}).get('event_key')
                reported=status.setdefault('held_from_dmk',dict(count=0,receipts=[]))
                if not any(r['phase']==phase and r['event_key']==event_key for r in reported['receipts']):
                    reported['receipts'].append(dict(phase=phase,event_key=event_key,held=result['held_from_dmk'],
                        reason_code=result.get('reason_code') or 'record_held_outside_dmk_scope'))
                    reported['count']+=result['held_from_dmk']
            status.update(steps=len(outcomes),updated_ns=time.time_ns())
            checkpoint(path,status)
            if result['state'] in {'idle','pending','deferred'}:
                held.add(phase)
            elif phase=='capture':
                # A new canonical receipt invalidates earlier idle observations.
                for downstream in ('organization','index'):
                    if status['phases'].get(downstream,{}).get('state')=='idle':
                        held.discard(downstream)
            elif phase=='organization' and status['phases'].get('index',{}).get('state')=='idle':
                held.discard('index')
        # After the phases: the head as it stands now. Moved: the alert withdraws by itself. Still
        # stopped: the one record (capture-head.json `stopped`) is derived again from the head's
        # current state, and the alert, this status and the night report all read it.
        capture=status['phases'].get('capture',{})
        try:
            now_head=_head_sequence(state_dir) if head else None
        except StateUnreadable as error:
            now_head=None
            head.update(waiting=True,reason='state_unreadable',error_type=None)
            _stop(memory,inbox,state_dir,head,'state_unreadable',None,None,owner,set_aside_command,unreadable=error.name)
        if head and now_head is not None:
            if now_head!=head['sequence']:
                Alerts(inbox).resolve('capture-head:'+owner)
                head=dict(sequence=now_head,cycles=0,since_ns=time.time_ns(),waiting=capture.get('state')!='idle',
                          reason='not_started')
            else:
                head.update(waiting=capture.get('state')!='idle',reason=capture.get('reason_code') or 'inspect_retained_phase_work',
                            error_type=capture.get('error_type'))
                if not head['waiting']:
                    head.pop('stopped',None)
                    Alerts(inbox).resolve('capture-head:'+owner)
                elif head.get('stopped') or unreadable_now:
                    # Derived again from the head as it stands now (its state may have changed).
                    before=head.get('stopped') or {}
                    reason=before.get('reason') if before.get('reason') not in (None,'state_unreadable') else head['reason']
                    _stop(memory,inbox,state_dir,head,reason,None if unreadable_now else before.get('error_type',head.get('error_type')),
                          None,owner,set_aside_command,unreadable=unreadable_now,ended=before.get('ended'))
        if head:
            checkpoint(head_path,head)
        if head is not None:
            status.pop('stopped',None)
            if head.get('stopped'):
                status['stopped']=head['stopped']
        status.pop('set_aside',None)
        status.pop('set_aside_unreadable',None)
        try:
            if set_aside_view(state_dir):  # what could not be learned because a being set it aside
                status['set_aside']=set_aside_view(state_dir)
        except StateUnreadable:
            status['set_aside_unreadable']=True  # unknown, never reported as none
        states=[status['phases'].get(p,{}).get('state') for p in PHASES]
        status.update(state='idle' if states==['idle']*len(PHASES) else 'pending',
                      phase=None,updated_ns=time.time_ns(),budget_exhausted=len(outcomes)==steps_here)
        checkpoint(path,status)
        return dict(status=status,outcomes=outcomes)


def main():
    import argparse
    parser=argparse.ArgumentParser(description='Read the last foreground worker observation; no processing or liveness claim.')
    parser.add_argument('command',choices=['status'])
    parser.add_argument('--state-dir',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(observe(args.state_dir)))


if __name__=='__main__':
    main()
