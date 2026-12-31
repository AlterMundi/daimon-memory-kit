#!/usr/bin/env python3
"""Sueño: the sleep pipeline. After a silence wake it collects what earlier sleeps asked, writes it
(`consolidate_in_sleep`; without it the owner does, by hand, with session_harvest), and asks up to three
new-core conversations for their harvest, one question each.

  harvest_sueno.py night  --config sueno.json   collect, write, then carry this wake's requests to their cores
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
  every effect: a collection, an expiry, each item written, the plan, the resume and each admission. A refused check
  performs nothing; the request stays pending with its wake, and the next authorized run continues it;
- every sleep first runs `collect` on the requests asked before it, with the owner's own reader: an
  answer that reader does not accept is not collected and moves no cursor;
- no valid answer that arrived is passed over: `collect` also reads the expired requests, so the plan
  that follows never asks a range that was answered late. A conversation whose expired question its
  core (or the journal before it) still holds is not asked again until that question is over: two in
  the queue would share one turn, and an answer to both is held. That is told, whoever expired it;
- no request takes the others' place for ever. One without a usable answer is told from the first
  later sleep that finds it so, and expires by itself: at once when its answer is invalid (it
  can never be accepted), otherwise in the `expire_after_sleeps`-th such sleep (default 2). Only
  sleeps after its question was given to the core count; before that, the refused admissions do. The
  sleep that expires a request asks another conversation, never the same one again;
- what waits, what expired and what was collected and not applied is told through the capture
  worker's alerts (`session_harvest.open_notices`, derived from the records at the end of each run);
- the writing is session_harvest's own `consolidate`, the same the owner runs by hand with `--apply`
  (there it needs `--sueno-config`, for the same checks): its effects are create-only, keyed
  `<request>#<item>`, so a sleep cut in the middle and run again writes each item once;
- one refused admission holds its own conversation and never the others. STOP is written only when the
  engine-flag command failed for every conversation it was called for.

With a `skills` block in sueno.json, the first sleep of the day compares the being's skills with their repository before it
collects, and puts a question of its own if there is something to decide (sleep_skills.py).
With a `recovery` block in sueno.json, a Topic is also asked about what it lived before (harvest_recovery.py).

The question is a routine `harvest` module original with an internal return address, written by
the owner into the engine-flag journal; the answer is read later from the core's record.
Documented in docs/sueno.md.
"""
import argparse
import json
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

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
    top = session_harvest.MAX_QUESTIONS_PER_SLEEP
    if profile['mode'] != 'live':
        raise ValueError('the harvest profile must be live')
    profile['asleep'] = cfg.get('asleep', {})  # as it is: whom it cannot be read of is not asked
    for name, value in (('the profile budget max_sessions_per_night', profile['budget'].get('max_sessions_per_night')),
                        ('max_requests_per_sleep', cfg.setdefault('max_requests_per_sleep', 1))):
        if type(value) is not int or not 1 <= value <= top:
            raise ValueError(f'{name} must be a whole number of questions, 1 to {top}')
    if type(cfg.setdefault('consolidate_in_sleep', False)) is not bool:
        raise ValueError('consolidate_in_sleep must be true or false')
    bound = cfg.setdefault('expire_after_sleeps', 2)
    if type(bound) is not int or bound < 1:
        raise ValueError('expire_after_sleeps must be a whole number of sleeps, 1 or more')
    if cfg.get('alerts_worker_profile') is not None:
        sueno_watch.absolute_path(cfg['alerts_worker_profile'], 'config alerts_worker_profile')
    recovery(cfg)
    return cfg, profile, session_harvest


def recovery(cfg):
    """harvest_recovery when sueno.json has its block (checked), otherwise None: then nothing of it runs."""
    if cfg.get('recovery') is None:
        return None
    import harvest_recovery
    harvest_recovery.settings(cfg)
    harvest_recovery.permission.in_force(cfg)
    return harvest_recovery


def report(state, **fields):
    print(json.dumps(dict(state=state, **fields), ensure_ascii=False, default=str))
    return state


