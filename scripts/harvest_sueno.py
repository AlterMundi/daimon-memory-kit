#!/usr/bin/env python3
"""Sueño: the deterministic sleep pipeline that asks new-core conversations for their harvest.

The script decides everything: which conversation, which turns and which request ID
(DMK's session_harvest plan on a canary-scoped profile), and the ingest of the answer.
The question goes to the conversation's own core through the ingress as a routine
module original attributed to `harvest`, written by the owner into the engine-flag
journal (`daimon-engine-flag STORE admit KEY old owner_socket return harvest:<request>
PAYLOAD`). No Gateway session and no human original are involved; the answer reaches
no person (internal return address) and is read from the core's record. Documented in
docs/sueno.md.

No clock starts a sleep. Only the silence watcher (sueno_watch.py) starts this
pipeline, after it has written a wake record.

  harvest_sueno.py night   --config sueno.json   carry at most one request to its core
  harvest_sueno.py collect --config sueno.json [--apply]
                                                 accept a returned answer; print the consolidation
                                                 effects (perform them, then read them back, with --apply)
  harvest_sueno.py status  --config sueno.json

Every request has one record in the outbox, written before each step it takes, so an
interrupted run always finds where it stopped:

  planned    the request ID is recorded; nothing was sent
  admitting  the admission was about to be journaled (outcome unknown until reconciled)
  journaled  the core's journal holds the question
  accepting  the answer was about to be accepted into DMK
  ingested   DMK holds the answer; its effects wait for review and `collect --apply`
  empty      a valid empty harvest: resolved, terminal, no receipt
  applying   the reviewed effects were about to be performed (performing again is idempotent)
  applied    every effect was performed and read back from its destination
  refused    the admission was refused; a human reviews it (STOP)

Rules:
- STOP (a file in the outbox) and the human's return are checked immediately before
  every effect: admission, acceptance and apply. A refused check performs nothing and
  keeps the request where it is, so the next authorized sleep continues it;
- every run first reconciles the records with DMK, the journal and the core: an
  interrupted step resumes when its outcome is known, and stops for review (STOP, with
  the reason) when it is not. A question is never sent again on a missing receipt alone;
- one request at a time, at most one question per wake per Topic; the wake's budget is counted
  from the durable records (every phase, applied included), never from a list that can lag;
- each pool write is checked against STOP and the human's return immediately before it, and
  the read-back needs positive evidence (content compared) for every item;
- the sleep ends `done` only after the reviewed effects were performed and read back;
- the first refusal stops: a STOP file is written and every later run (and the watcher)
  does nothing until a human removes it;
- the answering body is named only when exactly one completed turn carried the
  question; that turn's session harness is the author (counted, never inferred);
- at most max_requests_per_sleep requests per wake (the canary: 1); a request resumed
  from an earlier wake counts toward the wake that finishes it.

sueno.json (templates/sueno.json.example):
  {"runtime": ".../runtime/current/scripts", "profile": ".../harvest-canary.json",
   "gateway_db": ..., "flag_store": ..., "flag_cli": ".../bin/daimon-engine-flag",
   "outbox": ..., "carry_hours": 6, "max_requests_per_sleep": 1, "watch": {... sueno_watch.py ...}}
"""
import argparse
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import sueno_watch  # noqa: E402

PHASES = ('planned', 'admitting', 'journaled', 'accepting', 'ingested', 'empty', 'applying', 'applied',
          'refused')
RUNNER = subprocess.run  # the writer's runner (tests bind it to a disposable pool)


