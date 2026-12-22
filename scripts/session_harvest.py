#!/usr/bin/env python3
"""Sleep-window learning harvest across a being's own work sessions.

During the sleep window the harvest asks each owned session (Gateway topic) with
new activity since its last harvest one short, fixed questionnaire: what did you
learn that should become tribal knowledge? Answers are consolidated by
destination: DMK records through the supported 'memoryctl add-text' path,
shared-skill changes and new skills as pull-request proposals, role/AGENTS
context as proposals, and learning for selected experiments as log entries.

This module is model-free. It plans, records and routes. A question reaches a
new-core conversation through the core ingress `harvest` routine path (an
original authored by module `harvest`, dedup `harvest:<request>`, admitted by
the being's own sleep component); the answer is read back from that
conversation's core record (`collect`), which alone names the answering
harness. Gateway topics are planned in dry run only: they are asked once they
move to the new core. It never reads another being's sessions: the inventory
is the profile owner's own Gateway store and the owner's own new-core entries
(core.sqlite plus the adapter's native transcript), all opened read-only.

Commands (all take --profile PATH):

  plan         inventory deltas, apply budgets and write tonight's plan/report
  ingress      print the core ingress item for one pending request (JSON)
  collect      read one request's answer from the core record and accept it
  ingest       record a text answer with no answering body (no source_instance)
  expire       stop waiting for a pending request (a late answer is still accepted)
  consolidate  route ingested answers; --apply performs the effects
  status       print cursors and the latest night summary
  requests     refused (exit 3): Gateway topics are not asked live
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import unicodedata
import uuid
from contextlib import closing
from pathlib import Path

from codex_coordinator import checkpoint

PROFILE_SCHEMA = 'dmk.session-harvest-profile/v1'
PLAN_SCHEMA = 'dmk.session-harvest-plan/v1'
ANSWER_SCHEMA = 'dmk.session-harvest-answer/v1'
CURSOR_SCHEMA = 'dmk.session-harvest-cursors/v1'
NAMESPACE = uuid.UUID('6f1d7c3e-4a52-5b8e-9a51-2c1e0e6d9b7a')
KINDS = ('practice', 'operational', 'people', 'mistake')
DESTINATIONS = ('dmk', 'skill_change', 'new_skill', 'context', 'experiment')
MAX_ITEMS = 24
MAX_ITEM_CHARS = 2000
INVENTORY_KINDS = ('gateway-sqlite', 'core-entries')
KNOWN_SCHEMA = 'dmk.session-harvest-destinations/v1'
EXCLUDED = 'excluded (sleep process, arbiter or configured)'

QUESTIONNAIRE = """[{being} sleep harvest, low priority; answer when convenient, it never needs to interrupt work]
What did you learn in this conversation since {since} that should become tribal knowledge?
Answer only from what actually happened here; say "nothing new" if that is the case.
1. Practices that worked (how we do things well).
2. Operational knowledge and traps (commands, routes, states that misled).
3. People and context that are not yet in memory.
4. Mistakes and how they were fixed.
5. For each item, where it should live: dmk (durable memory), skill_change (name the shared skill),
   new_skill, context (role contract or AGENTS), or experiment (name it).
