"""Run Decisions over one explicitly approved, forward-only general conversation."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import tomllib
import uuid

from capture_inbox import Inbox, sha, wire
from codex_coordinator import checkpoint
from codex_hook_capture import capture
import forward_capture
from provider_status import Alerts, ProviderProblem

SCHEMA = 'dmk.paired-sleep/v1'
FOREGROUND_SCHEMA = 'dmk.paired-foreground-inputs/v1'
HISTORY_SCHEMA = 'dmk.paired-history/v1'
# Blocks the Gateway appends after the exact original in a native Codex input.
CONTROLLER_ACCESS = '\n\n[Controller access for this execution]\n'
FILE_ATTACHMENTS = '\n[Retained original file attachments]\n'


def gateway_framed(rendered, original, *, files=False):
    """Whether a native input carries exactly this original.

    The Gateway may append its own blocks after the original: the controller
    access note of the execution and, when the original has files, the retained
    file attachments. Only those exact block headers may follow; the human text
    itself always comes from the retained original, never from the suffix.
    """
    if rendered == original:
        return True
    suffixes = (CONTROLLER_ACCESS, FILE_ATTACHMENTS) if files else (CONTROLLER_ACCESS,)
    return any(rendered.startswith(original + suffix) for suffix in suffixes)


def readonly(path):
    return closing(sqlite3.connect(Path(path).resolve(strict=True).as_uri() + '?mode=ro', uri=True))


def conversation_registry(profile):
    registry = Path(profile['conversation_db']).resolve(strict=True)
    config_path = profile.get('conversation_config')
    if config_path is None:
        return registry, None
    with Path(config_path).open('rb') as source:
        config = tomllib.load(source)
    configured_registry = Path(config['db_path'])
    if not configured_registry.is_absolute() or configured_registry.resolve(strict=True) != registry:
        raise ValueError('Conversation configuration and registry differ')
    entry = config['interaction']
    coordinates = (entry['human_id'], entry['chat_id'], entry['topic_id'])
    if any(type(value) is not int or value == 0 for value in coordinates):
        raise ValueError('invalid configured Conversation coordinates')
    return registry, coordinates


def enrolled_thread(profile):
    """Resolve only the current paired human's enrolled general entry."""
    registry, coordinates = conversation_registry(profile)
    if coordinates is None:
        selection = 's.chat_id = u.tg_user_id AND s.thread_id = 1'
        coordinates = ()
    else:
        selection = 's.creator_user_id = ? AND s.chat_id = ? AND s.thread_id = ?'
    with readonly(registry) as con:
        rows = con.execute(f'''
            SELECT s.creator_user_id, s.codex_thread_id
              FROM sessions s JOIN users u ON u.tg_user_id = s.creator_user_id
             WHERE u.allowed=1 AND s.force_fresh_thread=0 AND length(s.codex_thread_id)>0
               AND {selection}
        ''', coordinates).fetchall()
    if len(rows) != 1:
        raise ValueError('one active paired general conversation is required')
    with readonly(profile['native_db']) as con:
        row = con.execute('SELECT rollout_path, cwd FROM threads WHERE id=? AND archived=0',
                          (rows[0][1],)).fetchone()
    if not row:
        raise ValueError('native source is not available')
    return (*rows[0], *row)


def gateway_original(con, coordinates, native, block, *, not_before=None,
                     voice_transcripts=False, foreground_voice_transcripts=False,
                     foreground_direct_inputs=False):
    """Accept a native reference only when its text and receiving journal agree."""
    header, separator, text = block.partition('\n\n')
    if header.startswith('[Device-reported playback context]\n'):
        header, separator, text = text.partition('\n\n')
    lines = header.splitlines()
    if (not separator or len(lines) < 2 or lines[0] not in {
            '[Original conversation input]', '[Device-reported conversational context]'}):
        return None
    try:
        ref = json.loads(lines[1])['input_ref']
        if str(uuid.UUID(ref)) != ref:
            return None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    row = con.execute("""
        SELECT c.doc, c.phase, t.status, c.created_at,
               t.session_id=s.id AND t.from_user_id=c.human_id AND t.native_thread_id=c.native_thread
          FROM conversation_inputs c JOIN sessions s ON s.id=c.session_id
          LEFT JOIN turns t ON t.id=c.local_turn
         WHERE c.id=? AND c.human_id=? AND s.chat_id=? AND s.thread_id=?
           AND c.native_thread=? AND c.retired=0
    """, (ref, *coordinates, native)).fetchone()
    if row is None:
        return None
    doc, phase, turn, received_at, linked = row
    value = json.loads(doc)
    original = value.get('text')
    if not isinstance(original, str) or value.get('tribu_source'):
        return None
    foreground = text.startswith('[Voice foreground formulation]\n')
    if foreground:
        if not foreground_voice_transcripts:
            return None
        text = foreground_original(text, value)
        if text is None:
            return None
    live = foreground and text.startswith('[Live input transcript window]\n')
    voice = text.startswith('[Committed voice input]\n')
    if voice:
        if foreground and foreground_direct_inputs and direct_voice_input(value, ref):
            return None  # The Gateway feed owns this original before and after native delegation.
        if not voice_transcripts or not committed_voice_matches(text, ref, value):
            return None
    elif live:
        if not live_window_matches(text, value):
            return None
    elif foreground:
        return None
    elif not gateway_framed(text, original, files=bool(value.get('files'))):
        return None
    if not_before is not None:
        received = datetime.fromisoformat(received_at)
        if received.tzinfo is None or received < not_before:
            return None
    if phase in {'sending', 'steering', 'uncertain'} or (
            phase == 'accepted' and (not linked or turn not in {'completed', 'failed', 'cancelled'})):
        raise ValueError('Gateway original has no settled native linkage')
    if phase != 'accepted':
        return None
    accepted = dict(text=original, original_input_ref=ref, received_at=received_at)
    if voice:
        accepted['channel'] = 'human_voice_transcription'
        if foreground and direct_voice_input(value, ref):
            accepted['foreground_direct'] = True
    if live:
        accepted['channel'] = 'live_input_transcription'
    return accepted


