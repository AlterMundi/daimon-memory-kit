"""What the others of the tribe published, read in the close of a being's day (day_close.py).

It is only the trigger, and it has no model. What reads another being is daimon-matrix's `source pull --member`: what arrives
lands in quarantine, signed by its author, and nothing of it is used by arriving.

What came is kept in one ledger of its own, and told from there by its number, whichever try of the close read it. Each member
is asked once in a day: that it is going to be is kept before, so one that was cut, or whose answer was lost, is said as not
known and is not asked again until the next day. Documented in docs/day-close.md.
"""
import datetime as dt
import json
import os
import re
import socket
import stat
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
from sueno_watch import absolute_path, now, write_json  # noqa: E402

READING_SECONDS = 15 * 60  # for all the members
MEMBER_SECONDS = 90        # daimon-matrix ends a reading by itself after 30, and its client waits 60
STARTS_IN = 20  # a body that has just started again takes connections after some 15 seconds
NEWS = 500   # kept: what is not told by then is still in quarantine
DAYS = 14
PLACE = 200  # characters of where a publication says it is from
REASONS = 5
CUT = 'cut'  # of a reading that is going, or that nobody ended
BEING = re.compile(r'dm:being:v1:[A-Za-z0-9_-]{43}')
CODE = re.compile(r'[a-z][a-z0-9_]{0,63}')


def check(tribe):
    """The `day.tribe` block of sueno.json."""
    from we_exchange import NAME, is_command
    if not isinstance(tribe, dict) or set(tribe) != {'command', 'key_file', 'members'}:
        raise ValueError('day.tribe takes command, key_file and members')
    if not is_command(tribe['command']) or not {'--client-config', '--socket'} <= set(tribe['command'][:-1]):
        raise ValueError('day.tribe.command must be a list, with its --socket and its --client-config')
    absolute_path(tribe['key_file'], 'config day.tribe.key_file')
    members = tribe['members']
    if not isinstance(members, dict) or not members or not all(
            NAME.fullmatch(name) and isinstance(ref, str) and BEING.fullmatch(ref) for name, ref in members.items()):
        raise ValueError('day.tribe.members must name who is read: {name of small letters: being reference}')


# --- the ledger

def ledger_file(cfg):
    return Path(cfg['watch']['state_dir']) / 'tribe.json'


def ledger(cfg):
    """news: what came, what is no longer offered and what could not be read, each with its number, for the report to tell
    once. days: of each day, how the asking of each member went. gone: by member and source, what its last whole reading said that is no longer offered: it says it each time."""
    try:
        return json.loads(ledger_file(cfg).read_text())
    except FileNotFoundError:  # any other error is not an empty ledger
        return dict(last=0, news=[], days={}, gone={})


# --- one member

def up(command):
    """Whether the body here takes connections. Nothing is sent, so this can be asked again while it starts."""
    path, until = command[command.index('--socket') + 1], time.monotonic() + STARTS_IN
    while True:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as body:
                body.settimeout(5)
                body.connect(path)
            return True
        except OSError:
            if time.monotonic() >= until:
                return False
        time.sleep(2)


def key_of(path):
    """The open key. One that is not a file could be waited for with no end."""
    key = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    if not stat.S_ISREG(os.fstat(key).st_mode):
        os.close(key)
        raise ValueError('key_not_a_file')
    return key


def ask(tribe, member, key):
    """What daimon-matrix says of one member."""
    from we_exchange import run_json
    answer = run_json([*tribe['command'], '--json', '--timeout', '60', '--capability-key-fd', str(key), 'source', 'pull',
                       '--member', member, '--operation-id', str(uuid.uuid4())], timeout=MEMBER_SECONDS, pass_fds=(key,))
    result = (answer.get('response') or {}).get('result')
    if not isinstance(result, dict) or result.get('state') not in ('own', 'read', 'in_part', 'not_read') \
            or result.get('member') != member:
        raise ValueError('its answer is not a reading')
    return result


def codes(reasons):
    """Reasons as they can be kept and said. One can come from the other being: what is not a code is not repeated."""
    found = sorted({reason if isinstance(reason, str) and CODE.fullmatch(reason) else 'other_reason'
                    for reason in reasons if reason is not None})
    return found[:REASONS]