Do not include secrets, tokens, private keys or credentials.
End with one block, exactly:
<harvest>{{"items":[{{"kind":"practice|operational|people|mistake","text":"...","destination":"dmk|skill_change|new_skill|context|experiment","target":"optional skill/file/experiment","corrects":"optional earlier belief this corrects"}}]}}</harvest>"""

SECRET_PATTERNS = [
    re.compile(p) for p in (
        r'-----BEGIN [A-Z ]*PRIVATE KEY-----',
        r'\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}',
        r'\bgh[pousr]_[A-Za-z0-9]{20,}',
        r'\bgithub_pat_[A-Za-z0-9_]{20,}',
        r'\bxox[abposr]-[A-Za-z0-9-]{10,}',
        r'\bAKIA[0-9A-Z]{16}\b',
        r'\bAIza[0-9A-Za-z_-]{30,}',
        r'(?i)\b(?:bearer|token|password|passwd|secret|api[_-]?key)\s*[:=]\s*\S{8,}',
        r'\b\d{8,10}:[A-Za-z0-9_-]{30,}\b',
    )
]


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def parse_time(value):
    """Gateway stores RFC3339 with nanoseconds, or '@<unix seconds>'; keep microseconds for Python."""
    value = value.strip()
    if value.startswith('@') and value[1:].lstrip('-').isdigit():
        return dt.datetime.fromtimestamp(int(value[1:]), dt.timezone.utc)
    value = value.replace('Z', '+00:00')
    match = re.match(r'^(.*?\.\d{6})\d*(.*)$', value)
    if match:
        value = match.group(1) + match.group(2)
    parsed = dt.datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


class PathRejected(ValueError):
    """A path input that is not absolute. It is refused, never interpreted (exit 2)."""


def absolute_path(value, what):
    """The one path rule of the harvest (as the #142 launcher): a path input is used only when it
    is a string that starts with `/`. A relative path, `.`, a literal `~` or `~user` and an empty
    value are refused before anything is read with them; nothing is expanded, resolved against a
    working directory or taken from the environment."""
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.startswith('/') or '\0' in value:
        raise PathRejected(f'{what} must be an absolute path; {value!r} is refused, not interpreted')
    return value


# Every path-typed input of the harvest, each checked by absolute_path before its first use.
PATH_INPUTS = (
    'cli --profile', 'cli --answer-file',
    'profile state_dir', 'profile inventory[].database', 'profile inventory[].flag_store',
    'profile inventory[].transcript_roots[]', 'profile inventory[].entries[].entry',
    'profile inventory[].entries[].transcript_roots[]', 'profile destinations.database',
    'profile quota.status_file', 'profile routing.dmk.binding', 'profile routing.dmk.labels',
    'profile routing.dmk.memoryctl', 'profile routing.skills.outbox', 'profile routing.context.outbox',
    'profile routing.experiments[].log',
    'entry.json dir', 'entry.json flag_store', 'entry.json adapter --state-dir',
    'binding pools[].database', 'state destinations.json flag_stores[]', 'state answer pool.database',
)


def profile_path_inputs(profile):
    """(input name, value) for every path the profile names."""
    def roots(value):
        return [r for paths in (value or {}).values() for r in (paths if isinstance(paths, list) else [paths])]
    yield 'profile state_dir', profile.get('state_dir')
    for source in inventory_sources(profile):
        if not isinstance(source, dict):
            continue
        for key in ('database', 'flag_store'):
            if key in source:
                yield f'profile inventory[].{key}', source[key]
        for root in roots(source.get('transcript_roots')):
            yield 'profile inventory[].transcript_roots[]', root
        for spec in source.get('entries') or []:
            if isinstance(spec, dict):
                yield 'profile inventory[].entries[].entry', spec.get('entry')
                for root in roots(spec.get('transcript_roots')):
                    yield 'profile inventory[].entries[].transcript_roots[]', root
    if 'database' in (profile.get('destinations') or {}):
        yield 'profile destinations.database', profile['destinations']['database']
    if (profile.get('quota') or {}).get('status_file') is not None:
        yield 'profile quota.status_file', profile['quota']['status_file']
    routing = profile.get('routing') or {}
    for key in ('binding', 'labels', 'memoryctl'):
        if key in (routing.get('dmk') or {}):
            yield f'profile routing.dmk.{key}', routing['dmk'][key]
    for section in ('skills', 'context'):
        if 'outbox' in (routing.get(section) or {}):
            yield f'profile routing.{section}.outbox', routing[section]['outbox']
    for experiment in routing.get('experiments') or []:
        if isinstance(experiment, dict) and 'log' in experiment:
            yield 'profile routing.experiments[].log', experiment['log']


def load_profile(path):
    profile = json.loads(Path(absolute_path(path, 'cli --profile')).read_text())
    if profile.get('schema') != PROFILE_SCHEMA:
        raise ValueError('unsupported harvest profile schema')
    for key in ('being', 'state_dir', 'inventory', 'budget', 'mode'):
        if key not in profile:
            raise ValueError(f'harvest profile requires {key}')
    if profile['mode'] not in {'dry-run', 'live'}:
        raise ValueError('mode must be dry-run or live')
    for what, value in profile_path_inputs(profile):  # before any source, state or pool is read
        absolute_path(value, what)
    sources = inventory_sources(profile)
    if not sources:
        raise ValueError('harvest profile needs at least one inventory source')
    names = set()
    for source in sources:
        if not isinstance(source, dict) or source.get('kind') not in INVENTORY_KINDS:
            raise ValueError('inventory kind must be one of: ' + ', '.join(INVENTORY_KINDS))
        if source.get('owner') != profile['being']:
            raise ValueError("the inventory must be the profile owner's own Gateway store or core entries")
        if source['kind'] == 'gateway-sqlite':
            if 'gateway' in names:
                raise ValueError('a profile reads at most one Gateway store')
            names.add('gateway')
            continue
        entries = source.get('entries')
        if not isinstance(entries, list) or not entries:
            raise ValueError('a core-entries inventory needs a non-empty entries list')
        for spec in entries:
            if not isinstance(spec, dict) or not spec.get('entry'):
                raise ValueError('each core entry needs an entry path (entry.json or its directory)')
            name = entry_name(spec)
            if name in names or not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
                raise ValueError(f'core entry name {name!r} must be unique and simple')
            names.add(name)
    return profile


def inventory_sources(profile):
    """'inventory' is one source (the original shape) or a list of sources."""
    value = profile['inventory']
    return list(value) if isinstance(value, list) else [value]


def entry_name(spec):
    if spec.get('name'):
        return spec['name']
    path = Path(absolute_path(spec['entry'], 'profile inventory[].entries[].entry'))
    directory = path.parent if path.name == 'entry.json' else path
    return directory.name.removeprefix('daimon-')


def state_paths(profile):
    root = Path(absolute_path(profile['state_dir'], 'profile state_dir'))
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root, root / 'cursors.json', root / 'answers', root / 'nights'


def load_cursors(path):
    if not path.exists():
        return {'schema': CURSOR_SCHEMA, 'sessions': {}}
    value = json.loads(path.read_text())
    if value.get('schema') != CURSOR_SCHEMA:
        raise ValueError('unsupported cursor schema')
    return value


def request_id(being, session_id, through_turn, renewal=0):
    """Stable per delta: a re-plan of the same delta reuses the same Gateway request ID.

    An explicitly expired request is renewed under a new, equally stable ID
    (the Gateway keeps a request ID's identity across turns and holds).
    """
    suffix = f':renewal-{renewal}' if renewal else ''
    return str(uuid.uuid5(NAMESPACE, f'{being}:{session_id}:{through_turn}{suffix}'))


def inventory(profile):
    return collect(profile)[0]


def collect(profile):
    """All owned sessions from every configured source, plus notes on what was skipped."""
    sessions, notes = [], []
    for cfg in inventory_sources(profile):
        if cfg['kind'] == 'gateway-sqlite':
            sessions += gateway_inventory(cfg)
        else:
            sessions += core_entries_inventory(cfg, profile['being'], notes)
    return sessions, notes


def gateway_inventory(cfg):
    uri = 'file:' + str(Path(cfg['database'])) + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as con:
        columns = {row[1] for row in con.execute('PRAGMA table_info(sessions)')}
        # chat_id:thread_id is the conversation key the engine flag and the new core use.
        key = ("s.chat_id || ':' || s.thread_id" if {'chat_id', 'thread_id'} <= columns else 'NULL')
        rows = con.execute(  # noqa: S608 - key is one of two constant expressions
            f"""SELECT s.id, s.session_title, s.busy,
                      EXISTS(SELECT 1 FROM turns r WHERE r.session_id=s.id AND r.status='running'),
                      {key}
                 FROM sessions s ORDER BY s.id""").fetchall()
        turns, harnesses = {}, {}
        turn_columns = {row[1] for row in con.execute('PRAGMA table_info(turns)')}
        harness = 'execution_harness' if 'execution_harness' in turn_columns else 'NULL'
        for session_id, turn_id, completed_at, recorded in con.execute(  # noqa: S608 - constant column choice
                f"""SELECT session_id, id, completed_at, {harness} FROM turns
                    WHERE status='completed' AND completed_at IS NOT NULL ORDER BY id"""):
            turns.setdefault(session_id, []).append((turn_id, completed_at))
            harnesses.setdefault(session_id, {})[turn_id] = recorded
    sessions = []
    for session_id, title, busy, running, conversation in rows:
        sessions.append(dict(
            id=session_id, title=title or f'session {session_id}', source='gateway',
            conversation=conversation or f'gateway:{session_id}', busy=bool(busy) or bool(running),
            excluded=False, turns=turns.get(session_id, []), turn_harness=harnesses.get(session_id, {})))
    return sessions


class IncompleteSidecars(ValueError):
    """A WAL store with only one of its -wal/-shm files cannot be read consistently without writing."""


def entry_file(spec):
    path = Path(absolute_path(spec['entry'], 'profile inventory[].entries[].entry'))
    return path if path.name == 'entry.json' else path / 'entry.json'


def checked_entry(entry):
    """An entry.json's own paths, refused unless absolute, before the entry is used."""
    require(entry, dict, 'entry.json')
    absolute_path(require(entry.get('dir'), str, 'entry dir'), 'entry.json dir')
    if isinstance(entry.get('flag_store'), str):
        absolute_path(entry['flag_store'], 'entry.json flag_store')
    args = (entry.get('adapter') or {}).get('args') or [] if isinstance(entry.get('adapter'), dict) else []
    for i, arg in enumerate(args[:-1]):
        if arg == '--state-dir' and isinstance(args[i + 1], str):
            absolute_path(args[i + 1], 'entry.json adapter --state-dir')
    return entry


def open_core_readonly(path):
    """Open a live core store (or engine flag store) without ever writing beside it.

    While the core runs its -wal and -shm both exist and a read-only reader
    uses them (the committed WAL pages are part of the store). When neither
    exists the store was closed cleanly; an immutable open reads the file as
    it is and never creates a -wal or -shm next to it. With only one of the
    two (for example a copy of the store and its WAL without the SHM), an
    immutable open would silently ignore committed WAL pages and a read-only
    open could create the missing file, so the store is refused.
    """
    path = Path(absolute_path(str(path), 'core or flag store')).resolve()
    present = [path.with_name(path.name + suffix).exists() for suffix in ('-wal', '-shm')]
    if any(present) and not all(present):
        missing = '-shm' if present[0] else '-wal'
        raise IncompleteSidecars(f'{path.name} has an incomplete WAL sidecar pair (no {missing})')
    uri = path.as_uri() + ('?mode=ro' if all(present) else '?mode=ro&immutable=1')
    return sqlite3.connect(uri, uri=True, timeout=5)


def turn_ordinal(turn_id):
    """Core turn IDs ('t-e0000000263') carry the store's monotonic counter."""
    match = re.search(r'(\d+)$', turn_id)
    if not match:
        raise ValueError(f'unrecognized core turn id {turn_id!r}')
    return int(match.group(1))


def core_entries_inventory(cfg, being, notes):
    sessions = []
    for spec in cfg['entries']:
        name = entry_name(spec)
        try:
            sessions += core_entry_sessions(cfg, spec, name, being, notes)
        except PathRejected:
            raise  # a path that is not absolute stops the run; it is never read around
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, sqlite3.Error) as error:
            # One unreadable entry never blocks the rest of the night; its conversation stays held.
            notes.append(f'{name}: unreadable ({type(error).__name__}: {error}); skipped')
            sessions += unreadable_entry_placeholder(spec, name)
    return sessions


def unreadable_entry_placeholder(spec, name):
    """Hold the conversation an unreadable entry names, if its entry.json still says which."""
    path = entry_file(spec)
    try:
        entry = checked_entry(json.loads(path.read_text()))
        conversation = entry['conversation']
        key, title = conversation['id'], conversation.get('name') or conversation['id']
        if not isinstance(key, str) or not isinstance(title, str):
            return []
    except PathRejected:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
    return [dict(id=f'unread:{key}', title=spec.get('title') or title, source=name,
                 conversation=key, shadow=True, busy=False, excluded=False,
                 flag_store=entry.get('flag_store') if isinstance(entry.get('flag_store'), str) else None,
                 inactive_reason='entry unreadable tonight; its conversation is held', turns=[])]


def finish_time(state):
    """A core turn's finish time (milliseconds since the epoch), validated."""
    at = state.get('at')
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 < at < 253402300800000:
        raise ValueError(f'core turn finish time {at!r} is out of range')
    return dt.datetime.fromtimestamp(at / 1000, dt.timezone.utc).isoformat()


def require(value, kind, what):
    if not isinstance(value, kind):
        raise ValueError(f'{what} must be a JSON {"object" if kind is dict else kind.__name__}')
    return value


def core_entry_sessions(cfg, spec, name, being, notes):
    sessions = []
    path = entry_file(spec)
    if not path.exists():
        notes.append(f'{name}: no entry at {path}; skipped (not created yet or retired)')
        return sessions
    entry = checked_entry(json.loads(path.read_text()))
    require(entry.get('conversation') or {}, dict, 'entry conversation')
    require(entry.get('adapter') or {}, dict, 'entry adapter')
    owner = str(entry.get('being', ''))
    if owner.casefold() != being.casefold():
        notes.append(f'{name}: entry belongs to {owner or "an unnamed being"}, not {being}; skipped')
        return sessions
    database = Path(entry['dir']) / 'core.sqlite'
    if not database.exists():
        # The entry still declares its conversation and flag store: keep them in force.
        notes.append(f'{name}: no core store at {database}; skipped')
        return unreadable_entry_placeholder(spec, name)
    conversation_cfg = entry.get('conversation') or {}
    with closing(open_core_readonly(database)) as con:
        docs = {}
        for kind, body in con.execute(
                "SELECT kind, body FROM docs WHERE kind IN ('conversation', 'session', 'turn')"):
            doc = require(json.loads(body), dict, f'core {kind} document')
            require(doc.get('id'), str, f'core {kind} id')
            docs.setdefault(kind, []).append(doc)
        # The harvest's own questions (module `harvest` originals) are not work to harvest.
        asked = {oid for (oid,) in con.execute(
            "SELECT id FROM docs WHERE kind='original' AND json_extract(body, '$.author.kind')='module' "
            "AND json_extract(body, '$.author.name')=?", (HARVEST_MODULE,))}
    conversations = {c['id']: c for c in docs.get('conversation', [])}
    turns, running = {}, set()
    for turn in docs.get('turn', []):
        state = require(turn.get('state') or {}, dict, 'core turn state')
        if state.get('state') == 'running':
            running.add(turn['session'])
        result = state.get('result') if isinstance(state.get('result'), dict) else {}
        carried = turn.get('originals') if isinstance(turn.get('originals'), list) else []
        if carried and set(carried) <= asked:
            continue  # a turn that only answered a harvest question
        # Only completed work is evidence; refused, interrupted and uncertain turns are not.
        if state.get('state') == 'finished' and result.get('result') == 'completed':
            turns.setdefault(turn['session'], []).append((turn_ordinal(turn['id']), finish_time(state)))
    for session in sorted(docs.get('session', []), key=lambda s: s['id']):
        conversation = conversations.get(session.get('conversation'), {})
        if session.get('conversation') == conversation_cfg.get('id'):
            title = spec.get('title') or conversation_cfg.get('name') or session['conversation']
        else:
            title = session.get('conversation') or session['id']
        key = f"core:{name}:{session['id']}"
        inactive = None
        if (session.get('state') or {}).get('state') != 'open':
            # A renewed conversation answers from its open native session; the old one is gone.
            inactive = 'archived native session; the conversation no longer holds its context'
        transcript = native_transcript(cfg, spec, entry, session)
        if transcript is None and inactive is None:
            notes.append(f"{name}: native transcript of {session['id']} "
                         f"({session.get('harness')} {session.get('native_session')}) not found")
        sessions.append(dict(
            id=key, core_session=session['id'], title=title, source=name, selector_override=spec.get('selector'),
            conversation=session.get('conversation'), native_session=session.get('native_session'),
            harness=session.get('harness'), transcript=transcript,
            flag_store=entry.get('flag_store') if isinstance(entry.get('flag_store'), str) else None,
            arbiter=bool(conversation.get('arbiter')),
            busy=session['id'] in running, excluded=bool(conversation.get('arbiter')),
            inactive_reason=inactive, turns=sorted(turns.get(session['id'], []))))
    if not sessions:
        notes.append(f'{name}: the core store has no session yet; its conversation is held')
        return unreadable_entry_placeholder(spec, name)
    return sessions


def norm(name):
    """A title as the Gateway compares it: trimmed, runs of whitespace as one space, without case."""
    return ' '.join(str(name).split()).lower()


def parse_i64(text):
    """Rust's `str::parse::<i64>`: an optional ASCII sign, ASCII digits only, within the i64 range.

    Python's int() would also accept Unicode digits ('٢'), underscores and
    surrounding whitespace, which the receiving Gateway reads as names.
    """
    if not re.fullmatch(r'[+-]?[0-9]+', text, re.ASCII):
        return None
    sign = -1 if text[0] == '-' else 1
    digits = text.lstrip('+-').lstrip('0') or '0'
    if len(digits) > 19:  # beyond i64; also keeps int() under Python's digit limit
        return None
    value = sign * int(digits)
    return value if -2 ** 63 <= value < 2 ** 63 else None


def is_control(c):
    return unicodedata.category(c) == 'Cc'  # Rust char::is_control


def selectable_whole_title(name):
    """The Gateway's rule (store/creation.rs): a tN shape or 'general' is never read as a title."""
    if not name or len(name.encode('utf-8')) > 128:  # Rust str::len counts bytes
        return False
    if name.isascii() and name.lower() == 'general':  # eq_ignore_ascii_case
        return False
    if any(is_control(c) or c in '#`"\'<>' for c in name):
        return False
    return not (name[:1] in 'tT' and parse_i64(name[1:]) is not None)


def thread_selector(selector):
    """'tN' or 'TN' with N parsed exactly as the Gateway parses it (interaction.rs `resolve`)."""
    return parse_i64(selector[1:]) if selector[:1] in ('t', 'T') else None


def selectable_title(name):
    """One token that cannot impersonate a tN selector or 'general' (Gateway `selectable_title`)."""
    return not any(c.isspace() for c in name) and selectable_whole_title(name)


def topic_selector(topic, title):
    return title if title and selectable_title(title) else f't{topic}'


def strip_selector(selector):
    selector = str(selector)
    if selector.startswith('/self#'):
        return selector[len('/self#'):]
    return selector[1:] if selector.startswith('#') else selector


def gateway_database(profile):
    cfg = profile.get('destinations') or {}
    if cfg.get('database'):
        return cfg['database']
    return next((s['database'] for s in inventory_sources(profile) if s['kind'] == 'gateway-sqlite'), None)


class Receiver:
    """The receiving Gateway's effective targets and its selector rules.

    With a profile `destinations` block (human, chat, general topic,
    configured targets, discover_owned_sessions) the effective target
    inventory is built from the Gateway store the way the Gateway builds it
    (DaimonApp store/creation.rs `interaction_profile_on`): configured
    targets, then enrollments, owned new-topic sessions, discovered owned
    sessions, then owner titles renaming a target. Whole titles are matched
    against the targets' display titles from the topic catalog
    (`interaction_target_labels`), never against the sessions being
    harvested. A selector strips '/self#' or '#', reads 'general' as the
    entry, 'tN'/'TN' as target N, then target names, then whole titles
    (interaction.rs `resolve`, creation.rs `interaction_select`).

    Without a `destinations` block only the legacy Gateway-only behaviour
    remains: a Gateway topic is addressed by its title, resolved among the
    Gateway store's titles, and no core conversation can be addressed.
    """

    def __init__(self, profile, sessions, notes):
        cfg = profile.get('destinations')
        self.configured = bool(cfg)
        self.targets, self.labels, self.archived = {}, {}, set()
        self.chat = self.general = None
        if not cfg:
            self.legacy_titles = {}
            for session in sessions:
                if session['source'] == 'gateway':
                    self.legacy_titles.setdefault(norm(session['title']), set()).add(session['conversation'])
            return
        self.human, self.chat = int(cfg['human']), int(cfg['chat'])
        self.general = int(cfg['general'])
        for target in cfg.get('targets', []):
            self.targets.setdefault(int(target['thread']), str(target['name']))
        database = gateway_database(profile)
        if not database:
            notes.append('destinations: no Gateway store to read effective targets from; only configured targets')
            return
        uri = 'file:' + str(Path(database)) + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as con:
            self.load(con, bool(cfg.get('discover_owned_sessions', True)), notes)

    def query(self, con, sql, params, notes, step):
        try:
            return con.execute(sql, params).fetchall()
        except sqlite3.OperationalError as error:
            if 'no such' not in str(error):
                raise
            note = f'destinations: the Gateway store has no {step} ({error})'
            if note not in notes:
                notes.append(note)
            return []

    def load(self, con, discover, notes):
        human, chat, general = self.human, self.chat, self.general
        for topic, name in self.query(con, """
                SELECT e.target_topic, e.name FROM interaction_enrollments e
                  JOIN interaction_creations c ON c.id=e.creation_id JOIN sessions s ON s.id=e.session_id
                  JOIN users u ON u.tg_user_id=s.creator_user_id
                 WHERE e.human_id=?1 AND e.entry_chat=?2 AND e.entry_topic=?3 AND s.creator_user_id=?1
                   AND u.allowed=1 AND s.chat_id=e.entry_chat AND s.thread_id=e.target_topic
                 ORDER BY e.target_topic""", (human, chat, general), notes, 'enrollments'):
            self.targets.setdefault(int(topic), str(name))
        for topic, title in self.query(con, """
                SELECT s.thread_id, s.session_title FROM new_topic_harness n
                  JOIN sessions s ON s.id=n.session_id JOIN users u ON u.tg_user_id=s.creator_user_id
                 WHERE s.creator_user_id=?1 AND u.allowed=1 AND s.chat_id=?2 AND s.thread_id>0
                   AND s.thread_id!=?3 ORDER BY s.thread_id""", (human, chat, general), notes, 'owned topics'):
            self.targets.setdefault(int(topic), topic_selector(topic, title))
        if discover:
            for topic, title in self.query(con, """
                    SELECT s.thread_id, s.session_title FROM sessions s
                      JOIN users u ON u.tg_user_id=s.creator_user_id
                     WHERE s.creator_user_id=?1 AND u.allowed=1 AND s.chat_id=?2 AND s.thread_id>0
                       AND s.thread_id!=?3 AND s.codex_thread_id IS NOT NULL AND s.codex_thread_id!=''
                       AND s.force_fresh_thread=0 ORDER BY s.thread_id""", (human, chat, general), notes,
                    'discoverable sessions'):
                self.targets.setdefault(int(topic), topic_selector(topic, title))
        for topic, title in self.query(con, """
                SELECT s.thread_id, b.value FROM sessions s
                  JOIN users u ON u.tg_user_id=s.creator_user_id AND u.allowed=1
                  JOIN bot_state b ON b.key='session_title_owner:'||s.chat_id||':'||s.thread_id
                 WHERE s.chat_id=?1 AND s.creator_user_id=?2""", (chat, human), notes, 'owner titles'):
            if int(topic) in self.targets and isinstance(title, str) and selectable_title(title):
                self.targets[int(topic)] = title
        self.archived = {int(t) for (t,) in self.query(con, """
                SELECT s.thread_id FROM sessions s WHERE s.chat_id=?1 AND EXISTS(
                  SELECT 1 FROM session_archive a WHERE a.session_id=s.id AND a.archived=1)""",
                (chat,), notes, 'archive')}
        for topic, name in self.targets.items():
            if topic in self.archived:
                continue
            row = self.query(con, """
                SELECT COALESCE(json_extract(b.value,'$.name.value'), s.session_title)
                  FROM sessions s JOIN users u ON u.tg_user_id=s.creator_user_id
                  LEFT JOIN bot_state b ON b.key='topic_catalog:'||s.chat_id||':'||s.thread_id
                 WHERE s.chat_id=?1 AND s.thread_id=?2 AND s.creator_user_id=?3 AND u.allowed=1""",
                (chat, topic, human), notes, 'topic catalog')
            label = row[0][0] if row and isinstance(row[0][0], str) else None
            label = label.strip() if label else None
            if not label or len(label) > 128 or any(is_control(c) for c in label):
                label = name
            self.labels[topic] = label

    def key(self, topic):
        return f'{self.chat}:{topic}'

    def resolve(self, selector):
        selector = strip_selector(selector)
        if not self.configured:
            if selector == 'general' or thread_selector(selector) is not None \
                    or not selectable_whole_title(norm(selector)):
                return set()
            return set(self.legacy_titles.get(norm(selector), set()))
        if selector == 'general':
            return {self.key(self.general)}
        topic = thread_selector(selector)
        if topic is not None:
            return {self.key(topic)} if topic in self.targets else set()
        named = {self.key(t) for t, name in self.targets.items() if name.lower() == selector.lower()}
        if named or not selectable_whole_title(norm(selector)):
            return named
        return {self.key(t) for t, label in self.labels.items() if norm(label) == norm(selector)}

    def stable_selector(self, key):
        """The selector that can only reach this conversation: 'general' or a confirmed tN target."""
        if not self.configured or not key:
            return None
        chat, _, topic = str(key).partition(':')
        if chat != str(self.chat) or not re.fullmatch(r'-?\d+', topic):
            return None
        if int(topic) == self.general:
            return 'general'
        return f't{int(topic)}' if int(topic) in self.targets else None


def core_conversation_of(key):
    """'core:<entry>:<chat:thread>~<n>' carries its conversation key."""
    match = re.fullmatch(r'core:[A-Za-z0-9_.-]+:(.+)~\d+', str(key))
    return match.group(1) if match else None


def load_known(profile):
    path = Path(profile['state_dir']) / 'destinations.json'
    if not path.exists():
        return dict(schema=KNOWN_SCHEMA, keys={}, flag_stores=[], pending={})
    value = json.loads(path.read_text())
    if value.get('schema') != KNOWN_SCHEMA:
        raise ValueError('unsupported destinations schema')
    for store in value.get('flag_stores', []):
        absolute_path(store, 'state destinations.json flag_stores[]')
    value.setdefault('pending', {})
    return value


def ownership(stores, key, cache):
    """Who serves a conversation, as the engine flag says.

    ('none', None): the profile has no engine flag integration.
    ('owner', engine): every flag store was readable; a conversation with no
    owner row is served by the old engine (the flag's Owner::DEFAULT).
    ('unavailable', why): a store is missing or unreadable, or stores disagree.
    """
    if key in cache:
        return cache[key]
    if not stores:
        cache[key] = ('none', None)
        return cache[key]
    owners = set()
    for store in stores:
        path = Path(store)
        if not path.exists():
            cache[key] = ('unavailable', f'engine flag store {path} is missing')
            return cache[key]
        try:
            with closing(open_core_readonly(path)) as con:
                row = con.execute('SELECT engine FROM owners WHERE conversation=?', (key,)).fetchone()
        except (ValueError, sqlite3.Error) as error:
            cache[key] = ('unavailable', f'engine flag store {path} is unreadable ({error})')
            return cache[key]
        owners.add(row[0] if row else 'old')
    cache[key] = ('owner', owners.pop()) if len(owners) == 1 else (
        'unavailable', f'engine flag stores disagree about {key}')
    return cache[key]


def resolve_destinations(profile, sessions, notes=None, known=None):
    """Decide once, before budgeting, which session (if any) may be asked for each conversation.

    Each session is addressed by the selector that can only reach its own
    conversation at the receiving Gateway ('general' or a confirmed tN
    target); a configured selector must resolve to that same conversation.
    Unresolved, ambiguous or conflicting selectors are deferred. Exclusions
    from every source, resolved the same way, apply to the conversation
    across sources; an arbiter exclusion seen earlier is kept while its entry
    is unreadable or gone. Ownership fails closed: a core session needs a
    readable engine flag that gives the conversation to the new core, a
    Gateway session of a conversation the flag gives to the new core is never
    asked, and an unavailable flag holds every candidate.
    """
    notes = [] if notes is None else notes
    known = known or dict(keys={}, flag_stores=[], pending={})
    sessions.extend(shadow_sessions(profile, sessions, known))
    receiver = Receiver(profile, sessions, notes)
    excluded_names, excluded_ids, stores = set(), set(), list(known.get('flag_stores', []))
    for cfg in inventory_sources(profile):
        excluded_names |= {norm(t) for t in cfg.get('exclude_titles', [])}
        if cfg.get('sleep_topic') is not None:
            excluded_names.add(norm(cfg['sleep_topic']))
        excluded_ids |= {str(i) for i in cfg.get('exclude_session_ids', [])}
        if cfg.get('flag_store'):
            stores.append(cfg['flag_store'])
    stores += [s['flag_store'] for s in sessions if s.get('flag_store')]
    stores = list(dict.fromkeys(stores))
    excluded_keys = {k for k, v in known.get('keys', {}).items() if v.get('arbiter')}
    for name in excluded_names:
        excluded_keys |= receiver.resolve(name)
    for session in sessions:
        ids = {str(session['id']), str(session.get('core_session')), str(session.get('conversation'))}
        if session['excluded'] or norm(session['title']) in excluded_names or ids & excluded_ids:
            session['excluded'] = True
            if session.get('conversation'):
                excluded_keys.add(session['conversation'])
    # A conversation the Gateway still lists that the core serves now, or served before, has moved.
    gateway_keys = {s['conversation'] for s in sessions if s['source'] == 'gateway'}
    core_keys = {s['conversation'] for s in sessions if s['source'] != 'gateway' and s.get('conversation')}
    core_keys |= {k for k, v in known.get('keys', {}).items() if v.get('core')}
    moved = gateway_keys & core_keys
    cache = {}
    for session in sessions:
        session['blocked'], session['destination'] = None, None
        own = session.get('conversation')
        gateway = session['source'] == 'gateway'
        # What goes on the wire is only ever the canonical selector of the session's own
        # conversation ('general' or an ASCII tN). A configured selector is a constraint: it
        # must resolve, by the receiver's rules, to exactly that conversation.
        canonical = (receiver.stable_selector(own) if receiver.configured
                     else (session['title'] if gateway else None))
        selector = session.get('selector_override') or canonical
        session['selector'] = canonical or selector or session['title']
        reached = receiver.resolve(selector) if selector else set()
        if session['excluded'] or own in excluded_keys or reached & excluded_keys:
            session['blocked'] = EXCLUDED
        elif session.get('inactive_reason'):
            session['blocked'] = session['inactive_reason']
        elif selector is None:
            session['blocked'] = ('deferred: not a confirmed target of the receiving Gateway'
                                  if receiver.configured else
                                  'deferred: no receiving Gateway described (profile destinations)')
        elif not reached:
            session['blocked'] = f'deferred: selector {selector!r} does not resolve at the receiving Gateway'
        elif len(reached) > 1:
            session['blocked'] = (f'deferred: selector {selector!r} is ambiguous at the receiving '
                                  f"Gateway ({', '.join(sorted(reached))})")
        elif reached != {own}:
            session['blocked'] = f'deferred: selector {selector!r} reaches {next(iter(reached))}, not {own}'
        elif canonical is None or receiver.resolve(canonical) != {own}:
            session['blocked'] = f'deferred: no selector that reaches only {own} at the receiving Gateway'
        if session['blocked']:
            continue
        session['destination'] = destination = own
        state, owner = ownership(stores, destination, cache)
        if state == 'unavailable':
            session['blocked'] = f'deferred: engine flag unavailable ({owner})'
        elif state == 'none':
            if not gateway:
                session['blocked'] = 'deferred: no engine flag configured; a core question needs ownership proof'
            elif destination in moved:
                session['blocked'] = 'deferred: the conversation moved to the core and no engine flag is configured'
        elif (owner == 'new') == gateway:
            session['blocked'] = f'served by the {"new core" if owner == "new" else "old engine"} (engine flag)'
    active = {}
    for session in sessions:
        if not session['blocked']:
            active.setdefault(session['destination'], []).append(session)
    for destination, group in active.items():
        if len(group) > 1:
            names = ', '.join(f"{s['title']} ({s['source']})" for s in group)
            for session in group:
                session['blocked'] = f'deferred: {destination} is reached by more than one session ({names})'
    return sessions


def shadow_sessions(profile, sessions, known):
    """Placeholders for registered conversations whose entry could not be read tonight.

    They are never asked; they keep the conversation's key, its arbiter
    exclusion, its flag store and its 'moved to the core' status in force.
    """
    present = {s['conversation'] for s in sessions if s.get('conversation') and s['source'] != 'gateway'}
    names = {entry_name(spec) for cfg in inventory_sources(profile) if cfg['kind'] == 'core-entries'
             for spec in cfg['entries']}
    shadows = []
    for key, info in known.get('keys', {}).items():
        if key in present or not set(info.get('core', [])) & names:
            continue
        shadows.append(dict(
            id=f'unread:{key}', title=info.get('title') or key, source=info['core'][0],
            conversation=key, shadow=True, busy=False, excluded=bool(info.get('arbiter')),
            flag_store=info.get('flag_store'),
            inactive_reason='entry unreadable tonight; its conversation is held', turns=[]))
    return shadows


def remember(profile, sessions, known):
    """Record what tonight's entries say about their conversations, and the pending mappings."""
    keys = known.setdefault('keys', {})
    for session in sessions:
        key = session.get('conversation')
        if session['source'] == 'gateway' or not key:
            continue
        info = keys.setdefault(key, {})
        info['core'] = sorted(set(info.get('core', [])) | {session['source']})
        if session.get('flag_store'):
            info['flag_store'] = session['flag_store']
            if session['flag_store'] not in known.setdefault('flag_stores', []):
                known['flag_stores'].append(session['flag_store'])
        if session.get('shadow'):
            continue
        info['title'] = session['title']
        info['arbiter'] = bool(session.get('arbiter'))
    checkpoint(Path(profile['state_dir']) / 'destinations.json', dict(known, schema=KNOWN_SCHEMA))


def outstanding(cursors, sessions, notes, known):
    """Pending requests by conversation, across every source and session key.

    A pending request written before it recorded its conversation is mapped
    through its session or its core key once; the mapping is kept in
    destinations.json, so it survives the source being removed. A request
    that cannot be mapped stays listed as unmapped.
    """
    own = {str(s['id']): s.get('destination') or s.get('conversation') for s in sessions}
    mapped = known.setdefault('pending', {})
    by_destination, unmapped = {}, []
    for key, entry in cursors.items():
        pending = entry.get('pending_request')
        if not pending:
            continue
        destination = (pending.get('destination') or mapped.get(pending['request_id'])
                       or own.get(key) or core_conversation_of(key))
        if destination is None:
            unmapped.append(dict(session_id=key, request_id=pending['request_id']))
            notes.append(f"pending request {pending['request_id'][:8]} of session {key} cannot be mapped to a "
                         'conversation; answer or expire it')
            continue
        if not pending.get('destination'):
            mapped[pending['request_id']] = destination
        by_destination.setdefault(destination, []).append((key, pending))
    return by_destination, unmapped


def used_request_ids(entry, answers):
    """IDs this session must never reuse: pending, retained expired and answered requests."""
    used = {old['request_id'] for old in entry.get('expired_requests', [])}
    if entry.get('pending_request'):
        used.add(entry['pending_request']['request_id'])
    return used, answers


def fresh_request_id(being, session_id, through_turn, entry, answers):
    renewal = entry.get('renewals', 0)
    used, folder = used_request_ids(entry, answers)
    while True:
        candidate = request_id(being, session_id, through_turn, renewal)
        if candidate not in used and not (folder / f'{candidate}.json').exists():
            return candidate
        renewal += 1


def planned_range(profile, request):
    """The turn range a request was planned with, from the night plans that asked it."""
    nights = Path(profile['state_dir']) / 'nights'
    for plan_file in sorted(nights.glob('*/plan.json'), reverse=True) if nights.exists() else []:
        try:
            planned = json.loads(plan_file.read_text())
        except (OSError, ValueError):
            continue
        for item in planned.get('requests', []) + planned.get('deferred_by_quota', []):
            if item.get('request_id') == request and 'since_turn' in item:
                return dict(since_turn=item['since_turn'], since=item.get('since'))
    return None


def transcript_roots(cfg, spec, entry, harness):
    """Directories (glob patterns allowed) where the adapter keeps native transcripts: only the
    absolute roots the profile names, or the entry's own absolute `--state-dir` for Antigravity.
    Nothing is taken from the environment or a home directory; without roots the transcript is
    simply not located (a note, never a hold)."""
    configured = (spec.get('transcript_roots') or cfg.get('transcript_roots') or {}).get(harness)
    if configured:
        return [absolute_path(root, 'profile transcript_roots[]') for root in configured]
    if harness == 'antigravity':
        args = (entry.get('adapter') or {}).get('args') or []
        state_dir = next((args[i + 1] for i, arg in enumerate(args[:-1]) if arg == '--state-dir'), None)
        return [os.path.join(absolute_path(state_dir, 'entry.json adapter --state-dir'), 'agy-sdk', 'app', 'brain')] \
            if state_dir else []
    return []


TRANSCRIPT_PATTERNS = {
    'claude': '*/{native}.jsonl',
    'codex': '*/*/*/rollout-*-{native}.jsonl',
    'antigravity': '{native}/.system_generated/logs/transcript.jsonl',
}


def native_transcript(cfg, spec, entry, session):
    """The newest native transcript of a core session, or None; it is only stat()ed, never opened for writing."""
    harness, native = session.get('harness'), session.get('native_session')
    pattern = TRANSCRIPT_PATTERNS.get(harness)
    if not pattern or not native or not re.fullmatch(r'[A-Za-z0-9_-]+', native):
        return None
    matches = []
    for root in transcript_roots(cfg, spec, entry, harness):
        matches += glob.glob(os.path.join(root, pattern.format(native=native)))
    if not matches:
        return None
    stats = {path: os.stat(path) for path in set(matches)}
    newest = max(stats, key=lambda p: stats[p].st_mtime)
    return dict(path=newest, bytes=stats[newest].st_size, copies=len(stats),
                modified_at=dt.datetime.fromtimestamp(stats[newest].st_mtime, dt.timezone.utc)
                .replace(microsecond=0).isoformat())


def quota_state(profile):
    """Read an optional account-pool snapshot; unknown never blocks a dry run."""
    cfg = profile.get('quota') or {}
    path = cfg.get('status_file')
    if not path:
        return dict(state='unchecked', reason='no account-pool status configured; the Gateway capacity hold applies')
    try:
        snapshot = json.loads(Path(absolute_path(path, 'profile quota.status_file')).read_text())
    except (OSError, ValueError):
        return dict(state='unknown', reason='account-pool status unreadable')
    remaining = snapshot.get('remaining_fraction')
    minimum = cfg.get('min_remaining_fraction', 0.25)
    if not isinstance(remaining, (int, float)):
        return dict(state='unknown', reason='account-pool status has no remaining_fraction')
    if remaining < minimum:
        return dict(state='insufficient', remaining_fraction=remaining, minimum=minimum)
    return dict(state='sufficient', remaining_fraction=remaining, minimum=minimum)


HARNESS_NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,62}')