def direct_voice_input(doc, ref):
    voice = doc.get('voice')
    proof = voice.get('transcription') if isinstance(voice, dict) else None
    if not isinstance(proof, dict):
        return False
    audio = proof.get('audio_sha256')
    return (isinstance(audio, str) and len(audio) == 64 and audio == voice.get('audio_sha256')
            and proof.get('capture_id') == ref and bool(doc.get('foreground_dialogue'))
            and not doc.get('tribu_source'))


VOICE_WARNINGS = {
    'duration_limit': 'Device reports recording stopped at the duration limit. The ending may be missing. Do not assume this fragment is the complete request; wait for or clarify the continuation. This warning is system metadata, not human speech.\n',
    'audio_flush_unconfirmed': 'Device could not confirm the final audio buffer. The human explicitly chose to send the retained fragment; its ending may be missing. Do not assume the complete request was captured; wait for or clarify the continuation. This warning is system metadata, not human speech.\n',
}


def committed_voice_matches(rendered, ref, original):
    parsed = rendered.split('\n', 4)
    if len(parsed) != 5 or parsed[1] != 'Capture: ' + ref or not parsed[3].startswith('Provenance: '):
        return False
    try:
        proof = json.loads(parsed[3].removeprefix('Provenance: '))
    except ValueError:
        return False
    voice = original.get('voice')
    if not isinstance(voice, dict) or not isinstance(proof, dict) or not proof or proof != voice.get('transcription'):
        return False
    warning = VOICE_WARNINGS.get(proof.get('capture_stop'), '')
    return gateway_framed(parsed[4], warning + '\n' + original['text'], files=bool(original.get('files')))


def foreground_original(rendered, original):
    header, separator, content = rendered.partition('\n\n')
    fields = header.split('\n', 2)
    retained = original.get('foreground_delegation')
    if not separator or len(fields) != 3 or not isinstance(retained, dict):
        return None
    try:
        metadata = json.loads(fields[1])
    except ValueError:
        return None
    if (metadata != retained or not original.get('foreground_dialogue')
            or retained.get('dialogue_id') != original['foreground_dialogue']):
        return None
    return content


def live_window_matches(rendered, original):
    fields = rendered.split('\n', 3)
    if len(fields) != 4 or not fields[2].startswith('Source: '):
        return False
    try:
        proof = json.loads(fields[2].removeprefix('Source: '))
    except ValueError:
        return False
    return (isinstance(proof, dict)
            and proof == original['foreground_delegation'].get('live_window')
            and proof.get('dialogue') == original.get('foreground_dialogue')
            and fields[3] == original['text']
            and proof.get('text_sha256') == hashlib.sha256(fields[3].encode()).hexdigest())


def telegram_original(con, coordinates, native, turn, text, *, not_before):
    """Accept a text update only through its exact retained native turn."""
    if not turn or text.startswith('/') or not text.strip():
        return None
    actor, chat, topic = coordinates
    matches = con.execute("""
        SELECT i.update_id, o.captured_at, t.status,
               EXISTS (SELECT 1 FROM interaction_native_messages m
                        WHERE m.local_turn=t.id AND m.native_thread=? AND m.native_turn=?) AS linked
          FROM incoming_updates i JOIN turns t ON t.id=i.turn_id
          JOIN sessions s ON s.id=t.session_id
          JOIN original_ingress_order o ON o.channel='telegram' AND o.event_id=CAST(i.update_id AS text)
         WHERE s.creator_user_id=? AND s.chat_id=? AND s.thread_id=?
           AND t.from_user_id=? AND t.native_thread_id=?
           AND i.status IN ('started','settled','steering')
           AND json_extract(i.payload_json,'$.message.from.id')=?
           AND json_extract(i.payload_json,'$.message.chat.id')=?
           AND json_extract(i.payload_json,'$.message.message_thread_id')=?
           AND json_extract(i.payload_json,'$.message.text')=?
           AND (linked OR t.status='running')
         ORDER BY linked DESC LIMIT 2
    """, (native, turn, *coordinates, actor, native, actor, chat, topic, text)).fetchall()
    if not matches or sum(row[3] for row in matches) > 1:
        return None
    update, received_at, status, linked = matches[0]
    received = datetime.fromisoformat(received_at)
    if received.tzinfo is None or received < not_before:
        return None
    if not linked or status not in {'completed', 'failed', 'cancelled'}:
        raise ValueError('Telegram original native turn is not settled')
    return dict(text=text, original_input_ref=str(update), original_channel='telegram',
                received_at=received_at)


@contextmanager
def original_resolver(profile, binding, human_id):
    registry, coordinates = conversation_registry(profile)
    coordinates = coordinates if coordinates is not None else (human_id, human_id, 1)
    if coordinates[0] != human_id:
        raise ValueError('Gateway actor differs from paired enrollment')
    boundary = datetime.fromisoformat(binding['sessions_started_at_or_after'])
    with readonly(registry) as con:
        native = binding['selected_session_id']
        original = partial(gateway_original, con, coordinates, native, not_before=boundary,
                           voice_transcripts=profile.get('voice_transcripts') is True,
                           foreground_voice_transcripts=profile.get('foreground_voice_transcripts') is True,
                           foreground_direct_inputs=profile.get('foreground_direct_inputs') is True)

        def resolve(text, *, turn=None):
            found = original(text)
            if found is None and profile.get('telegram_text') is True:
                found = telegram_original(con, coordinates, native, turn, text, not_before=boundary)
            return found

        yield resolve


