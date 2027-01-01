#!/usr/bin/env python3
"""The bodies of one being keep each other up to date: once a day, each one brings what the others have and it does not.

  we_exchange.py run    --config we.json [--tries N]   bring and write now; the daily timer does it with three tries
  we_exchange.py status --config we.json               the last whole exchange with each body; no text

It is only the trigger. What moves the signed events is daimon-matrix's `sync peer-pull`; what exports, recognizes and
writes memories is same_being_sync. For each of the other bodies, first the events and then the memory, page by page until
there is no more. Nobody pushes, no model runs and nobody is woken.

What another body of this being lived is this being's, so it is written as it arrives, with the body that lived it and its
date. Nothing is overwritten: what both bodies changed stays in its two versions, and keeps nothing else waiting. What
changes how a body acts (skills, instructions, settings) is never applied here: only memories are written, and the signed
events stay as received.

There is no list of what is left to do. Each run asks from what this memory has, so one that was cut, or a record that was
refused, is simply asked for again by the next one.

Told by age: TOLD_AFTER without a whole exchange with a body, or with the recovery point of these writes still open.
A try that fails is only in the output: that another body does not answer today is normal. Told at once: a body here that
its being retired, and a change of the being's signed list of bodies that could not be applied. Documented in
docs/we-exchange.md.
"""
import argparse
import collections
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import same_being_sync as sync  # noqa: E402
from sueno_watch import absolute_path, iso_time, now, read_json, write_json  # noqa: E402

# One number of the kit. A closed laptop, a weekend or a short trip are normal. The bodies' credentials are given for 30
# days: a week leaves three to repair it.
TOLD_AFTER = dt.timedelta(days=7)
BETWEEN_TRIES = 600      # a machine that has just started may not have its network yet
PAGE_SECONDS = 120
WRITER_SECONDS = 600
EVENTS_PER_PAGE = 128
RESTART_STEP, RESTART_SECONDS = 10, 120  # a body that applies its being's new list of bodies restarts: how often it is
# asked meanwhile, and how long in all, with what the asking takes
NAME = re.compile(r'[a-z0-9][a-z0-9.-]{0,62}')  # one that the notice can say (provider_status.SAFE_SOURCE)


# --- configuration and state

def load(path):
    """Everything of one being is in this file and in the ones that it names."""
    we = json.loads(Path(absolute_path(path, 'cli --config')).read_text())
    if not isinstance(we, dict) or set(we) - {'state_dir', 'binding', 'backup_config', 'legacy', 'alerts_worker_profile', 'bodies'}:
        raise ValueError('state_dir, binding, backup_config, legacy, alerts_worker_profile and bodies are all it takes')
    absolute_path(we.get('state_dir'), 'config state_dir')
    if we.get('alerts_worker_profile') is not None:
        absolute_path(we['alerts_worker_profile'], 'config alerts_worker_profile')
    if not isinstance(we.get('bodies'), dict) or not we['bodies']:
        raise ValueError('bodies must name the other bodies of this being')
    for name, body in we['bodies'].items():
        if not NAME.fullmatch(name):
            raise ValueError('a body has a name of small letters, digits, `.` and `-`')
        if not isinstance(body, dict) or not body or set(body) - {'events', 'memory'}:
            raise ValueError(f'bodies.{name}: events, memory or both')
        if not isinstance(body.get('events', [{}]), list) or body.get('events') == []:
            raise ValueError(f'bodies.{name}.events must name whose events it brings')  # or it would be whole with no exchange
        for lane in body.get('events', []):
            if (not {'command', 'key_file', 'target'} <= set(lane) <= {'command', 'key_file', 'target', 'retired_file'}
                    or not is_command(lane['command']) or '--client-config' not in lane['command'][:-1]):
                raise ValueError(f'bodies.{name}.events: command (with its --client-config), key_file and target in each')
            for key in ('key_file', 'retired_file'):
                if key in lane:
                    absolute_path(lane[key], f'config bodies.{name} {key}')
        if 'memory' in body and not is_command(body['memory']):
            raise ValueError(f'bodies.{name}.memory must be the command that serves its memory, as a list')
    if not isinstance(we.get('legacy', []), list):
        raise ValueError('legacy must be the options of same_being_sync, as a list')
    if any('memory' in body for body in we['bodies'].values()):
        for key in ('binding', 'backup_config'):
            absolute_path(we.get(key), f'config {key}')
    return we


