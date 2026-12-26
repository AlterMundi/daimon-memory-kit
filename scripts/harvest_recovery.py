#!/usr/bin/env python3
"""Recovery: what a being lived before its Topics were asked, read once from its text, inside the sleep.

  harvest_recovery.py export --config sueno.json [--apply]   make the parts; without --apply only counts
  harvest_recovery.py status --config sueno.json             how many parts are read and how many are left

`export` reads, read-only, what a person and the daimon wrote to each other: in the Gateway store, for the
conversations that lived there, and in a Topic's own core, before its first question. No tools, no messages
between Topics, no notices, no commands. Each conversation is cut in parts of at most PART_CHARS, kept as
0600 files in the harvest's own state (`<state_dir>/recovery`), next to `recovery.json`, which has no text.

The night (`harvest_sueno.py`, with a `recovery` block in sueno.json) goes on from there:
- a part of a Topic that the harvest asks is asked to that Topic: an ordinary request, in an ordinary place;
- a part of any other conversation is read by the sleep, in a lane of its own: at most PARTS_PER_SLEEP model
  turns, with DMK's own isolated native turn (`codex_memory_provider`: no tools, no session, no Topic).
  The first refusal of the account ends the lane for that night, and the next one goes on.

There is no second path after that: an answer is accepted, compared with the memory, written and told by
session_harvest. The accepted answer is the mark that its part was read, and then its file is deleted.
Documented in docs/sueno.md.
"""
import argparse
import datetime as dt
import json
import os
import shutil
import sqlite3
import sys
import time
import uuid
from collections import defaultdict
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import session_harvest as harvest  # noqa: E402
import sueno_watch  # noqa: E402
from codex_coordinator import checkpoint  # noqa: E402

SCHEMA = 'dmk.harvest-recovery/v1'
PART_CHARS = 120_000
PARTS_PER_SLEEP = 3
TRIES = 2                 # how often a part may fail by itself before it is left out, with why
MIN_MESSAGES = 3          # a conversation with fewer is left out, with why
LANE_SECONDS = 600        # no part is begun later than this: the sleep's unit has an end
TURN_SECONDS = 300
OUTPUT_TOKENS = 24_000
READER = 'codex'          # the harness of DMK's isolated native turn: the body that reads and writes
PERSON_SURFACE = 'daimonapp-web'  # a message with no Telegram update that is known to be the person's
# What the provider says when the fault is of this part; any other refusal is of the account or the provider.
OF_THE_PART = {'contextWindowExceeded', 'badRequest'}


class Refused(Exception):
    """The account or the provider did not take the turn: nothing is known against the part."""


def folder(profile):
    return harvest.state_paths(profile)[0] / 'recovery'


def load(profile):
    path = folder(profile) / 'recovery.json'
    if not path.exists():
        return None
    state = json.loads(path.read_text())
    if state.get('schema') != SCHEMA:
        raise ValueError('unsupported recovery state')
    return state


def save(profile, state):
    checkpoint(folder(profile) / 'recovery.json', state)


def settings(cfg):
    """The `recovery` block of sueno.json, or None: without it nothing here runs."""
    block = cfg.get('recovery')
    if block is None:
        return None
    if not isinstance(block, dict) or set(block) - {'since', 'person', 'leave_out', 'first_question'} or not all(
            isinstance(block.get(key), str) and block[key].strip() for key in ('since', 'person')):
        raise ValueError('recovery needs `since` and `person` (the name of who writes), and may have `leave_out`')
    out, first = block.get('leave_out', {}), block.get('first_question', {})
    if not isinstance(out, dict) or not all(isinstance(why, str) and why.strip() for why in out.values()):
        raise ValueError('recovery leave_out is {"<chat>:<thread>": why}')
    if not isinstance(first, dict):
        raise ValueError('recovery first_question is {"<chat>:<thread>": when}')
    return dict(since=harvest.parse_time(block['since']), person=block['person'].strip(), leave_out=out,
                first_question={key: harvest.parse_time(at) for key, at in first.items()})


# ---- the exporter -------------------------------------------------------

