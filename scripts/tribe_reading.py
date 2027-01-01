#!/usr/bin/env python3
"""What the others of the tribe published, read in the close of a being's day.

  tribe_reading.py read < {state_dir, tribe, day}   ask each member that was not asked this day, and say how it went

It is only the trigger, and it has no model. What reads another being is daimon-matrix's `source pull --member`: what arrives
lands in quarantine, signed by its author, and nothing of it is used by arriving.

Its ledger says what this being did, and the quarantine has what came: one row for each being and day, with whole counts, how it
went. Which publications they were is asked there. A being is its reference everywhere; its name is for reading.
Each one is asked once in a day: that it is going to be is kept before, so a reading that was cut, or whose answer was lost, is
said as not known and is not asked again until the next day.

day_close.py runs it as a process of its own and ends it at READING_SECONDS, whatever it waits for. In docs/day-close.md.
"""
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
from sueno_watch import absolute_path, write_json  # noqa: E402

READING_SECONDS = 15 * 60  # for all the members: day_close.py ends this process then
MEMBER_SECONDS = 90        # daimon-matrix ends a reading by itself after 30, and its client waits 60
STARTS_IN = 20  # a body that has just started again takes connections after some 15 seconds
DAYS = 14    # after which the rows of a being that nobody was told are added up in one, with no detail
REASONS = 5
CUT = 'cut'  # of a reading that is going, or that nobody ended
TROUBLES = ('not_read', 'in_part', 'unknown', 'withheld', 'not_served')
NOT_SENT = ('no_time_left', 'key_not_read', 'daemon_unavailable')  # why nothing was asked: the next try of the day can
KINDS = ('came', 'withdrawn', 'not_offered', 'refused')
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
    if len(set(members.values())) < len(members):
        raise ValueError('day.tribe.members has one being under two names')


# --- the ledger

def ledger_file(state_dir):
    return Path(state_dir) / 'tribe.json'


def opened(path):
    """The descriptor of a file. What is not one could be waited for with no end."""
    found = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    if not stat.S_ISREG(os.fstat(found).st_mode):
        os.close(found)
        raise ValueError('not_a_file')
    return found


def read_file(path, default):
    try:
        with open(opened(path)) as file:
            return json.load(file)
    except FileNotFoundError:  # any other error is not an empty one
        return default


def ledger(state_dir):
    """rows: one for each being and day, from the oldest. `id` is of what the row says: the report keeps which ones it told, so
    it needs no order with this. gone: by being and source, until when its withdrawals are known, and how many there were."""
    return read_file(ledger_file(state_dir), dict(rows=[], gone={}))


def good(row):
    """Whether a row of the ledger is one. That nothing was asked has to be said by the whole row: if not, it was."""
    try:
        return (all(isinstance(row[key], str) and row[key] for key in ('id', 'ref', 'name', 'day', 'state'))
                and all(type(n) is int for n in (row['readings'], row['withheld'], *row['counts'].values()))
                and {*row['counts']} <= {*KINDS}
                and all(state in TROUBLES and type(one['times']) is int and all(isinstance(why, str) for why in one['reasons'])
                        for state, one in row['troubles'].items())
                and (row['asked'] is True or row['asked'] is False and row['state'] == 'not_read' and not row['counts']
                     and {*row['troubles']} == {'not_read'} and {*row['troubles']['not_read']['reasons']} <= {*NOT_SENT}))
    except (AttributeError, KeyError, TypeError):
        return False


def row_of(ref, name, day, asked=True):
    return dict(ref=ref, name=name, day=day, asked=asked, readings=1, counts={}, withheld=0, troubles={})


def put(book, row):
    """Keep the row of a being and day, in the place of the one that it had."""
    book['rows'] = [one for one in book['rows'] if (one['ref'], one['day']) != (row['ref'], row['day'])] + [
        dict(row, id=uuid.uuid4().hex)]


def added(rows):
    """Several rows of a being as one: for the report, and for what gets old untold."""
    total = dict(rows[-1], readings=sum(row['readings'] for row in rows), counts={}, troubles={},
                 withheld=next((row['withheld'] for row in reversed(rows) if row['withheld']), 0))  # the last that is known
    for kind in KINDS:
        count = sum(row['counts'].get(kind, 0) for row in rows)
        if count:
            total['counts'][kind] = count
    for row in rows:
        for state, one in row['troubles'].items():
            before = total['troubles'].get(state, dict(times=0, reasons=[]))
            total['troubles'][state] = dict(times=before['times'] + one['times'],
                                            reasons=sorted({*before['reasons'], *one['reasons']})[:REASONS])
    return total


def age(book, told):
    """Of the rows of more than DAYS days ago, take off the ones that were told (`told`, by id) and add up the others. The sum
    has the id of its newest row: a report that is being sent now, with all of them, tells it."""
    recent = sorted({row['day'] for row in book['rows']})[-DAYS:]
    old = [row for row in book['rows'] if row['day'] not in recent and row['id'] not in told]
    book['rows'] = [dict(added(rows), asked=True, day=min(row['day'] for row in rows)) for rows in by_being(old).values()] + [
        row for row in book['rows'] if row['day'] in recent]