def load(path):
    cfg = json.loads(Path(sueno_watch.absolute_path(path, 'cli --config')).read_text())
    # Every path input, by the one rule, before the runtime is imported or anything is read.
    sueno_watch.check_config_paths(cfg, sueno_watch.CONFIG_PATHS)
    sueno_watch.load(path)  # validates the watch block the same way the watcher does
    cfg['_config_path'] = path
    sys.path.insert(0, cfg['runtime'])
    import session_harvest  # the installed release's own planner, never a copy
    planner = Path(session_harvest.__file__).resolve()
    if planner.parent != Path(cfg['runtime']).resolve():
        # A planner imported from anywhere else (an earlier sys.path entry, a stale module) is refused.
        raise ValueError(f'session_harvest was loaded from {planner}, not from the selected runtime {cfg["runtime"]}')
    profile = session_harvest.load_profile(cfg['profile'])  # DMK refuses the profile's own paths alike
    if profile['mode'] != 'live' or int(profile['budget'].get('max_sessions_per_night', 6)) != 1:
        raise ValueError('the canary profile must be live with max_sessions_per_night 1')
    return cfg, profile, session_harvest


def now():
    return sueno_watch.now()


def report(state, **fields):
    print(json.dumps(dict(state=state, **fields), ensure_ascii=False, default=str))
    return state


def flag(cfg, *args):
    """The owner's engine-flag command (its store is the owner's 0600 file); one JSON answer.
    A timeout raises subprocess.TimeoutExpired: the caller decides what an unknown outcome means."""
    done = subprocess.run([cfg['flag_cli'], cfg['flag_store'], *args], capture_output=True, text=True,
                          timeout=float(cfg.get('flag_timeout_seconds', 30)))
    try:
        answer = json.loads(done.stdout) if done.stdout.strip() else None
    except ValueError:
        answer = None
    return done.returncode, answer, done.stderr.strip()


def write(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, indent=1, ensure_ascii=False))
    os.replace(tmp, path)


def item_path(cfg, rid):
    return Path(cfg['outbox']) / f'{rid}.json'


def items(cfg):
    """[(path, record)] for every request record in the outbox (STOP and temporaries are not records)."""
    box = Path(cfg['outbox'])
    return [(p, json.loads(p.read_text())) for p in sorted(box.glob('*.json'))] if box.exists() else []


def record(cfg, rid, **changes):
    """Write a request's record before the step it names: an interruption always leaves a phase."""
    path = item_path(cfg, rid)
    item = json.loads(path.read_text()) if path.exists() else dict(request_id=rid)
    if 'phase' in changes:
        assert changes['phase'] in PHASES, changes['phase']
        item.setdefault('history', []).append(dict(phase=changes['phase'], at=now().isoformat()))
    item.update(changes)
    write(path, item)
    return item


def stopped(cfg):
    return sueno_watch.stop_present(cfg)


def stop(cfg, reason):
    write(sueno_watch.stop_file(cfg), dict(at=now().isoformat(), reason=reason))
    end_wake(cfg, 'stopped', reason)
    report('stopped', reason=reason)
    return True


def watch_cfg(cfg):
    return sueno_watch.load(cfg['_config_path'])


def wake_of(cfg):
    path, wake = sueno_watch.active_wake(watch_cfg(cfg))
    return (path, wake) if wake and wake.get('state') == 'sleeping' else (None, None)


def end_wake(cfg, outcome, reason, **fields):
    path, wake = wake_of(cfg)
    if wake:
        wake.update(state=outcome, ended_at=now().isoformat(), end_reason=reason, **fields)
        sueno_watch.write_json(path, wake)


def update_wake(cfg, **changes):
    path, wake = wake_of(cfg)
    if wake:
        wake.update(changes)
        sueno_watch.write_json(path, wake)
    return wake


def interrupted_by(cfg, wake):
    """A human turn after the silence began (silence wake) or after the wake (fallback wake)."""
    after = sueno_watch.iso_time(wake['last_human_turn']['at'] if wake['trigger'] == 'silence' else wake['at'])
    return sueno_watch.human_since(watch_cfg(cfg), after)