def capture_foreground(profile, binding, human_id, inbox, *, after):
    """Seal one page of owner-bound Gateway originals inside the existing inbox."""
    registry, coordinates = conversation_registry(profile)
    if coordinates is None:
        coordinates = (human_id, human_id, 1)
    if coordinates[0] != human_id:
        raise ValueError('Gateway actor differs from paired enrollment')
    cutoff = datetime.fromisoformat(binding['sessions_started_at_or_after'])
    with readonly(registry) as conn:
        conn.execute('ATTACH DATABASE ? AS review', (inbox.path.resolve().as_uri() + '?mode=ro',))
        if conn.execute('''
            SELECT 1 FROM review.observations
            WHERE id > ? AND json_extract(payload,'$.schema')=? LIMIT 1
        ''', (after, FOREGROUND_SCHEMA)).fetchone():
            return True
        rows = conn.execute('''
            WITH captured AS MATERIALIZED (
                SELECT value AS ref FROM review.observations a, json_each(a.payload,'$.originals')
                WHERE json_extract(a.payload,'$.schema')=?
            )
            SELECT c.id,c.created_at,c.doc,c.session_id
            FROM conversation_inputs c JOIN sessions s ON s.id=c.session_id
            JOIN original_ingress_order g ON g.channel='conversation' AND g.event_id=c.id
            LEFT JOIN turns t ON t.id=c.local_turn AND t.session_id=c.session_id
                            AND t.from_user_id=c.human_id AND t.native_thread_id=c.native_thread
            WHERE c.human_id=? AND s.chat_id=? AND s.thread_id=? AND c.native_thread=?
              AND c.retired=0 AND c.created_at>=?
              AND ((c.phase='foreground' AND c.local_turn IS NULL) OR
                   (c.phase='accepted' AND t.status IN ('completed','failed','cancelled')))
              AND json_type(c.doc,'$.foreground_dialogue')='text'
              AND json_extract(c.doc,'$.tribu_source') IS NULL
              AND json_extract(c.doc,'$.voice.transcription.capture_id')=c.id
              AND json_extract(c.doc,'$.voice.transcription.audio_sha256')=json_extract(c.doc,'$.voice.audio_sha256')
              AND length(json_extract(c.doc,'$.text'))>0
              AND c.id NOT IN (SELECT ref FROM captured)
            ORDER BY g.id LIMIT 9
        ''', (FOREGROUND_SCHEMA, *coordinates, binding['selected_session_id'],
              cutoff.replace(microsecond=0).isoformat())).fetchall()
    items = []
    for ref, when, encoded, session in rows:
        received = datetime.fromisoformat(when)
        if received < cutoff:
            continue
        doc = json.loads(encoded)
        if (str(uuid.UUID(ref)) != ref or not direct_voice_input(doc, ref)
                or (doc['id'], doc['session'], doc['human'], doc['native'])
                   != (ref, session, human_id, binding['selected_session_id'])
                or not isinstance(doc['text'], str) or len(doc['text'].encode()) > 65536):
            raise ValueError('retained Avatar original differs from its Gateway capture binding')
        items.append(dict(ref=ref, received_at=when, text=doc['text']))
    if not items:
        return False
    batch = items[:8]
    raw = wire(batch).encode()
    payload = dict(schema=FOREGROUND_SCHEMA, originals=[item['ref'] for item in batch],
                   capture_range=dict(header_bytes=0))
    inbox.observe('gateway-foreground:' + sha(raw), payload, raw)
    return len(items) > len(batch)


@contextmanager
def supervised_foreground(path, binding):
    """Resolve an Avatar feed for an existing broad native capture inbox."""
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError('private Avatar source profile required')
    profile = json.loads(path.read_text())
    if any(profile[k] != binding[v] for k,v in (('being_ref','subject'),('body_ref','source_instance'))):
        raise ValueError('Avatar source owner differs from the worker')
    human, thread, rollout, _ = enrolled_thread(profile)
    if not Path(rollout).resolve().is_relative_to(Path(binding['source_root']).resolve()):
        raise ValueError('Avatar source is outside the worker journal')
    cutoff = datetime.fromisoformat(profile['starts_at_or_after'])
    if cutoff.tzinfo is None or type(profile['native_observation_after']) is not int or profile['native_observation_after'] < 0:
        raise ValueError('Avatar source requires a fixed observation and time boundary')
    selected = dict(binding, selected_session_id=thread, sessions_started_at_or_after=cutoff.isoformat())
    registry, coordinates = conversation_registry(profile)
    if coordinates is None:
        coordinates = (human, human, 1)
    with readonly(registry) as conn:
        def exclude(block):
            if '[Voice foreground formulation]\n' not in block:
                return False
            original = gateway_original(conn, coordinates, thread, block, not_before=cutoff,
                                        voice_transcripts=True, foreground_voice_transcripts=True)
            return original is not None and original.get('foreground_direct') is True
        yield profile, selected, human, exclude


def enroll(profile, root):
    human, session, transcript, cwd = enrolled_thread(profile)
    source = Path(profile['source_root']).resolve(strict=True)
    path = Path(transcript)
    if path.resolve() != path or not path.is_relative_to(source):
        raise ValueError('native source is outside its owner journal')
    binding = dict(schema='hmk.codex-hook-binding/v2', subject=profile['being_ref'],
                   source_instance=profile['body_ref'], source_root=str(source),
                   allowed_cwds=[cwd], inbox=str(root/'capture.sqlite'),
                   max_source_bytes=32*1024*1024, selected_session_id=session,
                   sessions_started_at_or_after=datetime.now(timezone.utc).isoformat())
    config = dict(schema=SCHEMA, human_id=human, transcript=transcript, cwd=cwd, binding=binding)
    saved = root/'binding.json'
    if saved.exists():
        existing = json.loads(saved.read_bytes())
        config['binding']['sessions_started_at_or_after'] = existing['binding']['sessions_started_at_or_after']
        if 'workspace_reselections' in existing:
            # The binding keeps its enrolled scope; receipts add the moved workspace.
            config['binding']['allowed_cwds'] = existing['binding']['allowed_cwds']
            config['workspace_reselections'] = existing['workspace_reselections']
        if existing != config or not forward_capture.policy(binding['inbox']):
            raise ValueError('existing paired source requires explicit reconciliation')
        return
    forward_capture.activate(binding, root/'capture-before.sqlite')
    checkpoint(saved, config)