def at_once(do):
    return do()


def flag(cfg, *args, send=at_once):
    """The owner's engine-flag command (its store is the owner's 0600 file); one JSON answer. `send(do)` does the call."""
    command = [cfg['flag_cli'], cfg['flag_store'], *args]
    how = dict(capture_output=True, text=True, timeout=float(cfg.get('flag_timeout_seconds', 30)))
    done = send(lambda: subprocess.run(command, **how))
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


def recovered(record):
    """The recovered part that a request or an answer is about, for `harvest_permission`, or None."""
    return dict(record['recovered'], conversation=record['destination']) if record and record.get('recovered') else None


def permitted(cfg, profile, effect, record, do):
    """Do one effect about a request or an answer: about a recovered part, only through the permission in force."""
    if not recovered(record):
        return do()
    import harvest_permission  # only now: it imports the planner of the selected runtime
    return harvest_permission.through(cfg, profile, effect, recovered(record), do)


def admit(cfg, harvest, profile, rid, wake):
    """Journal `harvest:<rid>` for its core. Idempotent (see the module docstring). Returns 'journaled';
    'unfit' when its own records refuse it, before any command is called; 'not owned' or 'declined' when
    the engine-flag command answered no; 'owner failed' or 'admit failed' when that command did not answer
    in its form; 'unknown' when the admission took too long; or 'held' when nothing more may be done now."""
    def refuse(state, reason):  # kept on the request: it is told, and tried again by a later sleep
        harvest.hold_pending(profile, None, rid, reason, sueno_watch.now(), refused_in=wake['id'])
        return report(state, reason=reason, request_id=rid)
    try:
        # DMK names the item: conversation, dedup harvest:<rid> and the module harvest payload, after
        # revalidating the request against current core data.
        record = harvest.pending_requests(profile)[rid][1]
        if recovered(record):  # its file is whole, or it waits: also when nobody may open it to see
            import harvest_recovery
            harvest_recovery.whole_text(cfg, recovered(record))
        ingress = harvest.ingress_item(profile, rid, now=sueno_watch.now())
    except Exception as error:  # noqa: BLE001 - whatever its own records raise is about this request only
        return refuse('unfit', f'request {rid} was not admitted ({error}); it stays pending for review')
    key = ingress['conversation']
    try:
        code, owner, err = flag(cfg, 'owner', key)
    except (OSError, subprocess.SubprocessError) as error:
        code, owner, err = -1, None, f'{type(error).__name__}: {error}'
    if code != 0 or not isinstance(owner, dict) or 'engine' not in owner:
        return refuse('owner failed', f'the engine-flag command did not say who owns {key} ({owner or err}); '
                                      'nothing was journaled')
    if owner['engine'] != 'new':
        return refuse('not owned', f'conversation {key} is not owned by the new core ({owner}); nothing was journaled')
    held = guard(cfg, 'admission')
    if held:
        return report('held', reason=held, request_id=rid)
    try:
        code, admitted, err = flag(
            cfg, 'admit', key, 'old', 'owner_socket', 'return', ingress['dedup'], json.dumps(ingress['payload'], ensure_ascii=False),
            send=lambda do: permitted(cfg, profile, 'give text to a reader', record, do))
    except ValueError as error:  # NotPermitted
        if getattr(error, 'stop', False):
            return report('held', reason=str(error), request_id=rid)
        return refuse('unfit', f'request {rid} was not admitted: {error}')
    except subprocess.TimeoutExpired as error:  # unknown outcome: the next run admits again, harmlessly
        harvest.mark_admitted(profile, rid, sueno_watch.now())
        return report('unknown', reason=f'the admission did not answer ({error}); it is retried', request_id=rid)
    except (OSError, subprocess.SubprocessError) as error:
        code, admitted, err = -1, None, f'{type(error).__name__}: {error}'
    if code != 0 or not isinstance(admitted, dict) or 'admission' not in admitted:
        return refuse('admit failed', f'the engine-flag command failed to admit request {rid} for {key} '
                                      f'({admitted or err})')
    if admitted['admission'] != 'journaled' or admitted.get('owner') != 'new' or admitted.get('handover'):
        return refuse('declined', f'request {rid} was not journaled for {key} ({admitted}); a direct admission is a '
                                  'refusal')
    harvest.mark_admitted(profile, rid, sueno_watch.now())
    return report('journaled', request_id=rid, conversation=key, duplicate=bool(admitted.get('duplicate')))


