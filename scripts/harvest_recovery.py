#!/usr/bin/env python3
"""Recovery: what a being lived before its Topics were asked, read once from its text.

  harvest_recovery.py export --config sueno.json [--apply]   make the parts; without --apply only counts
  harvest_recovery.py status --config sueno.json             how many parts are read, and which are left
  harvest_recovery.py read [PART] --config sueno.json        give one part to a reader, once, and say how it went
  harvest_recovery.py again WHAT --config sueno.json         put back what was left out: a part or a conversation
  harvest_recovery.py leave-out PART --why WHY --config ...  leave one part out

`export` reads, read-only, what a person and the daimon wrote to each other: in the Gateway store, for the
conversations that lived there, and in a Topic's own core, before its first question. No tools, no messages
between Topics, no notices, no commands. Each conversation is cut in parts of at most PART_CHARS, kept as
0600 files in the harvest's own state (`<state_dir>/recovery`), next to `recovery.json`, which has no text.
A later export adds what it did not have: what was written since, and a Topic that could not be read then.

Then:
- a part of a Topic that the harvest asks is asked to that Topic by the sleep (`harvest_sueno.py`, with a `recovery` block
  in sueno.json): an ordinary request, in an ordinary place;
- a part of any other conversation is read by hand, with `read`: one part, one isolated model turn, and it ends. The
  reader is a body of this same being, in the harness in which it lives today (`reader_of`: no tools, no session, no Topic, and
  no option to choose another). No sleep calls a model for this, and nothing here decides to go on with another part: it says what
  was saved, where the file of the turn is, what its provider said of use and how its program ended. Who runs it looks at that.
  Nothing here deletes what a turn left. A part with an earlier turn whose answer is not saved is not asked again without a
  word: `--save` saves what that turn left, with no model, and `--ask-again` asks again.

There is no second path after that: an answer is accepted, compared with the memory, written and told by
session_harvest. The accepted answer is the mark that its part was read, and only then its text is deleted. What
is left out, or excluded, keeps its file: excluding stops reading and remembering, and deletes nothing.

Two things need the permission in force (harvest_permission.py), asked once, beside each one: giving a part to a
reader, and writing a memory. Nothing else here does, and nothing opens the file of a part that is excluded.
Documented in docs/sueno.md.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import uuid
from collections import defaultdict
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import claude_memory_provider  # noqa: E402
import codex_memory_provider  # noqa: E402
import harvest_permission as permission  # noqa: E402
import local_time  # noqa: E402
import session_harvest as harvest  # noqa: E402
import sueno_watch  # noqa: E402
from harvest_permission import NotPermitted, through  # noqa: E402
from codex_coordinator import checkpoint, sync_directory  # noqa: E402

SCHEMA = 'dmk.harvest-recovery/v1'
PART_CHARS = 120_000
TRIES = 2                 # how many unusable answers of its Topic leave a part out, with why
MIN_MESSAGES = 3          # a conversation with fewer is left out, with why
TURN_SECONDS = 300
OUTPUT_TOKENS = 24_000
COPY = dt.timedelta(minutes=1)
PERSON_SURFACE = 'daimonapp-web'  # a message with no Telegram update that is known to be the person's
SYSTEM = 'You read one text for the memory of the being that lived it, and answer its question. '
THE_END = '\n(The text ends here. Its code: {})\n'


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
    if not isinstance(block, dict) or set(block) - {'since', 'person', 'chats', 'leave_out', 'first_question'} or not all(
            isinstance(block.get(key), str) and block[key].strip() for key in ('since', 'person')):
        raise ValueError('recovery needs `since`, `person` (the name of who writes) and `chats`, and may have `leave_out`')
    chats = block.get('chats')
    if not isinstance(chats, list) or not chats or not all(
            isinstance(c, str) and c.lstrip('-').isdigit() for c in chats):
        raise ValueError('recovery chats is ["<chat>"]: the chats of the old store that may be read. No other one is')
    out, first = block.get('leave_out', {}), block.get('first_question', {})
    if not isinstance(out, dict) or not all(isinstance(why, str) and why.strip() for why in out.values()):
        raise ValueError('recovery leave_out is {"<chat>:<thread>": why}')
    if not isinstance(first, dict):
        raise ValueError('recovery first_question is {"<chat>:<thread>": when}')
    return dict(since=harvest.parse_time(block['since']), person=block['person'].strip(), chats=sorted(set(chats)), leave_out=out,
                first_question={key: harvest.parse_time(at) for key, at in first.items()})


def short_name(conversation):
    """What `again` takes for a conversation: its own key begins with a dash in a group."""
    return str(uuid.uuid5(harvest.NAMESPACE, f'recovery:{conversation}'))[:8]


# ---- the exporter -------------------------------------------------------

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


def writer(sender, human, person):
    """Who wrote something, by their identity and never by a name: {name, called, id, pair}. `called` is their own name. Who
    is not known is said so, and is not the paired person; nor is somebody of the same name."""
    sid = sender.get('id')
    if sid is not None and str(sid) == str(human):
        return dict(name=person, called=person, id=str(sid), pair=True)
    called = ' '.join(filter(None, (sender.get('first_name'), sender.get('last_name')))) or sender.get('title') or (
        'an author that is not known' if sid is None else 'somebody whose name is not kept' if str(sid).lstrip('-').isdigit()
        else f'somebody known only as {sid}')
    called = ' '.join(called.split())  # one line: it goes in a heading
    same = called.casefold() == person.casefold()
    return dict(name=f'{called} (another person of that name)' if same else called, called=called,
                id=None if sid is None else str(sid), pair=False)


def message_event(at, message, human, person, transcript=None, text=None, origin=None):
    """One message of a person as (when, None, its heading, text, its author as `writer` says it), or None. An
    answer of the daimon is (when, its harness or '', None, text, None)."""
    text = text if text is not None else message_text(message, transcript)
    if not text or text.startswith('/'):
        return None
    who = writer(message.get('from') or {}, human, person)
    heading = who['name']
    if origin:
        chat = origin.get('sender_chat') or origin.get('chat') or {}
        wrote = writer(origin.get('sender_user') or dict(id=chat.get('id'), first_name=origin_name(origin)), human, person)
        if wrote['id'] is None or wrote['id'] != who['id']:
            who, heading = wrote, f"{heading}, forwarding what {wrote['name']} wrote"
    return at, None, heading, text, who


def check_owner(con, profile, since):
    """Refuse the old store unless its own turns say that it is of this being, and of no other: by the being's reference
    in the owner's binding. The name of a pool authorizes nothing."""
    mine = harvest.pool_owner(profile)['being_ref']
    if {ref for (ref,) in con.execute(
            "SELECT DISTINCT json_extract(execution_body, '$.beingRef') FROM turns WHERE COALESCE(completed_at, started_at) >= ? "
            "AND json_extract(execution_body, '$.beingRef') IS NOT NULL", (since.isoformat(),))} != {mine}:
        raise ValueError('the turns of the old store do not say that it is of this being and of no other: nothing of it is read')