def enroll_history(profile, root, *, reason):
    """Select the enrolled conversation's own history before its forward boundary.

    The profile names the live paired state directory as `history_of`. The same
    owner, human, native session and transcript must be enrolled there. A new
    inbox in this state directory starts after the session header and ends at
    the exact byte where the live inbox's forward capture began, so no original
    is captured twice. The selection, its reason and both boundaries are kept
    in this binding; the live paired source is not changed. No model is called.
    """
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise ValueError('bounded explicit reason required')
    if profile.get('foreground_direct_inputs') is True or profile.get('telegram_text') is True:
        raise ValueError('historical intake reads the native session only')
    live_root = Path(profile['history_of'])
    if not live_root.is_absolute() or live_root.resolve() == root.resolve():
        raise ValueError('historical intake needs its own state beside the live paired source')
    live = json.loads((live_root/'binding.json').read_bytes())
    if live['schema'] != SCHEMA or 'history' in live:
        raise ValueError('a live paired source is required')
    live_binding = verified_binding(profile, live)
    path = Path(live['transcript'])
    with readonly(live_binding['inbox']) as con:
        row = con.execute('SELECT offset, aligned FROM forward_baselines WHERE path=?', (str(path),)).fetchone()
    if row is None or not row[1]:
        raise ValueError('the live forward baseline of the selected session is required')
    with path.open('rb') as source:
        header = source.readline(live_binding['max_source_bytes'] + 1)
    meta = json.loads(header) if header.endswith(b'\n') else None
    if (not isinstance(meta, dict) or meta.get('type') != 'session_meta'
            or not isinstance(meta.get('payload'), dict)
            or meta['payload'].get('id') != live_binding['selected_session_id']):
        raise ValueError('source header differs')
    from codex_hook_capture import timestamp
    started = timestamp(meta['payload']['timestamp'])
    through = datetime.fromisoformat(live_binding['sessions_started_at_or_after'])
    if not started < through:
        raise ValueError('the selected session has no history before its forward boundary')
    binding = dict(live_binding, inbox=str(root/'capture.sqlite'),
                   sessions_started_at_or_after=started.isoformat())
    config = {key: value for key, value in live.items() if key != 'workspace_reselections'}
    config.update(binding=binding, history=dict(
        schema=HISTORY_SCHEMA, through_offset=row[0], through=through.isoformat(),
        forward_binding_sha256=sha(wire(live_binding).encode()), reason=reason.strip()))
    saved = root/'binding.json'
    if saved.exists():
        existing = json.loads(saved.read_bytes())
        existing_history = dict(existing.get('history') or {})
        existing_history.pop('selected_at', None)
        if {**existing, 'history': existing_history} != config:
            raise ValueError('existing historical intake requires explicit reconciliation')
        return existing
    config['history']['selected_at'] = datetime.now(timezone.utc).isoformat()
    forward_capture.activate(binding, root/'capture-before.sqlite', include_selected_history=True,
                             history_through=row[0])
    checkpoint(saved, config)
    return config


def claude_selection(profile, root, config):
    """The Claude selection that applies to this paired source, if any."""
    import paired_claude

    history = config.get('history')
    if history is None:
        return paired_claude.verify(profile, root, config)
    if history.get('schema') != HISTORY_SCHEMA or (Path(root)/paired_claude.BINDING).exists():
        raise ValueError('historical intake reads only its selected native session')
    # Later turns, including Claude-served ones, belong to the live paired source.
    return paired_claude.verify(profile, root, config, until=datetime.fromisoformat(history['through']))


def owned_binding(profile, config):
    binding = config['binding']
    if (binding['subject'] != profile['being_ref'] or binding['source_instance'] != profile['body_ref']
            or Path(binding['source_root']).resolve() != Path(profile['source_root']).resolve()):
        raise ValueError('the authorized paired source owner has changed')
    return binding


def verified_binding(profile, config):
    binding = owned_binding(profile, config)
    actual = enrolled_thread(profile)
    if actual != (config['human_id'], binding['selected_session_id'], config['transcript'], config['cwd']):
        raise ValueError('the authorized native entry has changed')
    if forward_capture.workspace_receipt_hashes(binding) != config.get('workspace_reselections', []):
        raise ValueError('paired workspace reselection is incomplete; repeat it explicitly')
    return binding


def passed_over_turns(con, fd, sid, path, end, cwd, limit):
    """Return passed-over bytes after proving none carried a turn in cwd.

    Forward capture skips turns outside the selected workspaces without
    retaining them. Before a new workspace is selected, every unretained byte
    between the activation boundary and the cursor is read once (bounded), so a
    turn that already ran in that workspace cannot be silently lost.
    """
    covered = [tuple(row) for row in con.execute(
        'SELECT file_start, file_end FROM forward_ranges WHERE source=?', (sid,))]
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='forward_scope_gaps'").fetchone():
        covered += [tuple(row) for row in con.execute(
            'SELECT file_start, file_end FROM forward_scope_gaps WHERE source=?', (sid,))]
    baseline = con.execute('SELECT offset FROM forward_baselines WHERE path=?', (str(path),)).fetchone()
    start = baseline[0] if baseline else min((first for first, _ in covered), default=end)
    holes, position = [], start
    for first, last in sorted(covered):
        if first > position:
            holes.append((position, min(first, end)))
        position = max(position, last)
    if position < end:
        holes.append((position, end))
    holes = [(first, last) for first, last in holes if first < last]
    total = sum(last - first for first, last in holes)
    if total > limit:
        raise ValueError('passed-over source exceeds the verifiable bound')
    for first, last in holes:
        for line in os.pread(fd, last - first, first).split(b'\n'):
            try:
                item = json.loads(line)
            except ValueError:
                continue  # A boundary fragment cannot carry a complete turn context.
            if (isinstance(item, dict) and item.get('type') == 'turn_context'
                    and isinstance(item.get('payload'), dict) and item['payload'].get('cwd') == cwd):
                raise ValueError('a turn in the reselected workspace was already passed over; '
                                 'preserve it and reconcile it separately')
    return dict(start=start, end=end, bytes=total)