def guard(cfg, effect):
    """None when `effect` may be performed now, otherwise why not. Called immediately before
    each effect (admission, acceptance, apply), never only at planning: a running pipeline can
    outlive a disabled timer, and STOP or the human can arrive at any moment. A refusal
    performs nothing; a human's return ends the sleep `interrupted` and keeps its work."""
    if stopped(cfg):
        return 'STOP is present'
    _, wake = wake_of(cfg)
    if wake is None:
        return 'no sleeping wake'
    try:
        human = interrupted_by(cfg, wake)
    except sueno_watch.Unreadable as error:
        return f'cannot tell whether a human returned: {error}'
    if human:
        end_wake(cfg, 'interrupted', f'a human turn arrived before the {effect}; its work is kept for the next sleep',
                 human_turn=human)
        return f"a human turn arrived ({human['source']} {human['id']})"
    return None


class Unverifiable(Exception):
    """The journal or the core could not be read to settle an unknown outcome."""


def admission_evidence(cfg, profile, harvest, item):
    """Where an admission of `item` is recorded: 'journal', 'core' or None (neither). The journal
    is read by the owner's CLI (compacted items are gone from it), the core read-only."""
    try:
        code, entries, err = flag(cfg, 'journal', item['conversation'])
    except subprocess.TimeoutExpired as error:
        raise Unverifiable(f'the journal did not answer ({error})') from error
    if code != 0 or not isinstance(entries, list):
        raise Unverifiable(f'the journal is unreadable ({entries or err})')
    if any(isinstance(e, dict) and e.get('dedup') == item['dedup'] for e in entries):
        return 'journal'
    try:
        _, database = harvest.core_store_of(profile, item['session_id'])
        with closing(harvest.open_core_readonly(database)) as con:
            found = con.execute("SELECT COUNT(*) FROM docs WHERE kind='original' AND json_extract(body, '$.dedup')=?",
                                (item['dedup'],)).fetchone()[0]
    except (OSError, ValueError, sqlite3.Error) as error:
        raise Unverifiable(f'the core is unreadable ({error})') from error
    return 'core' if found else None


def journaled_now(cfg, rid, admission):
    carry_by = now() + dt.timedelta(hours=float(cfg.get('carry_hours', 6)))
    return record(cfg, rid, phase='journaled', admission=admission, carry_by=carry_by.isoformat())


def settle_admission(cfg, profile, harvest, item):
    """An admission whose outcome is unknown: journaled if the journal or the core records it,
    otherwise STOP. It is never sent again on a missing receipt alone."""
    rid = item['request_id']
    try:
        where = admission_evidence(cfg, profile, harvest, item)
    except Unverifiable as error:
        return stop(cfg, f'request {rid}: the admission outcome is unknown and cannot be checked: {error}; '
                         'it is not sent again')
    if where is None:
        return stop(cfg, f'request {rid}: the admission outcome is unknown and neither the journal nor the core '
                         'records it; it is not sent again on a missing receipt alone')
    journaled_now(cfg, rid, dict(reconciled_from=where))
    return False


def accepted_from(cfg, rid, answer):
    """The transition out of `accepting`: `ingested` when the answer has items, `empty` (resolved,
    terminal, no receipt) when it is a valid empty harvest."""
    common = dict(ingested_at=now().isoformat(), items=len(answer['items']),
                  turn=(answer.get('answered_by') or {}).get('turn'), answering_harness=answer.get('harness'),
                  source_instance=answer.get('source_instance'))
    if not answer['items']:
        return record(cfg, rid, phase='empty', resolved=True, receipt=None, **common)
    return record(cfg, rid, phase='ingested', resolved=False, **common)


def saved_answer(profile, harvest, rid):
    path = harvest.state_paths(profile)[2] / f'{rid}.json'
    return json.loads(path.read_text()) if path.exists() else None


TERMINAL = ('applied', 'empty')


