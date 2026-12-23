#!/usr/bin/env python3
"""Sueño: the sleep pipeline's first half. After a silence wake it asks at most one new-core
conversation for its harvest; the owner then collects and consolidates with session_harvest.

  harvest_sueno.py night  --config sueno.json   carry this wake's request to its core
  harvest_sueno.py status --config sueno.json

Sueño keeps no per-request state. The one record of a request is session_harvest's (its
pending request, then its answer), and every step can run again without duplicating:

- the request carries the wake that created it (`plan(..., wake=)`); a wake that resumes a request
  inherited from an earlier wake writes itself onto that record first (`claim`). The wake's budget
  is the number of requests it created or resumed (`wake_requests`). A request with no origin wake
  (planned by hand, or by anything else) is never admitted;
- the admission is idempotent: `daimon-engine-flag admit` journals a `(conversation, dedup)` once
  (UNIQUE in the journal; a repeat answers `journaled`, `duplicate`), and the core receives an
  original with a dedup key once (`Core::receive_inner`, keyed by conversation and key). Admitting
  `harvest:<request>` again after an interruption changes nothing;
- STOP (a file in the outbox directory) and the human's return are checked immediately before
  every effect: the plan, the resume and the admission. A refused check performs nothing; the
  request stays pending with its wake, and the next authorized run continues it;
- `collect` and `consolidate --apply` are the owner's (session_harvest.py, by hand); the apply
  needs `--sueno-config` and checks STOP and the human's return before every effect, and its
  effects are create-only, keyed `<request>#<item>`.

The question is a routine `harvest` module original with an internal return address, written by
the owner into the engine-flag journal; the answer is read later from the core's record.
Documented in docs/sueno.md.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import sueno_watch  # noqa: E402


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


def report(state, **fields):
    print(json.dumps(dict(state=state, **fields), ensure_ascii=False, default=str))
    return state


def flag(cfg, *args):
    """The owner's engine-flag command (its store is the owner's 0600 file); one JSON answer."""
    done = subprocess.run([cfg['flag_cli'], cfg['flag_store'], *args], capture_output=True, text=True,
                          timeout=float(cfg.get('flag_timeout_seconds', 30)))
    try:
        answer = json.loads(done.stdout) if done.stdout.strip() else None
    except ValueError:
        answer = None
    return done.returncode, answer, done.stderr.strip()


def watch_cfg(cfg):
    return sueno_watch.load(cfg['_config_path'])


def wake_of(cfg):
    path, wake = sueno_watch.active_wake(watch_cfg(cfg))
    return (path, wake) if wake and wake.get('state') == 'sleeping' else (None, None)


def end_wake(cfg, outcome, reason, **fields):
    path, wake = wake_of(cfg)
    if wake:
        wake.update(state=outcome, ended_at=sueno_watch.now().isoformat(), end_reason=reason, **fields)
        sueno_watch.write_json(path, wake)


def stop(cfg, reason):
    """The first refusal stops: STOP is written and every later run (and the watcher) does nothing."""
    path = sueno_watch.stop_file(cfg)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(at=sueno_watch.now().isoformat(), reason=reason)))
    end_wake(cfg, 'stopped', reason)
    return report('stopped', reason=reason)


def guard(cfg, effect):
    """None when `effect` may be performed now, otherwise why not. Called immediately before each
    effect: a running pipeline can outlive a disabled timer, and STOP or the human can arrive at any
    moment. A human's return ends the sleep `interrupted`; its request stays pending with its wake.
    STOP is read last, after every read that can be slow, so a STOP placed during them is seen."""
    if sueno_watch.stop_present(cfg):
        return 'STOP is present'
    _, wake = wake_of(cfg)
    if wake is None:
        return 'no sleeping wake'
    after = sueno_watch.iso_time(wake['last_human_turn']['at'] if wake['trigger'] == 'silence' else wake['at'])
    try:
        human = sueno_watch.human_since(watch_cfg(cfg), after)
    except sueno_watch.Unreadable as error:
        return f'cannot tell whether a human returned: {error}'
    if human:
        end_wake(cfg, 'interrupted', f'a human turn arrived before the {effect}; its request stays pending',
                 human_turn=human)
        return f"a human turn arrived ({human['source']} {human['id']})"
    if sueno_watch.stop_present(cfg):  # the last check: nothing is read between it and the effect
        return 'STOP is present'
    return None


def admit(cfg, harvest, profile, rid):
    """Journal `harvest:<rid>` for its core. Idempotent (see the module docstring)."""
    try:
        # DMK names the item: conversation, dedup harvest:<rid> and the module harvest payload, after
        # revalidating the request against current core data.
        ingress = harvest.ingress_item(profile, rid, now=sueno_watch.now())
    except ValueError as error:
        return stop(cfg, f'request {rid} was not admitted ({error}); it stays pending for review')
    key = ingress['conversation']
    try:
        code, owner, err = flag(cfg, 'owner', key)
    except subprocess.TimeoutExpired as error:
        code, owner, err = -1, None, f'timeout: {error}'
    if code != 0 or not isinstance(owner, dict) or owner.get('engine') != 'new':
        return stop(cfg, f'conversation {key} is not owned by the new core ({owner or err}); nothing was journaled')
    held = guard(cfg, 'admission')
    if held:
        return report('held', reason=held, request_id=rid)
    try:
        code, admitted, err = flag(cfg, 'admit', key, 'old', 'owner_socket', 'return', ingress['dedup'],
                                   json.dumps(ingress['payload'], ensure_ascii=False))
    except subprocess.TimeoutExpired as error:  # unknown outcome: the next run admits again, harmlessly
        return report('held', reason=f'the admission did not answer ({error}); it is retried', request_id=rid)
    journaled = isinstance(admitted, dict) and admitted.get('admission') == 'journaled' \
        and admitted.get('owner') == 'new' and not admitted.get('handover')
    if code != 0 or not journaled:
        return stop(cfg, f'request {rid} was not journaled for {key} ({admitted or err}); a direct admission is a '
                         'refusal')
    return report('journaled', request_id=rid, conversation=key, duplicate=bool(admitted.get('duplicate')))


def night(cfg, profile, harvest):
    if sueno_watch.stop_present(cfg):
        return report('stopped', note='remove STOP after review')
    _, wake = wake_of(cfg)
    if wake is None:
        return report('no-wake', note='only the silence watcher starts a sleep')
    held = guard(cfg, 'next step')
    if held:
        return report('held', reason=held)
    # An accepted answer is settled from its one record before any budget is counted: a request
    # whose answer was saved is never pending again, never resumed and never admitted again.
    harvest.settle_accepted(profile)
    budget = int(cfg.get('max_requests_per_sleep', 1))
    pending = harvest.pending_requests(profile)
    inherited = sorted(rid for rid, (_, record) in pending.items()
                       if record.get('wake') and wake['id'] not in record.get('wakes', []))
    resumed = inherited[:max(0, budget - len(harvest.wake_requests(profile, wake['id'])))]
    if resumed:
        held = guard(cfg, 'resume')
        if held:
            return report('held', reason=held)
    for rid in resumed:
        harvest.claim(profile, rid, wake['id'])  # resumed: recorded on the request before it is touched
    mine = harvest.wake_requests(profile, wake['id'])
    if len(mine) < budget:
        held = guard(cfg, 'plan')
        if held:
            return report('held', reason=held)
        # At most one question per wake per Topic: a conversation the wake carries is not planned again.
        scoped = json.loads(json.dumps(profile))
        carried = {record.get('destination') for record in mine.values()}
        for source in harvest.inventory_sources(scoped):
            source['entries'] = [e for e in source['entries'] if e.get('conversation') not in carried]
        # The night report says the real coverage: every Topic the harvest names, against every
        # Topic with human turns today (the whole profile, not this wake's scoped copy).
        coverage = sueno_watch.topic_coverage(watch_cfg(cfg), {
            spec['conversation']: name for _, spec, name in harvest.named_entries(profile)
            if spec.get('conversation')})
        planned = harvest.plan(scoped, now=sueno_watch.now(), wake=wake['id'], coverage=coverage)
        if len(planned['requests']) > 1:
            return stop(cfg, f"{len(planned['requests'])} requests planned; the canary carries one")
        mine = harvest.wake_requests(profile, wake['id'])
    pending = harvest.pending_requests(profile)
    for rid in sorted(mine):
        if rid in pending:
            outcome = admit(cfg, harvest, profile, rid)
            if outcome != 'journaled':
                return outcome
    unowned = sorted(rid for rid, (_, record) in pending.items() if not record.get('wake'))
    end_wake(cfg, 'done', f'{len(mine)} request(s) carried to their core; collect and consolidate are the owner\'s',
             requests=sorted(mine))
    return report('done', wake=wake['id'], requests=sorted(mine),
                  **({'not_admitted_without_a_wake': unowned} if unowned else {}))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('night', 'status'))
    p.add_argument('--config', required=True)
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        cfg, profile, harvest = load(a.config)
    except Exception as refused:  # noqa: BLE001 - only path refusals are mapped; others re-raise
        if type(refused).__name__ != 'PathRejected':
            raise
        print(f'harvest_sueno: {refused}', file=sys.stderr)
        return 2
    if a.action == 'night':
        night(cfg, profile, harvest)
        return 0
    try:
        _, wake = sueno_watch.active_wake(watch_cfg(cfg))
    except sueno_watch.PathRejected as refused:
        print(f'harvest_sueno: {refused}', file=sys.stderr)
        return 2
    marker = sueno_watch.stop_file(cfg)
    try:
        stopped = json.loads(marker.read_text()) if marker.exists() else None
    except ValueError:
        stopped = None
    report('status', stopped=(stopped if isinstance(stopped, dict) else dict(present=True, reason=None))
           if marker.exists() else None, wake=wake, pending=harvest.pending_requests(profile),
           wake_requests=harvest.wake_requests(profile, wake['id']) if wake else {})
    return 0


if __name__ == '__main__':
    sys.exit(main())