def gateway_conversations(con, human, person, since, chats, skip):
    """({conversation: {title, events, messages, unknown, unread}}, how many messages are of other chats) from the Gateway
    store: each message of a person in the authorized `chats`, and each answer that reached it there, by the store's own
    link from one to the other. Everything is chosen by its ids. Of a conversation that `skip`(it) names, and of
    the other chats, no text is read, and only the ids are kept, in `unread`: {event: whether a person wrote it}. Each
    event ends with its own id."""
    places = {sid: (chat, thread or 0) for sid, chat, thread in con.execute('SELECT id, chat_id, thread_id FROM sessions')}
    names = {(chat, thread or 0): title for chat, thread, title in con.execute(
        'SELECT chat_id, thread_id, session_title FROM sessions') if str(chat) in chats}
    found = {}

    def of(place):
        key = f'{place[0]}:{place[1]}'
        return found.setdefault(key, dict(
            title=names.get(place) or ('General' if not place[1] else f'thread {place[1]}'), events=[], messages=0, unknown=0,
            unread={}, skip=str(place[0]) not in chats or skip(key)))
    requests, sent = defaultdict(list), defaultdict(list)
    for rid, source in con.execute('SELECT id, input_id FROM interaction_requests'):
        requests[source].append(rid)
    for request, result, reader, chat, thread, internal in con.execute(
            "SELECT request_id, result_id, human_id, json_extract(doc, '$.origin.chat_id'), json_extract(doc, '$.origin.thread_id'), "
            "json_extract(doc, '$.internal') FROM interaction_deliveries WHERE phase IN ('delivered','uncertain')"):
        sent[request].append((result, None if internal else (reader, (chat, thread or 0))))
    turns = {tid: (harness, harvest.parse_time(done or started), (writer, places.get(sid))) for
             tid, sid, writer, harness, started, done in con.execute(
                 'SELECT id, session_id, from_user_id, execution_harness, started_at, completed_at FROM turns '
                 'WHERE COALESCE(completed_at, started_at) >= ? AND private_handoff = 0', (since.isoformat(),))}
    of_turn = dict(con.execute('SELECT id, local_turn FROM interaction_results'))
    told = set()  # an answer to several messages is one answer

    def answers(place, sender, source, turn, at):
        """Of this message: each answer that was sent to who wrote it, or to the paired person, where it was written."""
        one = of(place)
        allowed = {(who, place) for who in (human, sender) if who is not None}
        ways = [way for request in requests.get(source, []) for way in sent[request]]
        own = [(f'result:{result}', of_turn.get(result), True) for result, to in ways if to in allowed]
        if not ways and turn in turns and turns[turn][2] in allowed:
            own = [(f'turn:{turn}', turn, False)]
        for key, number, is_result in own:
            if number not in turns or key in told:
                continue
            if one['skip']:
                one['unread'][key] = False
                continue
            which = key.partition(':')[2]
            [text] = con.execute('SELECT body FROM interaction_results WHERE id=?', (which,)).fetchone() if is_result else \
                con.execute('SELECT assistant_text FROM turns WHERE id=?', (number,)).fetchone()
            if (text or '').strip():
                told.add(key)
                harness, when, _ = turns[number]
                one['events'].append((max(when, at), harness or '', None, text.strip(), None, key))
    sources = dict(con.execute('SELECT update_id, id FROM interaction_sources WHERE update_id IS NOT NULL'))
    texts, outside = defaultdict(list), 0
    for update, chat, thread, sender, turn, at in con.execute(
            "SELECT u.update_id, json_extract(u.payload_json, '$.message.chat.id'), json_extract(u.payload_json, '$.message.message_thread_id'), "
            "json_extract(u.payload_json, '$.message.from.id'), u.turn_id, COALESCE(o.captured_at, u.updated_at) "
            "FROM incoming_updates u LEFT JOIN original_ingress_order o ON o.channel='telegram' AND o.event_id=CAST(u.update_id AS TEXT) "
            "WHERE COALESCE(o.captured_at, u.updated_at) >= ? AND u.status != 'journaled' "  # `journaled`: the new core received it
            "AND COALESCE(json_extract(u.payload_json, '$.message.from.is_bot'), 0) = 0 "  # of other bots
            "AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.id=u.turn_id AND t.private_handoff=1) "
            "AND json_extract(u.payload_json, '$.message.chat.id') IS NOT NULL ORDER BY u.update_id", (since.isoformat(),)):
        place, at, event_id = (chat, thread or 0), harvest.parse_time(at), f'update:{update}'
        if at < since:
            continue
        one = of(place)
        outside += str(chat) not in chats
        if one['skip']:
            one['unread'][event_id] = True
            answers(place, sender, sources.get(update), turn, at)
            continue
        payload, origin, heard = con.execute(
            "SELECT payload_json, forwarded_origin_json, (SELECT text FROM interaction_voice_inputs v WHERE phase='committed' "
            'AND v.update_id=u.update_id AND v.human_id=?) FROM incoming_updates u WHERE update_id=?', (sender, update)).fetchone()
        message = json.loads(payload)['message']
        event = message_event(at, message, human, person, heard, origin=json.loads(origin) if origin else None)
        if event is None:
            continue
        one['events'].append((*event, event_id))
        one['messages'] += 1
        texts[(*place, message_text(message))].append(at)
        answers(place, sender, sources.get(update), turn, at)
    inputs = {event: source for source, event in con.execute(
        "SELECT id, event_id FROM interaction_sources WHERE channel='conversation'")}
    for iid, turn, at, chat, thread, surface in con.execute(
            "SELECT id, local_turn, created_at, json_extract(doc, '$.entry.chat_id'), json_extract(doc, '$.entry.thread_id'), "
            "json_extract(doc, '$.client.surface') FROM conversation_inputs c WHERE human_id=? AND created_at >= ? "
            "AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.id=c.local_turn AND t.private_handoff=1) "
            "AND json_extract(doc, '$.entry.chat_id') IS NOT NULL", (human, since.isoformat())):
        place, at, event_id = (chat, thread or 0), harvest.parse_time(at), f'input:{iid}'
        one = of(place)
        if one['skip']:
            if surface == PERSON_SURFACE:
                one['unread'][event_id] = False  # it may be the Gateway's own copy: not counted
                answers(place, human, inputs.get(iid), turn, at)
            continue
        text = (con.execute("SELECT json_extract(doc, '$.text') FROM conversation_inputs WHERE id=?", (iid,)).fetchone()[0] or '').strip()
        if not text or any(abs(at - other) < COPY for other in texts.get((*place, text), ())):
            continue  # the Gateway's own copy of a Telegram message, read above. The same words later, or elsewhere, are others
        if surface != PERSON_SURFACE:
            one['unknown'] += 1  # a client wrote it, and nothing says that it was the person
            continue
        event = message_event(at, {'from': dict(id=human)}, human, person, text=text)
        if event:
            one['events'].append((*event, event_id))
            one['messages'] += 1
            answers(place, human, inputs.get(iid), turn, at)
    return found, outside


# Who may see it, by the rule of the core itself: everyone there, or only the paired person. Another person's, and what is
# for another conversation, is not read.
SEEN = ("(json_extract(body, '$.audience.kind')='everyone' OR json_extract(body, '$.audience.kind')='human' "
        "AND CAST(json_extract(body, '$.audience.id') AS TEXT)=?)")