def read(profile, harvest, rid):
    try:
        return harvest.collect_answer(profile, rid, now=sueno_watch.now())
    except Exception as error:  # noqa: BLE001 - one unreadable record never stops the others
        return dict(state='unreadable', reason=f'{type(error).__name__}: {error}')


def in_journal(cfg, harvest, conversation, rid):
    """Whether the ingress journal has a question that its core does not: 'holds' (the core takes it when
    its entry is up; what it applied is compacted later), 'over', or None when it cannot be told."""
    try:
        code, entries, _ = flag(cfg, 'journal', conversation)
        if code == 0:
            return 'holds' if harvest.harvest_dedup(rid) in {entry['dedup'] for entry in entries} else 'over'
    except (OSError, subprocess.SubprocessError, TypeError, KeyError):
        pass
    return None


def collect_late(cfg, profile, harvest, wake, log):
    """Read the expired requests again. Returns (the conversations that cannot be asked yet, None), or
    (None, why it is held). A conversation is asked again only when it is known that the core is done with
    its question; until then the request keeps why, and that is told."""
    not_yet, blocks = set(), {}
    for rid, (conversation, record) in sorted(harvest.expired_requests(profile).items()):
        if record.get('unanswered', {}).get('cause') == 'invalid':
            continue  # its turn is over, and its answer never becomes valid
        held = guard(cfg, 'collection')
        if held:
            return None, held
        name, found = f'request {rid[:8]}', read(profile, harvest, rid)
        core = found.get('core')
        if core == 'absent':
            core = in_journal(cfg, harvest, conversation, rid)
        if found['state'] == 'answered':
            log.append(f"{name}: collected late, {len(found['record']['items'])} item(s)")
        elif found['state'] == 'invalid':
            harvest.mark_unanswered(profile, rid, wake['id'], 'invalid', found['reason'], sueno_watch.now())
            log.append(f"{name}: expired, and its late answer is invalid ({found['reason']})")
        elif core == 'holds':
            blocks[rid] = 'in_core'
            log.append(f'{name}: expired, but its core still holds it; its conversation is not asked again yet')
        elif core is None:  # nobody could say, whatever the reason: never taken as done
            blocks[rid] = 'unreadable'
            log.append(f"{name}: expired, and its record could not be read ({found['reason']}); its conversation "
                       'is not asked again yet')
        if rid in blocks:
            not_yet.add(conversation)
    harvest.mark_blocks(profile, blocks)
    return not_yet, None


def collect(cfg, profile, harvest, wake, log):
    """Read what earlier sleeps asked. Returns ({request: state}, None), or (None, why it is held)."""
    states = {}
    for rid, (_, record) in sorted(harvest.pending_requests(profile).items()):
        held = guard(cfg, 'collection')
        if held:
            return None, held
        name, found = f'request {rid[:8]}', read(profile, harvest, rid)
        states[rid] = found['state']
        if found['state'] == 'answered':
            log.append(f"{name}: collected, {len(found['record']['items'])} item(s)")
            continue
        planned = record.get('planned_at')
        if found['state'] != 'invalid' and planned and \
                sueno_watch.iso_time(planned) >= sueno_watch.iso_time(wake['at']):
            continue  # asked in this very sleep: nothing is late yet
        cause = 'unanswered' if found['state'] == 'pending' else found['state']
        refused = 0
        if found.get('core') == 'absent' and record.get('wake') and not record.get('admitted_at'):
            # Its core never had the question: this sleep admits it, unless too many were refused.
            cause, refused = 'refused', len(record.get('refused_in', []))
            if refused < cfg['expire_after_sleeps']:
                log.append(f'{name}: not admitted yet')
                continue
        sleeps = harvest.mark_unanswered(profile, rid, wake['id'], cause, found['reason'], sueno_watch.now())
        if cause != 'invalid' and max(sleeps, refused) < cfg['expire_after_sleeps']:
            log.append(f"{name}: {cause} ({found['reason']}); it still waits")
            continue
        held = guard(cfg, 'expiry')
        if held:
            return None, held
        harvest.expire(profile, rid, now=sueno_watch.now(), by=wake['id'])
        log.append(f"{name}: {cause} ({found['reason']}); expired by this sleep")
    return states, None