def is_command(value):
    return isinstance(value, list) and value and all(isinstance(part, str) and part for part in value)


def state_file(we):
    return Path(we['state_dir']) / 'we.json'


def load_state(we):
    """bodies: since when each is configured, and when it was last tried and last brought whole. checkpoint: the recovery
    point that was open when a run was cut. retired: the signed bodies here that their being retired, and since when.
    refused: by lane, the changes of the being's list of bodies that could not be applied. clients: the body that each
    client was last seen to be."""
    return dict(dict(bodies={}, checkpoint=None, retired={}, refused={}, clients={}), **read_json(state_file(we), {}))


@contextlib.contextmanager
def alone(we):
    """One at a time: a run by hand and the timer's never write at once."""
    Path(we['state_dir']).mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(Path(we['state_dir']) / '.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('another run is exchanging with the other bodies now') from None
        yield


def database(we):
    return absolute_path(json.loads(Path(we['backup_config']).read_text())['database'], 'backup_config database')


# --- commands

class Refused(ValueError):
    """daimon-matrix answered, and it was no. `code` is one of its fixed ones; `body`, the signed body here that asked."""
    body = None

    def __init__(self, code):
        super().__init__(f'refused: {code}')
        self.code = code


class EnrolledAgain(ValueError):
    """The client was replaced by another body's while it asked: nobody can say which of the two was refused."""

    def __init__(self):
        super().__init__('the body here was enrolled again while it asked')


def run_json(command, *, timeout, **how):
    """The JSON a command answers. Whatever it wrote besides is never repeated: it may be a memory."""
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout, **how)
    except subprocess.TimeoutExpired:
        raise ValueError('it did not answer in time') from None
    except OSError as error:
        raise ValueError(f'it could not be called ({type(error).__name__})') from None
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        answer = None
    error = (answer.get('response') or {}).get('error') if isinstance(answer, dict) else None
    if isinstance(error, dict) and re.fullmatch(r'[a-z_]{1,64}', str(error.get('code'))):
        raise Refused(error['code'])
    if done.returncode or not isinstance(answer, dict):
        raise ValueError(f'it ended with code {done.returncode} and no answer that can be read')
    return answer


def call(we, script, *args):
    """One of this release's own commands, on the memory of `backup_config`."""
    path = database(we)
    env = {key: value for key, value in os.environ.items() if not key.startswith(('HMK_', 'HERMES_', 'AGENT_MEMORY_'))}
    env.update(HMK_DB_PATH=path, HMK_AGENT_MEMORY_BASE=os.path.dirname(path))
    return run_json([sys.executable, '-B', str(Path(__file__).resolve().parent / script), *args], env=env,
                    timeout=WRITER_SECONDS)


def said(error):
    """What went wrong, with nothing that a memory or a private path could be in."""
    return str(error) if type(error) in (ValueError, Refused, EnrolledAgain) else type(error).__name__


# --- the events

# The being's signed list of bodies had a change that was not applied: a chain that does not link or has a bad signature, one
# that names a body without its address, one that could not be kept on the disk. Nothing changed, and it needs somebody.
NOT_APPLIED = ('authority_chain_rejected', 'authority_update_needs_endpoint', 'authority_update_not_retained')


def own_body(lane):
    """The signed body here that a lane pulls for, as its client says now. One that is enrolled again is another."""
    try:
        mine = json.loads(Path(client_of(lane)).read_text())['expected_server']['embodiment_id']
        return mine if isinstance(mine, str) and mine else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def lanes(we):
    return [lane for body in we['bodies'].values() for lane in body.get('events', [])]


def client_of(lane):
    return lane['command'][lane['command'].index('--client-config') + 1]


def known_body(state, lane):
    """The same, and while its client cannot be read, the last one that it was: only a new enrolment that is seen changes
    what is known of a lane."""
    mine = own_body(lane)
    if mine:
        state['clients'][client_of(lane)] = mine
    return mine or state['clients'].get(client_of(lane))


def retired(state, lane):
    return known_body(state, lane) in state['retired']


def left_a_note(lane, mine):
    """Whether `mine` learned of its retirement in another way (a message, a pull by hand): it does not start again, and
    its service left that written once."""
    try:
        note = json.loads(Path(lane['retired_file']).read_text())
        return note['event'] == 'embodiment_retired' and note['embodiment_id'] == mine is not None
    except (OSError, ValueError, KeyError, TypeError):
        return False


