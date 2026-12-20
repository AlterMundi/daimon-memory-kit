"""Claude-served turns of an enrolled paired general conversation.

A Gateway may serve the paired general entry through the Claude harness. Its
turns then run in Claude Code sessions, while the Codex binding of the same
entry receives nothing. This module keeps that move visible and recoverable:

- ``verify`` fails loudly when a turn of the entry ran on a native session that
  no binding captures, so a daily cycle never succeeds with silently zero pages;
- ``select`` is the explicit reconciliation: it reviews the entry's Claude
  sessions since a bounded, explicit time, locates each transcript under the
  configured root and retains an immutable selection receipt;
- ``capture`` seals the authenticated paired human's Gateway originals that the
  selected Claude transcript received, matched exactly, into the existing inbox.

The Gateway remains the authority for attribution: only its retained original
of the paired human, linked to a settled Claude turn of the selected session,
is captured, and only when the transcript carries that exact original under its
``[Gateway original <id>]`` marker. No model is called and nothing is written to
the Gateway, the Claude transcript or the Codex binding.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import uuid

from capture_inbox import Inbox, sha, wire
from codex_coordinator import checkpoint

CLAUDE_SCHEMA = 'dmk.paired-claude-inputs/v1'
SELECTION_SCHEMA = 'dmk.paired-claude-selection/v1'
BINDING = 'claude-binding.json'
RECEIPTS = 'claude-selections'
SETTLED = ('claude_replied', 'claude_unconfirmed')
BATCH = 8
BATCHES_PER_RUN = 4
MAX_TEXT_BYTES = 65536
MAX_TRANSCRIPT_BYTES = 512 * 1024 * 1024
COMPARE_CHUNK = 1024 * 1024
MARKER = re.compile(r'\s*(<pasted_content\b[^>]*>\s*)?\[Gateway original '
                    r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\]\n')
SURFACE = re.compile(r'From: [^\n]{1,80}\n')
FILES = '\n[Retained original file attachments]\n'
CHANNELS = {'human_message', 'human_voice_transcription'}


class UnselectedNativeSource(ValueError):
    """A turn of the paired entry ran on a native session no binding captures."""


def moment(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else None
    if result is None or result.tzinfo is None:
        raise ValueError('explicit timezone-aware time required')
    return result


def native_id(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise ValueError('exact native session UUID required')
    return value


def columns(con, table):
    return {row[1] for row in con.execute(f'PRAGMA table_info("{table}")')}


def entry(profile, config, con):
    """The enrolled general entry: (session row, chat, topic) of the paired human."""
    from paired_sleep import conversation_registry

    _, coordinates = conversation_registry(profile)
    human = config['human_id']
    chat, topic = (human, 1) if coordinates is None else coordinates[1:]
    if coordinates is not None and coordinates[0] != human:
        raise ValueError('Gateway actor differs from paired enrollment')
    cwd = 'cwd' if 'cwd' in columns(con, 'sessions') else 'NULL'
    rows = con.execute(f'SELECT id, {cwd} FROM sessions WHERE creator_user_id=? AND chat_id=? AND thread_id=?',
                       (human, chat, topic)).fetchall()
    if len(rows) != 1:
        raise ValueError('one enrolled paired general entry is required')
    return rows[0][0], rows[0][1], chat, topic


def entry_turns(con, session, *, after_turn=0):
    """Native turns of the entry: (id, harness, native session, started_at)."""
    # A registry without the harness journal predates Claude-served entries;
    # its Codex entry stays verified by the enrolled native binding alone.
    if not {'execution_harness', 'started_at'} <= columns(con, 'turns'):
        return []
    return con.execute('''
        SELECT id, execution_harness, native_thread_id, started_at FROM turns
         WHERE session_id=? AND native_thread_id IS NOT NULL AND length(native_thread_id)>0
           AND id>? ORDER BY id
    ''', (session, after_turn)).fetchall()


def private_file(path, root):
    """Open one regular, owner-private transcript strictly inside its root."""
    root = Path(root).resolve(strict=True)
    path = Path(path)
    if path.is_symlink() or path.resolve() != path or not path.is_relative_to(root) or path == root:
        raise ValueError('Claude transcript is outside its configured root')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > MAX_TRANSCRIPT_BYTES:
        os.close(fd)
        raise ValueError('regular owner-local Claude transcript within its bound required')
    return os.fdopen(fd, 'rb')


def same_prefix(shorter, longer):
    """Whether one open transcript is a byte prefix of another (a pool slot copy)."""
    shorter.seek(0); longer.seek(0)
    while chunk := shorter.read(COMPARE_CHUNK):
        if longer.read(len(chunk)) != chunk:
            return False
    return True


def locate(root, session):
    """The one current main transcript of a Claude session under the configured root.

    The root is a Claude projects directory (``<root>/<project>/<session>.jsonl``)
    or a pool of account slots (``<root>/<slot>/config/projects/<project>/...``).
    The pool may move a session to another slot by copying its transcript, so the
    session is located by ID at each use. Several copies are accepted only when
    every other copy is a byte prefix of the longest one, which is then current;
    any other duplicate is ambiguous and refused.
    """
    root = Path(root).resolve(strict=True)
    name = f'{native_id(session)}.jsonl'
    found = sorted({*root.glob(f'*/{name}'), *root.glob(f'*/config/projects/*/{name}')})
    if not found:
        raise ValueError('one Claude transcript for the selected session required')
    opened = []
    try:
        for path in found:
            opened.append((path, private_file(path, root)))
        opened.sort(key=lambda item: os.fstat(item[1].fileno()).st_size)
        current, longest = opened[-1]
        if any(not same_prefix(other, longest) for _, other in opened[:-1]):
            raise ValueError('ambiguous Claude transcripts for the selected session')
    finally:
        for _, source in opened:
            source.close()
    return str(current)


def workspaces(config, cwd):
    """Working directories authorized for the paired entry: current, enrolled and reselected."""
    import forward_capture

    binding = config['binding']
    values = [cwd, *binding['allowed_cwds'],
              *forward_capture.reselected_workspaces(binding, binding['selected_session_id'])]
    return [value for index, value in enumerate(values)
            if isinstance(value, str) and value not in values[:index]]


def transcript_lines(path, root):
    """Stream one private transcript; the bound applies when it is opened."""
    with private_file(path, root) as source:
        yield from source


def prompts(path, root, session, cwds):
    """Gateway-marked prompts of the main thread: {original: [(entry, line sha, body)]}."""
    marked = {}
    cwds = [cwds] if isinstance(cwds, str) else list(cwds)
    for raw in transcript_lines(path, root):
        if not raw.endswith(b'\n'):
            break  # The native writer may still be appending this line.
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get('sessionId') != session or row.get('isSidechain'):
            continue
        prompt = None
        if row.get('type') == 'user' and not row.get('isMeta'):
            content = (row.get('message') or {}).get('content') if isinstance(row.get('message'), dict) else None
            if isinstance(content, str):
                prompt = content
            elif isinstance(content, list):
                prompt = ''.join(item.get('text', '') for item in content
                                 if isinstance(item, dict) and item.get('type') == 'text')
        elif row.get('type') == 'attachment' and isinstance(row.get('attachment'), dict) \
                and row['attachment'].get('type') == 'queued_command':
            prompt = row['attachment'].get('prompt')
        if not isinstance(prompt, str) or not (found := MARKER.match(prompt)):
            continue
        where = row.get('cwd')
        if not cwds or not all(isinstance(value, str) for value in cwds) or (where is not None and not (
                isinstance(where, str) and any(Path(where).is_relative_to(value) for value in cwds))):
            raise ValueError('Claude prompt ran outside the selected working directory')
        body = prompt[found.end():]
        if found.group(1):
            body = re.sub(r'\s*</pasted_content(?:\s[^>]*)?>\s*$', '', body)
        marked.setdefault(found.group(2), []).append((row.get('uuid'), sha(raw), body))
    return marked


def received(body, text):
    """Whether one marked prompt carries exactly this paired-human original."""
    exact = text.rstrip()
    if not exact or body.startswith('[attributed session context]'):
        return False
    # A direct packet is the original, optionally after its surface line. The
    # native console trims trailing whitespace; Gateway instructions follow the
    # original only as a separate "[Gateway ...]" block.
    direct = [body] + ([body[SURFACE.match(body).end():]] if SURFACE.match(body) and not SURFACE.match(text) else [])
    # Retained file attachments follow the original as their own Gateway block.
    if any(value.rstrip() == exact or value.startswith((exact + '\n\n[Gateway ', exact + FILES))
           for value in direct):
        return True
    # A contextual packet labels the human's text apart from Gateway context.
    # A device-reported reference to an earlier message precedes the current
    # input inside the same label as one metadata line and one notice line.
    surface = '' if SURFACE.match(text) else r'(?:From: [^\n]{1,80}\n)?'
    device = (r'(?:\[Device-reported conversational context\]\n\{[^\n]*\}\n[^\n]*\n\n'
              r'\[Current input\]\n)?')
    return re.search(r'\[paired-human text\]\n' + device + surface + re.escape(exact)
                     + r'\s*\n\[end paired-human text\]\n', body) is not None


def load(root, profile, config):
    """The current explicit Claude selection, verified against its receipt."""
    path = Path(root) / BINDING
    if not path.exists():
        return None
    current = json.loads(path.read_bytes())
    receipt = Path(root) / RECEIPTS / (current.get('receipt_sha256', '') + '.json')
    if (current.get('schema') != SELECTION_SCHEMA or receipt.is_symlink() or not receipt.is_file()
            or sha(receipt.read_bytes()) != current['receipt_sha256']
            or {k: v for k, v in current.items() if k != 'receipt_sha256'} != json.loads(receipt.read_bytes())):
        raise ValueError('Claude selection differs from its retained receipt')
    if (current['human_id'] != config['human_id'] or current['subject'] != config['binding']['subject']
            or Path(current['claude_root']) != Path(profile['claude_source_root']).resolve(strict=True)):
        raise ValueError('Claude selection owner or root has changed')
    return current


def verify(profile, root, config, *, until=None):
    """Fail loudly when the entry runs on a native session nothing captures.

    `until` bounds a historical intake: later turns belong to the live source.
    """
    from paired_sleep import conversation_registry, readonly

    binding = config['binding']
    selection = load(root, profile, config) if (Path(root) / BINDING).exists() else None
    boundary = moment(binding['sessions_started_at_or_after'])
    registry, _ = conversation_registry(profile)
    with readonly(registry) as con:
        session, _, _, _ = entry(profile, config, con)
        if selection is not None and selection['entry_session'] != session:
            raise ValueError('Claude selection belongs to another entry')
        after = selection['reviewed_through_turn'] if selection else 0
        claude = {item['session_id'] for item in selection['sessions']} if selection else set()
        for turn, harness, native, started in entry_turns(con, session, after_turn=after):
            if moment(started) < boundary or (until is not None and moment(started) >= until):
                continue
            if harness in (None, 'codex') and native == binding['selected_session_id']:
                continue
            if harness == 'claude' and native in claude:
                continue
            raise UnselectedNativeSource('the paired entry continues on an unselected native session')
    return selection


def select(profile, root, config, *, reason, starts_at_or_after, exclude=()):
    """Review the entry's Claude sessions and retain an explicit selection receipt."""
    from paired_sleep import conversation_registry, readonly, verified_binding

    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise ValueError('an explicit selection reason is required')
    binding = verified_binding(profile, config)
    claude_root = Path(profile['claude_source_root'])
    if not claude_root.is_absolute():
        raise ValueError('absolute Claude transcript root required')
    claude_root = claude_root.resolve(strict=True)
    start = moment(starts_at_or_after)
    if start < moment(binding['sessions_started_at_or_after']) or start > datetime.now(timezone.utc):
        raise ValueError('the backfill must start within the authorized paired boundary')
    previous = load(root, profile, config) if (Path(root) / BINDING).exists() else None
    excluded = list(previous['excluded_originals']) if previous else []
    for ref in exclude:
        if native_id(ref) not in {item['original'] for item in excluded}:
            excluded.append(dict(original=ref, reason=reason.strip()))
    registry, _ = conversation_registry(profile)
    with readonly(registry) as con:
        session, cwd, chat, topic = entry(profile, config, con)
        turns = entry_turns(con, session)
    sessions, unselected = [], []
    for turn, harness, native, started in turns:
        if moment(started) < moment(binding['sessions_started_at_or_after']):
            continue
        if harness == 'claude' and moment(started) >= start:
            if native_id(native) not in [item['session_id'] for item in sessions]:
                sessions.append(dict(session_id=native, first_turn=turn,
                                     transcript=locate(claude_root, native)))
        elif not (harness in (None, 'codex') and native == binding['selected_session_id']):
            if native not in unselected:
                unselected.append(native)
    if not sessions:
        raise ValueError('no Claude-served turn of the paired entry since the selected time')
    if previous is not None:
        if previous['entry_session'] != session:
            raise ValueError('Claude selection belongs to another entry')
        kept = {item['session_id'] for item in sessions}
        if any(item['session_id'] not in kept for item in previous['sessions']):
            raise ValueError('a reselection keeps every previously selected Claude session')
    for item in sessions:
        prompts(item['transcript'], claude_root, item['session_id'], workspaces(config, cwd))
    value = dict(schema=SELECTION_SCHEMA, selected_at=datetime.now(timezone.utc).isoformat(),
                 reason=reason.strip(), previous=previous['receipt_sha256'] if previous else None,
                 subject=binding['subject'], source_instance=binding['source_instance'],
                 human_id=config['human_id'], entry_session=session, entry_chat=chat, entry_topic=topic,
                 cwd=cwd, cwds=workspaces(config, cwd), codex_session=binding['selected_session_id'], claude_root=str(claude_root),
                 starts_at_or_after=start.isoformat(), sessions=sessions,
                 reviewed_through_turn=max(turn for turn, *_ in turns),
                 unselected_sessions=unselected, excluded_originals=excluded)
    encoded = wire(value).encode()
    receipts = Path(root) / RECEIPTS
    receipts.mkdir(mode=0o700, exist_ok=True)
    name = sha(encoded)
    receipt = receipts / (name + '.json')
    if receipt.exists() and receipt.read_bytes() != encoded:
        raise ValueError('retained Claude selection receipt differs')
    if not receipt.exists():
        fd = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as out:
            out.write(encoded)
            out.flush()
            os.fsync(out.fileno())
    checkpoint(Path(root) / BINDING, dict(value, receipt_sha256=name))
    return dict(value, receipt_sha256=name)