def write(cfg, profile, harvest, run):
    """Write what was collected, by the owner's own `consolidate`: `guard` before every effect. Returns
    why it was halted, or None. Whatever goes wrong with an item is that item's, and is told."""
    try:
        effects = harvest.consolidate(profile, apply=True, now=sueno_watch.now(), in_sleep=True,
                                      before_effect=lambda effect: guard(cfg, 'writing'),
                                      permit=lambda answer, do: permitted(cfg, profile, 'write a memory', answer, do))
    except Exception as error:  # noqa: BLE001 - said, and what does not depend on it goes on
        run.otherwise = f'the writing could not run ({type(error).__name__}: {error})'
        run.log.append(run.otherwise)
        return None
    halted = None
    for effect in effects:
        if effect.get('performed') or effect.get('item') is None:
            continue
        run.reasons[f"{effect['request_id']}#{effect['item'] + 1}"] = effect['reason']
        halted = halted or (effect['reason'] if effect.get('halted') else None)
    run.log.append(f"written: {sum(bool(effect.get('performed')) for effect in effects)} item(s)")
    return halted


def account(cfg, profile, harvest, run, now):
    """What the report says of the night, from the saved records: what was learned, what was not applied
    and why, and the Topics that were not asked. Returns the conversations whose edge it speaks of, and
    those whose history it says for the first time. A part that fails is said, and the rest goes on."""
    try:
        for heading, lines in harvest.learned(profile):
            run.log.append('\n'.join([heading] + [f'  - {line}' for line in lines]))
        before = '\n'.join(run.log)
        run.log += [line for item, line in harvest.not_applied(profile, run.reasons, run.otherwise)
                    if f'possible duplicate {item} of' not in before]
    except Exception as error:  # noqa: BLE001 - what was learned stays untold, for the next report
        run.log.append(f'what was learned could not be said ({type(error).__name__}: {error})')
    try:
        run.log += recovery(cfg).left_unread(cfg, profile) if recovery(cfg) else []
    except Exception as error:  # noqa: BLE001 - said, and it is told by the next sleep
        run.log.append(f'the recovery could not be said ({type(error).__name__}: {error})')
    try:
        topics = harvest.mark_edges(profile, now)
    except Exception as error:  # noqa: BLE001 - said; nothing is taken as told, so nothing leaves
        run.log.append(f'what waits to be asked could not be read ({type(error).__name__}: {error})')
        return [], []
    said, never = [], []
    for conversation, topic in topics.items():
        try:
            if topic.get('fault'):
                raise ValueError(topic['fault'])
            before = topic.get('history')
            lines = [f"left out: {topic['title']}, {before[0]} turn(s) before {before[1]:%Y-%m-%d %H:%M} UTC, "
                     'lived before the first sleep that saw it and not asked'] if before and before[0] else []
            if topic['near'] or topic['delta'] and not topic['pending'] and not topic['reason']:
                lines.append(waiting_line(topic, conversation in run.excluded, run.not_asked))
        except Exception as error:  # noqa: BLE001 - this Topic's own fault, and none of its turns may leave
            run.log.append(f"{topic.get('title') or conversation}: what it has not been asked could not be said "
                           f'({type(error).__name__}: {error})')
            continue
        run.log += lines
        said.append(conversation)
        never += [conversation] if 'history' in topic else []
    return said, never