def lane_key(mine, lane):
    return f"{mine} {lane['target']}"


def left(state, body):
    """Whether every signed body here that pulls from this one was retired: then nothing more is asked of it."""
    return bool(body.get('events')) and all(retired(state, lane) for lane in body['events'])


def page_of_events(lane, seconds=PAGE_SECONDS):
    """A new request ID for each page: it starts from what that ledger has by then. A refusal is of the body that asked, and
    the client can be replaced in place at any moment."""
    mine = own_body(lane)
    try:
        with open(lane['key_file'], 'rb') as key:
            answer = run_json([*lane['command'], '--json', '--timeout', '60', '--capability-key-fd', str(key.fileno()),
                               'sync', 'peer-pull', '--sync-request-id', str(uuid.uuid4()), '--target-embodiment-id',
                               lane['target'], '--limit', str(EVENTS_PER_PAGE)],
                              timeout=seconds, pass_fds=(key.fileno(),))
    except Refused as refusal:
        if own_body(lane) != mine:
            raise EnrolledAgain from None
        refusal.body = mine
        raise
    result = (answer.get('response') or {}).get('result') or {}
    if type(result.get('more')) is not bool or type(result.get('events')) is not int:
        raise ValueError('its answer is not a page of events')
    return result


def page_after_restart(lane):
    """The body here received a newer signed list of its being's bodies, and restarts by itself to apply it. Meanwhile it
    does not answer, and that is no failure. It is asked until it answers, for RESTART_SECONDS in all; a second
    refusal is final."""
    end = time.monotonic() + RESTART_SECONDS
    while (left := end - time.monotonic()) > 0:
        time.sleep(min(RESTART_STEP, left))
        left = end - time.monotonic()
        if left <= 0:
            break
        try:
            return page_of_events(lane, min(PAGE_SECONDS, left))
        except Refused:
            raise
        except ValueError:
            pass
    raise ValueError('this body did not come back after it received the new list of bodies')


def pull_events(lane):
    """The signed events of one body, page by page, into the ledger of the one whose client this is. They are added and
    adopt nothing (daimon-matrix)."""
    count, restarted, again = 0, False, False
    while True:
        try:
            result = page_of_events(lane)
        except Refused as refusal:
            if restarted or refusal.code != 'authority_update_pending':
                raise
            result, restarted = page_after_restart(lane), True
        except EnrolledAgain:
            if again:
                raise
            again = True
            continue
        count += result['events']
        if not result['more']:
            return count
        if not result['events']:
            raise ValueError('it says that there is more and gives none')


# --- the memory

def pull_memory(we, state, command, found):
    """Bring and write what one body has and this memory does not. `found` counts it, also when it is cut."""
    me, after = sync.binding(json.loads(Path(we['binding']).read_text())), 0
    known = sync.inventory(database(we), me)
    origins, content = set(known['origins']), known['content']
    while True:
        packet = run_json(command, timeout=PAGE_SECONDS, input=sync.wire(dict(
            after=after, known=sorted(origins), known_content=content)))
        with closing(sqlite3.connect(Path(database(we)).as_uri() + '?mode=ro', uri=True)) as con:
            con.row_factory = sqlite3.Row
            sync._validate_packet(packet, me, con=con)
            records = [entry for entry in packet['records'] if not sync.already_lived(con, entry['document'])]
            links = [edge for edge in packet['links'] if not sync.table(con, 'dmk_sync_edges') or not con.execute(
                'SELECT 1 FROM dmk_sync_edges WHERE edge_hash=?', (sync.digest(edge),)).fetchone()]
        for reason in (omitted.get('reason') for omitted in packet['omissions']):
            if reason != sync.SIGNED:  # that one comes with the signed events
                found['omitted'][str(reason)] += 1
        if records or links:
            if not state['checkpoint']:  # kept before the first write: a run that was cut goes on with the same one
                state['checkpoint'] = dict(operation='we-' + str(uuid.uuid4()), at=now().isoformat())
                write_json(state_file(we), state)
            checkpoint = state['checkpoint']['operation']
            call(we, 'backupctl.py', 'begin', '--profile', we['backup_config'], '--operation', checkpoint,
                 '--reason', 'Before selected same-being integration ' + checkpoint)
            apply(we, dict(packet, links=links, omissions=[]), records, checkpoint, found)
        if not packet['more']:
            return
        if packet['cursor'] <= after:
            raise ValueError('it says that there is more and does not go on')
        after = packet['cursor']


