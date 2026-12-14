"""Codex scope gaps of unanswered turns close only through an explicit review."""
import json
from pathlib import Path

import pytest

import forward_capture
import paired_claude
import paired_sleep
from capture_inbox import Inbox
from tests.test_forward_capture import line, turn
from tests.test_paired_claude import CLAUDE, CODEX, at, prompt, ref, select, world  # noqa: F401


def append(world, data):
    with Path(world.config['transcript']).open('ab') as out:
        out.write(data)


def unanswered(turn_id, offset, *, reply=False):
    started = dict(type='event_msg', payload=dict(type='task_started', turn_id=turn_id), timestamp=at(offset))
    rows = [(json.dumps(started) + '\n').encode(),
            line('response_item', dict(type='message', role='user', content=[dict(type='input_text', text='Hi.')]))]
    if reply:
        rows.append(line('response_item', dict(type='message', role='assistant', content=[])))
    rows.append(line('event_msg', dict(type='task_complete', turn_id=turn_id, last_agent_message=None)))
    return b''.join(rows)


def codex(world):
    binding = world.config['binding']
    payload = dict(hook_event_name='Stop', session_id=CODEX, transcript_path=world.config['transcript'],
                   cwd=world.config['cwd'])
    return paired_sleep.capture(binding, payload)


def claude_selected(world):
    first = world.add_turn('claude', CLAUDE)
    world.original(1, 'The lake was frozen.', first)
    world.write(CLAUDE, prompt(CLAUDE, f'[Gateway original {ref(1)}]\nThe lake was frozen.'))
    return select(world)


def scoped(name):
    return turn(name, 'Recall this.').replace(b'/work', b'/being')


def test_reviewed_unanswered_turn_gap_completes_codex_capture_without_admission(world):
    append(world, unanswered('failed', 5) + scoped('later'))
    first = codex(world)
    assert first['error'] == 'session_scope_unverified' and not first['capture_complete']
    with pytest.raises(ValueError, match='Claude selection is required'):
        paired_sleep.review_scope_gaps(world.profile, world.root, reason='failed Codex turn')
    claude_selected(world)
    binding = world.config['binding']
    inbox = Inbox(binding['inbox'], binding)
    with inbox.connect() as con:
        revisions = con.execute('SELECT count(*) FROM revisions').fetchone()[0]
        cursor = con.execute('SELECT value FROM forward_cursors').fetchone()[0]
    review = paired_sleep.review_scope_gaps(world.profile, world.root, reason='Gateway failed over to Claude')
    assert review['reviewed'] and review['gaps'] == 1 and review['model_calls'] == 0
    copy = world.root / 'scope-gap-reviews' / (review['receipt_sha256'] + '.json')
    assert copy.stat().st_mode & 0o077 == 0
    assert forward_capture.sha(copy.read_bytes()) == review['receipt_sha256']
    assert json.loads(copy.read_bytes())['gaps'][0]['turn_id'] == 'failed'
    with inbox.connect() as con:
        # Nothing admitted, cursor unchanged; the gap itself stays retained.
        assert con.execute('SELECT count(*) FROM revisions').fetchone()[0] == revisions
        assert con.execute('SELECT value FROM forward_cursors').fetchone()[0] == cursor
        assert con.execute('SELECT count(*) FROM forward_scope_gaps').fetchone()[0] == 1
    assert codex(world)['capture_complete']
    assert paired_sleep.review_scope_gaps(world.profile, world.root, reason='again')['reviewed'] is False

    # A later gap is open again until reviewed explicitly.
    append(world, unanswered('failed-again', 6))
    assert codex(world)['error'] == 'session_scope_unverified'
    second = paired_sleep.review_scope_gaps(world.profile, world.root, reason='second failover')
    assert second['gaps'] == 1
    with inbox.connect() as con:
        receipts = forward_capture.gap_reviews(con, binding, CODEX)
    assert receipts[-1][0]['previous_receipt_sha256'] == review['receipt_sha256']
    assert codex(world)['capture_complete']


def test_gap_with_a_reply_or_before_the_claude_boundary_is_refused(world):
    claude_selected(world)
    append(world, unanswered('answered', 5, reply=True))
    codex(world)
    with pytest.raises(ValueError, match='native reply or scope'):
        paired_sleep.review_scope_gaps(world.profile, world.root, reason='not applicable')
    assert codex(world)['error'] == 'session_scope_unverified'


def test_gap_before_the_claude_boundary_is_refused(world):
    claude_selected(world)
    append(world, unanswered('early', -7200))
    codex(world)
    with pytest.raises(ValueError, match='precedes the Claude selection'):
        paired_sleep.review_scope_gaps(world.profile, world.root, reason='not covered')


def test_changed_gap_bytes_are_refused(world):
    claude_selected(world)
    append(world, unanswered('failed', 5))
    codex(world)
    path = Path(world.config['transcript'])
    data = bytearray(path.read_bytes())
    index = data.rindex(b'Hi.')
    data[index:index + 3] = b'Ho.'
    path.write_bytes(bytes(data))
    with pytest.raises(ValueError):
        paired_sleep.review_scope_gaps(world.profile, world.root, reason='changed')


def test_drain_capture_seals_bounded_batches_without_models(world, monkeypatch):
    monkeypatch.setattr(paired_claude, 'BATCHES_PER_RUN', 1)
    first = world.add_turn('claude', CLAUDE)
    rows = []
    for number in range(1, 20):
        text = f'Memory number {number}.'
        world.original(number, text, first, offset=number)
        rows.append(prompt(CLAUDE, f'[Gateway original {ref(number)}]\n{text}'))
    world.write(CLAUDE, *rows)
    select(world)
    append(world, scoped('later'))
    drained = paired_sleep.drain_capture(world.profile, world.root, max_steps=8)
    assert drained['codex_capture_complete'] and not drained['claude_remaining']
    assert drained['claude_sealed'] == 19 and drained['model_calls'] == 0 and drained['steps'] == 3
    assert not world.sent
    assert paired_sleep.run(world.profile, world.root)['capture_complete']