def askable_parts(cfg, profile, carried, wake, log):
    """The parts of the recovery that a Topic can be asked now (`askable`). What goes wrong with them is said, and
    the night asks its other questions."""
    try:
        return recovery(cfg).askable(cfg, profile, carried, wake['id']) if recovery(cfg) else ([], [])
    except Exception as error:  # noqa: BLE001
        log.append(f'recovery: its parts could not be read ({type(error).__name__}: {error})')
        return [], []


def waiting_line(topic, excluded, not_asked):
    why = 'it has a question with no answer yet' if topic['pending'] else topic['reason'] or (
        'its earlier question expired tonight, or its core still holds it' if excluded else not_asked)
    what = f"{len(topic['unasked'])} turn(s) never asked about" if topic['unasked'] else \
        'its last question got no answer'
    return f"not asked: {topic['title']}, {what}, waiting since {topic['since']:%Y-%m-%d}: {why}" + (
        f". They begin to leave its reach on {topic['leaves']:%Y-%m-%d %H:%M} UTC" if topic['near'] else '')


def tell_and_report(cfg, profile, harvest, wake, run):
    """The end of a run that got past its first check: the open notices are made current, and the
    night report gets what this sleep did, whether or not it planned a question."""
    now = sueno_watch.now()
    topics, never = account(cfg, profile, harvest, run, now)
    notices = harvest.tell(profile, cfg.get('alerts_worker_profile'))
    log = run.log + ['notices: ' + notices]
    night = harvest.state_paths(profile)[3] / sueno_watch.now().strftime('%Y-%m-%d')
    night.mkdir(parents=True, exist_ok=True, mode=0o700)
    path, heading = night / 'report.md', f"\n## Sleep {wake['id']}\n\n"
    text = path.read_text() if path.exists() else (
        f"# Sleep harvest · {profile['being']} · {night.name}\n\n{coverage(cfg, profile, harvest)}\n")
    if harvest.SLEEPS not in text:
        text = f'{text.rstrip()}\n\n{harvest.SLEEPS}\n'
    if heading not in text:  # the same sleep run again adds to its section
        text += heading
    text += ''.join(f'- {line}\n' for line in log)
    path.write_text(text)
    harvest.duplicates_told(profile, text, now=sueno_watch.now())
    harvest.learned_told(profile, text, now=sueno_watch.now())
    harvest.history_told(profile, never, now)
    if not notices.startswith(harvest.NOT_TOLD):  # what no alert could say has not been told
        harvest.edges_told(profile, topics, now)


def coverage(cfg, profile, harvest):
    """The night report's line: every Topic the harvest names, and what has arrived from it, against
    every Topic with human turns today (the whole profile, not a wake's scoped copy)."""
    try:
        asleep = sueno_watch.moved_asleep(cfg)
    except ValueError as error:  # it stops no night, and hides nothing: they are listed with those that have no path
        return coverage(dict(cfg, asleep={}), profile, harvest) + f' ({error})'
    entries = {spec['conversation']: str(harvest.entry_file(spec)) for _, spec, _ in harvest.named_entries(profile)}
    return sueno_watch.topic_coverage(watch_cfg(cfg), {
        spec['conversation']: name for _, spec, name in harvest.named_entries(profile)
        if spec.get('conversation')}, harvest.accepted_dates(profile), asleep=asleep,
        woke=sueno_watch.who_woke(cfg, entries))


def compare_skills(cfg, log):
    """The skills against their repository, once a day and with no model (sleep_skills.py). Nothing of it stops the sleep."""
    if cfg.get('skills') is None:
        return
    try:
        import sleep_skills
        said = sleep_skills.compare_today(cfg)
        log += [said] if said else []
    except Exception as error:  # noqa: BLE001
        log.append(f'skills: they could not be compared ({type(error).__name__})')


class Held(Exception):
    """Nothing was sent: STOP or the human's return was there at the moment of sending."""


