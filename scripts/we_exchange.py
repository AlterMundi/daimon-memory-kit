#!/usr/bin/env python3
"""The bodies of one being keep each other up to date: what a sleep does about /we when `sueno.json` has a `we` block.

  we_exchange.py status --config sueno.json            the last whole exchange with each body, and what waits; no text
  we_exchange.py pull   --config sueno.json            bring now what the other bodies have (what a sleep does at its end)
  we_exchange.py show   --config sueno.json --n N      the whole record that the open question names N

It is only the trigger. What moves the signed events is daimon-matrix's `sync peer-pull`; what exports, recognizes and
writes memories is same_being_sync. Three steps, none of them in the hands of the other body:

- `pull`, when a sleep has ended: this body asks each of the others for what is new, first the events, then the memory,
  until there is no more. Nobody pushes and nobody is woken: a laptop that was closed catches up in its next sleep.
  What arrives is kept apart (`arrived/`). Nothing of it is in memory yet;
- `ask`, in a later sleep: one conversation of this being is asked what it takes and what it leaves;
- `settle`, in the sleep after that: what it took is written. Nothing is overwritten: a record that both bodies have
  changed stays in its two versions, as same_being_sync keeps them.

One notice says that it stopped working, and the silence watcher gives it (`overdue`), since no sleep can tell that none
happens: TOLD_AFTER without a whole exchange with a body, or with something of it that nobody decided. One attempt that
fails is said in the night report and nowhere else: that another body does not answer today is normal.

Documented in docs/we-exchange.md.
"""
import argparse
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
import sueno_watch  # noqa: E402

# One number of the kit. A closed laptop, a weekend or a short trip are normal. The bodies' credentials are given for about
# 30 days: a week leaves three to repair it.
TOLD_AFTER = dt.timedelta(days=7)
PULL_SECONDS = 8 * 60          # of one sleep, for all the bodies: what is left goes on in the next one
PAGE_SECONDS = 120
EVENTS_PER_PAGE = 128
ARRIVED_BYTES = 64 * 1024 * 1024  # of one body, waiting for a decision: then no more is brought until some is decided
QUESTION_BYTES = 60_000        # it travels as one argument of a command, which holds 128 KiB
SUMMARY_CHARS = 200
WRITER_SECONDS = 600
STAMP = '%Y%m%dT%H%M%SZ'
NAME = re.compile(r'[a-z0-9][a-z0-9.@-]{0,62}')
IMPORTED = re.compile(r'^(Sync [0-9a-f]{16} )+')  # what same_being_sync puts before the title of one it wrote
ANSWER = re.compile(r'<we>(.*?)</we>', re.DOTALL)

QUESTION = """[{being} sleep: what your other bodies lived, low priority; answer when convenient, it never needs to interrupt work]

These {count} record(s) came from the memory of your other bodies. They are you, lived in another place. None is in this
memory yet: you decide which ones enter. What you take keeps who lived it and when, and nothing here is overwritten: where
both have changed the same one, the two versions stay.

Leave only what should not be in this memory, and say why. To read one whole: {show} --n N{rest}

Answer with one block and nothing else in it:
<we>{{"take": "all", "leave": [{{"n": 3, "why": "..."}}]}}</we>
`take` is "all" (all but the ones you leave) or a list of numbers. One that you neither take nor leave is asked again.

{lines}
"""


# --- configuration and state