def place(row):
    """Where a publication says that it is from. Its author wrote it: one line, and short."""
    said = ' '.join(''.join(c if c.isprintable() else ' ' for c in str(row['source_uri'])).split())
    return said if len(said) <= PLACE else said[:PLACE] + '…'


def new(book, name, kind, **more):
    book['last'] += 1
    book['news'].append(dict(n=book['last'], who=name, kind=kind, **more))


def taken(book, name, result):
    """Put in the ledger what is new in a reading."""
    if result['state'] == 'own':
        if result['reason']:
            new(book, name, 'not_served', reasons=codes([result['reason']]))
        if result['withheld']:
            new(book, name, 'withheld', count=len(result['withheld']), reasons=codes(row['reason'] for row in result['withheld']))
        return
    refused, gone = 0, book['gone'].setdefault(name, {})
    for source in result['sources']:
        for row in source['publications']:
            if row['outcome'] in ('admitted-to-quarantine', 'already-present'):
                new(book, name, 'came', place=place(row))
            else:
                refused += 1
        if source['not_offered'] is None:
            continue  # not read whole: what it had said before stands
        known, here = gone.get(source['source_id'], []), []
        for row in source['not_offered']:
            here.append(f"{row['publication_id']} {row['noticed_at_ms']}")
            if here[-1] not in known:
                seen = row['last_offered_at_ms']
                new(book, name, 'withdrawn' if row['change'] == 'withdrawn' else 'not_offered', place=place(row),
                    seen_at=seen and dt.datetime.fromtimestamp(seen / 1000, dt.timezone.utc).isoformat())
        gone[source['source_id']] = here
    if refused:
        new(book, name, 'refused', count=refused)
    if result['state'] != 'read':
        new(book, name, result['state'], reasons=codes([result['reason'], *(source['reason'] for source in result['sources'])]))


# --- the step

def read(cfg, tribe, day):
    """Ask each member that was not asked this day. What goes wrong with one holds neither the others nor what comes after."""
    until, file, book = time.monotonic() + READING_SECONDS, ledger_file(cfg), ledger(cfg)
    book['days'].setdefault(day, {})
    for name, member in tribe['members'].items():
        today = book['days'][day]
        if 'asked_at' in today.get(name, {}):
            continue

        def not_asked(why):
            today[name] = dict(state='not_read')
            new(book, name, 'not_read', reasons=codes([why]))
        try:
            if time.monotonic() + STARTS_IN + MEMBER_SECONDS > until:
                raise ValueError('no_time_left')
            key = key_of(tribe['key_file'])
        except (OSError, ValueError) as error:
            not_asked(str(error) if type(error) is ValueError else 'key_not_read')
            continue
        try:
            if not up(tribe['command']):
                not_asked('daemon_unavailable')
                continue
            today[name] = dict(state='unknown', asked_at=now().isoformat())
            new(book, name, 'unknown', reasons=[CUT])
            write_json(file, book)  # before it is asked: if this cannot be kept, it is not
            try:
                result, after = ask(tribe, member, key), json.loads(json.dumps(book))  # all of a reading is kept, or nothing
                after['news'].pop()
                taken(after, name, result)
                after['days'][day][name]['state'] = result['state']
                book = after
            except Exception as error:  # noqa: BLE001 - it may have brought something, and nobody knows what
                book['news'][-1]['reasons'] = codes([getattr(error, 'code', None) or 'no_answer'])
        finally:
            os.close(key)
        write_json(file, book)
    book['news'] = book['news'][-NEWS:]
    book['days'] = {day: book['days'][day] for day in sorted(book['days'])[-DAYS:]}
    book['gone'] = {name: book['gone'][name] for name in book['gone'] if name in tribe['members']}
    write_json(file, book)
    return summary(tribe, book['days'][day])


def summary(tribe, today):
    """How the reading of a day went: no text of anybody."""
    states = {name: today.get(name, {}).get('state', 'not_read') for name in tribe['members']}
    return dict(state='whole' if set(states.values()) <= {'own', 'read'} else 'not_whole', members=states)