def ask_skills(cfg, profile, harvest, excluded, log):
    """Put the question that today's comparison left, if there is one, in the being's own conversation for it. The sleep does
    not wait for its answer. `excluded` are the conversations that no question may go to in this sleep. Returns the ones that a
    question about the skills may still wait in: two in one queue would share a turn, so no harvest question goes there."""
    if cfg.get('skills') is None:
        return set()
    mine = {(cfg['skills'] or {}).get('conversation')} if isinstance(cfg['skills'], dict) else set()
    try:
        import sleep_skills
        where = sleep_skills.settings(cfg)['conversation']
        today = sleep_skills.day_close.day_of(sueno_watch.now())
        waits = {}
        for day, to in sleep_skills.open_questions(cfg).items():
            state = skills_question(cfg, harvest, to, sleep_skills.dedup(day))
            if state == 'over':
                sleep_skills.note_question(cfg, day, 'over')
            elif state == 'absent':  # the core and its journal were read, and it never arrived
                sleep_skills.note_question(cfg, day, 'not_put', 'it never arrived')
            else:
                waits[day] = (to, state)
        occupied = {to for to, _ in waits.values()}
        asking = sleep_skills.to_ask(cfg)
        # One of today that was being sent, and nobody can say, is sent again to the same place: the journal has it once.
        others = {day: said for day, said in waits.items() if day != today or said[0] != where}
        if asking is None or today in waits and waits[today][1] == 'holds':
            return occupied
        day, text = asking
        if others:
            why = 'the one before it still waits for its turn' if 'holds' in {state for _, state in others.values()} else \
                'nobody could tell whether the one before it is over'
        elif where in excluded or any(r.get('destination') == where for _, r in harvest.pending_requests(profile).values()):
            why = 'its conversation has a question of the harvest'
        else:
            code, owner, _ = flag(cfg, 'owner', where)
            why = None if code == 0 and isinstance(owner, dict) and owner.get('engine') == 'new' else \
                'its conversation is not of the new core'
        if why:
            if today not in waits:
                sleep_skills.note_question(cfg, day, 'not_put', why)
            log.append(f'skills: the question was not put ({why})')
            return occupied
        before = sleep_skills.days(cfg)[day].get('question')
        sleep_skills.note_question(cfg, day, 'sending', to=where)

        def send(do):  # the last thing before the effect: what is written first can take a while
            held = guard(cfg, 'question about the skills')
            if held:
                raise Held(held)
            return do()
        payload = dict(module=harvest.HARVEST_MODULE, dedup=sleep_skills.dedup(day), text=text)
        try:
            code, said, _ = flag(cfg, 'admit', where, 'old', 'owner_socket', 'return', payload['dedup'],
                                 json.dumps(payload, ensure_ascii=False), send=send)
        except Held as held:
            if not before or before['state'] not in sleep_skills.OPEN:
                sleep_skills.note_question(cfg, day, 'not_put', str(held))
            log.append(f'skills: the question was not put ({held})')
            return occupied
        if code == 0 and isinstance(said, dict) and said.get('admission') == 'journaled' and said.get('owner') == 'new':
            sleep_skills.note_question(cfg, day, 'put')
            log.append('skills: the question was put; its answer is not waited for')
        else:  # it may be in the journal all the same: it counts as put until its core and its journal say that it is not
            log.append('skills: it is not known whether the question was put; the next sleep looks')
        return occupied | {where}
    except Exception as error:  # noqa: BLE001 - said, and the sleep goes on; what may wait there is kept apart
        log.append(f'skills: the question could not be put ({type(error).__name__})')
        try:
            return mine | set(sleep_skills.open_questions(cfg).values())
        except Exception:  # noqa: BLE001
            return mine