def settings(cfg):
    """The `we` block, checked, or None when there is none. Everything of one being is here and in the files it names."""
    we = cfg.get('we')
    if we is None:
        return None
    if not isinstance(we, dict) or set(we) - {'state_dir', 'decides', 'binding', 'backup_config', 'legacy', 'bodies'}:
        raise ValueError('we: state_dir, decides, binding, backup_config, legacy and bodies are all it takes')
    sueno_watch.absolute_path(we.get('state_dir'), 'config we.state_dir')
    if not isinstance(we.get('bodies'), dict) or not we['bodies']:
        raise ValueError('we.bodies must name the other bodies of this being')
    for name, body in we['bodies'].items():
        if not NAME.fullmatch(name):
            raise ValueError('a body in we.bodies has a name of small letters, digits, `.`, `@` and `-`')
        if not isinstance(body, dict) or not body or set(body) - {'events', 'memory'}:
            raise ValueError(f'we.bodies.{name}: events, memory or both')
        for lane in body.get('events', []):
            if set(lane) != {'command', 'key_file', 'target'} or not is_command(lane['command']):
                raise ValueError(f'we.bodies.{name}.events: command, key_file and target in each')
            sueno_watch.absolute_path(lane['key_file'], f'config we.bodies.{name} key_file')
        if 'memory' in body and not is_command(body['memory']):
            raise ValueError(f'we.bodies.{name}.memory must be the command that serves its memory, as a list')
    if not isinstance(we.get('legacy', []), list):
        raise ValueError('we.legacy must be the options of same_being_sync, as a list')
    if any('memory' in body for body in we['bodies'].values()):
        for key in ('binding', 'backup_config'):
            sueno_watch.absolute_path(we.get(key), f'config we.{key}')
        if not isinstance(we.get('decides'), str) or not cfg.get('consolidate_in_sleep'):
            raise ValueError('to exchange memory, we.decides names the conversation that decides, and '
                             'consolidate_in_sleep is true')
    return we


def is_command(value):
    return isinstance(value, list) and value and all(isinstance(part, str) and part for part in value)


def state_file(we):
    return Path(we['state_dir']) / 'we.json'


def load_state(we):
    """bodies: when each was first tried and last brought whole. asked: the open question. taken: decided and not written
    yet (`decided_at`: the last time). left: decided no, with why, and never brought again. rest: the last question was one of these, so in the next sleep
    its conversation is free for the harvest."""
    return dict(dict(bodies={}, asked=None, taken=[], left={}, rest=False, decided_at=None, checkpoint=None),
                **sueno_watch.read_json(state_file(we), {}))


def save_state(we, state):
    sueno_watch.write_json(state_file(we), state)