def recorded_harness(session, delta):
    """The harness the store recorded for the asked turns, or None when it does not say.

    A core session runs on one harness. A Gateway session records it per turn
    (`execution_harness`); a delta that spans several harnesses, or has a turn
    without one, has no single answering body.
    """
    if session.get('source') != 'gateway':
        found = {session.get('harness')}
    else:
        recorded = session.get('turn_harness') or {}
        found = {recorded.get(turn_id) for turn_id, *_ in delta}
    harness = found.pop() if len(found) == 1 else None
    return harness if isinstance(harness, str) and HARNESS_NAME.fullmatch(harness) else None


LABEL_BEING = re.compile(r'[a-z0-9][a-z0-9-]{0,30}')
LABELS_SCHEMA = 'dm.labels.registry/v1'
LABEL_BEING_REF = re.compile(r'dm:being:v1:[A-Za-z0-9_-]{43}')
LABEL_PART = re.compile(r'[a-z0-9][a-z0-9-]{0,62}')
LABEL_DISCRIMINATOR = re.compile(r'[a-z0-9]{2,8}')
LABEL_EMBODIMENT = re.compile(r'embodiment:[A-Za-z0-9:._-]{1,180}')
LABEL_OVERRIDE_FIELDS = frozenset({'discriminator', 'harness', 'host'})