def core_conversation(database, key, title, human, person, since, before, skip, moved=None):
    """The same, for one Topic of the new core, from its own store: from `since` until its first question. Each original and
    each delivery by its own audience, and an answer only where the message was written. `moved`: when it moved asleep. A turn
    that began before is taken whenever it ended, and `earlier` has its events."""
    low, high = since.timestamp() * 1000, before.timestamp() * 1000
    one, seen = dict(title=title, events=[], messages=0, unknown=0, unread={}, skip=skip, earlier=set()), set()

    def when(at):
        return dt.datetime.fromtimestamp(at / 1000, dt.timezone.utc)
    with closing(harvest.open_core_readonly(database)) as con:
        said = {oid: received for oid, received in con.execute(
            "SELECT id, json_extract(body, '$.receipts.reception') FROM docs WHERE kind='original' "
            f"AND json_extract(body, '$.conversation')=? AND json_extract(body, '$.author.kind')='human' AND {SEEN}", (key, str(human)))}
        harness = dict(con.execute("SELECT id, json_extract(body, '$.harness') FROM docs WHERE kind='session' "
                                   "AND json_extract(body, '$.conversation')=?", (key,)))
        for tid, session, at, originals, began in con.execute(
                "SELECT id, json_extract(body, '$.session'), json_extract(body, '$.state.at'), json_extract(body, '$.originals'), "
                "json_extract(body, '$.started_at') "
                "FROM docs WHERE kind='turn' AND json_extract(body, '$.conversation')=?", (key,)).fetchall():
            mine = [oid for oid in json.loads(originals or '[]') if oid in said]
            early = moved is not None and isinstance(began, (int, float)) and began < moved.timestamp() * 1000
            if not mine or not isinstance(at, (int, float)) or not (low <= at if early else low <= at < high):
                continue
            if early:
                one['earlier'] |= {tid, *(oid for oid in mine if oid not in seen)}
            for oid in mine:
                received = said[oid] or at
                if oid in seen or received < low:
                    continue
                seen.add(oid)
                if skip:
                    one['unread'][oid] = True
                    continue
                original = json.loads(con.execute("SELECT body FROM docs WHERE kind='original' AND id=?", (oid,)).fetchone()[0])
                raw = (original.get('envelope') or {}).get('raw') or {}
                message, author = raw.get('message') or {}, original['author'].get('id')
                known = message.get('from') or {}  # its name, when it is of the author that the core kept
                message = dict(message, **{'from': dict(known if str(known.get('id', author)) == str(author) else {}, id=author)})
                event = message_event(when(received), message, human, person,
                                      text=(original.get('text') or '').strip() or None, origin=raw.get('forwarded_origin'))
                if event:
                    one['events'].append((*event, oid))
                    one['messages'] += 1
            # What was written in the app is answered in the place of the same chat where it was written.
            sent = [did for did, surface, place, covers in con.execute(
                "SELECT id, json_extract(body, '$.destination.surface'), json_extract(body, '$.destination.conversation'), "
                "json_extract(body, '$.covers') FROM docs WHERE kind='delivery' AND json_extract(body, '$.turn')=? "
                "AND json_extract(body, '$.kind')='answer' AND json_extract(body, '$.state.state') IN ('published','uncertain') "
                f"AND {SEEN} ORDER BY COALESCE(json_extract(body, '$.part'), 0)", (tid, str(human)))
                if surface not in (None, 'internal') and (str(place) == key or surface == 'web' and str(place).split(':')[0] == key.split(':')[0])
                and set(json.loads(covers or '[]') or mine) & set(mine)]
            if sent and skip:
                one['unread'][tid] = False
                continue
            texts = [con.execute("SELECT json_extract(body, '$.text') FROM docs WHERE kind='delivery' AND id=?", (did,)).fetchone()[0]
                     for did in sent]
            text = '\n\n'.join(text.strip() for text in texts if text)
            if text:
                one['events'].append((when(at), harness.get(session) or '', None, text, None, tid))
    return one


def cut(events, label, limit=PART_CHARS, *, hours=None):
    """The events in order, as parts of at most `limit` characters. A longer message goes on in the next part. Each one has
    a mark in its heading, and `marks` says what it is: its event, its time, and who wrote it or the body that answered."""
    parts, limit = [], limit - len(THE_END) - 8

    def add(at, name, text, body, who, event):
        size = len(name) + len(text) + 16  # with its mark
        if not parts or parts[-1]['chars'] + size > limit:
            parts.append(dict(text=[], chars=0, since=at, lived=[], others=[], events=[], marks={}, messages=0, answers=0))
        part = parts[-1]
        mark = f"e{len(part['marks']) + 1}"
        part['marks'][mark] = dict(event=event, at=at.isoformat(), **(dict(body=body) if who is None else dict(by=who)))
        part['text'].append(f'{name} · [{mark}]\n\n{text}\n\n')
        part.update(chars=part['chars'] + len(part['text'][-1]), through=at)
        for key, value in (('lived', body), ('others', who and not who['pair'] and who['name']), ('events', event)):
            if value and value not in part[key]:
                part[key].append(value)
        part['answers' if who is None else 'messages'] += 1
    for at, harness, name, text, who, event in sorted(events, key=lambda e: e[0]):
        body = label(harness) if harness else None
        text = harvest.scrub(harvest.CONTROL.sub('', text))[0]
        head = f"## {local_time.stamp(at, hours)} · {name if who else 'the daimon (' + (body or 'body not known') + ')'}"
        room = limit - len(head) - 16
        for start in range(0, len(text), room):
            add(at, head, text[start:start + room], body, who, event)
    return parts