def apply(we, packet, records, checkpoint, found):
    """Write a page by same_being_sync. It is written whole or not at all, so one that is refused is halved until the
    record that is refused is alone, and the links go last by themselves: it keeps nothing else out, and the next run asks
    for it again. A link to a record that is not here waits in the memory, as same_being_sync keeps it."""
    references = {ref['sha256'] for entry in records for ref in sync._references(entry['document'])}
    part = dict(packet, records=records, content=[c for c in packet['content'] if c['sha256'] in references])
    key = sync.digest(part)
    path = Path(we['state_dir']) / f'packet-{hashlib.sha256(key.encode()).hexdigest()[:16]}.tmp'
    path.unlink(missing_ok=True)
    sync.write_private(path, part)
    try:
        done = call(we, 'same_being_sync.py', 'apply', '--binding', we['binding'], '--packet', str(path), '--packet-sha256',
                    key, '--operation', 'we-' + key, '--backup-config', we['backup_config'], '--checkpoint-operation',
                    checkpoint, *we.get('legacy', []))
        found['written'] += done['imported']
        return
    except ValueError:
        if len(records) + bool(packet['links']) < 2:
            found['refused'] += 1
            return
    finally:
        path.unlink(missing_ok=True)
    half, unlinked = (len(records) + 1) // 2, dict(packet, links=[])
    for some in (records[:half], records[half:]):
        if some:
            apply(we, unlinked, some, checkpoint, found)
    if packet['links']:
        apply(we, packet, [], checkpoint, found)


# --- one run

def exchange(we, names):
    """Bring everything of the bodies in `names`. Returns (what to say of each, the ones that were not whole)."""
    lines, not_whole = [], []
    with alone(we):
        for rest in Path(we['state_dir']).glob('packet-*.tmp'):  # of a run that was killed: it is asked for again
            rest.unlink()
        state = load_state(we)
        seen = dict(state['clients'])
        for lane in lanes(we):
            known_body(state, lane)
        if state['clients'] != seen:  # kept also when nothing is asked: its client may not be there the next time
            write_json(state_file(we), state)
        for name in names:
            body, whole, brought = we['bodies'][name], True, []
            if left(state, body):
                lines.append(f'{name}: nothing is asked, the body here that did was retired by its being')
                continue
            if body.get('events'):
                count, failed = 0, []
                for lane in body['events']:
                    if retired(state, lane):
                        continue
                    try:
                        count += pull_events(lane)
                        if state['refused'].pop(lane_key(known_body(state, lane), lane), None):
                            changed(we, state, lines)
                    except Exception as error:  # noqa: BLE001 - said, and the rest goes on
                        code = getattr(error, 'code', None)
                        mine = known_body(state, lane)  # also kept: it may have been enrolled again since it was looked at
                        mine = error.body if code else mine
                        if mine and (code == 'embodiment_retired' or left_a_note(lane, mine)):  # proved by its own service
                            state['retired'][mine] = now().isoformat()
                            changed(we, state, lines)
                            brought.append('a body here was retired by its being and asks no more')
                            continue
                        failed.append(said(error))
                        if mine and code in NOT_APPLIED and (state['refused'].get(lane_key(mine, lane)) or {}).get('code') != code:
                            state['refused'][lane_key(mine, lane)] = dict(code=code, since=now().isoformat())
                            changed(we, state, lines)
                brought.append(f'{count} new events' + (
                    f", {len(failed)} of {len(body['events'])} not brought whole ({'; '.join(sorted(set(failed)))})" if failed else ''))
                whole = not failed
            if left(state, body):  # just now: what it is not part of any more brings no memory either
                lines.append(f"{name}: {', '.join(brought)}")
                continue
            if 'memory' in body:
                found, cut = dict(written=0, refused=0, omitted=collections.Counter()), ''
                try:
                    pull_memory(we, state, body['memory'], found)
                except Exception as error:  # noqa: BLE001
                    cut = f', not brought whole ({said(error)})'
                brought.append(f"{found['written']} new records" + (
                    f", {found['refused']} refused by same_being_sync" if found['refused'] else '') + ''.join(
                    f', {count} too large to be sent' if reason == sync.TOO_LARGE else
                    f', {count} that it could not give ({reason})' for reason, count in sorted(found['omitted'].items())) + cut)
                whole = whole and not cut and not found['refused'] and not found['omitted']
            at = now().isoformat()
            record = state['bodies'].setdefault(name, dict(since=at))
            record.update(tried_at=at, **(dict(good_at=at) if whole else {}))
            write_json(state_file(we), state)
            if not whole:
                not_whole.append(name)
            lines.append(f"{name}: {', '.join(brought)}" + (
                '' if whole else f". Last whole exchange: {record.get('good_at', 'never')[:16]}"))
        if state['checkpoint']:
            try:
                call(we, 'backupctl.py', 'complete', '--profile', we['backup_config'], '--operation',
                     state['checkpoint']['operation'], '--reason', 'The exchange with the other bodies was written')
                write_json(state_file(we), dict(state, checkpoint=None))
            except (OSError, ValueError) as error:  # what was written is written; the next run closes it
                lines.append(f'the recovery point of this run stays open ({said(error)})')
    return lines, not_whole