def stamp(at):
    return at.astimezone(dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


def origin_name(origin):
    """Who wrote a forwarded message, from Telegram's own origin."""
    user, chat = origin.get('sender_user') or {}, origin.get('sender_chat') or origin.get('chat') or {}
    return (' '.join(filter(None, (user.get('first_name'), user.get('last_name')))) or origin.get('sender_user_name')
            or chat.get('title') or 'somebody whose name is not kept')


MEDIA = ('voice', 'audio', 'video', 'video_note', 'photo', 'document', 'sticker')


def message_text(message, transcript=None):
    text = message.get('text') or message.get('caption') or transcript or ''
    media = next((kind for kind in MEDIA if message.get(kind)), None)
    if not text.strip():
        return f'[{media}: its text is not kept]' if media else ''
    return text.strip()


def message_event(at, message, human, person, transcript=None, text=None, origin=None):
    """One message of a person as (when, None, its author, text, the author when it is somebody else), or None. An
    answer of the daimon is (when, its harness or '', None, text, None)."""
    text = text if text is not None else message_text(message, transcript)
    if not text or text.startswith('/'):
        return None
    sender = message.get('from') or {}
    name = person if sender.get('id', human) == human else ' '.join(filter(None, (
        sender.get('first_name'), sender.get('last_name')))) or 'somebody whose name is not kept'
    other = None if name == person else name
    if origin and (origin.get('sender_user') or {}).get('id') != human:
        other = origin_name(origin)
        name = f'{name}, forwarding what {other} wrote'
    return at, None, name, text, other


def gateway_conversations(con, human, person, since):
    """{conversation: {title, events, messages, unknown}} from the Gateway store: each message of a person, and
    each answer that reached it, by the store's own link from one to the other."""
    names = {(chat, thread): (title, sid) for sid, chat, thread, title in con.execute(
        'SELECT id, chat_id, thread_id, session_title FROM sessions')}
    found = {}

    def of(chat, thread):
        key = f'{chat}:{thread or 0}'
        title = names.get((chat, thread or 0), (None, None))[0]
        return found.setdefault(key, dict(title=title or ('General' if not thread else f'thread {thread}'), events=[],
                                          messages=0, unknown=0))
    requests, results, sent = defaultdict(list), {}, defaultdict(list)
    for rid, source in con.execute('SELECT id, input_id FROM interaction_requests'):
        requests[source].append(rid)
    for request, result in con.execute(
            "SELECT request_id, result_id FROM interaction_deliveries WHERE phase IN ('delivered','uncertain')"):
        sent[request].append(result)
    turns = {tid: (harness, harvest.parse_time(done or started), text or '') for tid, harness, started, done, text
             in con.execute('SELECT id, execution_harness, started_at, completed_at, assistant_text FROM turns '
                            'WHERE COALESCE(completed_at, started_at) >= ? AND private_handoff = 0', (since.isoformat(),))}
    for result, turn, body in con.execute('SELECT id, local_turn, body FROM interaction_results'):
        if turn in turns:
            results[result] = (turn, body)
    told = set()  # an answer to several messages is one answer

    def answers(conversation, source, turn, at):
        own = [(('result', result), *results[result]) for request in requests.get(source, []) for result in sent[request]
               if result in results and results[result][1].strip()]
        if not own and turn in turns and turns[turn][2].strip():
            own = [(('turn', turn), turn, turns[turn][2])]
        for key, number, text in own:
            if key not in told:
                told.add(key)
                harness, when, _ = turns[number]
                conversation['events'].append((max(when, at), harness or '', None, text.strip(), None))
    sources = dict(con.execute('SELECT update_id, id FROM interaction_sources WHERE update_id IS NOT NULL'))
    voices = dict(con.execute("SELECT update_id, text FROM interaction_voice_inputs WHERE phase='committed'"))
    texts = set()
    for update, payload, turn, at, origin in con.execute(
            "SELECT u.update_id, u.payload_json, u.turn_id, COALESCE(o.captured_at, u.updated_at), u.forwarded_origin_json FROM incoming_updates u "
            "LEFT JOIN original_ingress_order o ON o.channel='telegram' AND o.event_id=CAST(u.update_id AS TEXT) "
            "WHERE COALESCE(o.captured_at, u.updated_at) >= ? AND u.status != 'journaled' ORDER BY u.update_id",
            (since.isoformat(),)):  # `journaled`: the new core received it
        message = json.loads(payload).get('message') or {}
        if not message or (message.get('from') or {}).get('is_bot'):
            continue  # what other bots wrote is not the person's conversation
        at = harvest.parse_time(at)
        if at < since:
            continue
        event = message_event(at, message, human, person, voices.get(update),
                              origin=json.loads(origin) if origin else None)
        if event is None:
            continue
        conversation = of(message['chat']['id'], message.get('message_thread_id'))
        conversation['events'].append(event)
        conversation['messages'] += 1
        texts.add(event[3])
        answers(conversation, sources.get(update), turn, at)
    inputs = {event: source for source, event in con.execute(
        "SELECT id, event_id FROM interaction_sources WHERE channel='conversation'")}
    for iid, turn, doc, at in con.execute(
            'SELECT id, local_turn, doc, created_at FROM conversation_inputs WHERE human_id=? AND created_at >= ?',
            (human, since.isoformat())):
        doc = json.loads(doc)
        text, entry, at = (doc.get('text') or '').strip(), doc.get('entry') or {}, harvest.parse_time(at)
        if not text or text in texts or 'chat_id' not in entry:
            continue  # the copy of a Telegram message, read above
        conversation = of(entry['chat_id'], entry.get('thread_id'))
        if (doc.get('client') or {}).get('surface') != PERSON_SURFACE:
            conversation['unknown'] += 1  # a client wrote it, and nothing says that it was the person
            continue
        event = message_event(at, {}, human, person, text=text)
        if event:
            conversation['events'].append(event)
            conversation['messages'] += 1
            answers(conversation, inputs.get(iid), turn, at)
    return found


def core_conversation(database, key, title, human, person, since, before):
    """The same, for one Topic of the new core, from its own store: from `since` until its first question."""
    low, high = since.timestamp() * 1000, before.timestamp() * 1000
    events, messages, seen = [], 0, set()

    def when(at):
        return dt.datetime.fromtimestamp(at / 1000, dt.timezone.utc)
    with closing(harvest.open_core_readonly(database)) as con:
        docs = {kind: [json.loads(body) for (body,) in con.execute(
            "SELECT body FROM docs WHERE kind=? AND json_extract(body, '$.conversation')=?", (kind, key))]
            for kind in ('original', 'turn', 'session')}
        said = {o['id']: o for o in docs['original'] if (o.get('author') or {}).get('kind') == 'human'}
        harness = {s['id']: s.get('harness') for s in docs['session']}
        for turn in docs['turn']:
            at = (turn.get('state') or {}).get('at')
            mine = [oid for oid in turn.get('originals') or [] if oid in said]
            if not mine or not isinstance(at, (int, float)) or not low <= at < high:
                continue
            for oid in mine:
                original = said[oid]
                received = (original.get('receipts') or {}).get('reception') or at
                if oid in seen or received < low:
                    continue
                seen.add(oid)
                raw = (original.get('envelope') or {}).get('raw') or {}
                message = raw.get('message') or {}
                message = dict(message, **({'from': dict(message.get('from') or {}, id=int(original['author']['id']))}
                                           if str(original['author'].get('id')).lstrip('-').isdigit() else {}))
                event = message_event(when(received), message, human, person,
                                      text=(original.get('text') or '').strip() or None, origin=raw.get('forwarded_origin'))
                if event:
                    events.append(event)
                    messages += 1
            parts = [json.loads(body) for (body,) in con.execute(
                "SELECT body FROM docs WHERE kind='delivery' AND json_extract(body, '$.turn')=?", (turn['id'],))]
            text = '\n\n'.join(p['text'].strip() for p in sorted(parts, key=lambda p: p.get('part') or 0) if p.get('kind') == 'answer'
                               and (p.get('destination') or {}).get('surface') != 'internal'
                               and (p.get('state') or {}).get('state') in ('published', 'uncertain') and p.get('text'))
            if text:
                events.append((when(at), harness.get(turn.get('session')) or '', None, text, None))
    return dict(title=title, events=events, messages=messages, unknown=0)


def cut(events, label, limit=PART_CHARS):
    """The events in order, as parts of at most `limit` characters. A longer message goes on in the next part."""
    parts = []

    def add(block, at, body, other, message):
        if not parts or parts[-1]['chars'] + len(block) > limit:
            parts.append(dict(text=[], chars=0, since=at, lived=[], others=[], messages=0, answers=0))
        part = parts[-1]
        part['text'].append(block)
        part.update(chars=part['chars'] + len(block), through=at)
        for name, value in (('lived', body), ('others', other)):
            if value and value not in part[name]:
                part[name].append(value)
        part['messages' if message else 'answers'] += 1
    for at, harness, name, text, other in sorted(events, key=lambda e: e[0]):
        message = harness is None
        body = None if message else label(harness)
        name = name if message else f"the daimon ({body or 'body not known'})"
        text = harvest.scrub(harvest.CONTROL.sub('', text))[0]
        head = f'## {stamp(at)} · {name}\n\n'
        room = limit - len(head) - 2
        for start in range(0, len(text), room):
            add(head + text[start:start + room] + '\n\n', at, body, other, message)
    return parts


def export(cfg, profile, *, apply=False):
    """Make the parts of every conversation. It is done once: a conversation that has parts, or that was left out,
    stays as it is."""
    chosen = settings(cfg)
    if chosen is None:
        raise ValueError('sueno.json has no recovery block')
    human, person, since = cfg['watch']['human_id'], chosen['person'], chosen['since']
    state = load(profile) or dict(schema=SCHEMA, since=since.isoformat(), exported_at=sueno_watch.now().isoformat(),
                                  parts=[], left_out=[])
    known = {p['conversation'] for p in state['parts']} | {one['conversation'] for one in state['left_out']}
    with closing(sueno_watch.open_ro(cfg['gateway_db'])) as con:
        con.execute('BEGIN')  # one view of the store
        conversations = gateway_conversations(con, human, person, since)
    # The Topics that the harvest asks answer for themselves, also for what they lived in the core before that.
    named = {spec['conversation']: (spec, harvest.entry_title(spec)) for _, spec, _ in harvest.named_entries(profile)}
    cursors, now, unknown = harvest.load_cursors(harvest.state_paths(profile)[1]), sueno_watch.now(), []
    sessions = harvest.read_sessions(profile)[0]
    for key, (spec, title) in named.items():
        start = now - dt.timedelta(days=harvest.lookback_days(profile))
        asked = harvest.asked_since(profile, cursors, key)
        if key in chosen['first_question']:  # an old question kept no start: who knows it says it
            asked = [chosen['first_question'][key]]
        if None in asked and key not in chosen['leave_out'] and key not in known:
            unknown.append(f'{title} ({key})')
            continue
        before = min(filter(None, asked), default=start)
        if any(harvest.parse_time(at) < before for s in sessions if s['conversation'] == key for _, at in s['turns']):
            entry = json.loads(harvest.entry_file(spec).read_text())
            own = core_conversation(Path(entry['dir']) / 'core.sqlite', key, title, human, person, since, before)
            old = conversations.setdefault(key, own)
            if old is not own:
                old.update(events=old['events'] + own['events'], messages=old['messages'] + own['messages'])
        if key in conversations:
            conversations[key]['title'] = title
    if unknown:
        raise ValueError(f"nobody kept where the first question of {', '.join(unknown)} began: say it in recovery "
                         'first_question, or leave it out')
    try:
        owner = harvest.pool_owner(profile)
    except harvest.Unattributable:
        owner = None
    files = {}
    for key, conversation in sorted(conversations.items(), key=lambda c: min((e[0] for e in c[1]['events']), default=now)):
        count = conversation['messages']
        if key in known or not (count or conversation['unknown']):
            continue
        why = chosen['leave_out'].get(key) or (f'it has only {count} message(s)' if count < MIN_MESSAGES else None)
        if why:
            state['left_out'].append(dict(conversation=key, title=conversation['title'], messages=count, why=why))
            continue
        parts = cut(conversation['events'], lambda harness: harvest.body_label(owner, harness))
        for n, part in enumerate(parts, 1):
            pid = str(uuid.uuid5(harvest.NAMESPACE, f"recovery:{profile['being']}:{key}:{since.isoformat()}:{n}"))
            files[pid] = ''.join(part.pop('text'))
            state['parts'].append(dict(
                part, id=pid, conversation=key, title=conversation['title'], person=person, n=n, of=len(parts),
                since=part['since'].isoformat(), through=part['through'].isoformat(),
                reader='topic' if key in named else 'sleep', file=str(folder(profile) / 'parts' / f'{pid}.txt')))
        if conversation['unknown']:
            state.setdefault('unknown_writers', {})[key] = conversation['unknown']
    if apply and files:
        (folder(profile) / 'parts').mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(folder(profile), 0o700)
        for pid, text in files.items():  # the texts first: the state never names a part that has none
            fd = os.open(folder(profile) / 'parts' / f'{pid}.txt', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(text)
        save(profile, state)
    return state, len(files)


# ---- where it is --------------------------------------------------------

def requests_of(profile):
    """{part: (its pending request or None, how many of its requests expired)}: a Topic's part."""
    found = {}
    for entry in harvest.load_cursors(harvest.state_paths(profile)[1])['sessions'].values():
        for record, pending in [(entry.get('pending_request'), True)] + [(r, False) for r in entry.get('expired_requests', [])]:
            if record and record.get('recovered'):
                was = found.get(record['recovered']['id'], (None, 0))
                found[record['recovered']['id']] = (record if pending else was[0], was[1] + (not pending))
    return found


def read_parts(profile):
    """{part: its accepted answer}: the one mark that a part was read."""
    return {answer['recovered']['id']: answer for _, answer in harvest.saved_answers(profile) if answer.get('recovered')}


def settle(profile, state):
    """Leave out the part whose questions got no answer, and delete the text of every part that is over. Returns
    (the parts that are left, the answers)."""
    answers, asked, changed = read_parts(profile), requests_of(profile), False
    for part in state['parts']:
        pending, expired = asked.get(part['id'], (None, 0))
        if part['id'] not in answers and not part.get('why') and not pending and expired >= TRIES:
            part['why'], changed = f'its Topic was asked {expired} times and gave no usable answer', True
        if part['id'] in answers or part.get('why'):
            Path(part['file']).unlink(missing_ok=True)
            shutil.rmtree(folder(profile) / 'turns' / part['id'], ignore_errors=True)
    if changed:
        save(profile, state)
    return [p for p in state['parts'] if p['id'] not in answers and not p.get('why')], answers


# ---- the Topics that answer for themselves ------------------------------

def askable(profile, state, carried):
    """The next part of each Topic that can be asked now: one question at a time, its oldest part first."""
    left, _ = settle(profile, state)
    cursors = harvest.load_cursors(harvest.state_paths(profile)[1])['sessions']
    busy = set(harvest.outstanding(cursors, [])[0]) | set(carried)
    named = {spec['conversation']: name for _, spec, name in harvest.named_entries(profile)}
    able, found = harvest.eligibility(profile), {}
    for part in left:
        key = part['conversation']
        if part['reader'] == 'topic' and key in named and key not in busy and not able[named[key]]:
            found.setdefault(key, (named[key], part))
    return list(found.values())


def ask(profile, chosen, wake, now):
    """Plan the question about one part: an ordinary pending request, under a session key of its own, so that
    the Topic's own cursor stays where it is."""
    name, part = chosen
    path = harvest.state_paths(profile)[1]
    state = harvest.load_cursors(path)
    key = f"core:{name}:{part['conversation']}~recovered-{part['n']}"
    entry = state['sessions'].setdefault(key, {})
    rid = harvest.fresh_request_id(profile['being'], key, 1, entry, harvest.state_paths(profile)[2])
    entry['pending_request'] = dict(
        request_id=rid, destination=part['conversation'], harness=None, since_turn=0, since=part['since'],
        through_turn=1, through_at=part['through'], planned_at=now.isoformat(), first=True, wake=wake, wakes=[wake],
        recovered={k: part.get(k) for k in ('id', 'title', 'person', 'n', 'of', 'since', 'through', 'lived', 'others', 'file')})
    checkpoint(path, state)
    return rid


# ---- the parts that the sleep reads -------------------------------------

def native_turn(cfg, text, place):
    """One model turn over `text`, with DMK's own isolated native turn (the capture worker's reader: its
    profile names the program, the catalog and the credential). Returns the answer's text."""
    import bounded_native_turn
    import codex_memory_provider
    from capturectl import digest
    try:
        review = json.loads(Path(sueno_watch.absolute_path(
            cfg.get('alerts_worker_profile'), 'config alerts_worker_profile')).read_text())['review']
        binary, catalog, credential = (sueno_watch.absolute_path(review[key], f'worker profile review.{key}')
                                       for key in ('binary', 'catalog', 'credential_file'))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused(f'the worker profile names no native reader ({type(error).__name__})') from None
    request = dict(format='hmk-selected-bounded-memory-operation/v1', source_scope='human-authorized-selected-context',
                   phase='capture', model='gpt-6.2-sol', reasoning_effort='low', output_token_limit=OUTPUT_TOKENS,
                   fresh_context=True, tools_allowed=False, native_memory_allowed=False,
                   response_schema=dict(type='object', required=['answer'], properties=dict(answer=dict(type='string'))),
                   messages=[dict(role='system', content='You read one text for the memory of the being that lived it, and '
                                                         'answer its question. "answer" is your whole answer, with its block.'),
                             dict(role='user', content=text)])
    place.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = place / f'{digest(request)}.json'
    checkpoint(path, request)
    try:
        receipt = codex_memory_provider.dispatch(path, place, catalog, credential_file=credential, binary=binary,
                                                 timeout=TURN_SECONDS)
    except bounded_native_turn.BoundedTurnFailure as error:
        said = error.evidence.get('native_error')
        if said in OF_THE_PART or error.evidence['code'] in ('request_frame_limit', 'invalid_final_message'):
            raise ValueError(f"the turn failed ({said or error.evidence['code']})") from None
        raise Refused(said or error.evidence['code']) from None
    except TimeoutError:
        raise ValueError('the turn did not end in time') from None
    except (OSError, EOFError) as error:
        raise Refused(f'the reader did not run ({type(error).__name__})') from None
    return json.loads(json.loads(Path(receipt).read_text())['content'])['answer']


def read_lane(cfg, profile, wake, guard, log, *, turn=None, clock=time.monotonic):
    """The parts that the sleep reads, at most PARTS_PER_SLEEP. Returns why it is held, or None. `guard` is asked before
    each part; the first refusal of the account ends the lane, and nothing is counted against its part."""
    turn = turn or native_turn
    state = load(profile)
    named = {spec['conversation'] for _, spec, _ in harvest.named_entries(profile)}
    # A Topic that the harvest does not ask any more gives its parts to the sleep.
    left = [p for p in settle(profile, state)[0] if p['reader'] == 'sleep' or p['conversation'] not in named]
    if not left:
        return None
    if harvest.quota_state(profile)['state'] == 'insufficient':
        log.append('recovery: nothing read, the account pool is below its minimum')
        return None
    shutil.rmtree(folder(profile) / 'turns', ignore_errors=True)  # what a sleep that was cut left: it has text
    begun, read = clock(), 0
    spent = sum(wake in p.get('wakes', []) for p in state['parts'])  # this sleep, when it was cut and started again
    for part in left:
        if spent >= PARTS_PER_SLEEP or clock() - begun > LANE_SECONDS:
            break
        if part.get('tries', 0) >= TRIES:  # each time the sleep was cut in the middle of it
            part['why'] = f"begun {part['tries']} times, and it never ended"
            continue
        held = guard('reading of a recovered part')
        if held:
            return held
        spent += 1
        # Written before the turn: one that never comes back is a try too.
        part.setdefault('wakes', []).append(wake)
        part['tries'] = part.get('tries', 0) + 1
        save(profile, state)
        place = folder(profile) / 'turns' / part['id'] / str(part['tries'])
        try:
            question = harvest.file_question(profile['being'], part, text=Path(part['file']).read_text(encoding='utf-8'))
            answer = turn(cfg, question, place)
            # The answer is the mark: from here on this part is not read again.
            harvest.accept_read(profile, part, answer, harness=READER, now=sueno_watch.now(),
                                answered_by=dict(sleep=wake, turn=f'recovery:{wake}'))
            read += 1
        except Refused as refused:
            part['tries'] -= 1
            save(profile, state)
            log.append(f'recovery: it stopped at a refusal ({refused}); the next sleep goes on from there')
            break
        except Exception as error:  # noqa: BLE001 - this part's own fault; the others go on
            why = str(error)[:200] if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError) \
                else type(error).__name__
            if part['tries'] >= TRIES:
                part['why'] = f'read {part["tries"]} times with no usable answer ({why})'
                save(profile, state)
            log.append(f"recovery: {part['title']}, part {part['n']} of {part['of']}: no usable answer ({why})")
        finally:
            shutil.rmtree(place, ignore_errors=True)  # it has the text
    save(profile, state)
    log.append(f'recovery: the sleep read {read} part(s)')
    settle(profile, state)
    return None


# ---- what is told -------------------------------------------------------

def told(profile):
    """(the lines of this night, whether they say that it ended). From the saved records."""
    state = load(profile)
    if state is None or state.get('ended'):
        return [], False
    left, answers = settle(profile, state)
    fresh = [done for a in answers.values() for done in a.get('applied', {}).values() if not done.get('told_at')]
    written = sum(done['action'] == 'add-text' for done in fresh)
    waiting = sum(len(a['items']) - len(set(a.get('consolidated', []))) for a in answers.values())
    lines = [f"recovery: {len(answers)} of {len(state['parts'])} part(s) read, {len(left)} left; written now: {written} "
             f"memory(ies), {len(fresh) - written} other item(s)"
             + (f'; {waiting} item(s) not decided yet' if waiting else '')]
    if left or waiting:
        return lines, False
    lost = [p for p in state['parts'] if p.get('why')]
    lines.append(f"recovery ended: {len(answers)} part(s) of {len({a['destination'] for a in answers.values()})} "
                 'conversation(s) read. ' + ('Left out:' if lost or state['left_out'] or state.get('unknown_writers')
                                             else 'Nothing was left out.'))
    lines += [f"left out: {p['title']}, part {p['n']} of {p['of']}: {p['why']}" for p in lost]
    lines += [f"left out: {one['title']}, {one['messages']} message(s): {one['why']}" for one in state['left_out']]
    if state.get('unknown_writers'):
        lines.append(f"left out: {sum(state['unknown_writers'].values())} text(s) that came through a client, with nothing "
                     'that says that the person wrote them')
    return lines, True


def end(profile, now):
    """The report that says it ended is written: it is not said again."""
    state = load(profile)
    state['ended'] = now.isoformat()
    save(profile, state)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('export', 'status'))
    p.add_argument('--config', required=True)
    p.add_argument('--apply', action='store_true', help='export: write the parts')
    a = p.parse_args(argv)
    os.umask(0o077)
    import harvest_sueno
    try:
        cfg, profile, _ = harvest_sueno.load(a.config)
        if a.action == 'export':
            state, made = export(cfg, profile, apply=a.apply)
        else:
            state, made = load(profile), 0
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f'harvest_recovery: {error}', file=sys.stderr)
        return 2
    if state is None:
        print(json.dumps(dict(state='nothing exported')))
        return 0
    answers = read_parts(profile)
    rows = defaultdict(lambda: dict(parts=0, read=0, messages=0, answers=0, chars=0))
    for part in state['parts']:
        row = rows[part['conversation']]
        row.update(title=part['title'], reader=part['reader'], parts=row['parts'] + 1, read=row['read'] + (part['id'] in answers),
                   **{k: row[k] + part[k] for k in ('messages', 'answers', 'chars')})
    print(json.dumps(dict(made=made, written=bool(a.apply and made), conversations=rows, left_out=state['left_out'],
                          unknown_writers=state.get('unknown_writers', {}), ended=state.get('ended')),
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