def gather(cfg, profile, wanted=()):
    """(the conversations with all their events, the Topics that the harvest asks, what cannot be read now, which core gave
    each one that was read, how many messages are of chats that nobody authorized). Of what is excluded or left out, only
    the ids are read."""
    chosen, now = settings(cfg), sueno_watch.now()
    if chosen is None:
        raise ValueError('sueno.json has no recovery block')
    human, person, since = cfg['watch']['human_id'], chosen['person'], chosen['since']
    chats = permission.in_force(cfg)[0].get('chats', [])

    def skip(key, old=True):
        return bool(permission.excluded(cfg, key, old) or key in chosen['leave_out'] and key not in wanted)
    with closing(sueno_watch.open_ro(cfg['gateway_db'])) as con:
        con.execute('BEGIN')  # one view of the store
        check_owner(con, profile, since)
        conversations, outside = gateway_conversations(con, human, person, since, chats, skip)

    asleep = sueno_watch.moved_asleep(cfg)

    def add(key, spec, title, before):
        entry = json.loads(harvest.entry_file(spec).read_text())
        own = core_conversation(Path(entry['dir']) / 'core.sqlite', key, title, human, person, since, before,
                                skip(key, False), asleep.get(key))
        old = conversations.setdefault(key, own)
        if old is not own:
            old.update(events=old['events'] + own['events'], messages=old['messages'] + own['messages'],
                       unread={**old['unread'], **own['unread']}, earlier=own['earlier'])
    # The Topics that the harvest asks answer for themselves, also for what they lived in the core before that.
    named = {spec['conversation']: (spec, harvest.entry_title(spec), name) for _, spec, name in harvest.named_entries(profile)}
    cursors, unknown, not_yet, read = harvest.load_cursors(harvest.state_paths(profile)[1]), [], [], {}
    (sessions, _, notes), able = harvest.read_sessions(profile), harvest.eligibility(profile)
    for key, (spec, title, name) in named.items():
        if key in conversations:
            conversations[key]['title'] = title
        if key in chosen['leave_out'] and key not in wanted:
            continue
        if able[name] == harvest.ASLEEP:  # what its core has from before it moved, if anything
            add(key, spec, title, asleep[key])
            read[key] = dict(entry=str(harvest.entry_file(spec)))
            continue
        held = able[name] or next((note.partition(': ')[2] for note in notes if note.startswith(f'{name}: unreadable')), None)
        if held:  # what it lived in the core before its first question cannot be read now
            not_yet.append(dict(conversation=key, title=title, why=held))
            continue
        start = now - dt.timedelta(days=harvest.lookback_days(profile))
        asked = harvest.asked_since(profile, cursors, key, recovered=False)
        if key in chosen['first_question']:  # an old question kept no start: who knows it says it
            asked = [chosen['first_question'][key]]
        asked = [at for at in asked if at is None or key not in asleep or at >= asleep[key]]  # any other was never its question
        if None in asked:
            unknown.append(f'{title} ({key})')
            continue
        before = max(filter(None, (min(asked, default=start), asleep.get(key))))
        if key in asleep or any(harvest.parse_time(at) < before for s in sessions if s['conversation'] == key for _, at in s['turns']):
            add(key, spec, title, before)
            read[key] = dict(entry=str(harvest.entry_file(spec)))
    if unknown:
        raise ValueError(f"nobody kept where the first question of {', '.join(unknown)} began: say it in recovery "
                         'first_question, or leave it out')
    return conversations, named, not_yet, read, outside


def event_times(cfg, profile, events, core=None):
    """{event: when it was}, of the ones that the stores still have: no text is read. `core`: the entry of the one that gave
    the events of a core; without it, each core that the profile names is looked in, and an id that is in two says nothing."""
    found, old = {}, defaultdict(list)
    for event in set(events):
        kind, _, key = event.partition(':')
        if event.startswith(permission.OLD):
            old[kind].append((event, key))
    ways = dict(
        update="SELECT COALESCE(o.captured_at, u.updated_at) FROM incoming_updates u LEFT JOIN original_ingress_order o "
               "ON o.channel='telegram' AND o.event_id=CAST(u.update_id AS TEXT) WHERE CAST(u.update_id AS TEXT)=?",
        result='SELECT COALESCE(t.completed_at, t.started_at) FROM interaction_results r JOIN turns t ON t.id=r.local_turn WHERE r.id=?',
        turn='SELECT COALESCE(completed_at, started_at) FROM turns WHERE CAST(id AS TEXT)=?',
        input='SELECT created_at FROM conversation_inputs WHERE id=?')
    if old:
        with closing(sueno_watch.open_ro(cfg['gateway_db'])) as con:
            for kind, those in old.items():
                for event, key in those if kind in ways else ():
                    row = con.execute(ways[kind], (key,)).fetchone()
                    if row and row[0]:
                        found[event] = harvest.parse_time(row[0])
    new = [event for event in set(events) if not event.startswith(permission.OLD)]
    entries = [core] if core else sorted({str(harvest.entry_file(spec)) for _, spec, _ in harvest.named_entries(profile)}) if new else []
    had, twice = set(), set()  # a core that has the event, also when it does not say its hour
    for entry in entries if new else ():
        with closing(harvest.open_core_readonly(Path(json.loads(Path(entry).read_text())['dir']) / 'core.sqlite')) as con:
            for event in new:
                row = con.execute("SELECT COALESCE(json_extract(body, '$.receipts.reception'), json_extract(body, '$.state.at')) "
                                  "FROM docs WHERE kind IN ('original', 'turn') AND id=?", (event,)).fetchone()
                if row:
                    (twice if event in had else had).add(event)
                if row and isinstance(row[0], (int, float)):
                    found[event] = dt.datetime.fromtimestamp(row[0] / 1000, dt.timezone.utc)
    return {event: at for event, at in found.items() if event not in twice}


def with_hours(cfg, profile, part):
    """A part whose marks say when each event was. One that was made before they did gets it from the stores, if they can say it."""
    lacks = [mark['event'] for mark in part.get('marks', {}).values() if not mark.get('at')]
    if not lacks:
        return part
    try:
        times = event_times(cfg, profile, lacks, (part.get('core') or {}).get('entry'))
    except (OSError, ValueError, KeyError, sqlite3.Error):
        return part  # its records say that their time is not known, and `harvest_dates` can give it later
    return dict(part, marks={name: dict(mark, at=times[mark['event']].isoformat()) if not mark.get('at') and mark['event'] in times
                             else mark for name, mark in part['marks'].items()})


def labels(profile):
    try:
        owner = harvest.pool_owner(profile)
    except harvest.Unattributable:
        owner = None
    return lambda harness: harvest.body_label(owner, harness)


def code_of(text):
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def file_of(cfg, part):
    """The file of a part, for who opens it now: every opening asks here, beside it. While its conversation is excluded
    nobody opens it (NotPermitted), and the part stays as it is. It says nothing about an effect: only `through` does."""
    try:
        why = permission.part_excluded(cfg, part)
    except Exception as error:  # noqa: BLE001 - who cannot tell does not open
        why = f'sueno.json cannot be read ({type(error).__name__}: {error})'
    if why:
        raise NotPermitted(why)
    return Path(part['file'])


def write_text(cfg, part, text):
    """The whole file or none: a cut leaves what there was, and at most a `.new` that nobody reads."""
    path = file_of(cfg, part)
    new = path.with_suffix('.new')
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(text.encode())
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(new, path)
    sync_directory(path.parent)


def drop_text(part):
    for path in (Path(part['file']), Path(part['file']).with_suffix('.new')):
        path.unlink(missing_ok=True)


def whole_text(cfg, part):
    """The text of a part, only when it is the very one that was made, to its last line. NotPermitted when it is not to be
    opened, and any other ValueError or OSError when it is damaged."""
    text = file_of(cfg, part).read_bytes().decode()
    end = THE_END.format(part['code'])
    if not text.endswith(end) or code_of(text[:-len(end)]) != part['code']:
        raise ValueError('its text is not whole')
    return text


def condition(cfg, part):
    """How the file of a part is: 'whole', 'damaged', or 'held' when it is not to be opened, and nobody knows."""
    try:
        whole_text(cfg, part)
    except NotPermitted:
        return 'held'
    except (OSError, ValueError):
        return 'damaged'
    return 'whole'


def work(cfg, parts):
    """The parts that there is something to do about now: the others are excluded."""
    return [part for part in parts if not permission.part_excluded(cfg, part)]


