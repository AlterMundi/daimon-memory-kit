"""What the others of the tribe published, read in the close of a being's day (day_close.py).

It is only the trigger, and it has no model. What reads another being is daimon-matrix's `source pull --member`: what arrives
lands in quarantine, signed by its author, and nothing of it is used by arriving. Each member is asked once in a run; one that
does not answer is told, and the next day asks again. Documented in docs/day-close.md.
"""
import datetime as dt
import json
import re
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
from sueno_watch import absolute_path, iso_time, now  # noqa: E402

READING_SECONDS = 15 * 60  # for all the members, and what goes out after them
MEMBER_SECONDS = 90        # daimon-matrix ends a reading by itself after 30, and its client waits 60
NOT_UP = 'it ended with code 4 '  # of daimon-matrix's client: the body here did not answer it
STARTS_IN = 20  # a body that has just started again answers after some 15 seconds
KEPT = 12    # of a member, the ones named in the record of the day: the rest is counted
PLACE = 200  # characters of where a publication says it is from
BEING = re.compile(r'dm:being:v1:[A-Za-z0-9_-]{43}')


def check(tribe):
    """The `day.tribe` block of sueno.json."""
    from we_exchange import NAME, is_command
    if not isinstance(tribe, dict) or set(tribe) != {'command', 'key_file', 'members'}:
        raise ValueError('day.tribe takes command, key_file and members')
    if not is_command(tribe['command']) or '--client-config' not in tribe['command'][:-1]:
        raise ValueError('day.tribe.command must be a list, with its --client-config')
    absolute_path(tribe['key_file'], 'config day.tribe.key_file')
    members = tribe['members']
    if not isinstance(members, dict) or not members or not all(
            NAME.fullmatch(name) and isinstance(ref, str) and BEING.fullmatch(ref) for name, ref in members.items()):
        raise ValueError('day.tribe.members must name who is read: {name of small letters: being reference}')


def ask(tribe, member):
    """What daimon-matrix says of one member. The operation is new each time: what was had already, it recognizes."""
    from we_exchange import run_json
    with open(tribe['key_file'], 'rb') as key:
        answer = run_json([*tribe['command'], '--json', '--timeout', '60', '--capability-key-fd', str(key.fileno()),
                           'source', 'pull', '--member', member, '--operation-id', str(uuid.uuid4())],
                          timeout=MEMBER_SECONDS, pass_fds=(key.fileno(),))
    result = (answer.get('response') or {}).get('result')
    if not isinstance(result, dict) or result.get('state') not in ('own', 'read', 'in_part', 'not_read') \
            or result.get('member') != member:
        raise ValueError('its answer is not a reading')
    return result


def place(row):
    """Where a publication says that it is from. Its author wrote it: one line, and short."""
    said = ' '.join(''.join(c if c.isprintable() else ' ' for c in str(row['source_uri'])).split())
    return said if len(said) <= PLACE else said[:PLACE] + '…'


def day(at_ms):
    return at_ms and dt.datetime.fromtimestamp(at_ms / 1000, dt.timezone.utc).isoformat()


def told(result, since):
    """What is new in a reading. What is no longer offered comes each time: it is new if it was noticed after `since`, when
    this member was asked the last time that it is known what came of it."""
    if result['state'] == 'own':
        why = [row['reason'] for row in result['withheld']]
        return dict(state='own', reason=result['reason'], withheld={reason: why.count(reason) for reason in sorted(set(why))})
    came, gone, refused = [], [], 0
    for source in result['sources']:
        for row in source['publications']:
            if row['outcome'] in ('admitted-to-quarantine', 'already-present'):
                came.append(place(row))
            else:
                refused += 1
        for row in source['not_offered'] or []:
            if since is None or row['noticed_at_ms'] >= iso_time(since).timestamp() * 1000:
                gone.append(dict(place=place(row), withdrawn=row['change'] == 'withdrawn',
                                 seen_at=day(row['last_offered_at_ms'])))
    reasons = {result['reason'], *(source['reason'] for source in result['sources'])} - {None}
    return dict(state=result['state'], reasons=sorted(reasons), came=came[:KEPT], came_all=len(came), refused=refused,
                gone=gone[:KEPT], gone_all=len(gone))


def last_known(days, name):
    """When this member was asked the last time that an answer came, of the days that are kept."""
    return max((one['asked_at'] for every in days.values() for trying in every.values()
                for one in [trying.get('tribe', {}).get('members', {}).get(name, {})]
                if one.get('state') in ('read', 'in_part')), default=None, key=iso_time)


def ask_when_up(tribe, member):
    """Ask, and once more if the body here refused the connection at once: it may be starting. One that took long is not asked
    again, for it may have been reading."""
    began = time.monotonic()
    try:
        return ask(tribe, member)
    except ValueError as error:
        if not str(error).startswith(NOT_UP) or time.monotonic() - began > STARTS_IN:
            raise
    time.sleep(STARTS_IN)
    try:
        return ask(tribe, member)
    except ValueError as error:
        if str(error).startswith(NOT_UP):
            raise ValueError('daemon_unavailable') from None
        raise


def read(tribe, days):
    """Ask each member. Whatever goes wrong with one holds neither the others nor what comes after."""
    until, members = time.monotonic() + READING_SECONDS, {}
    for name, member in tribe['members'].items():
        asked_at = now().isoformat()
        if time.monotonic() + 2 * STARTS_IN + MEMBER_SECONDS > until:
            members[name] = dict(state='not_read', reasons=['no_time_left'])
            continue
        try:
            members[name] = dict(told(ask_when_up(tribe, member), last_known(days, name)), asked_at=asked_at)
        except Exception as error:  # noqa: BLE001 - said, and the rest goes on. It may have brought something
            members[name] = dict(state='unknown', reasons=[getattr(error, 'code', None) or (
                str(error) if type(error) is ValueError else type(error).__name__)], asked_at=asked_at)
    whole = all(one['state'] in ('own', 'read') for one in members.values())
    return dict(state='whole' if whole else 'not_whole', ended_at=now().isoformat(), members=members)