def reselect_workspace(profile, root, *, reason, _fault=None):
    """Follow the same enrolled conversation into its moved working directory.

    Only the working directory may differ: the paired human, native session,
    transcript and owner must be unchanged. Retained ranges are re-verified, the
    inbox binding and its owner hash stay unchanged, and one receipt adds the new
    workspace for this exact session. Capture resumes from the existing cursor.
    """
    from rebind_forward_source import verify_retained

    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise ValueError('bounded explicit reason required')
    saved = root/'binding.json'
    config = json.loads(saved.read_bytes())
    if config['schema'] != SCHEMA:
        raise ValueError('unsupported paired binding')
    binding = owned_binding(profile, config)
    human, session, transcript, cwd = enrolled_thread(profile)
    if human != config['human_id']:
        raise ValueError('the paired human differs; enroll a new paired source')
    if session != binding['selected_session_id']:
        raise ValueError('the native session differs; enroll a new paired source')
    if transcript != config['transcript']:
        raise ValueError('the native transcript differs; workspace reselection does not apply')
    if not isinstance(cwd, str) or not Path(cwd).is_absolute() or os.path.normpath(cwd) != cwd:
        raise ValueError('an absolute normalized working directory is required')
    receipts = config.get('workspace_reselections', [])
    if cwd == config['cwd']:
        if forward_capture.workspace_receipt_hashes(binding) != receipts:
            raise ValueError('paired workspace receipts differ from the inbox')
        return dict(reselected=False, cwd=cwd, receipts=len(receipts))
    path = Path(transcript)
    if path.resolve() != path or not path.is_relative_to(Path(binding['source_root']).resolve(strict=True)):
        raise ValueError('native source is outside its owner journal')
    inbox = Inbox(binding['inbox'], binding)
    owner = sha(inbox.binding.encode())
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        with inbox.connect() as con:
            con.execute('BEGIN IMMEDIATE')
            policy = con.execute('SELECT value FROM forward_policy').fetchone()
            if policy is None or json.loads(policy[0])['binding_sha256'] != owner:
                raise ValueError('forward policy binding differs')
            with os.fdopen(os.dup(fd), 'rb') as source:
                header = source.readline(binding['max_source_bytes'] + 1)
            meta = json.loads(header) if header.endswith(b'\n') else None
            if (not isinstance(meta, dict) or meta.get('type') != 'session_meta'
                    or not isinstance(meta.get('payload'), dict) or meta['payload'].get('id') != session):
                raise ValueError('source header differs')
            row = con.execute('SELECT value FROM forward_cursors WHERE source=?', (session,)).fetchone()
            if row is None:
                raise ValueError('an existing forward cursor is required')
            cursor = json.loads(row[0])
            if (cursor['path'] != str(path) or [cursor['device'], cursor['inode']] != [before.st_dev, before.st_ino]
                    or cursor['header_sha256'] != sha(header) or before.st_size < cursor['offset']
                    or forward_capture.guard(fd, cursor['offset']) != cursor['guard']):
                raise ValueError('source identity or boundary differs; reconcile the source first')
            checked, ranges, gaps, digest = verify_retained(con, inbox, fd, session, cursor['offset'])
            passed = passed_over_turns(con, fd, session, path, cursor['offset'], cwd,
                                       binding['max_source_bytes'])
            con.execute('CREATE TABLE IF NOT EXISTS forward_workspaces(id INTEGER PRIMARY KEY, value TEXT NOT NULL)')
            existing = forward_capture.workspace_receipts(con, binding, session)
            retained = [digest_ for _, digest_ in existing]
            if retained[:len(receipts)] != receipts or len(retained) > len(receipts) + 1:
                raise ValueError('paired workspace receipts differ from the inbox')
            if len(retained) == len(receipts) + 1:
                # A previous attempt committed its receipt; finish the same selection.
                receipt, value_sha = existing[-1]
                if (receipt['previous_cwd'], receipt['cwd']) != (config['cwd'], cwd):
                    raise ValueError('a different workspace reselection is pending')
            else:
                receipt = dict(
                    schema=forward_capture.WORKSPACE_SCHEMA, source=session, binding_sha256=owner,
                    human_id=human, transcript=transcript, previous_cwd=config['cwd'], cwd=cwd,
                    reason=reason.strip(), at_ns=time.time_ns(), cursor=cursor,
                    verified_bytes=checked, verified_ranges=ranges, preserved_scope_gaps=gaps,
                    ranges_sha256=digest, passed_over=passed,
                    previous_receipt_sha256=receipts[-1] if receipts else None)
                value = wire(receipt)
                con.execute('INSERT INTO forward_workspaces(value) VALUES(?)', (value,))
                value_sha = sha(value.encode())
            # The live conversation may append; verified bytes lie below the cursor.
            after = os.fstat(fd); live = path.stat()
            if ((after.st_dev, after.st_ino) != (before.st_dev, before.st_ino) or after.st_size < before.st_size
                    or (live.st_dev, live.st_ino) != (before.st_dev, before.st_ino)
                    or forward_capture.guard(fd, cursor['offset']) != cursor['guard']):
                raise ValueError('source changed during verification')
        if _fault:
            _fault()
        config['cwd'] = cwd
        config['workspace_reselections'] = receipts + [value_sha]
        checkpoint(saved, config)
    finally:
        os.close(fd)
    return dict(reselected=True, previous_cwd=receipt['previous_cwd'], cwd=cwd, receipt_sha256=value_sha,
                source_offset=receipt['cursor']['offset'], verified_bytes=receipt['verified_bytes'],
                verified_ranges=receipt['verified_ranges'], preserved_scope_gaps=receipt['preserved_scope_gaps'],
                passed_over_bytes=receipt['passed_over']['bytes'], model_calls=0)