def export(cfg, profile, *, apply=False):
    """Make the parts of every conversation. Made again, it adds what no part has yet: what was written since, and
    what a Topic that was held then lived in the core. What it leaves out, and what it cannot read, it says anew. A
    part whose file is not whole any more gets it again when its messages give the very same text (`short`: when not).
    What one that moved asleep lived before that is read by hand, also after it woke, in whichever store it is. Only what it
    lived in its core since is asked of its Topic."""
    chosen, now = settings(cfg), sueno_watch.now()
    if chosen is None:
        raise ValueError('sueno.json has no recovery block')
    person, since, asleep, hours = chosen['person'], chosen['since'], sueno_watch.moved_asleep(cfg), local_time.hours(profile)
    state = load(profile) or dict(schema=SCHEMA, parts=[], left_out=[])
    taken, wanted = defaultdict(set), set(state.get('wanted', []))
    for part in state['parts']:
        taken[part['conversation']].update(part['events'])
    conversations, named, not_yet, cores, state['outside'] = gather(cfg, profile, wanted)
    label, answers = labels(profile), read_parts(profile)
    files, left_out, state['unknown_writers'], state['short'], not_whole = {}, [], {}, {}, defaultdict(list)
    for part in state['parts']:
        if part['id'] not in answers and condition(cfg, part) == 'damaged':
            not_whole[part['conversation']].append(part)
    for key, conversation in sorted(conversations.items(), key=lambda c: min((e[0] for e in c[1]['events']), default=now)):
        if conversation['skip'] and key.rpartition(':')[0] not in chosen['chats'] and key not in named:
            continue  # of another chat: only counted, in `outside`
        events = [event for event in conversation['events'] if event[5] not in taken[key]]
        count = sum(event[1] is None for event in events) + sum(
            person for event, person in conversation['unread'].items() if event not in taken[key])
        why = permission.excluded(cfg, key, any(e.startswith(permission.OLD) for e in [*conversation['unread'], *(
            e[5] for e in events)])) or (None if key in wanted else chosen['leave_out'].get(key) or (
            f'it has only {count} message(s)' if count < MIN_MESSAGES and not taken[key] else None))
        if why and (count or conversation['unknown']):
            left_out.append(dict(conversation=key, title=conversation['title'], messages=count, why=why))
        if why:
            continue
        if conversation['unknown']:
            state['unknown_writers'][key] = conversation['unknown']
        by_hand, by_topic = [], events
        if key in asleep:
            by_hand, by_topic = ([e for e in events if (e[5].startswith(permission.OLD) or e[5] in conversation.get('earlier', ())) is old] for old in (True, False))
        by_hand = cut(by_hand, label, hours=hours)
        parts, had = by_hand + cut(by_topic, label, hours=hours), [p for p in state['parts'] if p['conversation'] == key]
        for part in not_whole[key]:  # a message that was cut between parts is in each of them by the same id: the code says which piece it is
            again_cut = [''.join(one['text']) for one in cut([
                e for e in conversation['events'] if e[5] in part['events']], label, hours=local_time.hours(part))]
            files.update({part['id']: text + THE_END.format(part['code']) for text in again_cut if code_of(text) == part['code']})
        first = max((p['n'] for p in had), default=0) + 1
        for n, part in enumerate(parts, first):
            text = ''.join(part.pop('text'))
            if not all(event.startswith(permission.OLD) for event in part['events']):
                part['core'] = cores.get(key)
            code = code_of(text)
            pid = str(uuid.uuid5(harvest.NAMESPACE, f"recovery:{profile['being']}:{key}:{n}:{code}"))
            files[pid] = text + THE_END.format(code)
            state['parts'].append(dict(
                part, id=pid, conversation=key, title=conversation['title'], person=person, n=n, of=len(had) + len(parts),
                since=part['since'].isoformat(), through=part['through'].isoformat(), code=code,
                **{kept: profile[kept] for kept in ('timezone', 'stays') if profile.get(kept)},
                reader='topic' if key in named and n - first >= len(by_hand) else 'hand', file=str(folder(profile) / 'parts' / f'{pid}.txt')))
    for key, lost in not_whole.items():
        gave = sum(p['id'] in files for p in lost)
        if gave < len(lost):
            state['short'][key] = dict(title=lost[0]['title'], cut=len(lost), gave=gave)
    state.update(left_out=left_out, not_yet=not_yet, exported_at=now.isoformat())
    made = len(files)
    if apply:
        home = folder(profile) / 'parts'
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(folder(profile), 0o700)
        for part in state['parts']:  # the texts first: the state never names a part that has none
            if part['id'] in files:
                write_text(cfg, part, files[part['id']])
        save(profile, state)
        for path in set(home.iterdir()) - {Path(p['file']) for p in state['parts']}:
            path.unlink()  # of an export that was cut before its state
    return state, made


# ---- where it is --------------------------------------------------------

def requests_of(profile):
    """{part: (its pending request or None, how many answers about it were not usable, whether its Topic's core may still
    have a question about it)}: a Topic's part. A question that nobody answered says nothing about the part."""
    found = {}
    for entry in harvest.load_cursors(harvest.state_paths(profile)[1])['sessions'].values():
        for record, pending in [(entry.get('pending_request'), True)] + [(r, False) for r in entry.get('expired_requests', [])]:
            if record and record.get('recovered'):
                was = found.get(record['recovered']['id'], (None, 0, False))
                bad = not pending and record.get('unanswered', {}).get('cause') == 'invalid'
                found[record['recovered']['id']] = (record if pending else was[0], was[1] + bad, was[2] or bool(record.get('blocks')))
    return found


def read_parts(profile, damaged=None):
    """{part: its accepted answer}: the one mark that a part was read. `damaged` gets the path of each answer that cannot be
    read, as `session_harvest.saved_answers`: one of them may be about any part."""
    given, bad = list(harvest.saved_answers(profile, damaged)), [] if damaged is None else damaged
    if damaged is not None:  # a directory that cannot be listed looks like an empty one
        answers = harvest.state_paths(profile)[2]
        try:
            if sum(name.endswith('.json') for name in os.listdir(answers)) != len(given) + len(bad):
                bad.append(answers)
        except FileNotFoundError:
            pass
        except OSError:
            bad.append(answers)
    return {answer['recovered']['id']: answer for _, answer in given if answer.get('recovered')}


def settle(profile, state, damaged=None):
    """Leave out the part whose answers were not usable, and delete the text of every part that was read: only then,
    and whether or not it is excluded now. Returns (the parts that are left, the answers). `damaged` as in `read_parts`."""
    answers, asked, changed = read_parts(profile, damaged), requests_of(profile), False
    for part in state['parts']:
        pending, bad, in_core = asked.get(part['id'], (None, 0, False))
        if part['id'] in answers:
            changed = part.pop('why', None) is not None or changed  # its answer came late, and it was usable
            drop_text(part)
        elif not part.get('why') and not pending and not in_core and bad - part.get('forgiven', 0) >= TRIES:
            part['why'], changed = f'its Topic answered {bad} times, and no answer was usable', True
    if changed:
        save(profile, state)
    return [p for p in state['parts'] if p['id'] not in answers and not p.get('why')], answers


def name_of(part):
    """How the report, the alert and `status` call a part, and how `again` and `leave-out` take it."""
    return part['id'][:8]


# ---- the Topics that answer for themselves ------------------------------