class Unattributable(ValueError):
    """The destination pool's being cannot be named; nothing is written for it."""


def validate_registry(value):
    """daimon-matrix `labels.validate_registry`, mirrored rule for rule (rule 7.2): exactly the
    keys schema, beings and overrides; valid being refs and names, no shared name; overrides
    keyed by embodiment ID with only discriminator, harness and host. Patterns match whole
    strings. DaimonApp's dmk_curate validates by the same rules."""
    if not isinstance(value, dict) or set(value) != {'beings', 'overrides', 'schema'} \
            or value['schema'] != LABELS_SCHEMA:
        raise Unattributable('labels_registry_invalid')
    beings, overrides = value['beings'], value['overrides']
    if not isinstance(beings, dict) or not isinstance(overrides, dict):
        raise Unattributable('labels_registry_invalid')
    for ref, name in beings.items():
        if not LABEL_BEING_REF.fullmatch(ref) or not isinstance(name, str) or not LABEL_BEING.fullmatch(name):
            raise Unattributable('labels_registry_invalid')
    if len(set(beings.values())) != len(beings):
        raise Unattributable('labels_being_name_duplicated')
    for key, row in overrides.items():
        if not LABEL_EMBODIMENT.fullmatch(key) or not isinstance(row, dict) or not row \
                or set(row) - LABEL_OVERRIDE_FIELDS:
            raise Unattributable('labels_registry_invalid')
        for field, text in row.items():
            pattern = LABEL_DISCRIMINATOR if field == 'discriminator' else LABEL_PART
            if not isinstance(text, str) or not pattern.fullmatch(text):
                raise Unattributable('labels_registry_invalid')
    return value