def unanswered_turn(data, turn_id):
    """Return the start time of a closed native turn that produced no reply.

    A retained scope gap qualifies only if it is exactly one native turn:
    task_started ... task_complete of the same turn, no turn_context, and no
    assistant message, agent message or final agent message.
    """
    items = []
    for line in data.split(b'\n')[:-1]:
        item = json.loads(line)
        if not isinstance(item, dict) or not isinstance(item.get('payload', {}), dict):
            raise ValueError('scope gap is not a native turn')
        items.append(item)
    if not items or data[-1:] != b'\n':
        raise ValueError('scope gap is not a native turn')
    first, last = items[0].get('payload', {}), items[-1].get('payload', {})
    if (items[0].get('type'), first.get('type'), first.get('turn_id')) != ('event_msg', 'task_started', turn_id) \
            or (items[-1].get('type'), last.get('type'), last.get('turn_id')) != ('event_msg', 'task_complete', turn_id) \
            or last.get('last_agent_message') is not None:
        raise ValueError('scope gap is not one closed native turn')
    for item in items:
        event = item.get('payload', {})
        if (item.get('type') == 'turn_context'
                or (event.get('type') == 'message' and event.get('role') == 'assistant')
                or (item.get('type') == 'event_msg' and event.get('type') in ('agent_message', 'agent_reasoning'))
                or (item.get('type') == 'event_msg' and event.get('type') == 'task_started'
                    and item is not items[0])):
            raise ValueError('scope gap carries a native reply or scope; reconcile it separately')
    return items[0].get('timestamp')


def review_scope_gaps(profile, root, *, reason):
    """Explicitly review retained scope gaps of unanswered native turns.

    Each open gap must still match its exact source bytes and be one closed
    turn with no turn context and no reply, started at or after the current
    Claude selection boundary: the Gateway retained that human input and the
    selected Claude source carries the conversation from then on. The gaps stay
    gaps; nothing is admitted, the cursor is unchanged and no model is called.
    One immutable receipt lets the Codex source report complete capture.
    """
    import paired_claude
    from rebind_forward_source import verify_retained

    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise ValueError('bounded explicit reason required')
    config = json.loads((root/'binding.json').read_bytes())
    if config['schema'] != SCHEMA:
        raise ValueError('unsupported paired binding')
    binding = verified_binding(profile, config)
    selection = paired_claude.verify(profile, root, config)
    if selection is None:
        raise ValueError('a current Claude selection is required to review Codex scope gaps')
    boundary = paired_claude.moment(selection['starts_at_or_after'])
    session, path = binding['selected_session_id'], Path(config['transcript'])
    if path.resolve() != path or not path.is_relative_to(Path(binding['source_root']).resolve(strict=True)):
        raise ValueError('native source is outside its owner journal')
    inbox = Inbox(binding['inbox'], binding)
    owner = sha(inbox.binding.encode())
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        with inbox.connect() as con:
            con.execute('BEGIN IMMEDIATE')
            policy = con.execute('SELECT value FROM forward_policy').fetchone()
            if policy is None or json.loads(policy[0])['binding_sha256'] != owner:
                raise ValueError('forward policy binding differs')
            row = con.execute('SELECT value FROM forward_cursors WHERE source=?', (session,)).fetchone()
            if row is None:
                raise ValueError('an existing forward cursor is required')
            cursor = json.loads(row[0])
            if (cursor['path'] != str(path) or [cursor['device'], cursor['inode']] != [before.st_dev, before.st_ino]
                    or before.st_size < cursor['offset']
                    or forward_capture.guard(fd, cursor['offset']) != cursor['guard']):
                raise ValueError('source identity or boundary differs; reconcile the source first')
            checked, ranges, gaps, digest = verify_retained(con, inbox, fd, session, cursor['offset'])
            pending = forward_capture.open_scope_gaps(con, binding, session)
            previous = forward_capture.gap_reviews(con, binding, session)
            if not pending:
                return dict(reviewed=False, open_scope_gaps=0, receipts=len(previous), model_calls=0)
            reviewed = []
            for turn_id, start, end, delta in pending:
                data = os.pread(fd, end - start, start)
                if sha(data) != delta:
                    raise ValueError('retained scope gap differs')
                started = unanswered_turn(data, turn_id)
                if not isinstance(started, str) or paired_claude.moment(started) < boundary:
                    raise ValueError('scope gap precedes the Claude selection; reconcile it separately')
                reviewed.append(dict(turn_id=turn_id, file_start=start, file_end=end,
                                     delta_sha256=delta, started_at=started))
            receipt = dict(schema=forward_capture.GAP_REVIEW_SCHEMA, source=session, binding_sha256=owner,
                           human_id=config['human_id'], transcript=str(path), reason=reason.strip(),
                           at_ns=time.time_ns(), claude_selection=selection['receipt_sha256'],
                           claude_starts_at_or_after=selection['starts_at_or_after'],
                           cursor_offset=cursor['offset'], verified_bytes=checked, verified_ranges=ranges,
                           retained_scope_gaps=gaps, ranges_sha256=digest, gaps=reviewed,
                           previous_receipt_sha256=previous[-1][1] if previous else None)
            value = wire(receipt)
            value_sha = sha(value.encode())
            con.execute('CREATE TABLE IF NOT EXISTS forward_gap_reviews(id INTEGER PRIMARY KEY, value TEXT NOT NULL)')
            con.execute('INSERT INTO forward_gap_reviews(value) VALUES(?)', (value,))
            after = os.fstat(fd)
            if ((after.st_dev, after.st_ino) != (before.st_dev, before.st_ino) or after.st_size < before.st_size
                    or forward_capture.guard(fd, cursor['offset']) != cursor['guard']):
                raise ValueError('source changed during verification')
        receipts = root/'scope-gap-reviews'
        receipts.mkdir(mode=0o700, exist_ok=True)
        copy = receipts/f'{value_sha}.json'
        if not copy.exists():
            out = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(out, 'wb') as target:
                target.write(value.encode())
                target.flush()
                os.fsync(target.fileno())
    finally:
        os.close(fd)
    return dict(reviewed=True, receipt_sha256=value_sha, gaps=len(reviewed), source_offset=cursor['offset'],
                verified_bytes=checked, verified_ranges=ranges, claude_selection=selection['receipt_sha256'],
                model_calls=0)