def changed(we, state, lines):
    """What the signed list of bodies did to one here is kept and told in that moment: what comes after it can take long, or
    end it. If it cannot be told now, the end of the run tells what is still so."""
    write_json(state_file(we), state)
    try:
        tell_bodies(we, state)
    except Exception as error:  # noqa: BLE001 - said, and the exchange goes on
        lines.append(f'a notice could not be given yet ({said(error)})')


def notice(kind, since, source, of, **more):
    return dict(dict(state=kind, count=0, source=source, since=iso_time(since).astimezone(dt.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ'), request=str(uuid.uuid5(uuid.NAMESPACE_URL, f'we-exchange:{of}'))), **more)


def tell_as(we, part, notices):
    """Make the open notices of this part exactly these. Returns how many."""
    if we.get('alerts_worker_profile'):
        from provider_status import tell_worker
        tell_worker(we['alerts_worker_profile'], f"we-exchange:{Path(we['state_dir']).resolve()}{part}", notices)
    return len(notices)


def tell_bodies(we, state):
    """Which bodies here were retired, and which changes of the being's list were not applied: at once, and once for each
    body here however many others it pulls from."""
    here = {}
    for lane in lanes(we):
        mine = known_body(state, lane)
        refused = state['refused'].get(lane_key(mine, lane))
        if mine in state['retired']:
            here[mine] = notice('retired', state['retired'][mine], mine, mine)
        elif refused:
            here.setdefault((mine, refused['code']), notice('not_applied', refused['since'], mine, f"{mine}:{refused['code']}",
                                                            error=refused['code']))
    return tell_as(we, ':bodies', list(here.values()))


def tell(we):
    """Make the alerts say exactly what is so at the end of a run: besides tell_bodies, the bodies that have had no whole
    exchange for TOLD_AFTER, and a recovery point that has been open for as long. These wait for the last try."""
    state, notices = load_state(we), []
    for name, body in we['bodies'].items():
        if left(state, body):  # its retirement is what is told
            continue
        record = state['bodies'].get(name) or {}
        since = record.get('good_at') or record.get('since')
        if since and now() - iso_time(since) >= TOLD_AFTER:
            notices.append(notice('no_exchange', since, name, f"{we['state_dir']}:{name}"))
    if state['checkpoint'] and now() - iso_time(state['checkpoint']['at']) >= TOLD_AFTER:
        notices.append(notice('open_checkpoint', state['checkpoint']['at'], None, None,
                              request=state['checkpoint']['operation'].removeprefix('we-')))
    count = tell_bodies(we, state) + tell_as(we, '', notices)
    if not count:
        return ''
    return f'{count} open' + ('' if we.get('alerts_worker_profile') else
                              ', told nowhere: the configuration names no alerts_worker_profile')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('run', 'status'))
    p.add_argument('--config', required=True)
    p.add_argument('--tries', type=int, default=1, help='how many times a body that was not brought whole is tried, '
                   f'{BETWEEN_TRIES // 60} minutes apart')
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        we = load(a.config)
        if a.action == 'status':
            state = load_state(we)
            print(json.dumps({name: state['bodies'].get(name) for name in we['bodies']}))
            return 0
        names = list(we['bodies'])
        for left in range(max(1, a.tries) - 1, -1, -1):
            lines, names = exchange(we, names)
            print('\n'.join(f'/we {line}' for line in lines), flush=True)
            if not names or not left:
                break
            time.sleep(BETWEEN_TRIES)
        notices = tell(we)
        if notices:
            print(f'notices: {notices}')
        return 0
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        print(f'we_exchange: {said(error)}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
