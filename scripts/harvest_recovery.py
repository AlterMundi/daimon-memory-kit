#!/usr/bin/env python3
"""Recovery: what a being lived before its Topics were asked, read once from its text, inside the sleep.

  harvest_recovery.py export --config sueno.json [--apply]   make the parts; without --apply only counts
  harvest_recovery.py status --config sueno.json             how many parts are read and how many are left
  harvest_recovery.py again WHAT --config sueno.json         put back what was left out: a part or a conversation
  harvest_recovery.py leave-out PART --why WHY --config ...  leave one part out
  harvest_recovery.py resume --config sueno.json             end by hand the turn that switched it off

`export` reads, read-only, what a person and the daimon wrote to each other: in the Gateway store, for the
conversations that lived there, and in a Topic's own core, before its first question. No tools, no messages
between Topics, no notices, no commands. Each conversation is cut in parts of at most PART_CHARS, kept as
0600 files in the harvest's own state (`<state_dir>/recovery`), next to `recovery.json`, which has no text.
A later export adds what it did not have: what was written since, and a Topic that could not be read then.

The night (`harvest_sueno.py`, with a `recovery` block in sueno.json) goes on from there:
- a part of a Topic that the harvest asks is asked to that Topic: an ordinary request, in an ordinary place;
- a part of any other conversation is read by the sleep, in a lane of its own: at most PARTS_PER_SLEEP model
  turns, with an isolated native turn of a body of this same being, in the harness in which it lives today
  (`reader_of`: no tools, no session, no Topic, and no option to choose another).
  What goes wrong before anything is sent (the pool, the proxy, the reader's setup) ends the lane for that night:
  the part goes to the end of the line, the report says why, and a lane that stopped in two sleeps running, for
  whatever reasons, raises one alert.

That lane is closed unless there is proof. A small file of its own (`in-progress.json`) says which part is being read,
from before its text is given to a reader (`begin`) until its answer is saved and read again, and it is known that it
was not paid by use (`finish`). While that file is there, or cannot be read, no text goes to anybody. `finish` is
the one evaluation of a turn, in the sleep that asked it and in every later one, and asks no model: a sleep that was cut is
ended by the next one with what the reader had left. What it cannot end (paid use, no answer, or nobody knows) waits
for `resume`. The harvest of each night does not look at that file.

There is no second path after that: an answer is accepted, compared with the memory, written and told by
session_harvest. The accepted answer is the mark that its part was read, and only then its file is deleted. What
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
import time
import uuid
from collections import defaultdict
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import claude_memory_provider  # noqa: E402
import codex_memory_provider  # noqa: E402
import harvest_permission as permission  # noqa: E402
import session_harvest as harvest  # noqa: E402
import sueno_watch  # noqa: E402
from harvest_permission import NotPermitted, through  # noqa: E402
from codex_coordinator import checkpoint, sync_directory  # noqa: E402

SCHEMA = 'dmk.harvest-recovery/v1'
PART_CHARS = 120_000
PARTS_PER_SLEEP = 3
TRIES = 2                 # how many unusable answers about a part leave it out, with why
KEPT = 8                  # how many reasons and parts of a stop are kept: the last ones
STOPS = 2                 # in how many sleeps running the lane stops before it is an alert
MIN_MESSAGES = 3          # a conversation with fewer is left out, with why
LANE_SECONDS = 600        # no part is begun later than this: the sleep's unit has an end
TURN_SECONDS = 300
OUTPUT_TOKENS = 24_000
COPY = dt.timedelta(minutes=1)
PERSON_SURFACE = 'daimonapp-web'  # a message with no Telegram update that is known to be the person's
SYSTEM = 'You read one text for the memory of the being that lived it, and answer its question. '
OPEN = 'dmk.recovery-in-progress/v1'
PAID = {True: 'its account was paid by use, past its plan', False: 'it was not paid by use', None: 'whether it was paid by use is not known'}
ANSWER = dict(saved='its answer is saved', whole='its answer is whole in the file of its turn, and is not saved yet',
              unreadable='its saved answer cannot be used, and it is whole in the file of its turn', missing='it left no usable answer',
              unknown='whether there is an answer of it is not known')
THE_END = '\n(The text ends here. Its code: {})\n'


class Refused(Exception):
    """Nothing went to a reader, and nothing is known against the part. `code` is why, and is safe to tell."""

    def __init__(self, code, words=None):
        super().__init__(f'{code}: {words}' if words else code)
        self.code = code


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


# ---- the part in progress ------------------------------------------------
# The permission to give a text to a reader is that nothing is in progress. It is never deduced from what else can be read.

def record_of(profile):
    return folder(profile) / 'in-progress.json'


def answer_of(profile, part):
    """Where the answer that the sleep reads about a part is saved."""
    return harvest.state_paths(profile)[2] / f'{part}.json'


def is_there(path):
    """Whether there is something at a path. OSError when that cannot be known."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