def skills_question(cfg, harvest, conversation, dedup):
    """'holds' while a question about the skills waits for a turn or has one, 'over', 'absent' if it never arrived, or None when
    it cannot be told. The journal is read first: what it hands over meanwhile is then seen in the core."""
    try:
        code, entries, _ = flag(cfg, 'journal', conversation)
        if code:
            return None
        journaled = dedup in {one['dedup'] for one in entries}
        for path in cfg['watch']['entries']:
            entry = json.loads(Path(path).read_text())
            if entry['conversation']['id'] != conversation:
                continue
            with closing(harvest.open_core_readonly(Path(entry['dir']) / 'core.sqlite')) as con:
                state = harvest.core_holds([json.loads(body) for (body,) in con.execute(
                    "SELECT body FROM docs WHERE kind='original' AND json_extract(body, '$.dedup') = ?", (dedup,))])
            return 'holds' if state == 'absent' and journaled else state
        return 'holds' if journaled else None  # no entry says where its core is
    except Exception:  # noqa: BLE001 - nobody could say: never taken as over
        return None


def night(cfg, profile, harvest):
    _, wake = wake_of(cfg)
    run = SimpleNamespace(  # what the report needs of this run and no record keeps
        log=[], reasons={}, excluded=set(), not_asked='the sleep ended before asking',
        otherwise='the sleep ended before writing it' if cfg['consolidate_in_sleep'] else
        'written by hand (sueno.json does not set consolidate_in_sleep)')
    outcome = sleep(cfg, profile, harvest, run)
    if wake and run.log:
        tell_and_report(cfg, profile, harvest, wake, run)
    return outcome