def askable(cfg, profile, carried, wake):
    """The next part of each Topic that can be asked now: one question at a time, its oldest part first. Returns (the ones
    that may take the place of a part, the ones whose Topic was asked about a part last: for one sleep it can be
    asked what it lives now, and its part only takes a place that nobody needs). A part that was given to a reader by hand is not asked."""
    state = load(profile)
    if state is None:
        return [], []
    damaged = []
    left = [part for part in work(cfg, settle(profile, state, damaged)[0]) if not turns_of(profile, part)]
    if damaged:  # nobody knows which part has its answer
        return [], []
    cursors = harvest.load_cursors(harvest.state_paths(profile)[1])['sessions']
    busy = set(harvest.outstanding(cursors, [])[0]) | set(carried)
    named = {spec['conversation']: name for _, spec, name in harvest.named_entries(profile)}
    able, found, last = harvest.eligibility(profile), {}, state.get('last', {})
    for part in left:
        key = part['conversation']
        if part['reader'] == 'topic' and key in named and key not in busy and not able[named[key]]:
            if key not in found and condition(cfg, part) == 'whole':
                found[key] = (named[key], part)
    gives_way = {key for key in found if key in last and last[key] in (None, wake)}
    if any(last[key] is None for key in gives_way):
        last.update(dict.fromkeys(gives_way, wake))
        save(profile, state)
    return [found[key] for key in found if key not in gives_way], [found[key] for key in gives_way]


def ask(cfg, profile, chosen, wake, now):
    """Plan the question about one part: an ordinary pending request, under a session key of its own, so that
    the Topic's own cursor stays where it is. Nothing goes to it here: that is its admission."""
    name, part = chosen[0], with_hours(cfg, profile, chosen[1])
    path = harvest.state_paths(profile)[1]
    state = harvest.load_cursors(path)
    key = f"core:{name}:{part['conversation']}~recovered-{part['n']}"
    entry = state['sessions'].setdefault(key, {})
    rid = harvest.fresh_request_id(profile['being'], key, 1, entry, harvest.state_paths(profile)[2])
    entry['pending_request'] = dict(
        request_id=rid, destination=part['conversation'], harness=None, since_turn=0, since=part['since'],
        through_turn=1, through_at=part['through'], planned_at=now.isoformat(), first=True, wake=wake, wakes=[wake],
        hours=harvest.asked_hours(profile, {}),
        recovered={k: part.get(k) for k in ('id', 'title', 'person', 'n', 'of', 'since', 'through', 'lived', 'others', 'events', 'marks', 'core', 'file', 'code', 'timezone', 'stays') if k not in ('timezone', 'stays') or part.get(k)})
    checkpoint(path, state)
    mine = load(profile)
    mine.setdefault('last', {})[part['conversation']] = None
    save(profile, mine)
    return rid


# ---- one part, read by hand ----------------------------------------------

def lives_in(spec, entry):
    """(the harness in which a conversation lives now, that harness's adapter): of its open session, or else of its `entry`."""
    began = (entry.get('conversation') or {}).get('harness')
    with closing(harvest.open_core_readonly(Path(entry['dir']) / 'core.sqlite')) as con:
        row = con.execute("SELECT json_extract(body, '$.harness') FROM docs WHERE kind='session' AND json_extract(body, "
                          "'$.conversation')=? AND json_extract(body, '$.state.state')='open' ORDER BY id DESC LIMIT 1",
                          (spec['conversation'],)).fetchone()
    harness = row[0] if row and row[0] else began
    return harness, (entry.get('adapters') or {}).get(harness) or (entry.get('adapter') if harness == began else None)


def reader_of(profile):
    """Who reads for this being: {harness, adapter, spec, entry}. It is a body of its own, in the harness in which most of its
    conversations live today (of two with the same number, the one that the profile names first), with the first of them
    as its configuration. Nothing chooses another one, and nothing takes its place.
    `entry` is the text that its adapter was taken from: beside the effect the permission asks that it still says the same
    (`harvest_permission.reader_lost`)."""
    bodies = {}
    for _, spec, _ in harvest.named_entries(profile):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):  # the others say it
            text = harvest.entry_file(spec).read_text()
            entry = json.loads(text)
            if harvest.decide(spec, profile['being']) is None:
                harness, adapter = lives_in(spec, entry)
                bodies.setdefault(harness, []).append(dict(adapter=adapter, spec=spec, entry=text))
    if not bodies:
        raise ValueError('no_reader: no conversation of the profile says in which harness this being lives')
    harness = max(bodies, key=lambda name: len(bodies[name]))  # the first one of the most
    if harness not in TURNS:
        raise ValueError(f'no_reader: it lives in {harness}, and there is no isolated turn for it')
    return dict(bodies[harness][0], harness=harness)


def codex_turn(cfg, text, place, send, reader):
    """With native Codex, as the capture worker's reader: its profile names the program, the catalog and the credential."""
    from capturectl import digest
    from memory_models import BOUNDED_FORMATS
    try:
        review = json.loads(Path(sueno_watch.absolute_path(
            cfg.get('alerts_worker_profile'), 'config alerts_worker_profile')).read_text())['review']
        binary, catalog, credential = (sueno_watch.absolute_path(review[key], f'worker profile review.{key}')
                                       for key in ('binary', 'catalog', 'credential_file'))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f'no_reader: the worker profile names no native reader ({type(error).__name__})') from None
    [selected] = [name for name in BOUNDED_FORMATS if '-selected-' in name]  # the reader's own name for it
    request = dict(format=selected, source_scope='human-authorized-selected-context',
                   phase='capture', model='gpt-6.2-sol', reasoning_effort='low', output_token_limit=OUTPUT_TOKENS,
                   fresh_context=True, tools_allowed=False, native_memory_allowed=False,
                   response_schema=dict(type='object', required=['answer'], properties=dict(answer=dict(type='string'))),
                   messages=[dict(role='system', content=SYSTEM + '"answer" is your whole answer, with its block.'),
                             dict(role='user', content=text)])
    place.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = place / f'{digest(request)}.json'
    checkpoint(path, request)
    codex_memory_provider.dispatch(path, place, catalog, credential_file=credential, binary=binary, timeout=TURN_SECONDS, send=send)


def claude_turn(cfg, text, place, send, reader):
    """With Claude Code: its program, its model and its account's way are those of the being's own Claude adapter."""
    claude_memory_provider.dispatch(reader['adapter'], SYSTEM + 'Your reply is your whole answer, with its block.', text, place,
                                    output_tokens=OUTPUT_TOKENS, timeout=TURN_SECONDS, send=send)


TURNS = dict(codex=codex_turn, claude=claude_turn)  # by harness: the isolated turn that DMK has for each
SAID = dict(codex=codex_memory_provider.said, claude=claude_memory_provider.said)  # and what it left
LEFT = dict(codex='dispatches', claude=claude_memory_provider.EVENTS)  # and where