def pool_owner(profile):
    """Who owns the harvest's destination pool, read from the owner's own files.

    The attribution invariant (#138 r3): `source_instance` is
    `<being>.<harness>@<host>`, where `being` is the labels registry's
    (`dm.labels.registry/v1`, daimon-matrix embodiment-labels) name for the
    `being_ref` of the binding that owns the destination pool, `host` is that
    binding's `body_ref` host, and `harness` is the harness of the session that
    produced the answer. The pool written to is the binding's own pool. A
    missing registry name or pool raises Unattributable (the item is held).

    The pool is resolved once, here, to an absolute path, and that path is what
    the answer keeps: the binding is checked by the reader's own validation
    (hmk_mcp.load_binding: an owner-local regular file whose pools have
    unique absolute databases), and the binding and registry are named by
    absolute paths. Nothing is resolved later against a working directory.
    """
    from hmk_mcp import load_binding  # the reader's binding validation, imported only here
    dmk = profile.get('routing', {}).get('dmk', {})
    if 'binding' not in dmk or 'labels' not in dmk:
        raise Unattributable('routing.dmk needs a binding and a labels registry')
    paths = [Path(absolute_path(dmk[key], f'profile routing.dmk.{key}')) for key in ('binding', 'labels')]
    try:
        raw = json.loads(paths[0].read_text())
    except (OSError, ValueError) as error:
        raise Unattributable(f'the binding is unreadable ({type(error).__name__})') from None
    for entry in raw.get('pools') if isinstance(raw, dict) and isinstance(raw.get('pools'), list) else []:
        if isinstance(entry, dict) and 'database' in entry:
            absolute_path(entry['database'], 'binding pools[].database')  # refused before the answer is taken
    try:
        binding = load_binding(paths[0])
    except (OSError, ValueError) as error:
        raise Unattributable(f'the binding is not valid for the reader ({error})') from None
    try:
        registry = json.loads(paths[1].read_text())
    except (OSError, ValueError) as error:
        raise Unattributable(f'the labels registry is unreadable ({type(error).__name__})') from None
    validate_registry(registry)
    if registry['overrides']:
        # A binding names a body, not an embodiment ID: an override cannot be matched to it.
        raise Unattributable('labels_override_unresolved: the registry has embodiment overrides and the '
                             'binding names no embodiment; no label is derived')
    if not isinstance(binding, dict):
        raise Unattributable('the binding is not a JSON object')
    name = registry['beings'].get(binding.get('being_ref'))
    if name is None:
        raise Unattributable('labels_being_name_missing: the registry names no being for the binding')
    parts = binding.get('body_ref', '').split(':') if isinstance(binding.get('body_ref'), str) else []
    if len(parts) != 3 or not all(LABEL_PART.fullmatch(part) for part in parts[:2]) or not parts[2]:
        raise Unattributable('the binding has no valid body_ref <kind>:<host>:<name>')
    pool = dmk.get('pool', 'main')
    databases = [p.get('database') for p in binding.get('pools') or [] if isinstance(p, dict) and p.get('name') == pool]
    if len(databases) != 1:
        raise Unattributable(f'the binding owns no single pool named {pool!r}')
    absolute_path(databases[0], 'binding pools[].database')
    return dict(being=name, being_ref=binding['being_ref'], host=parts[1], pool=pool, database=databases[0])


def body_label(owner, harness):
    """`<being>.<harness>@<host>` for a known owner and answering harness; None otherwise."""
    if not owner or not isinstance(harness, str) or not HARNESS_NAME.fullmatch(harness):
        return None
    label = f"{owner['being']}.{harness}@{owner['host']}"
    return label if len(label.encode()) <= 128 and not any(c.isspace() for c in label) else None


def plan(profile, *, now=None):
    """Tonight's plan and report. A live plan asks new-core sessions only: Gateway topics are
    harvested once they move to the new core (decided 2026-12-22), so none is left pending."""
    return _plan(profile, now=now, ask_gateway=False)


def _plan(profile, *, now=None, ask_gateway=True):
    now = now or now_utc()
    _, cursor_path, _, nights = state_paths(profile)
    cursors = load_cursors(cursor_path)['sessions']
    budget = profile['budget']
    max_sessions = int(budget.get('max_sessions_per_night', 6))
    min_turns = int(budget.get('min_completed_turns', 2))
    # A session with no cursor yet is asked only about recent work, never its whole history.
    lookback = now - dt.timedelta(days=float(budget.get('initial_lookback_days', 7)))
    quota = quota_state(profile)
    candidates, skipped = [], []
    sessions, notes = collect(profile)
    known = load_known(profile)
    sources = {}
    for session in sessions:
        if session.get('shadow'):
            continue
        summary = sources.setdefault(session['source'], dict(sessions=0, completed_turns=0))
        summary['sessions'] += 1
        summary['completed_turns'] += len(session['turns'])
    resolve_destinations(profile, sessions, notes, known)
    waiting, unmapped = outstanding(cursors, sessions, notes, known)
    remember(profile, sessions, known)
    for session in sessions:
        if session.get('shadow'):
            continue
        cursor = cursors.get(str(session['id']), {})
        since_turn = cursor.get('through_turn', 0)
        delta = [t for t in session['turns'] if t[0] > since_turn]
        if 'through_turn' not in cursor:
            delta = [t for t in delta if parse_time(t[1]) >= lookback]
        record = dict(session_id=session['id'], title=session['title'], source=session['source'])
        if session.get('selector'):
            record['selector'] = session['selector']
        if session.get('transcript'):
            record['transcript'] = session['transcript']['path']
        if session['blocked']:
            if delta:
                skipped.append(dict(record, reason=session['blocked']))
            continue
        if not delta:
            continue
        if len(delta) < min_turns:
            skipped.append(dict(record, reason=f'only {len(delta)} new turn(s); waits for more'))
            continue
        if profile['mode'] == 'live' and session['source'] == 'gateway' and not ask_gateway:
            # Decided 2026-12-22: old-engine topics are asked once they move to the new core.
            skipped.append(dict(record, reason=GATEWAY_WAITS))
            continue
        pending = cursor.get('pending_request')
        if pending:
            # The asked request stays the session's until it is answered or explicitly expired.
            already = 'already asked for this delta' if pending.get('through_turn') == delta[-1][0] else (
                f"asked through turn {pending.get('through_turn')}; newer turns wait")
            skipped.append(dict(record, reason=f"{already}; waiting for its answer "
                                               f"(request {pending['request_id'][:8]}, expire to ask again)"))
            continue
        # A conversation is asked once at a time, whichever source or session key asked it before.
        elsewhere = [(k, p) for k, p in waiting.get(session['destination'], []) if k != str(session['id'])]
        if elsewhere:
            key, other = elsewhere[0]
            skipped.append(dict(record, reason=f"request {other['request_id'][:8]} of session {key} is still "
                                               'pending for this conversation; answer or expire it first'))
            continue
        since = cursor.get('through_at') or lookback.replace(microsecond=0).isoformat()
        through_turn, through_at = delta[-1]
        candidates.append(dict(
            record, destination=session['destination'], busy_now=session['busy'], new_turns=len(delta),
            harness=recorded_harness(session, delta),
            since_turn=since_turn, since=since, through_turn=through_turn, through_at=through_at,
            request_id=fresh_request_id(profile['being'], session['id'], through_turn, cursor,
                                        state_paths(profile)[2])))
    # Most new activity first; the per-night cap bounds model use and quota.
    # Gateway sessions keep their numeric order; core sessions (string keys) follow.
    candidates.sort(key=lambda c: (-c['new_turns'], isinstance(c['session_id'], str), c['session_id']))
    selected = candidates[:max_sessions]
    for extra in candidates[max_sessions:]:
        skipped.append(dict(session_id=extra['session_id'], title=extra['title'], source=extra['source'],
                            reason='over the per-night session budget; next night'))
    blocked = quota['state'] == 'insufficient'
    for item in selected:
        item['text'] = QUESTIONNAIRE.format(being=profile['being'], since=item['since'])
    result = dict(schema=PLAN_SCHEMA, being=profile['being'], mode=profile['mode'],
                  planned_at=now.isoformat(), quota=quota,
                  requests=[] if blocked else selected,
                  deferred_by_quota=selected if blocked else [],
                  skipped=skipped, sources=sources, notes=notes, unmapped_pending=unmapped)
    night = nights / now.strftime('%Y-%m-%d')
    night.mkdir(parents=True, exist_ok=True, mode=0o700)
    checkpoint(night / 'plan.json', result)
    (night / 'report.md').write_text(night_report(result, profile))
    if profile['mode'] == 'live' and not blocked:
        state = load_cursors(cursor_path)
        for item in selected:
            entry = state['sessions'].setdefault(str(item['session_id']), {})
            # The request keeps its own range and conversation, so its answer's provenance never
            # depends on later cursor moves and other sources can see it is outstanding.
            entry['pending_request'] = dict(request_id=item['request_id'], destination=item['destination'],
                                            harness=item['harness'],
                                            since_turn=item['since_turn'], since=item['since'],
                                            through_turn=item['through_turn'],
                                            through_at=item['through_at'], planned_at=now.isoformat())
        checkpoint(cursor_path, state)
    return result