def captured(inbox):
    from paired_sleep import FOREGROUND_SCHEMA

    with inbox.connect() as con:
        return {row[0] for row in con.execute('''
            SELECT value FROM observations a, json_each(a.payload,'$.originals')
             WHERE json_extract(a.payload,'$.schema') IN (?,?)
        ''', (CLAUDE_SCHEMA, FOREGROUND_SCHEMA))}


def capture(profile, config, selection, inbox):
    """Seal bounded batches of exactly received paired-human originals."""
    from paired_sleep import conversation_registry, readonly

    human = config['human_id']
    sessions = {item['session_id']: item for item in selection['sessions']}
    excluded = {item['original'] for item in selection['excluded_originals']}
    start = moment(selection['starts_at_or_after'])
    done = captured(inbox)
    registry, _ = conversation_registry(profile)
    with readonly(registry) as con:
        session, _, _, _ = entry(profile, config, con)
        if session != selection['entry_session']:
            raise ValueError('Claude selection belongs to another entry')
        marks = ','.join('?' * len(sessions))
        rows = con.execute(f'''
            SELECT c.id, c.phase, c.created_at, c.doc, t.native_thread_id
              FROM conversation_inputs c JOIN sessions s ON s.id=c.session_id
              JOIN turns t ON t.id=c.local_turn AND t.session_id=c.session_id AND t.from_user_id=c.human_id
             WHERE c.human_id=? AND s.id=? AND s.creator_user_id=c.human_id AND c.retired=0
               AND c.phase IN (?,?) AND t.execution_harness='claude'
               AND t.native_thread_id IN ({marks})
             ORDER BY c.created_at, c.rowid
        ''', (human, session, *SETTLED, *sessions)).fetchall()
    transcripts = {}
    items, unreceived = [], 0
    for ref, phase, created, encoded, native in rows:
        if ref in done or ref in excluded or moment(created) < start:
            continue
        doc = json.loads(encoded)
        portable = doc.get('portable') if isinstance(doc.get('portable'), dict) else {}
        body = portable.get('body') if isinstance(portable.get('body'), dict) else {}
        text = doc.get('text')
        if (str(uuid.UUID(ref)) != ref or (doc.get('id'), doc.get('human'), doc.get('session')) != (ref, human, session)
                or doc.get('paired_actor') is not True or portable.get('harness') != 'claude'
                or body.get('being_ref') != selection['subject'] or doc.get('tribu_source')
                or not isinstance(text, str) or not text.strip() or len(text.encode()) > MAX_TEXT_BYTES):
            raise ValueError('retained Claude-served original differs from its paired Gateway binding')
        if native not in transcripts:
            # Located by session ID at each run: the pool may move it to another slot.
            transcripts[native] = prompts(locate(selection['claude_root'], native), selection['claude_root'],
                                          native, selection.get('cwds', [selection['cwd']]))
        proofs = [(entry_id, line) for entry_id, line, value in transcripts[native].get(ref, ())
                  if received(value, text)]
        if not proofs:
            if phase == 'claude_replied':
                raise ValueError('Claude-served original lacks its exact native transcript receipt')
            unreceived += 1  # Unconfirmed and never received natively: not native dialogue.
            continue
        voice = doc.get('voice') if isinstance(doc.get('voice'), dict) else {}
        channel = 'human_voice_transcription' if isinstance(voice.get('transcription'), dict) else 'human_message'
        entry_id, line = proofs[0]
        items.append(dict(ref=ref, received_at=created, text=text, channel=channel, native_session=native,
                          transcript_entry=entry_id, transcript_line_sha256=line))
    sealed = 0
    for index in range(0, min(len(items), BATCH * BATCHES_PER_RUN), BATCH):
        batch = items[index:index + BATCH]
        raw = wire(batch).encode()
        payload = dict(schema=CLAUDE_SCHEMA, originals=[item['ref'] for item in batch],
                       selection=selection['receipt_sha256'], capture_range=dict(header_bytes=0))
        inbox.observe('gateway-claude:' + sha(raw), payload, raw)
        sealed += len(batch)
    return dict(captured=sealed, remaining=len(items) > sealed, unreceived=unreceived)


def pages(batch, payload, conversation, delta):
    """Exact retained Claude-served originals of one sealed batch."""
    refs = [item['ref'] for item in batch] if isinstance(batch, list) else []
    if (not 0 < len(refs) <= BATCH or len(set(refs)) != len(refs) or refs != payload['originals']
            or conversation != 'gateway-claude:' + sha(delta)
            or any(item.get('channel') not in CHANNELS or not isinstance(item.get('text'), str)
                   for item in batch)):
        raise ValueError('retained Claude-served source differs from its exact capture')
    return [dict(source_id='gateway-claude:' + item['ref'], original_input_ref=item['ref'],
                 text=item['text'], received_at=item['received_at'], channel=item['channel'])
            for item in batch]