def sleep(cfg, profile, harvest, run):
    log = run.log
    if sueno_watch.stop_present(cfg):
        return report('stopped', note='remove STOP after review')
    _, wake = wake_of(cfg)
    if wake is None:
        return report('no-wake', note='only the silence watcher starts a sleep')
    held = guard(cfg, 'next step')
    if held:
        return report('held', reason=held)
    compare_skills(cfg, log)
    # An accepted answer is settled from its one record before any budget is counted: a request
    # whose answer was saved is never pending again, never resumed and never admitted again.
    harvest.settle_accepted(profile)
    damaged = []
    for _ in harvest.saved_answers(profile, damaged):
        pass
    log.extend(f'answer file {path.name} cannot be read; it is left as it is' for path in damaged)
    if not cfg['consolidate_in_sleep']:
        log.extend(harvest.held_duplicates(profile, now=sueno_watch.now()))
    not_yet, held = collect_late(cfg, profile, harvest, wake, log)
    if held:
        return report('held', reason=held)
    states, held = collect(cfg, profile, harvest, wake, log)
    if held:
        return report('held', reason=held)
    if cfg['consolidate_in_sleep']:
        held = write(cfg, profile, harvest, run)
        if held:
            return report('held', reason=held)
        # After the writing, which writes a held one whose duplicate is gone.
        log.extend(harvest.held_duplicates(profile, now=sueno_watch.now()))
    # The same for the two planners: a conversation whose question this sleep expired may still have it in its queue.
    not_now = not_yet | harvest.expired_in(profile, wake['id'])
    not_now |= ask_skills(cfg, profile, harvest, not_now, log)
    budget = min(cfg['max_requests_per_sleep'], profile['budget']['max_sessions_per_night'])
    run.not_asked = f'no place left in this sleep ({budget} at most)'
    pending = harvest.pending_requests(profile)
    # A held or unreadable request gains nothing from another admission, so it takes no place either.
    inherited = sorted(rid for rid, (_, record) in pending.items()
                       if record.get('wake') and states.get(rid) == 'pending'
                       and wake['id'] not in record.get('wakes', []))
    resumed = inherited[:max(0, budget - len(harvest.wake_requests(profile, wake['id'])))]
    if resumed:
        held = guard(cfg, 'resume')
        if held:
            return report('held', reason=held)
    for rid in resumed:
        harvest.claim(profile, rid, wake['id'])  # resumed: recorded on the request before it is touched
        log.append(f'request {rid[:8]}: resumed')
    mine = harvest.wake_requests(profile, wake['id'])
    if len(mine) < budget:
        held = guard(cfg, 'plan')
        if held:
            return report('held', reason=held)
        # At most one question per wake per Topic: a conversation the wake carries is not planned
        # again, one whose request it expired leaves its place to another, and one whose expired
        # question is still in its core waits.
        scoped = json.loads(json.dumps(profile))
        run.excluded = not_now
        carried = {record.get('destination') for record in mine.values()} | run.excluded
        parts, give_way = askable_parts(cfg, profile, carried, wake, log)
        # What a Topic lived before takes one place of a sleep that has several, and then the ones that nobody needs. One
        # Topic with several parts is asked by turns about a part and about what it lives now.
        first = parts[:1 if budget - len(mine) > 1 and not any(r.get('recovered') for r in mine.values()) else 0]
        if first:
            carried.add(first[0][1]['conversation'])
        for source in harvest.inventory_sources(scoped):
            source['entries'] = [e for e in source['entries'] if e.get('conversation') not in carried]
        planned = harvest.plan(scoped, now=sueno_watch.now(), wake=wake['id'], limit=budget - len(mine) - len(first),
                               coverage=coverage(cfg, profile, harvest))
        log.append(f"planned: {', '.join(r['request_id'][:8] for r in planned['requests']) or 'nothing to ask'}")
        if planned['quota']['state'] != 'insufficient':
            carried |= {r['destination'] for r in planned['requests']}
            free = budget - len(mine) - len(first) - len(planned['requests'])
            for chosen in first + [p for p in parts[len(first):] + give_way if p[1]['conversation'] not in carried][:free]:
                rid, part = recovery(cfg).ask(profile, chosen, wake['id'], sueno_watch.now()), chosen[1]
                log.append(f"recovery: asked {part['title']}, part {part['n']} of {part['of']}, {rid[:8]}")
        if planned['deferred_by_quota']:
            run.not_asked = 'the account pool is below its minimum'
        mine = harvest.wake_requests(profile, wake['id'])
    pending = harvest.pending_requests(profile)
    outcomes = {}
    for rid in sorted(mine):
        if rid in pending and states.get(rid, 'pending') == 'pending':
            outcomes[rid] = admit(cfg, harvest, profile, rid, wake)
            if outcomes[rid] == 'held':
                return 'held'  # STOP or the human's return: nothing more for anybody
            if outcomes[rid] != 'journaled':
                log.append(f'request {rid[:8]}: not admitted ({outcomes[rid]}); it is tried again')
    # A command that failed every time it was called is nobody's own fault: STOP.
    came = set(outcomes.values())
    failed = [step for step, answered in (('owner', came - {'unfit', 'owner failed'}),
                                          ('admit', came & {'journaled', 'declined', 'unknown'}))
              if f'{step} failed' in came and not answered]
    if failed:
        reason = (f"the engine-flag command failed at `{'` and `'.join(failed)}` for every conversation it was "
                  'called for')
        log.append(f'STOP: {reason}')
        for rid in (rid for rid, outcome in outcomes.items() if outcome.endswith(' failed')):
            harvest.hold_pending(profile, None, rid, reason, sueno_watch.now(), refused_in=wake['id'], stopped=True)
        return stop(cfg, reason)
    if 'unknown' in outcomes.values():
        return report('held', reason='an admission did not answer; the sleep goes on with it')
    unowned = sorted(rid for rid, (_, record) in pending.items() if not record.get('wake'))
    refused = sorted(rid for rid, outcome in outcomes.items() if outcome != 'journaled')
    end_wake(cfg, 'done', f'{len(mine) - len(refused)} request(s) carried to their core; the next sleep collects',
             requests=sorted(mine), **({'not_admitted': refused} if refused else {}))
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
        if cfg.get('day') is None:
            night(cfg, profile, harvest)
            return 0
        with sueno_watch.turn(cfg, sueno_watch.SLEEP) as mine:  # the close of the day writes its copy with nobody beside it
            if mine:
                night(cfg, profile, harvest)
            else:
                report('held', reason='the day is being closed; the next check goes on with this sleep')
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
           wake_requests=harvest.wake_requests(profile, wake['id']) if wake else {},
           notices=harvest.open_notices(profile))
    return 0


if __name__ == '__main__':
    sys.exit(main())