def revalidate(profile, planned):
    """Split a saved plan into requests still valid under the current profile and withheld ones.

    A plan can outlive the profile that made it (a rollback to the Gateway
    store alone, a new exclusion, a renewed session). Each request is sent
    only if its session is still an active destination with the same
    selector and, in live mode, is still that session's pending request.
    Withheld requests keep their pending cursor, so an answer that does
    arrive can still be ingested.
    """
    sessions, notes = collect(profile)
    known = load_known(profile)
    resolve_destinations(profile, sessions, notes, known)
    active = {str(s['id']): s for s in sessions if not s['blocked']}
    blocked = {str(s['id']): s['blocked'] for s in sessions if s['blocked']}
    cursors = load_cursors(state_paths(profile)[1])['sessions']
    pending = {k: (v.get('pending_request') or {}).get('request_id') for k, v in cursors.items()}
    waiting, _ = outstanding(cursors, sessions, notes, known)
    remember(profile, sessions, known)  # a legacy mapping learned here must outlive this call
    valid, withheld = [], []
    for item in planned['requests']:
        key = str(item['session_id'])
        session = active.get(key)
        selector = str(item.get('selector') or item['title'])
        others = [k for k, p in waiting.get(item.get('destination') or (session or {}).get('destination'), [])
                  if k != key]
        if session is None:
            reason = blocked.get(key) or 'no longer a session of this profile'
        elif session['selector'] != selector:
            reason = (f"saved selector {selector!r} is not the session's canonical selector "
                      f"{session['selector']!r}; a new plan is required")
        elif item.get('destination') and session['destination'] != item['destination']:
            reason = f"selector now reaches {session['destination']}, not {item['destination']}"
        elif others:
            reason = f'session {others[0]} has a pending request for this conversation'
        elif profile['mode'] == 'live' and pending.get(key) != item['request_id']:
            reason = 'no longer the pending request of this session'
        else:
            valid.append(item)
            continue
        withheld.append(dict(session_id=item['session_id'], title=item['title'],
                             request_id=item['request_id'], reason=reason))
    return valid, withheld


class HarvestDisabled(RuntimeError):
    """A harvest path this release does not run."""


GATEWAY_WAITS = ('Gateway topics are not asked live: they are harvested once they move to the new core '
                 '(decided 2026-12-22)')


def controller_calls(profile, planned, *, parent_instruction, now=None, withheld=None):
    """Refused: the Gateway `session_request` path is not used to ask live."""
    raise HarvestDisabled(GATEWAY_WAITS)


def _controller_calls(profile, planned, *, parent_instruction, now=None, withheld=None):
    """Controller calls for the sleep conversation's own turn to send, revalidated against the current profile."""
    now = now or now_utc()
    window = profile.get('window', {})
    expires = now + dt.timedelta(hours=float(window.get('hold_hours', 6)))
    valid, stale = revalidate(profile, planned)
    if withheld is not None:
        withheld.extend(stale)
    calls = []
    for item in valid:
        calls.append(dict(operation='session_request', arguments=dict(
            parent_instruction=parent_instruction, request_id=item['request_id'],
            selector=str(item.get('selector') or item['title']), text=item['text'],
            report_to_topic=False,
            hold=dict(start=dict(all=[{'idle': 'target'}, {'capacity': 'target'}]),
                      expires_at=expires.replace(microsecond=0).isoformat().replace('+00:00', 'Z')))))
    return calls


def scrub(text):
    found = False
    for pattern in SECRET_PATTERNS:
        text, count = pattern.subn('[withheld secret]', text)
        found = found or count > 0
    return text, found


def parse_answer(raw):
    """Extract the closed harvest block; anything else in the answer stays retained only."""
    match = re.search(r'<harvest>(.*?)</harvest>', raw, re.S)
    if not match:
        if re.search(r'(?i)\bnothing new\b|\bnada nuevo\b', raw):
            return []
        raise ValueError('answer has no <harvest> block')
    value = json.loads(match.group(1))
    items = value.get('items')
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError(f'harvest needs 0..{MAX_ITEMS} items')
    clean = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('harvest item must be an object')
        kind, destination, text = item.get('kind'), item.get('destination'), item.get('text')
        if kind not in KINDS or destination not in DESTINATIONS:
            raise ValueError('harvest item has an unsupported kind or destination')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('harvest item needs text')
        entry = dict(kind=kind, destination=destination, text=text.strip()[:MAX_ITEM_CHARS])
        for optional in ('target', 'corrects'):
            if isinstance(item.get(optional), str) and item[optional].strip():
                entry[optional] = item[optional].strip()[:MAX_ITEM_CHARS]
        if destination in {'skill_change', 'experiment'} and 'target' not in entry:
            raise ValueError(f'{destination} item needs a target')
        flagged = False
        for field in ('text', 'target', 'corrects'):
            if field in entry:
                entry[field], hit = scrub(entry[field])
                flagged = flagged or hit
        if flagged:
            entry['secret_withheld'] = True
        clean.append(entry)
    return clean


def ingest(profile, request, raw_answer, *, now=None):
    """Accept a text answer. Text alone names no answering body: the record carries no
    `source_instance` and its evidence says `body:unknown`. A body is named only by
    `collect`, from the core record of the turn that answered."""
    return _accept(profile, request, raw_answer, harness=None, answered_by=None, now=now)


def find_request(state, request):
    """(session key, cursor entry, request record) for a pending or expired request, or None."""
    found = next(((key, entry, entry['pending_request']) for key, entry in state['sessions'].items()
                  if entry.get('pending_request', {}).get('request_id') == request), None)
    # An explicitly expired request still accepts its late answer; nothing asked is lost.
    return found or next(((key, entry, old) for key, entry in state['sessions'].items()
                          for old in entry.get('expired_requests', []) if old.get('request_id') == request), None)


def _accept(profile, request, raw_answer, *, harness, answered_by, now=None):
    now = now or now_utc()
    _, cursor_path, answers, _ = state_paths(profile)
    state = load_cursors(cursor_path)
    owner = find_request(state, request)
    if owner is None:
        raise ValueError('unknown or already answered harvest request')
    key, entry, pending = owner
    items = parse_answer(raw_answer)
    harness = harness if isinstance(harness, str) and HARNESS_NAME.fullmatch(harness) else None
    try:
        owner, unattributable = pool_owner(profile), None
    except Unattributable as error:
        owner, unattributable = None, str(error)
    if 'since_turn' in pending:
        since_turn = pending['since_turn']
    else:  # a request planned before requests kept their range
        since_turn = (planned_range(profile, request) or {}).get('since_turn')
    record = dict(schema=ANSWER_SCHEMA, being=profile['being'], session_id=int(key) if key.isdigit() else key,
                  # The request's own range, never a later cursor; unknown provenance is marked.
                  request_id=request, since_turn=since_turn,
                  through_turn=pending['through_turn'], through_at=pending['through_at'],
                  answered_at=now.isoformat(), items=items,
                  # Attribution is fixed here, at acceptance (the #138 r3 invariant, pool_owner):
                  # the destination pool's being and host, and the harness that answered. The
                  # asked range's harness stays evidence only; a later profile changes nothing.
                  harness=harness, range_harness=pending.get('harness'), pool=owner,
                  source_instance=body_label(owner, harness),
                  answer_sha256=hashlib.sha256(raw_answer.encode()).hexdigest(),
                  consolidated=[])
    if unattributable:
        record['attribution_hold'] = unattributable
    if answered_by:
        record['answered_by'] = answered_by
    if since_turn is None:
        record['provenance'] = 'since_turn unavailable: the request kept no range and no plan names it'
    answers.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = answers / f'{request}.json'
    if target.exists():
        raise ValueError('answer already recorded')
    checkpoint(target, record)
    if pending['through_turn'] > entry.get('through_turn', -1):
        entry.update(through_turn=pending['through_turn'], through_at=pending['through_at'])
    entry.update(last_request=request, last_answered_at=now.isoformat())
    if entry.get('pending_request', {}).get('request_id') == request:
        entry.pop('pending_request')
    # The matching expired record is resolved too (older states could hold both under one ID).
    entry['expired_requests'] = [old for old in entry.get('expired_requests', []) if old['request_id'] != request]
    if not entry['expired_requests']:
        entry.pop('expired_requests')
    checkpoint(cursor_path, state)
    return record


def expire(profile, request, *, now=None):
    """Explicitly give up waiting for a pending request so the session can be asked again.

    The request is kept under expired_requests: a late answer is still ingested.
    """
    now = now or now_utc()
    cursor_path = state_paths(profile)[1]
    state = load_cursors(cursor_path)
    for entry in state['sessions'].values():
        pending = entry.get('pending_request')
        if pending and pending.get('request_id') == request:
            # Snapshot the range it was asked with before the cursor can move on.
            if 'since_turn' not in pending:
                recovered = planned_range(profile, request)
                pending.update(recovered or dict(since_turn=None, provenance='range unavailable'))
            entry.setdefault('expired_requests', []).append(dict(entry.pop('pending_request'), expired_at=now.isoformat()))
            # The renewed question gets a distinct ID, stable through ordinary replans.
            entry['renewals'] = entry.get('renewals', 0) + 1
            checkpoint(cursor_path, state)
            return pending
    raise ValueError('no pending harvest request with that ID')


HARVEST_MODULE = 'harvest'


def harvest_dedup(request):
    """The dedup key of the core original that carries a harvest question."""
    return f'harvest:{request}'


CORE_SESSION_KEY = re.compile(r'core:([A-Za-z0-9_.-]+):(.+)')


def core_store_of(profile, key):
    """(entry name, core.sqlite) of the owner's own core entry a `core:<entry>:<session>` key names."""
    match = CORE_SESSION_KEY.fullmatch(str(key))
    if not match:
        raise HarvestDisabled(f'session {key} is not a new-core session; {GATEWAY_WAITS}')
    name = match.group(1)
    specs = [spec for source in inventory_sources(profile) if source.get('kind') == 'core-entries'
             for spec in source['entries'] if entry_name(spec) == name]
    if len(specs) != 1:
        raise ValueError(f'the profile names no single core entry {name!r}')
    entry = checked_entry(json.loads(entry_file(specs[0]).read_text()))
    if str(entry.get('being', '')).casefold() != profile['being'].casefold():
        raise ValueError(f'core entry {name} is not {profile["being"]}\'s own')
    return name, Path(entry['dir']) / 'core.sqlite'


def ingress_item(profile, request):
    """What the sleep component admits at the core ingress for one pending request: the
    conversation, the dedup key and the `harvest` module payload. Nothing is sent here."""
    state = load_cursors(state_paths(profile)[1])
    found = next(((key, entry['pending_request']) for key, entry in state['sessions'].items()
                  if entry.get('pending_request', {}).get('request_id') == request), None)
    if found is None:
        raise ValueError('no pending harvest request with that ID')
    key, pending = found
    name, _ = core_store_of(profile, key)
    if not pending.get('destination'):
        raise ValueError('the pending request names no conversation')
    dedup = harvest_dedup(request)
    return dict(request_id=request, entry=name, session_id=key, conversation=pending['destination'], dedup=dedup,
                payload=dict(module=HARVEST_MODULE, dedup=dedup,
                             text=QUESTIONNAIRE.format(being=profile['being'], since=pending['since'])))