@contextlib.contextmanager
def alone(we):
    """One at a time: a pull by hand and a sleep never write the state at once."""
    Path(we['state_dir']).mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(Path(we['state_dir']) / '.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('another run is exchanging with the other bodies now') from None
        yield


def files(we, name=None):
    """[(path, arrival, how many records)] of what was brought and is not all decided and written, the oldest first. The
    name says it, so the watcher opens none."""
    found = []
    for path in (Path(we['state_dir']) / 'arrived').glob(f"{name or '*'}/*.json"):
        at, page, count, _ = path.name.split('-')
        found.append((at, int(page), path.name, path, int(count)))
    return [(path, dt.datetime.strptime(at, STAMP).replace(tzinfo=dt.timezone.utc), count)
            for at, _, _, path, count in sorted(found)]


def arrived(we):
    """[(path, packet)] of them."""
    return [(path, json.loads(path.read_text())) for path, _, _ in files(we)]


def database(we):
    return sueno_watch.absolute_path(json.loads(Path(we['backup_config']).read_text())['database'], 'backup_config database')


def owner(we):
    return sync.binding(json.loads(Path(we['binding']).read_text()))


def opened(we):
    con = sqlite3.connect(Path(database(we)).as_uri() + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    return con


def mine(con, document, me):
    """'same' when it is a record of this memory as it is now, 'changed' when this memory changed it since, else None."""
    source = document['record']
    if document['source_binding']['pool_lineage'] != me['pool_lineage'] or not source.get('record_uid'):
        return None
    row = con.execute('SELECT id FROM chapters WHERE record_uid=?', (source['record_uid'],)).fetchone()
    if row is None:
        return None
    here = sync.record(con, row['id'])
    return 'same' if all(here.get(key) == value for key, value in source.items()) else 'changed'


# --- bringing

def run_json(command, *, timeout, **how):
    """The JSON a command answers. Whatever it wrote besides is never repeated: it may be a memory."""
    try:
        done = subprocess.run(command, capture_output=True, timeout=max(1, timeout), **how)
    except subprocess.TimeoutExpired:
        raise ValueError('it did not answer in time') from None
    except OSError as error:
        raise ValueError(f'it could not be called ({type(error).__name__})') from None
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        answer = None
    if done.returncode or not isinstance(answer, dict):
        raise ValueError(f'it ended with code {done.returncode} and no answer that can be read')
    return answer


def pull_events(lane, may_go_on):
    """The signed events of one body, page by page, into the ledger of the one whose client this is. They are added and
    adopt nothing (daimon-matrix)."""
    count = 0
    while True:
        left = may_go_on()
        with open(lane['key_file'], 'rb') as key:
            answer = run_json([*lane['command'], '--json', '--timeout', '60', '--capability-key-fd', str(key.fileno()),
                               'sync', 'peer-pull', '--sync-request-id', str(uuid.uuid4()), '--target-embodiment-id',
                               lane['target'], '--limit', str(EVENTS_PER_PAGE)],
                              timeout=min(PAGE_SECONDS, left), pass_fds=(key.fileno(),))
        result = (answer.get('response') or {}).get('result') or {}
        if type(result.get('more')) is not bool or type(result.get('events')) is not int:
            raise ValueError('its answer is not a page of events')
        count += result['events']
        if not result['more']:
            return count
        if not result['events']:
            raise ValueError('it says that there is more and gives none')


def pull_memory(we, name, command, state, may_go_on, at):
    """The records of one body that this memory does not have, page by page, kept in `arrived/`. Returns how many."""
    me, count, after = owner(we), 0, 0
    folder = Path(we['state_dir']) / 'arrived' / name
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    known = sync.inventory(database(we), me)
    origins = set(known['origins']) | set(state['left'])
    waiting = {entry['origin_hash'] for _, packet in arrived(we) for entry in packet['records']}
    with closing(opened(we)) as con:
        edges = {row[0] for row in con.execute('SELECT edge_hash FROM dmk_sync_edges')} \
            if sync.table(con, 'dmk_sync_edges') else set()
        while True:
            left = may_go_on()
            if sum(path.stat().st_size for path in folder.glob('*.json')) >= ARRIVED_BYTES:
                raise ValueError('what already arrived waits for a decision, and no more is brought until then')
            packet = run_json(command, timeout=min(PAGE_SECONDS, left), input=sync.wire(dict(
                after=after, known=sorted(origins | waiting), known_content=known['content'])))
            sync._validate_packet(packet, me, con=con)
            for entry in list(packet['records']):
                if mine(con, entry['document'], me) == 'changed':  # an earlier version of one of mine: it is in its history
                    state['left'][entry['origin_hash']] = dict(why='changed here since', at=at.isoformat())
                    origins.add(entry['origin_hash'])
                    packet['records'].remove(entry)
            new = {entry['origin_hash'] for entry in packet['records']}
            within = set(known['origins']) | waiting | new
            packet['links'] = [edge for edge in packet['links'] if sync.digest(edge) not in edges
                               and {edge['source_origin'], edge['target_origin']} <= within]
            if new or packet['links']:
                sueno_watch.write_json(folder / f'{at.astimezone(dt.timezone.utc).strftime(STAMP)}-{packet["cursor"]}-{len(new)}-'
                                       f'{sync.digest(packet)[:32]}.json', packet)
            waiting |= new
            count += len(new)
            if not packet['more']:
                return count
            if packet['cursor'] <= after:
                raise ValueError('it says that there is more and does not go on')
            after = packet['cursor']


def pull(cfg):
    """Bring what each body has and this one does not. Returns the lines for the night report. Nothing here writes in memory."""
    we = settings(cfg)
    if not we:
        return []
    lines, end, at = [], time.monotonic() + PULL_SECONDS, sueno_watch.now()

    def may_go_on():
        if sueno_watch.stop_present(cfg):
            raise ValueError('STOP is present')
        if time.monotonic() >= end:
            raise ValueError('there was no more time in this sleep; the next one goes on')
        return end - time.monotonic()
    with alone(we):
        state = load_state(we)
        for name, body in we['bodies'].items():
            record, whole, brought = state['bodies'].setdefault(name, dict(since=at.isoformat())), True, []
            steps = [('events', lambda lane=lane: pull_events(lane, may_go_on)) for lane in body.get('events', [])]
            if 'memory' in body:
                steps.append(('records', lambda: pull_memory(we, name, body['memory'], state, may_go_on, at)))
            for what, step in steps:
                try:
                    brought.append(f'{step()} new {what}')
                except Exception as error:  # noqa: BLE001 - said, and the rest goes on
                    whole = False
                    brought.append(f'{what} not brought whole ({said(error)})')
            record.update(tried_at=at.isoformat(), **({'good_at': at.isoformat()} if whole else {}))
            save_state(we, state)
            last = '' if whole else f"; last whole exchange: {record.get('good_at', 'never')[:16]}"
            lines.append(f"/we {name}: {', '.join(brought)}{last}")
    return lines


def said(error):
    """What went wrong, with nothing that a memory or a private path could be in."""
    return str(error) if type(error) is ValueError else type(error).__name__


# --- deciding

def undecided(we, state, *, listed=()):
    """[(origin hash, body, entry)] of what waits for a decision, each once, the oldest first; or the ones `listed`."""
    found, me = {}, owner(we)
    with closing(opened(we)) as con:
        done = {row[0] for row in con.execute('SELECT origin_hash FROM dmk_sync_origins')} \
            if sync.table(con, 'dmk_sync_origins') else set()
        for path, packet in arrived(we):
            for entry in packet['records']:
                key = entry['origin_hash']
                if listed and key in listed or not listed and key not in done and key not in state['left'] \
                        and key not in state['taken'] and not mine(con, entry['document'], me):
                    found.setdefault(key, (key, path.parent.name, entry))
        others = {row[0] for row in con.execute('SELECT logical_key FROM dmk_sync_origins')} \
            if sync.table(con, 'dmk_sync_origins') else set()
        for key, name, entry in found.values():
            entry['other_version'] = entry['document']['logical_key'] in others or bool(entry['document']['prior_origins'])
    return [found[key] for key in listed if key in found] if listed else list(found.values())


def line_of(harvest, n, name, entry):
    record = entry['document']['record']
    try:
        lived = json.loads(record.get('source_metadata_json') or '{}').get('source_instance')
    except (ValueError, AttributeError):
        lived = None
    when = record.get('event_ts')
    try:
        when = dt.datetime.fromtimestamp(when, dt.timezone.utc).strftime('%Y-%m-%d') if when else 'no date'
    except (ValueError, OSError, OverflowError, TypeError):
        when = 'no date'
    text = harvest.short(record.get('spr') or record.get('raw') or '', SUMMARY_CHARS)
    return harvest.CONTROL.sub('', harvest.one_line(
        f"{n}. {IMPORTED.sub('', record.get('title') or record.get('book_title') or '')} · {when} · lived by {lived or name} · "
        f"{record.get('shelf_name')}{' · CHANGED THERE, another version of one that both had' if entry.get('other_version') else ''}: {text}"))


def key_of(harvest, profile, conversation):
    """The harvest's own name of a conversation: its entry has to be one the harvest names."""
    names = [name for _, spec, name in harvest.named_entries(profile) if spec['conversation'] == conversation]
    if len(names) != 1:
        raise ValueError('the harvest profile does not name the conversation of we.decides')
    return f'core:{names[0]}:we'


def answer_to(cfg, flag, profile, harvest, asked):
    """What the core has of the question: as session_harvest reads its own."""
    key = key_of(harvest, profile, asked['conversation'])
    refused = harvest.ineligibility(profile, key, asked['conversation'])
    if refused:
        return dict(state='held', core='holds', reason=refused)
    name, store = harvest.core_store_of(profile, key)
    with closing(harvest.open_core_readonly(store)) as con:
        rows = [(oid, json.loads(body)) for oid, body in con.execute(
            "SELECT id, body FROM docs WHERE kind='original' AND json_extract(body, '$.dedup') = ?",
            (harvest.harvest_dedup(asked['id']),))]
        found = dict(harvest.read_original(con, rows, name, asked['conversation']), core=harvest.core_holds([o for _, o in rows]))
    if found['core'] == 'absent':
        code, entries, _ = flag(cfg, 'journal', asked['conversation'])
        if code == 0 and harvest.harvest_dedup(asked['id']) in {entry['dedup'] for entry in entries}:
            found['core'] = 'holds'
    return found


def decision(text, count):
    """({numbers taken}, {number: why it is left}) of an answer, or ValueError."""
    blocks = ANSWER.findall(text)
    if len(blocks) != 1:
        raise ValueError(f'{len(blocks)} <we> blocks in the answer')
    try:
        value = json.loads(blocks[0])
    except ValueError:
        raise ValueError('its <we> block is not JSON') from None
    if not isinstance(value, dict) or set(value) - {'take', 'leave'} or 'take' not in value:
        raise ValueError('its <we> block has take and leave, and nothing else')
    leave, every = {}, set(range(1, count + 1))
    for one in value.get('leave') or []:
        if not isinstance(one, dict) or set(one) != {'n', 'why'} or type(one['n']) is not int or not str(one['why']).strip():
            raise ValueError('each one it leaves has its number and why')
        leave[one['n']] = str(one['why'])[:500]
    take = value['take']
    if take == 'all':
        take = every - set(leave)
    elif not isinstance(take, list) or any(type(n) is not int for n in take):
        raise ValueError('take is "all" or a list of numbers')
    take = set(take)
    if not take | set(leave) <= every or take & set(leave):
        raise ValueError('it names a number that is not in the question, or takes and leaves the same one')
    return take, leave


def settle(cfg, flag, guard, profile, harvest, log):
    """Read the answer, if there is one, and write what was taken. Returns why it was halted, or None."""
    we = settings(cfg)
    if not we or 'decides' not in we:
        return None
    with alone(we):
        state = load_state(we)
        asked = state['asked']
        state['rest'] = False
        if asked and asked.get('admitted'):
            found = answer_to(cfg, flag, profile, harvest, asked)
            if found['state'] == 'answered':
                try:
                    take, leave = decision(found['text'], len(asked['items']))
                except ValueError as error:
                    found = dict(state='invalid', reason=str(error))
                else:
                    when = sueno_watch.now().isoformat()
                    by = dict(at=when, turn=found['answered_by']['turn'], harness=found['harness'])
                    state['taken'] = sorted(set(state['taken']) | {asked['items'][n - 1] for n in take})
                    state['left'].update({asked['items'][n - 1]: dict(by, why=why) for n, why in leave.items()})
                    state.update(asked=None, rest=True, **({'decided_at': when} if take or leave else {}))
                    log.append(f"/we: of {len(asked['items'])} record(s), {len(take)} taken and {len(leave)} left")
            if found['state'] == 'invalid' or found['state'] != 'answered' and found.get('core') == 'over':
                state.update(asked=None, rest=True)  # it never becomes an answer: the records are asked about again
                log.append(f"/we: the question of {asked['at'][:10]} has no usable answer ({found['reason']}); asked again later")
            elif found['state'] != 'answered':
                log.append(f"/we: {len(asked['items'])} record(s) wait for an answer since {asked['at'][:10]} ({found['reason']})")
            save_state(we, state)
        return write(we, state, guard, log)


def write(we, state, guard, log):
    """What was taken, by same_being_sync, one packet for each that arrived. What it refuses stays taken, and is said."""
    written, refused = 0, 0
    for path, packet in arrived(we):
        me = owner(we)
        known = set(sync.inventory(database(we), me)['origins'])
        with closing(opened(we)) as con:  # one of mine that came back as it is changes nothing, and lets links find it
            chosen = [entry for entry in packet['records'] if entry['origin_hash'] not in known and (
                entry['origin_hash'] in state['taken'] or mine(con, entry['document'], me) == 'same')]
        there = known | {entry['origin_hash'] for entry in chosen}
        links = [edge for edge in packet['links'] if {edge['source_origin'], edge['target_origin']} <= there]
        if chosen or links:
            held = guard('writing')
            if held:
                return held
            if not state['checkpoint']:  # kept before the first write: one cut here goes on with the same one
                state['checkpoint'] = 'we-' + str(uuid.uuid4())
                save_state(we, state)
            done, not_done = apply(we, dict(packet, links=links, omissions=[]), chosen, state['checkpoint'])
            written, refused = written + done, refused + not_done
            known = set(sync.inventory(database(we), me)['origins'])
        state['taken'] = [key for key in state['taken'] if key not in known]
        save_state(we, state)
        with closing(opened(we)) as con:
            over = all(entry['origin_hash'] in known or entry['origin_hash'] in state['left']
                       or mine(con, entry['document'], me) == 'changed' for entry in packet['records'])
        if over:
            path.unlink()  # a link whose other end is not here yet comes again with a later pull
    if state['checkpoint']:
        call(we, 'backupctl.py', 'complete', '--profile', we['backup_config'], '--operation', state['checkpoint'],
             '--reason', 'The exchange with the other bodies was written')
        state['checkpoint'] = None
        save_state(we, state)
    if written or refused:
        log.append(f'/we: {written} record(s) of the other bodies written'
                   + (f'; {refused} not written, same_being_sync refused them: they stay as they arrived' if refused else ''))
    return None


def call(we, script, *args):
    """One of this release's own commands, on the memory that the binding names."""
    path = database(we)
    env = {key: value for key, value in os.environ.items() if not key.startswith(('HMK_', 'HERMES_', 'AGENT_MEMORY_'))}
    env.update(HMK_DB_PATH=path, HMK_AGENT_MEMORY_BASE=os.path.dirname(path))
    return run_json([sys.executable, '-B', str(Path(__file__).resolve().parent / script), *args], env=env,
                    timeout=WRITER_SECONDS)


def apply(we, packet, records, checkpoint):
    """(how many were written, how many refused). A packet is written whole or not at all, so one that is refused is
    halved until the record that is refused is alone."""
    references = {ref['sha256'] for entry in records for ref in sync._references(entry['document'])}
    part = dict(packet, records=records, content=[c for c in packet['content'] if c['sha256'] in references])
    key = sync.digest(part)
    path = Path(we['state_dir']) / f'packet-{hashlib.sha256(key.encode()).hexdigest()[:16]}.tmp'
    path.unlink(missing_ok=True)
    sync.write_private(path, part)
    try:
        call(we, 'same_being_sync.py', 'apply', '--binding', we['binding'], '--packet', str(path), '--packet-sha256', key,
             '--operation', 'we-' + key, '--backup-config', we['backup_config'], '--checkpoint-operation', checkpoint,
             *legacy_options(we))
        return len(records), 0
    except ValueError:
        if len(records) < 2:
            return 0, len(records)
    finally:
        path.unlink(missing_ok=True)
    half = len(records) // 2
    first, second = (apply(we, packet if last else dict(packet, links=[]), some, checkpoint)
                     for last, some in ((False, records[:half]), (True, records[half:])))
    return first[0] + second[0], first[1] + second[1]


def legacy_options(we):
    """The options of same_being_sync for a memory that has records of the exchange before it."""
    return we.get('legacy') or []


def ask(cfg, flag, guard, profile, harvest, wake, taken_places, log):
    """Ask what to do with what arrived. Returns the conversation that has a question of these open (the harvest does not
    ask it another in the same sleep), whether it takes a place of this sleep, and why it was halted."""
    we = settings(cfg)
    if not we or 'decides' not in we:
        return None, False, None
    with alone(we):
        state = load_state(we)
        asked = state['asked']
        if asked and asked.get('admitted'):
            return asked['conversation'], False, None
        if we['decides'] in taken_places:
            if files(we):
                log.append('/we: what arrived waits to be asked about; its conversation has another question')
            return None, False, None
        if not asked:
            waiting = undecided(we, state)
            if not waiting or state['rest']:
                return None, False, None
            conversation = we['decides']
            refused = harvest.ineligibility(profile, key_of(harvest, profile, conversation), conversation)
            if refused:
                log.append(f'/we: {len(waiting)} record(s) wait to be asked about: {refused}')
                return None, False, None
            items, size = [], 0
            for n, (key, name, entry) in enumerate(waiting, 1):
                size += len(line_of(harvest, n, name, entry).encode()) + 1
                if size > QUESTION_BYTES and items:
                    break
                items.append(key)
            asked = state['asked'] = dict(id=str(uuid.uuid4()), wake=wake['id'], conversation=conversation, items=items,
                                          of=len(waiting), at=sueno_watch.now().isoformat())
            save_state(we, state)  # before it is sent: one cut here sends the same one again
        lines = [line_of(harvest, n, name, entry)
                 for n, (_, name, entry) in enumerate(undecided(we, state, listed=asked['items']), 1)]
        if len(lines) != len(asked['items']):
            state['asked'] = None
            save_state(we, state)
            raise ValueError('what the question names is no longer there; it is asked again')
        more = asked['of'] - len(lines)
        text = QUESTION.format(being=profile['being'], count=len(lines), lines='\n'.join(lines), show=show_command(cfg),
                               rest=f'\nAnother {more} wait and are asked about later.' if more > 0 else '')
        held = guard('admission')
        if held:
            return asked['conversation'], True, held
        dedup = harvest.harvest_dedup(asked['id'])
        code, owned, _ = flag(cfg, 'owner', asked['conversation'])
        if code != 0 or not isinstance(owned, dict) or owned.get('engine') != 'new':
            raise ValueError('the new core does not own the conversation of we.decides, or nobody could say')
        try:
            code, admitted, _ = flag(cfg, 'admit', asked['conversation'], 'old', 'owner_socket', 'return', dedup, json.dumps(
                dict(module=harvest.HARVEST_MODULE, dedup=dedup, text=text), ensure_ascii=False))
        except subprocess.TimeoutExpired:  # it may have been: the core receives the same one once
            return asked['conversation'], True, None
        if code != 0 or not isinstance(admitted, dict) or admitted.get('admission') != 'journaled' \
                or admitted.get('owner') != 'new' or admitted.get('handover'):
            raise ValueError('its core did not take the question; the next sleep sends it again')
        asked['admitted'] = sueno_watch.now().isoformat()
        save_state(we, state)
        log.append(f"/we: asked what to take of {len(lines)} record(s){f', {more} more wait' if more > 0 else ''}")
        return asked['conversation'], True, None


def asked_in(cfg):
    """The conversation that was given a question of these and has not answered it, or None."""
    asked = load_state(settings(cfg))['asked'] or {}
    return asked.get('conversation') if asked.get('admitted') else None


def show_command(cfg):
    return f"python3 {Path(cfg['runtime']) / 'we_exchange.py'} show --config {cfg['_config_path']}"


# --- telling

def standing(we, state, name, since):
    """Since when the exchange with a body is not whole: its last whole one, or the arrival of the oldest thing of it that
    waits to be decided or written. While there are decisions it is not stopped: the first time a body is brought takes several."""
    dates = [sueno_watch.iso_time(state['bodies'].get(name, {}).get('good_at') or since)]
    waiting = [at for _, at, count in files(we, name) if count]
    if waiting:
        dates.append(max([min(waiting)] + ([sueno_watch.iso_time(state['decided_at'])] if state['decided_at'] else [])))
    return min(dates)


def overdue(cfg, first_seen, at):
    """For the watcher: ({body: since when it is configured}, [(body, since when)]) of the ones to be told."""
    we = settings(cfg)
    if not we:
        return {}, []
    first_seen = {name: first_seen.get(name, at.isoformat()) for name in we['bodies']}
    state = load_state(we)
    late = [(name, standing(we, state, name, first_seen[name])) for name in we['bodies']]
    return first_seen, [(name, since) for name, since in late if at - since >= TOLD_AFTER]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('status', 'pull', 'show'))
    p.add_argument('--config', required=True)
    p.add_argument('--n', type=int)
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        cfg = sueno_watch.load(a.config)
        we = settings(cfg)
        if not we:
            raise ValueError('sueno.json has no `we`')
        state = load_state(we)
        if a.action == 'pull':
            print('\n'.join(pull(cfg)))
        elif a.action == 'show':
            items = (state['asked'] or {}).get('items', [])
            if a.n is None or not 1 <= a.n <= len(items):
                raise ValueError('no open question names that number')
            [(_, _, entry)] = undecided(we, state, listed=[items[a.n - 1]])
            print(json.dumps(entry['document']['record'], ensure_ascii=False, indent=1))
        else:
            memory = 'decides' in we
            print(json.dumps(dict(
                bodies={name: dict(state['bodies'].get(name, {}), waiting=sum(
                    count for _, _, count in files(we, name))) for name in we['bodies']},
                undecided=len(undecided(we, state)) if memory else 0, taken_not_written=len(state['taken']),
                left=len(state['left']), asked=state['asked'] and dict(
                    {key: state['asked'].get(key) for key in ('id', 'at', 'admitted', 'conversation')},
                    records=len(state['asked']['items'])))))
        return 0
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        print(f'we_exchange: {said(error)}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