def drain_capture(profile, root, *, max_steps):
    """Model-free bounded intake of the selected Codex and Claude sources.

    This only seals originals into the inbox, as each run does; review stays
    with the worker's cursor and page allowance.
    """
    import paired_claude

    if type(max_steps) is not int or not 1 <= max_steps <= 64:
        raise ValueError('bounded positive step count required')
    config = json.loads((root/'binding.json').read_bytes())
    if config['schema'] != SCHEMA:
        raise ValueError('unsupported paired binding')
    binding = verified_binding(profile, config)
    selection = claude_selection(profile, root, config)
    inbox = Inbox(binding['inbox'], binding)
    payload = dict(hook_event_name='Stop', session_id=binding['selected_session_id'],
                   transcript_path=config['transcript'], cwd=config['cwd'])
    codex, claude, previous, sealed = None, None, None, 0
    for step in range(max_steps):
        codex = capture(binding, payload)
        if codex['error'] not in (None, 'capture_deferred', 'session_scope_unverified'):
            raise ValueError('captured source is unavailable')
        claude = paired_claude.capture(profile, config, selection, inbox) if selection is not None else None
        sealed += claude['captured'] if claude else 0
        stalled = codex.get('source_offset') == previous and not (claude and claude['captured'])
        previous = codex.get('source_offset')
        if (codex['capture_complete'] and not (claude and claude['remaining'])) or stalled:
            break
    return dict(steps=step + 1, codex_capture_complete=codex['capture_complete'], codex_error=codex['error'],
                codex_remaining_bytes=codex.get('remaining_bytes'),
                claude_sealed=sealed, claude_remaining=bool(claude and claude['remaining']), model_calls=0)


def run(profile, root, *, worker_settings=None, retry=None):
    config = json.loads((root/'binding.json').read_bytes())
    if config['schema'] != SCHEMA:
        raise ValueError('unsupported paired binding')
    binding = config['binding']
    inbox = Inbox(binding['inbox'], binding)
    alerts = Alerts(inbox)
    operation = 'paired-sleep-input'
    triage = root/'triage'
    cursor = triage/'cursor.json'
    initial = None if cursor.exists() else 0
    foreground_direct_inputs = profile.get('foreground_direct_inputs') is True
    import paired_claude

    claude = None
    try:
        verified_binding(profile, config)
        selection = claude_selection(profile, root, config)
        if config.get('history') is not None and (foreground_direct_inputs or profile.get('telegram_text') is True):
            raise ValueError('historical intake reads the native session only')
        payload = dict(hook_event_name='Stop', session_id=binding['selected_session_id'],
                       transcript_path=config['transcript'], cwd=config['cwd'])
        source = capture(binding, payload)
        if source['error'] not in (None, 'capture_deferred'):
            raise ValueError('captured source is unavailable')
        foreground_remaining = False
        if foreground_direct_inputs:
            if profile.get('foreground_voice_transcripts') is not True:
                raise ValueError('Avatar source requires the selected foreground voice policy')
            current = json.loads(cursor.read_text()) if cursor.exists() else dict(after=0,page=0)
            if (not current.get('foreground_direct_inputs')
                    and (current['after'] or current['page'] or current.get('consumed_dispatches')
                         or any((triage / name).exists()
                                for name in ('dispatch.json','context-dispatch.json','rejections'))
                         or any((triage / 'packets').glob('*.json')))):
                raise ValueError('Avatar source selection requires an unadvanced triage cursor')
            foreground_remaining = capture_foreground(profile, binding, config['human_id'], inbox,
                                                       after=current['after'])
        if selection is not None:
            claude = paired_claude.capture(profile, config, selection, inbox)
    except paired_claude.UnselectedNativeSource:
        error = ProviderProblem('dmk', operation, dict(code='native_source_unselected'))
        alert = alerts.report(operation, 'selection', error, reopen=True)
        return dict(state='blocked', reason_code='native_source_unselected', alert_id=alert)
    except (ValueError, KeyError, OSError, sqlite3.Error):
        error = ProviderProblem('dmk', operation, dict(code='observation_unreadable'))
        alert = alerts.report(operation, 'selection', error, reopen=True)
        return dict(state='blocked', reason_code='observation_unreadable', alert_id=alert)
    if source['capture_complete'] and not (claude and claude['remaining']):
        alerts.resolve(operation)
    status = dict(schema='hmk.worker-status/v1', state='complete', observed=True,
                  owner='paired-sleep', updated_ns=time.time_ns(), phases={})
    # Reuse the owning DMK outbox and exact received-result reconciliation.
    from memory_runtime import run_sleep_triage
    checkpoint(root/'worker-status.json', status)
    saved = dict(status=status)
    settings = dict(state_dir=str(triage), initial_after=initial, steps=4,
                    human_id=config['human_id'], credential_env='DMK_DECISIONS_API_KEY',
                    max_age_seconds=93600, source_review_report=profile.get('source_review_report'))
    if profile.get('decisions') is not None:
        settings['decisions'] = profile['decisions']
    if 'triage_steps' in profile:
        steps = profile['triage_steps']
        if type(steps) is not int or not 1 <= steps <= 32:
            raise ValueError('triage_steps must be between 1 and 32')
        settings['steps'] = steps
    if worker_settings is not None:
        settings.update({key: worker_settings[key] for key in
                         ('steps', 'credential_env', 'max_age_seconds')})
        if 'decisions' in worker_settings:
            settings['decisions'] = worker_settings['decisions']
        if 'provider_blocked' in worker_settings:
            settings['provider_blocked'] = worker_settings['provider_blocked']
    value = dict(state_dir=str(root), sleep_triage=settings)
    with original_resolver(profile, binding, config['human_id']) as resolver:
        run_sleep_triage(value, inbox, binding, saved, gateway_original=resolver,
                         telegram_text=profile.get('telegram_text') is True,
                         voice_transcripts=profile.get('voice_transcripts') is True,
                         foreground_voice_transcripts=profile.get('foreground_voice_transcripts') is True,
                         foreground_direct_inputs=foreground_direct_inputs, retry=retry)
    out = saved['status']['sleep_triage']
    capture_complete = (source['capture_complete'] and not foreground_remaining
                        and not (claude and claude['remaining']))
    outcome = dict(triage=out, state=('pending' if out['state'] != 'blocked' and not capture_complete else out['state']),
                   capture_complete=capture_complete)
    if claude is not None:
        outcome['claude'] = claude
    return outcome