def read_core_answer(profile, request):
    """What the core recorded for one harvest question, read-only.

    The question is the single original with dedup `harvest:<request>`, authored by
    module `harvest`. Every turn that carried it is counted: while any is unfinished
    (or none exists yet) the answer is pending; exactly one completed turn answers it,
    in the request's own conversation, with only internal deliveries. The harness is
    that turn's session harness, read from the core record and nowhere else.
    The answering turn must carry only the question (exclusive coverage); otherwise, and on
    any other doubt, the answer is held and nothing is accepted.
    Returns dict(state='pending'|'held'|'answered', ...).
    """
    state = load_cursors(state_paths(profile)[1])
    found = find_request(state, request)
    if found is None:
        raise ValueError('unknown or already answered harvest request')
    key, _, pending = found
    name, database = core_store_of(profile, key)
    conversation = pending.get('destination')
    with closing(open_core_readonly(database)) as con:
        originals = con.execute("SELECT id, body FROM docs WHERE kind='original' "
                                "AND json_extract(body, '$.dedup') = ?", (harvest_dedup(request),)).fetchall()
        if not originals:
            return dict(state='pending', reason='the core has not admitted the question yet')
        if len(originals) != 1:
            return dict(state='held', reason=f'{len(originals)} originals carry the question')
        oid, body = originals[0]
        original = require(json.loads(body), dict, 'core original')
        author = original.get('author') or {}
        if not isinstance(author, dict) or (author.get('kind'), author.get('name')) != ('module', HARVEST_MODULE):
            return dict(state='held', reason='the original is not authored by module harvest')
        address = original.get('return_address') or {}
        if original.get('wake') != 'routine' or address != dict(surface='internal', conversation=conversation,
                                                                 message=None):
            return dict(state='held', reason='the original is not the harvest routine returning internally to '
                                             'the requested conversation')
        turns = []
        for tid, tbody in con.execute("SELECT id, body FROM docs WHERE kind='turn'"):
            turn = require(json.loads(tbody), dict, 'core turn')
            if oid in (turn.get('originals') or []):
                turns.append((tid, turn))
        if not turns:
            return dict(state='pending', reason='no turn has taken the question yet', linked_turns=0)
        states = [(turn.get('state') or {}) for _, turn in turns]
        if any(st.get('state') != 'finished' for st in states):
            return dict(state='pending', reason='a turn carrying the question has not finished',
                        linked_turns=len(turns))
        completed = [(tid, turn) for (tid, turn), st in zip(turns, states)
                     if isinstance(st.get('result'), dict) and st['result'].get('result') == 'completed']
        if len(completed) != 1:
            return dict(state='held', linked_turns=len(turns),
                        reason=(f'{len(completed)} completed turns carried the question; no single answering body'
                                if completed else 'no turn carrying the question completed'))
        tid, turn = completed[0]
        carried = turn.get('originals') or []
        if carried != [oid]:
            # An answer covering anything besides the question (an alert, a person's message) is
            # not the harvest's answer alone: nothing is accepted, the owner reviews it.
            return dict(state='held', linked_turns=len(turns),
                        reason=f'the answering turn carried {len(carried)} originals, not only the harvest question')
        row = con.execute("SELECT body FROM docs WHERE kind='session' AND id=?", (turn.get('session'),)).fetchone()
        session = require(json.loads(row[0]), dict, 'core session') if row else {}
        parts, elsewhere = [], 0
        for (dbody,) in con.execute("SELECT body FROM docs WHERE kind='delivery'"):
            delivery = require(json.loads(dbody), dict, 'core delivery')
            if delivery.get('turn') == tid:
                parts.append(delivery)
            elif oid in (delivery.get('covers') or []):
                elsewhere += 1
    if session.get('conversation') != conversation:
        return dict(state='held', linked_turns=len(turns),
                    reason='the answering turn is not in the conversation the request asked')
    harness = session.get('harness')
    if not isinstance(harness, str) or not HARNESS_NAME.fullmatch(harness):
        return dict(state='held', linked_turns=len(turns), reason='the answering session records no harness')
    text, why = answer_text(parts, oid, address)
    if elsewhere:
        why = 'another turn has a delivery covering the question'
    if why:
        return dict(state='held', linked_turns=len(turns), reason=why)
    return dict(state='answered', text=text, harness=harness, linked_turns=len(turns),
                answered_by=dict(entry=name, conversation=conversation, original=oid, turn=tid,
                                 session=turn.get('session')))


def answer_text(deliveries, oid, address):
    """The answering turn's own reply, by the core's delivery contract (daimon-core model.rs
    `Delivery`, engine/turns.rs `deliver_parts`), or (None, why it is held).

    Every delivery of the turn goes to the question's own internal return address and covers
    exactly the question: an uncovered delivery (interim text said while the turn ran, a
    draft) or one covering anything else holds the answer. Only `answer` deliveries supply
    text, and they must be one complete set of published parts 0..n-1, each index once, all
    of the same `parts` n. A `notice` (the harness's status, which may share an answer's part
    index) is not text; progress, files and late texts hold the answer.
    """
    answer = []
    for d in deliveries:
        to = d.get('destination') or {}
        if to.get('surface') != 'internal':
            return None, 'a delivery of the answering turn left the core'
        if to != address:  # the whole internal address: surface, conversation and message
            return None, 'a delivery of the answering turn went to another internal address'
        if (d.get('covers') or []) != [oid]:
            return None, ('a delivery of the answering turn covers nothing (interim or draft text)'
                          if not d.get('covers') else 'a delivery of the answering turn covers another original')
        if d.get('late') is not None:
            return None, 'the answering turn published a late text'
        if d.get('kind') == 'notice':
            continue
        if d.get('kind') != 'answer':
            return None, f"the answering turn has a {d.get('kind') or 'kindless'} delivery"
        answer.append(d)
    if not answer:
        return None, 'the answering turn delivered no answer'
    count = answer[0].get('parts')
    indexes = sorted(d.get('part') for d in answer if type(d.get('part')) is int)
    if type(count) is not int or any(d.get('parts') != count for d in answer) or indexes != list(range(count)) \
            or len(answer) != count:
        return None, 'the answer is not one complete set of uniquely numbered parts'
    if any((d.get('state') or {}).get('state') != 'published' or not isinstance(d.get('text'), str)
           for d in answer):
        return None, 'an answer part is not published text'
    text = '\n\n'.join(d['text'] for d in sorted(answer, key=lambda d: d['part']))
    if not text.strip():
        return None, 'the answering turn delivered no text'
    return text, None


def collect_answer(profile, request, *, now=None):
    """Read one request's answer from the core record and, when it is answered, accept it
    with the answering turn's harness. Pending and held answers change nothing."""
    found = read_core_answer(profile, request)
    if found['state'] == 'answered':
        found['record'] = _accept(profile, request, found['text'], harness=found['harness'],
                                  answered_by=found['answered_by'], now=now)
    return found


HARVEST_SOURCE_VERSION = 'dmk-session-harvest/v1'


def item_event_id(answer, index):
    """One stable key per request and item: two answers never share a record."""
    return f"{answer['request_id']}#{index + 1}"


def native_metadata(answer, item, index):
    """The provenance of a harvested DMK record in DMK's own native fields
    (native_records.SOURCE_FIELDS): DMK refuses any other key.

    The answering conversation reported it (`mode: reported`, `reported_at`
    the answer time); the request item is the source event; session, delta
    end, harvest date and kind stay as attributed evidence. `source_instance`
    is the label fixed when the answer was accepted (pool_owner, body_label);
    when the answering harness is unknown it is absent and the evidence says
    `body:unknown`. `range-body` is the harness of the asked turns.
    """
    key = str(answer['session_id'])
    meta = dict(source_version=HARVEST_SOURCE_VERSION, source_event_id=item_event_id(answer, index),
                source_uri=f"session-harvest:{answer['being']}:{key}"[:512], mode='reported',
                reported_at=int(parse_time(answer['answered_at']).timestamp()),
                evidence=[e[:512] for e in (f'session:{key}', f"request:{answer['request_id']}",
                                            f"through:{answer['through_at']}",
                                            f"harvested:{answer['answered_at'][:10]}", f"kind:{item['kind']}",
                                            f"body:{answer.get('harness') or 'unknown'}",
                                            f"range-body:{answer.get('range_harness') or 'unknown'}")]
                + ([f"turn:{answer['answered_by']['turn']}"[:512]] if answer.get('answered_by') else []))
    if answer.get('source_instance'):
        meta['source_instance'] = answer['source_instance']
    return meta


def route(profile, answer, item, index):
    """One effect description per item; nothing here performs the effect."""
    routing = profile.get('routing', {})
    stamp = answer['answered_at'][:10]
    provenance = dict(source='session-harvest', being=answer['being'], session_id=answer['session_id'],
                      request_id=answer['request_id'], through_at=answer['through_at'],
                      harvested_on=stamp, kind=item['kind'])
    if item.get('corrects'):
        provenance['corrects'] = item['corrects']
    destination = item['destination']
    if item.get('secret_withheld'):
        return dict(destination=destination, action='hold',
                    reason='a secret-like value was withheld; the owner reviews this item')
    if destination == 'dmk' and not (answer.get('pool') or {}).get('database'):
        return dict(destination='dmk', action='hold',
                    reason='attribution: ' + (answer.get('attribution_hold') or
                                              'the answer was accepted without a destination pool owner'))
    database = (answer.get('pool') or {}).get('database')
    try:
        absolute_path(database, 'state answer pool.database')
    except PathRejected:
        database = None
    if destination == 'dmk' and database is None:
        # An answer accepted by an earlier reader may keep a relative pool; it is never resolved
        # against the consolidating process's working directory, for a write or a retry lookup.
        return dict(destination='dmk', action='hold',
                    reason='the accepted pool database is not an absolute path; nothing is written or looked up')
    if destination == 'dmk':
        dmk = routing.get('dmk', {})
        command, unbound = writer_command(dmk)
        if unbound:
            return dict(destination='dmk', action='hold', reason=unbound)
        title = (f"{item['kind'].capitalize()} from session {answer['session_id']} ({stamp}) "
                 f"· request {answer['request_id']} #{index + 1}")
        raw = item['text'] + (f"\n\nCorrects: {item['corrects']}" if item.get('corrects') else '')
        tags = ['session-harvest', item['kind']] + (['correction'] if item.get('corrects') else [])
        argv = command + [
            'add-text', '--create-only', '--shelf', dmk.get('shelf', 'library'), '--title', title, '--raw', raw,
            '--tags', ','.join(tags),
            '--type', 'procedural' if item['kind'] in {'practice', 'operational'} else 'semantic',
            '--metadata-json', json.dumps(native_metadata(answer, item, index), sort_keys=True)]
        return dict(destination='dmk', action='add-text', argv=argv, title=title, raw=raw,
                    database=answer['pool']['database'], metadata=native_metadata(answer, item, index),
                    shelf=dmk.get('shelf', 'library'), command=command,
                    event_id=item_event_id(answer, index))
    if destination in {'skill_change', 'new_skill'}:
        skills = routing.get('skills', {})
        name = item.get('target') or 'new-skill'
        outbox = skills.get('outbox')
        return dict(destination=destination, action='skill-proposal', repo=skills.get('repo', 'AlterMundi/Skills'),
                    file=str(Path(outbox) / f"{stamp}-{answer['request_id'][:8]}-{index + 1}-{slug(name)}.md") if outbox else None,
                    skill=name, body=proposal_body(item, provenance))
    if destination == 'context':
        outbox = routing.get('context', {}).get('outbox')
        return dict(destination='context', action='context-proposal',
                    file=str(Path(outbox) / f"{stamp}-{answer['request_id'][:8]}-{index + 1}.md") if outbox else None,
                    body=proposal_body(item, provenance))
    experiments = {e['name']: e for e in routing.get('experiments', [])}
    selected = experiments.get(item['target'])
    if selected is None:
        return dict(destination='experiment', action='hold',
                    reason=f"no configured experiment log named {item['target']!r}")
    return dict(destination='experiment', action='append-log', log=selected['log'],
                entry=f"- {stamp} · session {answer['session_id']} · {item['kind']}: {item['text']}"
                      f" (harvest {answer['request_id'][:8]})\n")