def reconcile(cfg, profile, harvest):
    """Bring every record to a known phase before anything else runs. True when it stopped.

    Each transition is idempotent and keyed by request ID; the evidence is DMK's state (saved
    answers and cursors), the engine-flag journal and the core. Missing or contradicting
    evidence stops for review with the reason; nothing is guessed and nothing is resent."""
    try:
        harvest.settle_accepted(profile)  # an answer saved without its cursor move: completed from the answer
    except (OSError, ValueError) as error:
        return stop(cfg, f'DMK state does not agree: {error}')
    state = harvest.load_cursors(harvest.state_paths(profile)[1])
    pending = {e['pending_request']['request_id'] for e in state['sessions'].values() if e.get('pending_request')}
    known = {item['request_id']: item for _, item in items(cfg)}
    orphans = sorted(pending - set(known))
    if orphans:
        # Planned by DMK, interrupted before its record: never sent (admission follows the record).
        _, wake = wake_of(cfg)
        found = harvest.find_request(state, orphans[0])
        planned_at = found[2].get('planned_at') if found else None
        if len(orphans) == 1 and wake is not None and not carried(cfg, wake) and planned_at \
                and sueno_watch.iso_time(planned_at) >= sueno_watch.iso_time(wake['at']):
            record(cfg, orphans[0], phase='planned', resolved=False, conversation=found[2].get('destination'),
                   adopted=True, wake=wake_ref(wake))
            known[orphans[0]] = json.loads(item_path(cfg, orphans[0]).read_text())
        else:
            return stop(cfg, f"DMK holds pending request(s) {', '.join(orphans)} with no Sueño record that this "
                             'wake can adopt; they were never sent; review, then expire them in DMK')
    for rid, item in known.items():
        phase, answer = item.get('phase'), saved_answer(profile, harvest, rid)
        if phase == 'refused':
            return stop(cfg, f'request {rid} was refused at admission ({item.get("admission")}); review it, expire '
                             'it in DMK and remove its record')
        if phase == 'admitting':
            if settle_admission(cfg, profile, harvest, item):
                return True
        elif phase in ('planned', 'journaled', 'accepting'):
            if answer is not None:
                if phase == 'planned':
                    return stop(cfg, f'request {rid} was never admitted, yet DMK holds an answer for it')
                accepted_from(cfg, rid, answer)  # accepted before the interruption (or outside Sueño)
            elif harvest.find_request(state, rid) is None:
                return stop(cfg, f'request {rid} is {phase} but DMK holds neither its answer nor the request')
            elif phase == 'accepting':
                record(cfg, rid, phase='journaled')  # not accepted: the next collect accepts it
        elif phase in ('ingested', 'applying', 'applied', 'empty'):
            if answer is None:
                return stop(cfg, f'request {rid} is {phase} but DMK has no saved answer for it')
        else:
            return stop(cfg, f'request {rid} has an unknown phase {phase!r}')
    return False


def open_items(cfg):
    return [item for _, item in items(cfg) if item.get('phase') not in TERMINAL]


def carried(cfg, wake):
    """The records this wake carries, from the durable records alone: those it planned (any phase,
    applied included) and those from earlier wakes it resumed."""
    resumed = set(wake.get('resumed', []))
    return [item for _, item in items(cfg)
            if (item.get('wake') or {}).get('id') == wake['id'] or item['request_id'] in resumed]


def finish_if_done(cfg):
    """End the sleep `done` once its budget is spent and every request it carried is terminal."""
    _, wake = wake_of(cfg)
    if wake is None or open_items(cfg):
        return None
    mine = carried(cfg, wake)
    if len(mine) < int(cfg.get('max_requests_per_sleep', 1)):
        return None
    empty = [i['request_id'] for i in mine if i['phase'] == 'empty']
    end_wake(cfg, 'done', f'{len(mine)} request(s) carried and resolved; {len(mine) - len(empty)} applied and read '
                          f'back' + (f"; {len(empty)} empty (no receipt)" if empty else ''))
    return report('done', wake=wake['id'], empty=empty)


def wake_ref(wake):
    return dict(id=wake['id'], trigger=wake['trigger'], last_human_turn=wake.get('last_human_turn'),
                silence_hours=wake.get('silence_hours'), author=wake['author'])