def owner_backup_profile(profile, binding):
    import snapshot_store

    path = Path(profile['backup_profile'])
    if (not path.is_absolute() or path.is_symlink() or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077):
        raise ValueError('private backup profile required')
    backup = json.loads(path.read_bytes())
    policy = snapshot_store.policy(backup['snapshots'])
    if policy['routine_backup']['subject'] != binding['subject']:
        raise ValueError('backup and paired source owner differ')
    return backup['database'], policy


def maintain_backup(profile, root):
    """Refresh the selected canonical owner's existing periodic protection."""
    from memory_runtime import backup_notice
    from periodic_backups import Baselines

    config = json.loads((root/'binding.json').read_bytes())
    binding = verified_binding(profile, config)
    inbox = Inbox(binding['inbox'], binding)
    database, policy = owner_backup_profile(profile, binding)
    try:
        pool = Baselines(database, policy)
        if not pool.manifest_path.is_file():
            raise ValueError('existing paired baseline enrollment required')
        result = pool.refresh()
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        result = dict(state='failed', reason_code='backup_state_unreadable')

    return backup_notice(dict(database=database, snapshots=policy,
                              context={k: binding[k] for k in ('subject', 'source_instance')}),
                         inbox, result)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('enroll', 'enroll-history', 'run', 'reselect-workspace', 'select-claude',
                                      'review-scope-gaps', 'drain-capture'))
    p.add_argument('--profile', required=True, type=Path)
    p.add_argument('--retry-request', help='Exact hash of a retained request the provider rejected')
    p.add_argument('--reason', help='Why the rejected request can now be retried, why the same '
                                    'conversation moved to its new working directory, or the Claude '
                                    'selection made')
    p.add_argument('--max-steps', type=int, default=8, help='drain-capture: bounded intake steps')
    p.add_argument('--starts-at-or-after', help='select-claude: earliest Claude-served original to capture')
    p.add_argument('--exclude-original', action='append', default=[],
                   help='select-claude: an exact original reviewed and left out of capture')
    args = p.parse_args()
    if args.action == 'select-claude':
        if not args.reason or not args.starts_at_or_after or args.retry_request:
            p.error('select-claude requires --reason and --starts-at-or-after')
    elif args.starts_at_or_after or args.exclude_original:
        p.error('--starts-at-or-after and --exclude-original belong to select-claude')
    elif args.action in ('reselect-workspace', 'review-scope-gaps', 'enroll-history'):
        if not args.reason or args.retry_request:
            p.error(f'{args.action} requires --reason and no --retry-request')
    elif args.action == 'drain-capture':
        if args.reason or args.retry_request:
            p.error('drain-capture takes no --reason or --retry-request')
    elif bool(args.retry_request) != bool(args.reason) or (args.retry_request and args.action != 'run'):
        p.error('--retry-request and --reason go together, with run')
    os.umask(0o077)
    profile = json.loads(args.profile.read_bytes())
    root = Path(profile['state_dir'])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError('private owner state required')
    with (root/'paired.lock').open('ab') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == 'enroll':
            enroll(profile, root)
            print(json.dumps(dict(state='enrolled')))
            return
        if args.action == 'enroll-history':
            history = enroll_history(profile, root, reason=args.reason)['history']
            print(json.dumps(dict(state='history_enrolled', **history)))
            return
        if args.action == 'reselect-workspace':
            print(json.dumps(reselect_workspace(profile, root, reason=args.reason)))
            return
        if args.action == 'review-scope-gaps':
            print(json.dumps(review_scope_gaps(profile, root, reason=args.reason)))
            return
        if args.action == 'drain-capture':
            print(json.dumps(drain_capture(profile, root, max_steps=args.max_steps)))
            return
        if args.action == 'select-claude':
            import paired_claude
            config = json.loads((root/'binding.json').read_bytes())
            if config['schema'] != SCHEMA:
                raise ValueError('unsupported paired binding')
            selected = paired_claude.select(profile, root, config, reason=args.reason,
                                            starts_at_or_after=args.starts_at_or_after,
                                            exclude=args.exclude_original)
            print(json.dumps(dict(state='selected', receipt_sha256=selected['receipt_sha256'],
                                  sessions=[item['session_id'] for item in selected['sessions']],
                                  starts_at_or_after=selected['starts_at_or_after'],
                                  unselected_sessions=selected['unselected_sessions'])))
            return
        backup = maintain_backup(profile, root) if 'backup_profile' in profile else None
        if profile.get('decisions') is None:
            # OpenAI Decisions needs its scoped key; the Claude pool provider needs none.
            credential = os.environ.get('CREDENTIALS_DIRECTORY')
            key = (Path(credential)/'dmk-decisions').read_text().strip() if credential else sys.stdin.read(1025).strip()
            if not 10 < len(key) <= 1024 or any(char.isspace() for char in key):
                raise ValueError('existing scoped Decisions credential required')
            os.environ['DMK_DECISIONS_API_KEY'] = key
        outcome = run(profile, root, retry=(args.retry_request, args.reason) if args.retry_request else None)
        if backup is not None:
            outcome['backup'] = backup
        checkpoint(root/'receiving.json', outcome)
        print(json.dumps(outcome))
        if outcome['state'] == 'blocked' or (backup is not None and backup['state'] == 'failed'):
            raise SystemExit(2)


if __name__ == '__main__':
    main()