def slug(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')[:40] or 'item'


def proposal_body(item, provenance):
    lines = [f"# {item['destination'].replace('_', ' ').title()}: {item.get('target', 'proposal')}", '',
             item['text'], '']
    if item.get('corrects'):
        lines += [f"Corrects: {item['corrects']}", '']
    lines += ['Provenance: ' + json.dumps(provenance, sort_keys=True), '',
              'Proposal only. Review before any pull request or merge.']
    return '\n'.join(lines) + '\n'


def consolidate(profile, *, apply=False, runner=subprocess.run):
    _, _, answers, _ = state_paths(profile)
    effects = []
    if not answers.exists():
        return effects
    live = apply and profile['mode'] == 'live'
    retained = [(path, json.loads(path.read_text())) for path in sorted(answers.glob('*.json'))]
    for path, answer in retained:  # before any effect: a kept pool that is not absolute stops the run
        if (answer.get('pool') or {}).get('database') is not None:
            absolute_path(answer['pool']['database'], 'state answer pool.database')
    for path in sorted(answers.glob('*.json')):
        answer = json.loads(path.read_text())
        done = set(answer.get('consolidated', []))
        for index, item in enumerate(answer['items']):
            if index in done:
                continue
            effect = route(profile, answer, item, index)
            effect['request_id'], effect['item'] = answer['request_id'], index
            if live and effect['action'] != 'hold':
                try:
                    perform(effect, runner)
                except DivergentRecord as e:
                    # Never overwrite and never acknowledge: the owner reviews it.
                    effect.update(action='hold', reason=str(e))
                    effects.append(effect)
                    continue
                answer.setdefault('consolidated', []).append(index)
                checkpoint(path, answer)
                effect['performed'] = True
            effects.append(effect)
    return effects


class DivergentRecord(ValueError):
    """The item's title is taken by a record that is not this item's committed write."""


def writer_command(dmk):
    """The bound runtime's own memoryctl, run directly: `routing.dmk.memoryctl` is the absolute
    path of the runtime's scripts/memoryctl.py. A workspace wrapper (scripts/dmk) sources its
    own .env after it receives its environment and can point the write at another pool, so a
    `command` is not accepted. Returns (argv prefix, None) or (None, hold reason)."""
    if 'command' in dmk:
        # Refused even beside a valid memoryctl, so no profile can be read as using the wrapper.
        return None, ('routing.dmk.command is not accepted: the harvest calls the bound runtime directly; '
                      'remove it and set routing.dmk.memoryctl')
    path = dmk.get('memoryctl')
    if not isinstance(path, str) or not path.startswith('/') or Path(path).name != 'memoryctl.py':
        return None, 'routing.dmk.memoryctl must be the absolute path of the bound runtime\'s memoryctl.py'
    if not Path(path).is_file():
        return None, f'routing.dmk.memoryctl {path} does not exist'
    return [sys.executable, '-B', path], None


POOL_DB_VARS = ('HMK_DB_PATH', 'HERMES_DB_PATH')
POOL_BASE_VARS = ('HMK_AGENT_MEMORY_BASE', 'AGENT_MEMORY_BASE', 'HMK_BASE_DIR', 'HERMES_AGENT_MEMORY_BASE')


def pool_env(effect):
    """The writer is pointed at the binding's own pool, the one the label was derived from,
    whatever the inherited environment names: as the workspace wrapper does for a caller that
    names a pool (#142), every pool variable is set to that one pool and no inherited vault
    stays. The database was resolved to an absolute path at acceptance."""
    database = absolute_path(effect['database'], 'state answer pool.database')
    env = {k: v for k, v in os.environ.items() if k != 'HMK_VAULT_DIR'}
    env.update({k: database for k in POOL_DB_VARS})
    env.update({k: os.path.dirname(database) for k in POOL_BASE_VARS})
    return env


def perform(effect, runner):
    action = effect['action']
    if action == 'add-text':
        try:
            runner(effect['argv'], check=True, capture_output=True, text=True, env=pool_env(effect))
        except subprocess.CalledProcessError as e:
            if 'native record conflict' not in f'{e.stderr or ""}{e.stdout or ""}':
                raise
            # A retry after a committed write whose checkpoint was lost: acknowledge it only
            # if the record under that title is exactly this item's write.
            if not committed_as_expected(effect, runner):
                raise DivergentRecord(f"a different record holds the title {effect['title']!r}; "
                                      'nothing was written or acknowledged') from e
    elif action in {'skill-proposal', 'context-proposal'}:
        if not effect.get('file'):
            raise ValueError(f'{action} needs a configured outbox')
        target = Path(effect['file'])
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise ValueError('proposal file already exists; nothing is overwritten')
        target.write_text(effect['body'])
    elif action == 'append-log':
        with open(effect['log'], 'a', encoding='utf-8') as handle:
            handle.write(effect['entry'])
    else:
        raise ValueError(f'unsupported effect {action}')


def writer_text(text):
    """memoryctl.normalize_text: what the writer stores for a given input."""
    return text.replace('\r\n', '\n').replace('\r', '\n').strip()


def committed_as_expected(effect, runner):
    """True only if the record under the title is exactly this item's write: same text as the
    writer stores it and every provenance field the item supplied, `reported_at` included, with
    no other field (an absent `source_instance` must be absent there too)."""
    done = runner(effect['command'] + ['search', '--query', effect['title'], '--shelf', effect['shelf'],
                                       '--limit', '20'], check=True, capture_output=True, text=True,
                  env=pool_env(effect))
    try:
        rows = json.loads(done.stdout)
    except (TypeError, ValueError):
        return False
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get('title') != effect['title']:
            continue
        try:
            meta = json.loads(row.get('source_metadata_json') or '{}')
        except ValueError:
            return False
        if not isinstance(meta, dict) or writer_text(row.get('raw') or '') != writer_text(effect['raw']):
            return False
        expected = effect['metadata']
        stored = {k: v for k, v in meta.items() if v is not None}
        return stored == expected
    return False


def night_report(result, profile):
    budget = profile['budget']
    lines = [f"# Sleep harvest · {result['being']} · {result['planned_at'][:10]}", '',
             f"Mode: **{result['mode']}**" + (' (nothing was sent)' if result['mode'] == 'dry-run' else ''),
             '',
             f"Quota: {result['quota']['state']}" + (f" ({result['quota']['reason']})" if result['quota'].get('reason') else ''),
             '',
             f"Budget: at most {budget.get('max_sessions_per_night', 6)} sessions per night; "
             f"a session needs {budget.get('min_completed_turns', 2)} or more new completed turns.", '']
    if result['requests']:
        lines += ['## Would ask' if result['mode'] == 'dry-run' else '## Asked', '',
                  '| Session | New turns | Since | Through | Busy now | Request |', '|---|---|---|---|---|---|']
        for item in result['requests']:
            lines.append(f"| {item['title']} | {item['new_turns']} | {item['since'][:16].replace('T', ' ')} | "
                         f"{item['through_at'][:16].replace('T', ' ')} | "
                         f"{'yes (held until idle)' if item['busy_now'] else 'no'} | {item['request_id'][:8]} |")
        lines.append('')
    if result['deferred_by_quota']:
        lines += ['## Deferred by quota', ''] + [f"- {i['title']}" for i in result['deferred_by_quota']] + ['']
    if result['skipped']:
        lines += ['## Not asked tonight', ''] + [f"- {s['title']}: {s['reason']}" for s in result['skipped']] + ['']
    if result.get('sources'):
        lines += ['## Sources', ''] + [f"- {name}: {s['sessions']} session(s), {s['completed_turns']} completed turn(s)"
                                       for name, s in result['sources'].items()] + ['']
    if result.get('notes'):
        lines += ['## Notes', ''] + [f'- {note}' for note in result['notes']] + ['']
    lines += ['## Questionnaire', '', '~~~text',
              QUESTIONNAIRE.format(being=result['being'], since='<last harvest>'), '~~~', '']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('plan', 'requests', 'ingress', 'collect', 'ingest', 'expire', 'consolidate', 'status'):
        p = sub.add_parser(name)
        p.add_argument('--profile', required=True)
        if name == 'requests':
            p.add_argument('--parent-instruction', required=True)
            p.add_argument('--night', help='YYYY-MM-DD; defaults to the latest plan')
        if name in ('ingest', 'expire', 'collect', 'ingress'):
            p.add_argument('--request-id', required=True)
        if name == 'ingest':
            p.add_argument('--answer-file', required=True)
        if name == 'consolidate':
            p.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        if getattr(args, 'answer_file', None) is not None:
            absolute_path(args.answer_file, 'cli --answer-file')
        profile = load_profile(args.profile)
        return command(args, profile)
    except PathRejected as refused:
        print(f'session_harvest: {refused}', file=sys.stderr)
        return 2
    except HarvestDisabled as refused:
        print(f'session_harvest: {refused}', file=sys.stderr)
        return 3


def command(args, profile):
    if args.command == 'requests':
        raise HarvestDisabled(GATEWAY_WAITS)  # before anything is read or written
    if args.command == 'plan':
        result = plan(profile)
        print(json.dumps(dict(requests=len(result['requests']), skipped=len(result['skipped']),
                              quota=result['quota']['state'], mode=result['mode'],
                              sources=result['sources'], notes=result['notes']), ensure_ascii=False))
    elif args.command == 'ingest':
        record = ingest(profile, args.request_id, Path(args.answer_file).read_text())
        print(json.dumps(dict(request_id=record['request_id'], items=len(record['items']))))
    elif args.command == 'ingress':
        print(json.dumps(ingress_item(profile, args.request_id), ensure_ascii=False))
    elif args.command == 'collect':
        found = collect_answer(profile, args.request_id)
        record = found.pop('record', None)
        found.pop('text', None)
        if record:
            found.update(items=len(record['items']), source_instance=record.get('source_instance'))
        print(json.dumps(found, ensure_ascii=False))
        return 0 if found['state'] != 'held' else 4
    elif args.command == 'expire':
        print(json.dumps(dict(expired=expire(profile, args.request_id)['request_id'])))
    elif args.command == 'consolidate':
        for effect in consolidate(profile, apply=args.apply):
            effect.pop('body', None)
            print(json.dumps(effect, ensure_ascii=False))
    else:
        _, cursor_path, _, nights = state_paths(profile)
        latest = max(nights.iterdir(), default=None) if nights.exists() else None
        print(json.dumps(dict(cursors=load_cursors(cursor_path)['sessions'],
                              latest_night=latest.name if latest else None)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