def night(cfg, profile, harvest):
    if stopped(cfg):
        return report('stopped', note='remove STOP after review')
    if reconcile(cfg, profile, harvest):
        return 'stopped'
    _, wake = wake_of(cfg)
    if wake is None:
        return report('no-wake', note='only the silence watcher starts a sleep')
    held = guard(cfg, 'next request')
    if held:
        return report('held', reason=held)
    waiting = open_items(cfg)
    resumed = [i['request_id'] for i in waiting if (i.get('wake') or {}).get('id') != wake['id']
               and i['request_id'] not in wake.get('resumed', [])]
    if resumed:  # carried by an earlier wake: this one finishes it, and it counts here
        wake = update_wake(cfg, resumed=wake.get('resumed', []) + resumed)
    planned = [i for i in waiting if i['phase'] == 'planned']
    if planned:
        return admit(cfg, profile, harvest, planned[0]['request_id'])
    if waiting:
        return report('waiting', open={i['request_id']: i['phase'] for i in waiting}, wake=wake['id'])
    if finish_if_done(cfg):
        return 'done'
    mine = carried(cfg, wake)
    if len(mine) >= int(cfg.get('max_requests_per_sleep', 1)):
        return report('waiting', note='the budget is spent', wake=wake['id'])
    # At most one question per wake per Topic: a conversation this wake already carried is not planned.
    asked_here = {i.get('conversation') for i in mine}
    scoped = json.loads(json.dumps(profile))
    for source in harvest.inventory_sources(scoped):
        if source.get('kind') == 'core-entries':
            source['entries'] = [e for e in source['entries'] if e.get('conversation') not in asked_here]
    try:
        planned = harvest.plan(scoped, now=now())
    except getattr(harvest, 'HarvestDisabled', ()) as refused:
        end_wake(cfg, 'done', f'harvest disabled in this DMK release: {refused}')
        return report('disabled', reason=str(refused), wake=wake['id'])
    asked = planned['requests']
    if len(asked) > 1:
        stop(cfg, f'{len(asked)} requests planned; the canary carries one')
        return 'stopped'
    if not asked:
        end_wake(cfg, 'done', 'nothing left to ask', skipped=len(planned['skipped']))
        return report('nothing', skipped=len(planned['skipped']), wake=wake['id'])
    rid = asked[0]['request_id']
    record(cfg, rid, phase='planned', resolved=False, conversation=asked[0]['destination'], wake=wake_ref(wake))
    update_wake(cfg, requests=sorted({*wake['requests'], rid}))  # informational; the records are the truth
    return admit(cfg, profile, harvest, rid)


def admit(cfg, profile, harvest, rid):
    try:
        # DMK names the item: conversation, dedup harvest:<rid> and the module harvest payload.
        ingress = harvest.ingress_item(profile, rid, now=now())
    except ValueError as error:
        # DMK revalidates against current core data; an ineligible request stays pending there, with its reason.
        stop(cfg, f'request {rid} was not admitted ({error}); it stays pending for review')
        return 'stopped'
    key, dedup, payload = ingress['conversation'], ingress['dedup'], ingress['payload']
    record(cfg, rid, conversation=key, dedup=dedup, session_id=ingress['session_id'])
    try:
        code, owner, err = flag(cfg, 'owner', key)
    except subprocess.TimeoutExpired as error:
        code, owner, err = -1, None, f'timeout: {error}'
    if code != 0 or not isinstance(owner, dict) or owner.get('engine') != 'new':
        stop(cfg, f'conversation {key} is not owned by the new core ({owner or err}); nothing was journaled')
        return 'stopped'
    held = guard(cfg, 'admission')  # immediately before the effect; the planned request is kept
    if held:
        return report('held', reason=held, request_id=rid, phase='planned')
    record(cfg, rid, phase='admitting')
    try:
        code, admitted, err = flag(cfg, 'admit', key, 'old', 'owner_socket', 'return', dedup,
                                   json.dumps(payload, ensure_ascii=False))
    except subprocess.TimeoutExpired:
        if settle_admission(cfg, profile, harvest, json.loads(item_path(cfg, rid).read_text())):
            return 'stopped'
        return report('journaled', request_id=rid, conversation=key, reconciled=True)
    journaled = isinstance(admitted, dict) and admitted.get('admission') == 'journaled' \
        and admitted.get('owner') == 'new' and not admitted.get('handover')
    if code != 0 or not journaled:
        record(cfg, rid, phase='refused', admission=admitted or err)
        stop(cfg, f'request {rid} was not journaled for {key} ({admitted or err}); a direct admission is a refusal')
        return 'stopped'
    journaled_now(cfg, rid, admitted)
    _, wake = wake_of(cfg)
    return report('journaled', request_id=rid, conversation=key, wake=wake['id'] if wake else None,
                  trigger=wake['trigger'] if wake else None)