def by_being(rows):
    found = {}
    for row in rows:
        found.setdefault(row['ref'], []).append(row)
    return found


# --- one member

def up(command):
    """Whether the body here takes connections. Nothing is sent, so this can be asked again while it starts."""
    path, until = command[command.index('--socket') + 1], time.monotonic() + STARTS_IN
    while (left := until - time.monotonic()) > 0:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as body:
                body.settimeout(min(5, left))
                body.connect(path)
            return True
        except OSError:
            time.sleep(min(2, max(0, until - time.monotonic())))
    return False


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


def taken(row, gone, result):
    """What a reading brought, in the row of its day. `gone` is what was known of that being's withdrawals."""
    reasons = [result['reason']]
    if result['state'] == 'own':
        row['withheld'] = len(result['withheld'])
        if row['withheld']:
            row['troubles']['withheld'] = dict(times=1, reasons=codes(one['reason'] for one in result['withheld']))
        if result['reason']:
            row['troubles']['not_served'] = dict(times=1, reasons=codes(reasons))
        return dict(row, state='own')

    def count(kind, n=1):
        row['counts'][kind] = row['counts'].get(kind, 0) + n
    for source in result['sources']:
        reasons.append(source['reason'])
        for one in source['publications']:
            count('came' if one['outcome'] in ('admitted-to-quarantine', 'already-present') else 'refused')
        if source['not_offered'] is None:
            continue  # not read whole: what was known stands
        # It says each time all that it no longer offers, each with when it was noticed.
        known = gone.get(source['source_id'], dict(until=0, count=0))
        old = [one for one in source['not_offered'] if one['noticed_at_ms'] <= known['until']]
        for one in source['not_offered']:
            if one['noticed_at_ms'] > known['until']:
                count('withdrawn' if one['change'] == 'withdrawn' else 'not_offered')
        if len(old) > known['count']:  # noticed since, by a clock that went back: which ones is not known
            count('not_offered', n=len(old) - known['count'])
        gone[source['source_id']] = dict(count=len(source['not_offered']), until=max(
            [known['until'], *(one['noticed_at_ms'] for one in source['not_offered'])]))
    if result['state'] != 'read':
        row['troubles'][result['state']] = dict(times=1, reasons=codes(reasons))
    return dict(row, state=result['state'])


# --- the step

def read(state_dir, tribe, day):
    """Ask each member that was not asked this day. What goes wrong with one does not hold the others."""
    until, file, book = time.monotonic() + READING_SECONDS, ledger_file(state_dir), ledger(state_dir)
    if not all(map(good, book['rows'])):  # it could be the one that says who was asked already
        raise ValueError('a row of the ledger is not one')
    for name, ref in tribe['members'].items():
        if any((row['ref'], row['day']) == (ref, day) and row['asked'] for row in book['rows']):
            continue

        def trouble(state, reason, asked=True):
            row = dict(row_of(ref, name, day, asked), state=state)
            row['troubles'][state] = dict(times=1, reasons=codes([reason]))
            return row
        try:
            if time.monotonic() + STARTS_IN + MEMBER_SECONDS > until:
                raise ValueError('no_time_left')
            key = opened(tribe['key_file'])
        except (OSError, ValueError) as error:
            put(book, trouble('not_read', str(error) if 'time' in str(error) else 'key_not_read', asked=False))
            continue
        try:
            if not up(tribe['command']):
                put(book, trouble('not_read', 'daemon_unavailable', asked=False))
                continue
            put(book, trouble('unknown', CUT))
            write_json(file, book)  # before it is asked: if this cannot be kept, it is not
            try:
                gone = json.loads(json.dumps(book['gone'].get(ref, {})))  # all of a reading is kept, or nothing
                row = taken(row_of(ref, name, day), gone, ask(tribe, ref, key))
                book['gone'][ref] = gone
            except Exception as error:  # noqa: BLE001 - it may have brought something, and nobody knows what
                row = trouble('unknown', getattr(error, 'code', None) or 'no_answer')
            put(book, row)
        finally:
            os.close(key)
        write_json(file, book)
    try:
        age(book, set(read_file(Path(state_dir) / 'daily-report.json', {}).get('tribe', [])))
    except (OSError, ValueError, AttributeError, TypeError):
        pass  # what was told is not known, so nothing gets old
    write_json(file, book)
    return summary(tribe, book, day)


def summary(tribe, book, day):
    """How the reading of a day went: no text of anybody."""
    found = {row['ref']: row['state'] for row in book['rows'] if row['day'] == day}
    states = {name: found.get(ref, 'not_read') for name, ref in tribe['members'].items()}
    return dict(state='whole' if set(states.values()) <= {'own', 'read'} else 'not_whole', members=states)


if __name__ == '__main__':
    if sys.argv[1:] != ['read']:
        sys.exit(__doc__)
    os.umask(0o077)
    asked = json.load(sys.stdin)
    print(json.dumps(read(asked['state_dir'], asked['tribe'], asked['day'])))