@contextlib.contextmanager
def alone(profile):
    """The lane, for one at a time: a sleep, from before it reads the state until its last turn is over, or an order by hand
    that writes. The unit runs once at a time, but `night` can also be run by hand. Refused when another one has it.
    No reader inherits it; it ends with who has it, also when that is killed."""
    folder(profile).mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(folder(profile) / 'lane.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('another_one_has_the_lane', 'a sleep, or an order by hand, is at work in the recovery') from None
        yield


def taken(profile):
    """Whether somebody has the lane now: then a turn in progress is being read, and it waits for nobody."""
    try:
        with open(folder(profile) / 'lane.lock', 'rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:  # nobody ever had it, or nobody knows: what is in progress is told
        return False
    return False


def begin(profile, part, harness, wake):
    """The one place where a part begins to be in progress: right before its text goes. Any error: it may not go. Two sleeps
    cannot be here at once: each one has the lane, whole, while it reads (`alone`)."""
    if is_there(record_of(profile)) or is_there(answer_of(profile, part['id'])):
        raise Refused('something_is_in_progress')
    checkpoint(record_of(profile), dict(schema=OPEN, part=part['id'], turn=part['turns'], harness=harness, wake=wake,
                                        at=sueno_watch.now().isoformat()))


def close(profile):
    """The one place where it stops being so."""
    record_of(profile).unlink()
    sync_directory(record_of(profile).parent)


def turn_of(profile, part, turn):
    return folder(profile) / 'turns' / part / str(turn)


def in_progress(profile):
    """What is known now of the turn in progress, or None when nothing is. It changes nothing, and never raises: what cannot be
    read is in progress too. `answer`: a key of ANSWER; `text`, `why`, `of_the_text` and `paid` as its provider's `said`; `record`:
    None when it cannot be read; `blocked`: what there is in the place of its saved answer: 'damaged', or 'error' when it cannot be read."""
    path, now = record_of(profile), sueno_watch.now().isoformat()
    try:
        record = json.loads(path.read_text())
        if record['schema'] != OPEN or type(record['turn']) is not int or record['harness'] not in SAID or not all(
                isinstance(record[key], str) for key in ('part', 'wake')):
            raise ValueError('not a record of a turn')
        harvest.parse_time(record['at'])
        uuid.UUID(record['part'])
    except FileNotFoundError:
        return None
    except Exception as error:  # noqa: BLE001 - whatever it has, it is no word that nothing is in progress
        return dict(record=None, at=now, answer='unknown', text=None, paid=None, of_the_text=False, blocked=None,
                    why=f'in-progress.json cannot be read ({type(error).__name__})')
    try:
        said = SAID[record['harness']](turn_of(profile, record['part'], record['turn']))
    except Exception as error:  # noqa: BLE001 - who cannot tell does not go on
        said = dict(text=None, why=f'its file is not understood ({type(error).__name__})', of_the_text=False, paid=None, read=False)
    if said['text'] is not None:
        said['text'] = said['text'].encode('utf-8', 'replace').decode()  # half a letter cannot be saved
        try:
            harvest.parse_answer(said['text'])
        except Exception as error:  # noqa: BLE001 - whatever it is, it cannot be taken in
            why = type(error).__name__ if isinstance(error, json.JSONDecodeError) else str(error)[:200]
            said.update(text=None, why=why, of_the_text=True)
    answer, blocked = 'whole' if said['text'] is not None else 'missing' if said['read'] else 'unknown', None
    try:
        if is_there(answer_of(profile, record['part'])):
            check_saved(profile, record['part'], said['text'])
            answer = 'saved'
    except Exception as error:  # noqa: BLE001 - it is left as it is
        answer, blocked = 'unreadable' if said['text'] is not None else 'unknown', 'error' if isinstance(error, OSError) else 'damaged'
        said['why'] = f'its saved answer cannot be used ({type(error).__name__})'
    return dict(said, record=record, at=record['at'], answer=answer, blocked=blocked)


def check_saved(profile, part, text):
    """Read the saved answer of a part, and raise when it is none, or not the one that its turn gave, when that `text` is there."""
    saved = json.loads(answer_of(profile, part).read_text())
    harvest.check_answer(saved)
    if saved['recovered']['id'] != part:
        raise ValueError('what is saved is of another part')
    if text is not None and (saved['answer_sha256'] != hashlib.sha256(text.encode()).hexdigest() or [
            item['text'] for item in saved['items']] != [item['text'] for item in harvest.parse_answer(text)]):
        raise ValueError('what is saved is not what was answered')


def finish(cfg, profile, state):
    """End the turn in progress with what it left, and with no model: save its answer, read it again, and close it if it was not
    paid by use. Returns None when nothing is in progress; otherwise what is known of it (`in_progress`), and in `ended` whether
    that is over: only then may another text go. No error comes out of here: it stays in progress."""
    found = in_progress(profile)
    if found is None:
        return None
    record, found['ended'] = found['record'], False
    try:
        if found['answer'] == 'whole':
            part = next((p for p in state['parts'] if p['id'] == record['part']), None)
            if part is None:
                return dict(found, why='its part is not in recovery.json')
            if not work(cfg, [part]):  # nothing is taken in about it: its answer waits where it is
                return dict(found, why='its conversation is excluded')
            wake = record['wake']
            harvest.accept_read(profile, part, found['text'], harness=record['harness'], now=sueno_watch.now(),
                                answered_by=dict(sleep=wake, turn=f'recovery:{wake}'))
            check_saved(profile, part['id'], found['text'])
            found['answer'] = 'saved'
        if found['answer'] == 'saved' and found['paid'] is False:
            close(profile)
            found['ended'] = True
            shutil.rmtree(turn_of(profile, record['part'], record['turn']), ignore_errors=True)  # it has the text
    except Exception as error:  # noqa: BLE001 - whatever it is, nothing else goes
        what = 'closed' if found['answer'] == 'saved' else 'saved'
        return dict(in_progress(profile) or found, ended=False, why=f'it could not be {what} ({type(error).__name__})')
    return found


def words(found):
    """What is known of the turn in progress, for a person."""
    return f"{PAID[found['paid']]}; {ANSWER[found['answer']]}" + (f" ({found['why']})" if found['why'] else '')


def label(found):
    """Why it is still in progress, in one fixed word: the reader's own label when it has one."""
    if found['answer'] == 'missing':
        return found['why'] if found['why'].isidentifier() else 'answer_not_usable'
    return dict(saved={True: 'paid_use', None: 'paid_use_not_known', False: 'not_closed'}[found['paid']], whole='answer_not_saved',
                unreadable='saved_answer_unreadable', unknown='not_readable')[found['answer']]


def way_out(found):
    """What ends it."""
    if found['answer'] in ('whole', 'saved') and found['paid'] is False:
        return 'Each sleep tries to end it, and asks nobody again. If it goes on: harvest_recovery.py resume --config <sueno.json>'
    return ('Once that account is out of its pool: ' if found['paid'] else '') + 'harvest_recovery.py resume --config <sueno.json>'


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


def core_conversation(database, key, title, human, person, since, before, skip):
    """The same, for one Topic of the new core, from its own store: from `since` until its first question. Each original and
    each delivery by its own audience, and an answer only where the message was written."""
    low, high = since.timestamp() * 1000, before.timestamp() * 1000
    one, seen = dict(title=title, events=[], messages=0, unknown=0, unread={}, skip=skip), set()

    def when(at):
        return dt.datetime.fromtimestamp(at / 1000, dt.timezone.utc)
    with closing(harvest.open_core_readonly(database)) as con:
        said = {oid: received for oid, received in con.execute(
            "SELECT id, json_extract(body, '$.receipts.reception') FROM docs WHERE kind='original' "
            f"AND json_extract(body, '$.conversation')=? AND json_extract(body, '$.author.kind')='human' AND {SEEN}", (key, str(human)))}
        harness = dict(con.execute("SELECT id, json_extract(body, '$.harness') FROM docs WHERE kind='session' "
                                   "AND json_extract(body, '$.conversation')=?", (key,)))
        for tid, session, at, originals in con.execute(
                "SELECT id, json_extract(body, '$.session'), json_extract(body, '$.state.at'), json_extract(body, '$.originals') "
                "FROM docs WHERE kind='turn' AND json_extract(body, '$.conversation')=?", (key,)).fetchall():
            mine = [oid for oid in json.loads(originals or '[]') if oid in said]
            if not mine or not isinstance(at, (int, float)) or not low <= at < high:
                continue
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


def cut(events, label, limit=PART_CHARS):
    """The events in order, as parts of at most `limit` characters. A longer message goes on in the next part. Each one has
    a mark in its heading, and `marks` says what it is: its event, and who wrote it or the body that answered."""
    parts, limit = [], limit - len(THE_END) - 8

    def add(at, name, text, body, who, event):
        size = len(name) + len(text) + 16  # with its mark
        if not parts or parts[-1]['chars'] + size > limit:
            parts.append(dict(text=[], chars=0, since=at, lived=[], others=[], events=[], marks={}, messages=0, answers=0))
        part = parts[-1]
        mark = f"e{len(part['marks']) + 1}"
        part['marks'][mark] = dict(event=event, body=body) if who is None else dict(event=event, by=who)
        part['text'].append(f'{name} · [{mark}]\n\n{text}\n\n')
        part.update(chars=part['chars'] + len(part['text'][-1]), through=at)
        for key, value in (('lived', body), ('others', who and not who['pair'] and who['name']), ('events', event)):
            if value and value not in part[key]:
                part[key].append(value)
        part['answers' if who is None else 'messages'] += 1
    for at, harness, name, text, who, event in sorted(events, key=lambda e: e[0]):
        body = label(harness) if harness else None
        text = harvest.scrub(harvest.CONTROL.sub('', text))[0]
        head = f"## {stamp(at)} · {name if who else 'the daimon (' + (body or 'body not known') + ')'}"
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

    def add(key, spec, title, before):
        entry = json.loads(harvest.entry_file(spec).read_text())
        own = core_conversation(Path(entry['dir']) / 'core.sqlite', key, title, human, person, since, before,
                                skip(key, False))
        old = conversations.setdefault(key, own)
        if old is not own:
            old.update(events=old['events'] + own['events'], messages=old['messages'] + own['messages'],
                       unread={**old['unread'], **own['unread']})
    # The Topics that the harvest asks answer for themselves, also for what they lived in the core before that.
    named = {spec['conversation']: (spec, harvest.entry_title(spec), name) for _, spec, name in harvest.named_entries(profile)}
    cursors, unknown, not_yet, read = harvest.load_cursors(harvest.state_paths(profile)[1]), [], [], {}
    (sessions, _, notes), able = harvest.read_sessions(profile), harvest.eligibility(profile)
    for key, (spec, title, name) in named.items():
        if key in conversations:
            conversations[key]['title'] = title
        if key in chosen['leave_out'] and key not in wanted:
            continue
        held = able[name] or next((note.partition(': ')[2] for note in notes if note.startswith(f'{name}: unreadable')), None)
        if held:  # what it lived in the core before its first question cannot be read now
            not_yet.append(dict(conversation=key, title=title, why=held))
            continue
        start = now - dt.timedelta(days=harvest.lookback_days(profile))
        asked = harvest.asked_since(profile, cursors, key, recovered=False)
        if key in chosen['first_question']:  # an old question kept no start: who knows it says it
            asked = [chosen['first_question'][key]]
        if None in asked:
            unknown.append(f'{title} ({key})')
            continue
        before = min(asked, default=start)
        if any(harvest.parse_time(at) < before for s in sessions if s['conversation'] == key for _, at in s['turns']):
            add(key, spec, title, before)
            read[key] = dict(entry=str(harvest.entry_file(spec)))
    if unknown:
        raise ValueError(f"nobody kept where the first question of {', '.join(unknown)} began: say it in recovery "
                         'first_question, or leave it out')
    return conversations, named, not_yet, read, outside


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
    part whose file is not whole any more gets it again when its messages give the very same text (`short`: when not)."""
    chosen, now = settings(cfg), sueno_watch.now()
    if chosen is None:
        raise ValueError('sueno.json has no recovery block')
    person, since = chosen['person'], chosen['since']
    state = load(profile) or dict(schema=SCHEMA, parts=[], left_out=[])
    before_it = json.dumps([state['left_out'], state.get('not_yet')])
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
        parts, had = cut(events, label), [p for p in state['parts'] if p['conversation'] == key]
        for part in not_whole[key]:  # a message that was cut between parts is in each of them by the same id: the code says which piece it is
            again_cut = [''.join(one['text']) for one in cut([e for e in conversation['events'] if e[5] in part['events']], label)]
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
                reader='topic' if key in named else 'sleep', file=str(folder(profile) / 'parts' / f'{pid}.txt')))
    for key, lost in not_whole.items():
        gave = sum(p['id'] in files for p in lost)
        if gave < len(lost):
            state['short'][key] = dict(title=lost[0]['title'], cut=len(lost), gave=gave)
    state.update(left_out=left_out, not_yet=not_yet, exported_at=now.isoformat())
    made = len(files)
    if files or json.dumps([left_out, not_yet]) != before_it:
        state.pop('ended', None)  # there is something that no report has told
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


def prepare(cfg, profile):
    """The state to go on with, or None. What waits again after the end (somebody took it out of `not_harvested`) opens
    the end again."""
    state = load(profile)
    if state and work(cfg, settle(profile, state)[0]) and state.pop('ended', None):
        save(profile, state)
    return state


def name_of(part):
    """How the report, the alert and `status` call a part, and how `again` and `leave-out` take it."""
    return part['id'][:8]


def stopped(state, wake, code, part=None):
    """Write down that this sleep's lane stopped: since when, in how many sleeps running (`sleeps`) and how many times, and the
    last KEPT reasons and parts, each one once, the last one last, with how many times. What it is told by does not grow."""
    was = state.setdefault('stopped', dict(since=sueno_watch.now().isoformat(), sleeps=0, times=0, wake=None, reasons={}, parts={}))
    was.update(sleeps=was['sleeps'] + (was['wake'] != wake), times=was['times'] + 1, wake=wake, at=sueno_watch.now().isoformat())
    for name, value in (('reasons', code), ('parts', part and name_of(part))):
        if value:
            times = was[name].pop(value, [0, 0])[0] + 1
            was[name][value] = [times, was['times']]  # and which time was the last
            was[name] = dict(sorted(was[name].items(), key=lambda one: one[1][1])[-KEPT:])


def in_order(kept):
    """The kept reasons or parts of a stop, the last one last: the state file keeps them by name."""
    return sorted(kept, key=lambda name: kept[name][1])


def notice(profile):
    """The lane as an open notice (`session_harvest.open_notices`), or None: a turn is in progress and nobody ended it, or
    it stopped in STOPS sleeps running, for whatever reasons, or nobody can read where it is."""
    about = dict(state='recovery', request=str(uuid.uuid5(harvest.NAMESPACE, f"recovery:{profile['being']}")))
    found = in_progress(profile)
    if found and taken(profile):
        return None
    if found:
        return dict(about, off=True, paid=found['paid'], answer=found['answer'], since=found['at'], count=1, reasons=[label(found)],
                    parts=[found['record']['part'][:8]] if found['record'] else [])
    path = folder(profile) / 'recovery.json'
    if not path.exists():
        return None
    try:
        state = load(profile) or {}
        held = state.get('stopped') or {}
        return dict(about, reasons=in_order(held['reasons']), parts=in_order(held['parts']), since=held['since'],
                    count=held['sleeps']) if held and held['sleeps'] >= STOPS else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return dict(about, reasons=['state_unreadable'], parts=[], count=1,
                    since=dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat())


def could_not(profile, wake, error):
    """The lane itself broke: it stopped too, for a reason of its own."""
    state = load(profile)
    stopped(state, wake, type(error).__name__)
    save(profile, state)


def off(profile):
    """sueno.json has no recovery block any more: nothing of it runs, so nothing holds it."""
    if (folder(profile) / 'recovery.json').exists():
        state = load(profile)
        if state.pop('stopped', None):
            save(profile, state)


# ---- the Topics that answer for themselves ------------------------------

def askable(cfg, profile, carried, wake):
    """The next part of each Topic that can be asked now: one question at a time, its oldest part first. Returns (the ones
    that may take the place of a part, the ones whose Topic was asked about a part last: for one sleep it can be
    asked what it lives now, and its part only takes a place that nobody needs). The part whose turn nobody ended is not asked."""
    state = prepare(cfg, profile)
    if state is None:
        return [], []
    damaged, now = [], in_progress(profile)
    left = settle(profile, state, damaged)[0]
    if damaged or now and now['record'] is None:  # nobody knows which part has its answer, or is being read
        return [], []
    left = [part for part in left if not now or part['id'] != now['record']['part']]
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


def ask(profile, chosen, wake, now):
    """Plan the question about one part: an ordinary pending request, under a session key of its own, so that
    the Topic's own cursor stays where it is. Nothing goes to it here: that is its admission."""
    name, part = chosen
    path = harvest.state_paths(profile)[1]
    state = harvest.load_cursors(path)
    key = f"core:{name}:{part['conversation']}~recovered-{part['n']}"
    entry = state['sessions'].setdefault(key, {})
    rid = harvest.fresh_request_id(profile['being'], key, 1, entry, harvest.state_paths(profile)[2])
    entry['pending_request'] = dict(
        request_id=rid, destination=part['conversation'], harness=None, since_turn=0, since=part['since'],
        through_turn=1, through_at=part['through'], planned_at=now.isoformat(), first=True, wake=wake, wakes=[wake],
        recovered={k: part.get(k) for k in ('id', 'title', 'person', 'n', 'of', 'since', 'through', 'lived', 'others', 'events', 'marks', 'core', 'file', 'code')})
    checkpoint(path, state)
    mine = load(profile)
    mine.setdefault('last', {})[part['conversation']] = None
    save(profile, mine)
    return rid


# ---- the parts that the sleep reads -------------------------------------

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
    Each entry is read once: whose it is and its adapter come from the same text, `entry`, and beside the effect the
    permission asks that it is still that one (`harvest_permission.reader_lost`)."""
    bodies = {}
    for _, spec, _ in harvest.named_entries(profile):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):  # the others say it
            text = harvest.entry_file(spec).read_text()
            entry = json.loads(text)
            if harvest.decide(spec, profile['being'], entry) is None:
                harness, adapter = lives_in(spec, entry)
                bodies.setdefault(harness, []).append(dict(adapter=adapter, spec=spec, entry=text))
    if not bodies:
        raise Refused('no_reader', 'no conversation of the profile says in which harness this being lives')
    harness = max(bodies, key=lambda name: len(bodies[name]))  # the first one of the most
    if harness not in TURNS:
        raise Refused('no_reader', f'it lives in {harness}, and there is no isolated turn for it')
    return dict(bodies[harness][0], harness=harness)


def native_turn(cfg, text, place, send, reader):
    """Ask one model turn over `text`, isolated, of the body that `reader` says. `send` does the one call that lets it go to
    the provider. What it said stays in `place`, and only `in_progress` reads it. Refused or ValueError, before `send`:
    it cannot be asked; ValueError, when that is of the text."""
    TURNS[reader['harness']](cfg, text, place, send, reader)


def claude_turn(cfg, text, place, send, reader):
    """With Claude Code: its program, its model and its account's way are those of the being's own Claude adapter."""
    try:
        claude_memory_provider.dispatch(reader['adapter'], SYSTEM + 'Your reply is your whole answer, with its block.', text,
                                        place, output_tokens=OUTPUT_TOKENS, timeout=TURN_SECONDS, send=send)
    except NotPermitted:  # nothing went
        raise
    except claude_memory_provider.ClaudeTurnFailure as failed:
        raise Refused(failed.code) from None
    except Exception as error:  # noqa: BLE001 - the program, the model or the account's way did not serve
        raise Refused('reader_setup', f"the reader's program, model or account did not serve ({type(error).__name__})") from None


def codex_turn(cfg, text, place, send, reader):
    """With native Codex, as the capture worker's reader: its profile names the program, the catalog and the credential."""
    import bounded_native_turn
    from capturectl import digest
    from memory_models import BOUNDED_FORMATS
    try:
        review = json.loads(Path(sueno_watch.absolute_path(
            cfg.get('alerts_worker_profile'), 'config alerts_worker_profile')).read_text())['review']
        binary, catalog, credential = (sueno_watch.absolute_path(review[key], f'worker profile review.{key}')
                                       for key in ('binary', 'catalog', 'credential_file'))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused('no_reader', f'the worker profile names no native reader ({type(error).__name__})') from None
    [selected] = [name for name in BOUNDED_FORMATS if '-selected-' in name]  # the reader's own name for it
    request = dict(format=selected, source_scope='human-authorized-selected-context',
                   phase='capture', model='gpt-6.2-sol', reasoning_effort='low', output_token_limit=OUTPUT_TOKENS,
                   fresh_context=True, tools_allowed=False, native_memory_allowed=False,
                   response_schema=dict(type='object', required=['answer'], properties=dict(answer=dict(type='string'))),
                   messages=[dict(role='system', content=SYSTEM + '"answer" is your whole answer, with its block.'),
                             dict(role='user', content=text)])
    place.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = place / f'{digest(request)}.json'
    try:
        checkpoint(path, request)
        with codex_memory_provider.at_work(place):
            codex_memory_provider.dispatch(path, place, catalog, credential_file=credential, binary=binary, timeout=TURN_SECONDS, send=send)
    except NotPermitted:  # nothing went: the request stays where it is, and goes later
        raise
    except bounded_native_turn.BoundedTurnFailure as failed:
        code = failed.evidence.get('native_error') or failed.evidence['code']
        if code in codex_memory_provider.OF_THE_REQUEST:
            raise ValueError(f'it cannot be asked ({code})') from None
        raise Refused(code) from None
    except TimeoutError:
        raise Refused('timeout') from None
    except Exception as error:  # noqa: BLE001 - what the worker profile names did not serve
        raise Refused('reader_setup', f"the reader's program, catalog or credential did not serve ({type(error).__name__})") from None


TURNS = dict(codex=codex_turn, claude=claude_turn)  # by harness: the isolated turn that DMK has for each
SAID = dict(codex=codex_memory_provider.said, claude=claude_memory_provider.said)  # and what it left


def read_one(cfg, profile, part, wake, turn, place):
    """Give one part to its reader. NotPermitted: it may not be read now. ValueError and Refused: it could not be asked. After
    its text went, whatever this returns or raises says nothing: only `finish` does."""
    reader = reader_of(profile)
    try:
        question = harvest.file_question(profile['being'], part, text=whole_text(cfg, part))
    except NotPermitted:
        raise
    except (OSError, ValueError) as error:
        raise Refused('part_text_unreadable', type(error).__name__) from None

    def send(do):
        begin(profile, part, reader['harness'], wake)  # before the permission: between that one and the effect there is nothing
        try:
            return through(cfg, profile, 'give text to a reader', part, do, reader)
        except NotPermitted:  # it did not go
            close(profile)
            raise
    turn(cfg, question, place, send, reader)


def tidy(profile, waiting):
    """Delete what a turn that is over left: it has text. The place of the next turn of a part that waits is kept: what
    was prepared there and not sent goes on. It is never called while a turn is in progress."""
    keep = {(part['id'], str(part.get('turns', 0) + 1)) for part in waiting}
    for place in (folder(profile) / 'turns').glob('*/*'):
        if (place.parent.name, place.name) not in keep:
            shutil.rmtree(place, ignore_errors=True)
    for home in [*(folder(profile) / 'turns').glob('*'), folder(profile) / 'turns']:
        with contextlib.suppress(OSError):  # it has something that is kept
            home.rmdir()


def read_lane(cfg, profile, wake, guard, log, *, turn=None, clock=time.monotonic):
    """The parts that the sleep reads, at most PARTS_PER_SLEEP. Returns why it is held, or None. `guard` is asked before
    each part. What does not end as it should ends the lane for this sleep; and, once a text went, until `finish` can end it."""
    try:
        with alone(profile):
            return read_waiting(cfg, profile, wake, guard, log, turn or native_turn, clock)
    except Refused as busy:  # nothing else comes out as a Refused: each one of a part ends in it
        log.append(f'recovery: this sleep reads no part ({busy})')
        return None


def read_waiting(cfg, profile, wake, guard, log, turn, clock):
    """`read_lane`, for the only one that has the lane."""
    state = prepare(cfg, profile)
    left_over = finish(cfg, profile, state)  # of a sleep that did not end it
    if left_over and not left_over['ended']:  # the report says that it is switched off (`told`)
        if left_over['why']:
            log.append(f"recovery: the turn in progress could not be ended: {left_over['why']}")
        return None
    if left_over:
        log.append('recovery: an earlier sleep did not end a turn. Its answer was in its file: it is saved, and nobody was asked again')
    named, damaged = {spec['conversation'] for _, spec, _ in harvest.named_entries(profile)}, []
    waiting, answers = settle(profile, state, damaged)
    tidy(profile, waiting)
    if damaged:  # one of them may be the answer of a part that seems to wait
        stopped(state, wake, 'saved_answer_unreadable')
        save(profile, state)
        log.append(f'recovery: nothing read, {len(damaged)} saved answer(s) cannot be read, and nobody knows of which part')
        return None
    asked = requests_of(profile)
    # A Topic that the harvest does not ask any more gives its parts to the sleep, once no question about them waits. The part
    # that was refused goes last: when the reason is its own, the others are read before it.
    left = sorted((p for p in work(cfg, waiting) if p['reader'] == 'sleep' or p['conversation'] not in named and not asked.get(
        p['id'], (None,))[0]),
        key=lambda p: p.get('refused', 0))
    if not left:
        state.pop('stopped', None)
        save(profile, state)
        return None
    if wake == (state.get('stopped') or {}).get('wake'):
        save(profile, state)
        log.append(f"recovery: it stopped in this sleep ({in_order(state['stopped']['reasons'])[-1]}); the next one goes on")
        return None
    if harvest.quota_state(profile)['state'] == 'insufficient':
        stopped(state, wake, 'pool_below_minimum')
        save(profile, state)
        log.append('recovery: nothing read, the account pool is below its minimum')
        return None
    begun, read, tried = clock(), 0, 0
    spent = sum(p.get('wake') == wake for p in state['parts'])  # this sleep, when it was cut and started again
    for part in left:
        if part.get('wake') == wake:
            continue
        if spent >= PARTS_PER_SLEEP or clock() - begun > LANE_SECONDS:
            break
        held = guard('reading of a recovered part')
        if held:
            save(profile, state)
            return held
        spent, tried, before = spent + 1, tried + 1, dict(part)
        part.update(wake=wake, turns=part.get('turns', 0) + 1)  # the last sleep that took it up, and in how many
        save(profile, state)
        place, title = turn_of(profile, part['id'], part['turns']), f"{part['title']}, part {part['n']} of {part['of']} [{name_of(part)}]"
        why = Refused('nothing_was_asked')
        try:
            read_one(cfg, profile, part, wake, turn, place)
        except Exception as error:  # noqa: BLE001 - what it is worth, `finish` says
            why = error
        found = finish(cfg, profile, state)
        if found and found['ended']:
            read += 1
            continue
        if found:
            log.append(f'recovery: {title}: {words(found)}. No other part is read in this sleep')
            save(profile, state)
            return None
        if isinstance(why, NotPermitted):  # it goes back as it was, and it waits: nothing counts against it
            spent, tried = spent - 1, tried - 1
            part.clear()
            part.update(before)
            save(profile, state)
            log.append(f'recovery: {title} was not read: {why}')
            if why.stop:
                return str(why)
            continue
        shutil.rmtree(place, ignore_errors=True)
        if isinstance(why, ValueError):  # of its text: the others go on
            unusable(part, str(why)[:200])
            save(profile, state)
            log.append(f'recovery: {title}: {why}')
            continue
        code = why.code if isinstance(why, Refused) else type(why).__name__
        part['refused'] = part.get('refused', 0) + 1
        stopped(state, wake, code, part)
        log.append(f'recovery: it stopped at a refusal ({why if isinstance(why, Refused) else code}), at {title}; nothing was sent, nothing counts '
                   'against its part, and the next sleep goes on')
        break
    if tried and wake != (state.get('stopped') or {}).get('wake'):
        state.pop('stopped', None)
    save(profile, state)
    log.append(f'recovery: the sleep read {read} part(s)')
    settle(profile, state)
    return None


def unusable(part, why):
    """One turn about a part gave nothing, and that was of its text. The same turn is counted once."""
    part['tries'] = sorted({*part.get('tries', []), part['turns']})
    if len(part['tries']) >= TRIES:
        part['why'] = f"read {len(part['tries'])} times with no usable answer ({why})"


# ---- what is told -------------------------------------------------------

def warnings(cfg):
    """What somebody has to correct in sueno.json. It is said until they do, and it decides nothing."""
    return [f'{key} is in not_harvested with no reason: it is excluded all the same, and somebody has to write why'
            for key in permission.unexplained(cfg)]


def told(cfg, profile):
    """(the lines of this night, whether they say that it ended). From the saved records."""
    state, warned = load(profile), [f'recovery: {line}' for line in warnings(cfg)]
    if (found := in_progress(profile)) and not taken(profile):
        warned.append(f"recovery: it is switched off since {stamp(harvest.parse_time(found['at']))}, and no sleep reads a part. Of its last "
                      f'turn: {words(found)}. {way_out(found)}')
    if state is None or state.get('ended'):
        return warned, False
    left, answers = settle(profile, state)
    away = {p['id']: permission.part_excluded(cfg, p) for p in left}
    kept_away, left = [p for p in left if away[p['id']]], [p for p in left if not away[p['id']]]
    fresh = [done for a in answers.values() for done in a.get('applied', {}).values() if not done.get('told_at')]
    written = sum(done['action'] == 'add-text' for done in fresh)
    waiting = sum(len(a['items']) - len(set(a.get('consolidated', []))) for a in answers.values())
    lines = warned + [f"recovery: {len(answers)} of {len(state['parts'])} part(s) read, {len(left)} left; written now: {written} "
             f"memory(ies), {len(fresh) - written} other item(s)"
             + (f'; {waiting} item(s) not decided yet' if waiting else '')]
    able = harvest.eligibility(profile)
    held = {spec['conversation']: able[name] for _, spec, name in harvest.named_entries(profile) if able[name]}
    lines += [f'recovery: {title} answers for itself, and it cannot be asked: {held[key]}' for key, title in
              {p['conversation']: p['title'] for p in left if p['reader'] == 'topic' and p['conversation'] in held}.items()]
    lines += [f"recovery: what {one['title']} lived in the core before its first question is not exported: {one['why']}. "
              'Export again when it can be read' for one in state.get('not_yet') or []]
    lost_core = {p['id']: permission.core_lost(profile, p) for p in left}
    lines += [f"recovery: {p['title']}, part {p['n']} of {p['of']} [{name_of(p)}] waits: {lost_core[p['id']]}"
              for p in left if lost_core[p['id']]]
    lines += [f"recovery: {p['title']}, part {p['n']} of {p['of']} [{name_of(p)}] waits: its text is not whole. "
              '`harvest_recovery.py export --apply` gives it again, when its messages give the very same one'
              for p in left if not lost_core[p['id']] and condition(cfg, p) == 'damaged']
    lines += [f"recovery: the last export gave again {one['gave']} of the {one['cut']} part(s) of {one['title']} whose text is not "
              'whole. The others wait: what their messages give now is not the text that was cut'
              for one in state.get('short', {}).values()]
    if left:
        return lines, False
    lost, unknown = [p for p in state['parts'] if p.get('why')], sum(state.get('unknown_writers', {}).values())
    try:
        later = sum(p['messages'] for p in export(cfg, profile)[0]['parts'][len(state['parts']):])
        since = later and f'{later} message(s) written after the export of {stamp(harvest.parse_time(state["exported_at"]))}'
    except (OSError, ValueError, sqlite3.Error) as error:
        since = f'whatever was written after the export, which could not be looked at ({type(error).__name__})'

    out = [f"{p['title']}, part {p['n']} of {p['of']}: {p['why']} [{name_of(p)}]" for p in lost]
    out += [f"{one['title']}, {one['messages']} message(s): {one['why']} [{short_name(one['conversation'])}]"
            for one in state['left_out']]
    out += [f"{p['title']}, part {p['n']} of {p['of']}: not harvested, {away[p['id']]}" for p in kept_away]
    out += [f'{unknown} text(s) that came through a client, with nothing that says that the person wrote them'] * bool(unknown)
    out += [f"{state['outside']} message(s) of chats that recovery `chats` does not name, and nothing of them was read"] * bool(
        state.get('outside'))
    out += [f'{since}: `harvest_recovery.py export --apply` adds it'] * bool(since)
    lines.append(f"recovery ended: {len(answers)} part(s) of {len({a['destination'] for a in answers.values()})} "
                 'conversation(s) read. ' + ('Left out:' if out or state.get('not_yet') else 'Nothing was left out.'))
    lines += [f'left out: {line}' for line in out]
    if lost or state['left_out']:
        lines.append('to put one back: harvest_recovery.py again <what is between [ ]> --config <sueno.json>')
    if waiting:
        lines.append(f'{waiting} item(s) of it are not written, each one named here with why. To give one up: session_harvest.py '
                     'consolidate --apply --drop <request>#<item>')
    return lines, True


def end(profile, now):
    """The report that says it ended is written: it is not said again."""
    state = load(profile)
    state['ended'] = now.isoformat()
    save(profile, state)


# ---- by hand ------------------------------------------------------------

def named_parts(state, what, chosen):
    return [p for p in state['parts'] if chosen(p) and (what == p['conversation'] or what == short_name(p['conversation'])
                                                        or len(what) >= 8 and p['id'].startswith(what))]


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
        part.pop('tries', None)
        part['forgiven'] = asked.get(part['id'], (None, 0))[1]  # what counted until now does not count any more
    state.pop('ended', None)
    save(profile, state)
    return len(parts)


def leave_out(cfg, profile, what, why):
    """Leave one part out by hand. No other is touched: a name of several is refused."""
    state = load(profile) or dict(parts=[])
    left, asked = {p['id'] for p in settle(profile, state)[0]}, requests_of(profile)
    parts = named_parts(state, what, lambda p: p['id'] in left)
    if not parts:
        raise ValueError(f'no part that waits to be read is named {what}')
    if len(parts) > 1:
        raise ValueError(f"that is the name of {len(parts)} parts, and one is left out at a time: "
                         + ', '.join(f"{name_of(p)} (part {p['n']} of {p['of']})" for p in parts))
    if asked.get(parts[0]['id'], (None,))[0]:
        raise ValueError('its Topic has a question about it: it can be left out once that is over')
    parts[0]['why'] = why
    held = state.get('stopped') or {}
    if name_of(parts[0]) in held.get('parts', {}):
        held['parts'].pop(name_of(parts[0]))
    save(profile, state)
    return 1


def resume(cfg, profile, lose=False):
    """Let the lane go on after a turn that no sleep could end. First its answer is saved, if it left one; and with an answer that
    cannot be saved, or when nobody knows whether there is one, it is refused unless `lose`. Nothing else does it."""
    state = load(profile)
    found = finish(cfg, profile, state or dict(parts=[]))
    if found is None or state is None and not lose:
        raise ValueError('nothing exported' if found else 'it is not switched off')
    nobody_works(profile)
    if found['blocked'] and (lose or found['blocked'] == 'damaged' and found['answer'] == 'unreadable'):  # it is kept, with another name, and what the turn left is saved
        path = answer_of(profile, found['record']['part'])
        os.rename(path, path.with_name(f'{path.name}.damaged-{sueno_watch.now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}'))
        sync_directory(path.parent)
        found = finish(cfg, profile, state or dict(parts=[]))
    if not found['ended']:
        if found['answer'] not in ('saved', 'missing') and not lose:
            raise ValueError(f'it stays switched off: {words(found)}. Fix that and try again; or, to delete whatever there is of that '
                             'answer and ask for it again, resume --lose-the-answer')
        record = found['record']
        for part in state['parts'] if state and record and found['answer'] == 'missing' else []:
            if part['id'] == record['part'] and found['of_the_text']:
                unusable(part, found['why'])
            elif part['id'] == record['part']:
                part['refused'] = part.get('refused', 0) + 1
        if state:
            save(profile, state)  # before it is closed: a cut here leaves it switched off
        if is_there(record_of(profile)):
            close(profile)
        if record:
            shutil.rmtree(turn_of(profile, record['part'], record['turn']), ignore_errors=True)
    if state and state.pop('stopped', None):
        save(profile, state)
    return 0


def nobody_works(profile):
    """ValueError when the reader of any turn still works, or that cannot be known: also when the record cannot be read."""
    path = folder(profile) / 'turns'
    try:
        for part in sorted(os.listdir(path)) if is_there(path) else []:
            path = folder(profile) / 'turns' / part
            for turn in sorted(os.listdir(path)):
                path = folder(profile) / 'turns' / part / turn / claude_memory_provider.EVENTS
                if is_there(path) and claude_memory_provider.still_working(path.parent):
                    raise ValueError(f'it stays switched off: {claude_memory_provider.STILL_WORKING}. Try again when what has {path} open '
                                     'ends, or stop it')
    except OSError as error:
        raise ValueError(f'it stays switched off: nobody can tell whether its reader ended, {path} cannot be read ({type(error).__name__}). '
                         'Repair it, or move it away, and try again') from None


def off_now(profile):
    """For `status`: what switched the lane off, or None."""
    found = in_progress(profile)
    return found and dict(since=found['at'], part=found['record'] and found['record']['part'][:8], paid_by_use=found['paid'],
                          answer=found['answer'], reason=label(found), why=found['why'])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('export', 'status', 'again', 'leave-out', 'resume'))
    p.add_argument('what', nargs='?', help='again, leave-out: a part, or a conversation: the name in [ ] of the report, or its '
                                           'key (after `--` when it begins with a dash)')
    p.add_argument('--config', required=True)
    p.add_argument('--apply', action='store_true', help='export: write the parts')
    p.add_argument('--why', help='leave-out: the reason, which the report says')
    p.add_argument('--lose-the-answer', action='store_true', help='resume: also when the answer cannot be saved or read. It is '
                                                                 'deleted, and its text goes to a reader again')
    a = p.parse_args(argv)
    if (a.action in ('again', 'leave-out')) != bool(a.what) or (a.action == 'leave-out') != bool((a.why or '').strip()):
        p.error('again and leave-out take one part or conversation, and leave-out its --why')
    if a.lose_the_answer and a.action != 'resume':
        p.error('--lose-the-answer is only of resume')
    os.umask(0o077)
    import harvest_sueno
    made = 0
    try:
        cfg, profile, _ = harvest_sueno.load(a.config)
        for line in warnings(cfg):
            print(f'harvest_recovery: {line}', file=sys.stderr)
        if (a.apply or a.what or a.action == 'resume') and harvest_sueno.wake_of(cfg)[1]:
            raise ValueError('a sleep is running, and it writes the same state: try again when it ends')
        with alone(profile) if a.apply or a.what or a.action == 'resume' else contextlib.nullcontext():
            if a.action == 'export':
                state, made = export(cfg, profile, apply=a.apply)
            else:
                made = again(cfg, profile, a.what) if a.action == 'again' else \
                    leave_out(cfg, profile, a.what, a.why.strip()) if a.action == 'leave-out' else \
                    resume(cfg, profile, a.lose_the_answer) if a.action == 'resume' else 0
                state = load(profile)
    except (ValueError, OSError, sqlite3.Error, Refused) as error:
        print(f'harvest_recovery: {error}', file=sys.stderr)
        return 2
    if state is None:
        print(json.dumps(dict(state='nothing exported')))
        return 0
    answers = read_parts(profile)
    rows = defaultdict(lambda: dict(parts=0, read=0, left_out=0, messages=0, answers=0, chars=0))
    for part in state['parts']:
        row = rows[part['conversation']]
        row.update(title=part['title'], reader=part['reader'], parts=row['parts'] + 1, read=row['read'] + (part['id'] in answers),
                   left_out=row['left_out'] + bool(part.get('why')),
                   **{k: row[k] + part[k] for k in ('messages', 'answers', 'chars')})
    held = state.get('stopped')
    if held:
        held = dict(sleeps=held['sleeps'], times=held['times'], since=held['since'], reasons=in_order(held['reasons']), parts=[
            dict(part=name_of(p), title=p['title'], n=p['n'], of=p['of']) for p in state['parts'] if name_of(p) in held['parts']])
    print(json.dumps(dict(
        made=made, written=bool(a.apply and made or a.what), conversations=rows, left_out=state['left_out'],
        parts_left_out=[dict(part=name_of(p), title=p['title'], n=p['n'], why=p['why']) for p in state['parts'] if p.get('why')],
        not_exported=state.get('not_yet', []), not_given_again=state.get('short', {}), unknown_writers=state.get('unknown_writers', {}), outside=state.get('outside', 0), stopped=held,
        switched_off=off_now(profile), ended=state.get('ended')), ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