def accept(cfg, profile, harvest, item):
    """Accept one journaled request's answer when the core has it. False when the run must stop.
    Every answer shape ends in a defined phase: `ingested`, `empty`, or STOP with its reason."""
    rid = item['request_id']
    try:
        # DMK reads the core record: counted linked turns, exclusive coverage, the turn's harness.
        found = harvest.read_core_answer(profile, rid)
    except Exception as error:  # noqa: BLE001 - whatever it is, a human reviews it
        return not stop(cfg, f'request {rid}: the core record cannot be read ({type(error).__name__}: {error})')
    if found['state'] == 'pending':
        if now() > dt.datetime.fromisoformat(item['carry_by']):
            return not stop(cfg, f'request {rid} has no finished turn after its carry window; review before '
                                 'expiring')
        return True
    if found['state'] != 'answered':
        return not stop(cfg, f"request {rid} held: {found.get('reason')}")
    held = guard(cfg, 'acceptance')
    if held:
        report('held', reason=held, request_id=rid, phase='journaled')
        return False
    record(cfg, rid, phase='accepting')
    try:
        found = harvest.collect_answer(profile, rid, now=now())
    except Exception as error:  # noqa: BLE001 - invalid, oversized or unexpected: never a silent loop
        answer = saved_answer(profile, harvest, rid)
        if answer is not None:  # it was saved before the failure: the acceptance stands
            accepted_from(cfg, rid, answer)
            return True
        record(cfg, rid, phase='journaled')
        return not stop(cfg, f'the answer to request {rid} was refused ({type(error).__name__}: {error})')
    if found['state'] != 'answered':  # changed between the two reads; nothing was accepted
        record(cfg, rid, phase='journaled')
        return True
    item = accepted_from(cfg, rid, found['record'])
    report(item['phase'], request_id=rid, items=item['items'], turn=item['turn'])
    return True


def readback(profile, harvest, rid, runner):
    """Problems reading an applied answer back from its destinations ([] only on positive
    evidence for every item). A hold, an unavailable reader or a failed read is a problem, never
    a success; content is compared, not existence."""
    answer = saved_answer(profile, harvest, rid)
    done = set(answer.get('consolidated', []))
    problems = []
    for index, item in enumerate(answer['items']):
        if index not in done:
            problems.append(f'item {index + 1} was not performed')
            continue
        effect = harvest.route(profile, answer, item, index)
        action = effect['action']
        try:
            if action == 'add-text':
                agrees = harvest.committed_as_expected(effect, runner)
            elif action in ('skill-proposal', 'context-proposal'):
                agrees = bool(effect.get('file')) and Path(effect['file']).read_text() == effect['body']
            elif action == 'append-log':
                agrees = effect['entry'] in Path(effect['log']).read_text()
            else:
                agrees, problems = False, problems + [f"item {index + 1} cannot be read back ({action}: "
                                                      f"{effect.get('reason')})"]
                continue
        except Exception as error:  # noqa: BLE001 - a read that cannot run is a failure
            problems.append(f'item {index + 1} cannot be read back ({type(error).__name__}: {error})')
            continue
        if not agrees:
            problems.append(f'item {index + 1}: the destination does not hold exactly this write')
    return problems