@contextlib.contextmanager
def alone(profile):
    """One `read` at a time: refused while another one is at work. It ends with who has it, also when that is killed."""
    with open(folder(profile) / 'read.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('another `read` is at work: nothing was done') from None
        yield


def turns_of(profile, part):
    """The place of each turn that was asked about a part, the last one last: `<number>-<harness of its reader>`.
    ValueError: they cannot be listed, which is not that there are none."""
    try:
        return sorted((folder(profile) / 'turns' / part['id']).iterdir(), key=lambda place: int(place.name.partition('-')[0]))
    except FileNotFoundError:
        return []
    except OSError as error:
        raise ValueError(f'nobody knows which turns {title_of(part)} has: {type(error).__name__}: {error}') from None


def turns_told(profile, part):
    try:
        return [str(place) for place in turns_of(profile, part)]
    except ValueError as error:
        return str(error)


def said(place):
    return SAID[place.name.partition('-')[2]](place)


def title_of(part):
    return f"{part['title']}, part {part['n']} of {part['of']} [{name_of(part)}]"


def how_it_went(place, saved):
    """What is known of a turn, for who decides whether to ask for another part. What its provider said of use is as it said it."""
    left = said(place)
    return [f'answer: {saved}', f"file of the turn: {left['file']}", f"program: {left['ended']}",
            *(f'use: {json.dumps(reading, ensure_ascii=False)}' for reading in left['use']),
            *([] if left['use'] else ['use: its provider said nothing of it'])]


def save_answer(cfg, profile, part, place):
    """Take in what a turn left, read it again, and say so. Returns (whether it is saved, that in words)."""
    left = said(place)
    if left['text'] is None:
        return False, f"NOT saved: no answer that can be used ({left['why']})"
    if permission.part_excluded(cfg, part):
        return False, 'NOT saved: its conversation is excluded'
    try:
        harvest.accept_read(profile, with_hours(cfg, profile, part), left['text'], harness=place.name.partition('-')[2],
                            answered_by=dict(turn=f"recovery:{name_of(part)}:{place.name}"))
        kept = read_parts(profile).get(part['id']) or {}
        if kept.get('answer_sha256') != hashlib.sha256(left['text'].encode()).hexdigest():
            raise ValueError('what is saved is not what was answered')
    except Exception as error:  # noqa: BLE001 - whatever it is, it is said, and the file of the turn stays
        return False, f'NOT saved: {type(error).__name__}: {error}'
    return True, f"saved, and read again: {len(kept['items'])} item(s)"


def read(cfg, profile, what=None, *, save_it=False, ask_again=False):
    """One part, at most one model turn, and it ends. Returns (whether its answer is saved, what is said of it). ValueError: nothing
    went to anybody."""
    state, damaged = load(profile), []
    if state is None:
        raise ValueError('nothing exported')
    answers = read_parts(profile, damaged)
    if damaged:
        raise ValueError(f"nothing was asked: these saved answers cannot be read, and one may be of any part: {', '.join(map(str, damaged))}")
    left = [p for p in by_hand(cfg, profile, state) if p['id'] not in answers and not p.get('why')]
    part = only_one(left, what, 'that waits to be read by hand') if what else next((p for p in left if condition(cfg, p) == 'whole'), None)
    if part is None:
        raise ValueError(f'nothing to read by hand now: {len(left)} part(s) are left, and `status` says what each waits for')
    before = turns_of(profile, part)
    for place in before:
        if said(place)['working']:
            raise ValueError(f"nothing was asked: the reader of an earlier turn of {title_of(part)} is still working, on {said(place)['file']}")
    if save_it and not before:
        raise ValueError(f'{title_of(part)} has no earlier turn to save')
    if before and not save_it and not ask_again:
        raise ValueError('\n'.join([
            f'nothing was asked: {title_of(part)} has an earlier turn, and its answer is not saved.', *how_it_went(before[-1], 'not saved'),
            f'To save what it left, with no model: read {name_of(part)} --save. To ask again, which is another turn: read {name_of(part)} --ask-again']))
    if save_it:
        place = next((place for place in reversed(before) if said(place)['text'] is not None), before[-1])
    else:
        place = ask_reader(cfg, profile, part, len(before) + 1)
    try:
        saved, words = save_answer(cfg, profile, part, place)
        return saved, [title_of(part), *how_it_went(place, words)]
    except Exception as error:  # noqa: BLE001 - it was asked: that is never told as if it was not
        return False, [title_of(part), f'answer: nobody knows how it went: {type(error).__name__}: {error}',
                       f"file of the turn: {place / LEFT[place.name.partition('-')[2]]}"]


def by_hand(cfg, profile, state):
    """The parts that no Topic answers for: those of a Topic that the harvest does not ask any more too, once no question about them waits."""
    named, asked = {spec['conversation'] for _, spec, _ in harvest.named_entries(profile)}, requests_of(profile)
    return [p for p in work(cfg, state['parts']) if p['reader'] == 'hand' or p['conversation'] not in named and not asked.get(
        p['id'], (None,))[0]]


def ask_reader(cfg, profile, part, number):
    """Give one part to its reader, and return the place of its turn. ValueError: it did not go, and there is no turn."""
    reader = reader_of(profile)
    text = harvest.file_question(profile['being'], part, text=whole_text(cfg, part), hours=local_time.hours(profile))
    place, went = folder(profile) / 'turns' / part['id'] / f"{number}-{reader['harness']}", False

    def send(do):
        nonlocal went
        went = True
        try:
            return through(cfg, profile, 'give text to a reader', part, do, reader)
        except NotPermitted:
            went = False
            raise
    place.mkdir(parents=True, mode=0o700)  # new, or nothing is asked: only what this call made is deleted below
    try:
        TURNS[reader['harness']](cfg, text, place, send, reader)
    except Exception as error:  # noqa: BLE001 - once it went, what its file says is what is known
        if not went:
            shutil.rmtree(place, ignore_errors=True)
            raise ValueError(f'nothing was sent of {title_of(part)}: {type(error).__name__}: {error}') from None
    return place


# ---- what is told -------------------------------------------------------

def warnings(cfg):
    """What somebody has to correct in sueno.json. It is said until they do, and it decides nothing."""
    return [f'{key} is in not_harvested with no reason: it is excluded all the same, and somebody has to write why'
            for key in permission.unexplained(cfg)]


def left_unread(cfg, profile):
    """For the report of a night: how many parts nobody read yet."""
    state = load(profile)
    left = work(cfg, settle(profile, state)[0]) if state else []
    return [f'recovery: {len(left)} part(s) not read yet'] if left else []


def waits_for(cfg, profile, part):
    """Why a part that is left cannot be read as it is, or None."""
    return permission.part_excluded(cfg, part) or permission.core_lost(profile, part) or (
        'its text is not whole: `export --apply` gives it again, when its messages give the very same one'
        if condition(cfg, part) == 'damaged' else None)


def asleep_now(cfg, profile, state, answers):
    """(the conversations that moved to the new core asleep and that no turn came to since, the ones of which nobody can tell):
    no sleep asks them, and what they lived is read by hand, as of any conversation of the old store. `waits_for`: why none
    of it is taken, or None. One whose core no file names is with the first: nobody enrolled it."""
    woke = sueno_watch.who_woke(cfg, {spec['conversation']: str(harvest.entry_file(spec)) for _, spec, _ in harvest.named_entries(profile)})
    state = state or dict(parts=[], left_out=[])
    left, out, unsure = {one['conversation']: one for one in state['left_out']}, [], []
    for key, at in sorted(sueno_watch.moved_asleep(cfg).items(), key=lambda one: one[1]):
        if woke.get(key) is True:
            continue
        unknown = woke.get(key) or None
        parts = [p for p in state['parts'] if p['conversation'] == key]
        why = permission.excluded(cfg, key) or (None if parts else left[key]['why'] if key in left else 'nothing of it was exported')
        (unsure if unknown else out).append(dict(conversation=key, name=short_name(key), title=next((one['title'] for one in [*parts, *filter(None, [left.get(key)])]), None),
                        moved_at=at.isoformat(), parts=len(parts), read=sum(p['id'] in answers for p in parts), waits_for=why,
                        **(dict(unknown=unknown) if unknown else {})))
    return dict(asleep=out, asleep_unknown=unsure)


# ---- by hand ------------------------------------------------------------

def named_parts(state, what, chosen):
    return [p for p in state['parts'] if chosen(p) and (what == p['conversation'] or what == short_name(p['conversation'])
                                                        or len(what) >= 8 and p['id'].startswith(what))]


def only_one(parts, what, which):
    """The one part of these that a name says: a name of several is refused."""
    parts = named_parts(dict(parts=parts), what, lambda p: True)
    if not parts:
        raise ValueError(f'no part {which} is named {what}')
    if len(parts) > 1:
        raise ValueError(f"that is the name of {len(parts)} parts, and it is one at a time: "
                         + ', '.join(f"{name_of(p)} (part {p['n']} of {p['of']})" for p in parts))
    return parts[0]


def again(cfg, profile, what):
    """Put back what was left out: a part, all those of a conversation, or a conversation that never had one. Returns
    how many parts it gives."""
    state = load(profile) or dict(parts=[], left_out=[])
    parts = named_parts(state, what, lambda p: p.get('why'))
    found = {p['conversation'] for p in parts} or {one['conversation'] for one in state['left_out']
                                                   if what in (one['conversation'], short_name(one['conversation']))}
    if not found:
        raise ValueError(f'nothing that was left out is named {what}')
    if any(permission.excluded(cfg, key, not any(p['conversation'] == key and not permission.is_old(p) for p in parts)) for key in found):
        raise ValueError('that conversation is not to be harvested (not_harvested, or not in chats): only who said so takes it back')
    if not parts:
        state['wanted'] = sorted({*state.get('wanted', []), *found})
        save(profile, state)
        return export(cfg, profile, apply=True)[1]
    if any(condition(cfg, p) != 'whole' for p in parts):
        raise ValueError('its text is not whole, or it was excluded just now: `export --apply` gives it again, when its messages give the very same one')
    asked = requests_of(profile)
    for part in parts:
        part.pop('why')
        part['forgiven'] = asked.get(part['id'], (None, 0))[1]  # what counted until now does not count any more
    save(profile, state)
    return len(parts)


def leave_out(cfg, profile, what, why):
    """Leave one part out by hand. No other is touched: a name of several is refused."""
    state = load(profile) or dict(parts=[])
    part = only_one(settle(profile, state)[0] if state['parts'] else [], what, 'that waits to be read')
    if requests_of(profile).get(part['id'], (None,))[0]:
        raise ValueError('its Topic has a question about it: it can be left out once that is over')
    part['why'] = why
    save(profile, state)
    return 1


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('export', 'status', 'read', 'again', 'leave-out'))
    p.add_argument('what', nargs='?', help='read, again, leave-out: a part, or a conversation: the name in [ ] that `status` gives, or its '
                                           'key (after `--` when it begins with a dash). read without it: the next part')
    p.add_argument('--config', required=True)
    p.add_argument('--apply', action='store_true')
    p.add_argument('--why', help='leave-out: why that part is not read')
    p.add_argument('--save', action='store_true', help='read: save what an earlier turn left, with no model')
    p.add_argument('--ask-again', action='store_true', help='read: ask again, though an earlier turn left no saved answer. It is another turn')
    a = p.parse_args(argv)
    if a.action in ('again', 'leave-out') and not a.what or a.action in ('export', 'status') and a.what or (
            a.action == 'leave-out') != bool((a.why or '').strip()):
        p.error('again and leave-out take one part or conversation, and leave-out its --why')
    if (a.save or a.ask_again) and (a.action != 'read' or not a.what or a.save and a.ask_again):
        p.error('--save or --ask-again is only of read, with its part')
    os.umask(0o077)
    import harvest_sueno
    made = 0
    try:
        cfg, profile, _ = harvest_sueno.load(a.config)
        for line in warnings(cfg):
            print(f'harvest_recovery: {line}', file=sys.stderr)
        if a.action != 'read':  # said before anything is written
            sueno_watch.moved_asleep(cfg)
        if (a.apply or a.action in ('read', 'again', 'leave-out')) and harvest_sueno.wake_of(cfg)[1]:
            raise ValueError('a sleep is running, and it writes the same state: try again when it ends')
        if a.action == 'read' and not folder(profile).is_dir():
            raise ValueError('nothing exported')
        if a.action == 'read':
            with alone(profile):
                saved, said_of_it = read(cfg, profile, a.what, save_it=a.save, ask_again=a.ask_again)
        elif a.action == 'export':
            state, made = export(cfg, profile, apply=a.apply)
        else:
            made = again(cfg, profile, a.what) if a.action == 'again' else \
                leave_out(cfg, profile, a.what, a.why.strip()) if a.action == 'leave-out' else 0
            state = load(profile)
        if a.action != 'read':
            answers = read_parts(profile) if state else {}
            asleep = asleep_now(cfg, profile, state, answers)
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f'harvest_recovery: {error}', file=sys.stderr)
        return 2
    if a.action == 'read':  # out of the `try`: what fails from here on is no `nothing was asked`
        print('\n'.join(said_of_it))
        return 0 if saved else 1
    if state is None:
        print(json.dumps(dict(state='nothing exported', **asleep), ensure_ascii=False))
        return 0
    rows = defaultdict(lambda: dict(parts=0, read=0, left_out=0, messages=0, answers=0, chars=0))
    for part in state['parts']:
        row = rows[part['conversation']]
        row.update(title=part['title'], reader=' and '.join(sorted({*filter(None, row.get('reader', '').split(' and ')), part['reader']})), parts=row['parts'] + 1, read=row['read'] + (part['id'] in answers),
                   left_out=row['left_out'] + bool(part.get('why')),
                   **{k: row[k] + part[k] for k in ('messages', 'answers', 'chars')})
    written = bool(a.apply and made or a.what)
    print(json.dumps(dict(
        made=made, written=written, conversations=rows, left_out=[dict(one, name=short_name(one['conversation'])) for one in state['left_out']],
        **asleep,
        parts_left_out=[dict(part=name_of(p), title=p['title'], n=p['n'], why=p['why']) for p in state['parts'] if p.get('why')],
        parts_left=[] if a.action == 'export' and not a.apply else [
            dict(part=name_of(p), title=p['title'], n=p['n'], of=p['of'], reader=p['reader'], chars=p['chars'],
                 turns=turns_told(profile, p), waits_for=waits_for(cfg, profile, p))
            for p in state['parts'] if p['id'] not in answers and not p.get('why')],
        not_exported=state.get('not_yet', []), not_given_again=state.get('short', {}), unknown_writers=state.get('unknown_writers', {}),
        outside=state.get('outside', 0)), ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