def summary(effects):
    return [{k: e.get(k) for k in ('request_id', 'item', 'action', 'title', 'performed', 'reason')} for e in effects]


def collect(cfg, profile, harvest, apply, runner=None):
    runner = runner or RUNNER
    if stopped(cfg):
        return report('stopped', note='nothing is accepted or applied while STOP is present')
    if reconcile(cfg, profile, harvest):
        return 'stopped'
    for item in open_items(cfg):
        if item['phase'] == 'journaled' and not accept(cfg, profile, harvest, item):
            break
    if stopped(cfg):
        return 'stopped'
    if not apply:
        finish_if_done(cfg)  # an empty answer resolves the request without an apply
        return report('effects', apply=False, effects=summary(harvest.consolidate(profile, apply=False)))
    targets = [i['request_id'] for i in open_items(cfg) if i['phase'] in ('ingested', 'applying')]
    if not targets:
        return report('apply-held', reason='nothing ingested is waiting to be applied')
    held = guard(cfg, 'apply')  # before the first effect; `before_effect` repeats it before each one
    if held:
        return report('apply-held', reason=held, requests=targets)
    for rid in targets:
        record(cfg, rid, phase='applying')
    try:
        effects = harvest.consolidate(profile, apply=True, runner=runner,
                                      before_effect=lambda effect: guard(cfg, 'write'))
    except Exception as error:  # noqa: BLE001 - performing again is idempotent, after review
        stop(cfg, f'apply failed ({type(error).__name__}: {error}); the requests stay applying')
        return 'stopped'
    report('effects', apply=True, effects=summary(effects))
    halted = [e for e in effects if e.get('halted')]
    if halted:  # the writes already made stay checkpointed; the rest waits for an authorized run
        return report('apply-held', reason=halted[0]['reason'], requests=targets)
    _, wake = wake_of(cfg)
    for rid in targets:
        problems = readback(profile, harvest, rid, runner)
        if problems:
            stop(cfg, f"request {rid}: the read-back does not agree: {'; '.join(problems)}")
            return 'stopped'
        item = record(cfg, rid, phase='applied', resolved=True, applied_at=now().isoformat())
        if wake and (item.get('wake') or {}).get('id') != wake['id'] and rid not in wake.get('resumed', []):
            wake = update_wake(cfg, resumed=wake.get('resumed', []) + [rid])
        report('applied', request_id=rid, read_back=True)
    return finish_if_done(cfg) or 'applied'


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('night', 'collect', 'status'))
    p.add_argument('--config', required=True)
    p.add_argument('--apply', action='store_true', help='collect: perform consolidation effects and read them back')
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        cfg, profile, harvest = load(a.config)
        run(cfg, profile, harvest, a)
        return 0
    except Exception as refused:  # noqa: BLE001 - only path refusals are mapped; others re-raise
        if type(refused).__name__ != 'PathRejected':
            raise
        print(f'harvest_sueno: {refused}', file=sys.stderr)
        return 2


def run(cfg, profile, harvest, a):
    if a.action == 'night':
        night(cfg, profile, harvest)
    elif a.action == 'collect':
        collect(cfg, profile, harvest, a.apply)
    else:
        report('status', stopped=stop_marker(cfg), wake=wake_of(cfg)[1], items=[item for _, item in items(cfg)])


def stop_marker(cfg):
    """STOP's content, or None. A marker made by hand (`touch`, any text) is reported as present."""
    path = sueno_watch.stop_file(cfg)
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text())
    except ValueError:
        value = None
    return value if isinstance(value, dict) else dict(present=True, reason=None)


if __name__ == '__main__':
    sys.exit(main())
