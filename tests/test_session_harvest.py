"""Sleep-window session harvest: planning, idempotent deltas, ingestion and routing."""
import datetime as dt
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import session_harvest as harvest

FIXTURES = Path(__file__).parent / 'fixtures' / 'session_harvest'
NOW = dt.datetime(2026, 12, 5, 7, 0, tzinfo=dt.timezone.utc)


@pytest.fixture
def profile(tmp_path):
    database = tmp_path / 'gateway.sqlite3'
    with sqlite3.connect(database) as con:
        con.executescript((FIXTURES / 'gateway.sql').read_text())
    experiment_log = tmp_path / 'integradora-learning-log.md'
    experiment_log.write_text('# Integradora replicability: learning log\n')
    return dict(
        schema=harvest.PROFILE_SCHEMA, being='fixture-being', mode='live',
        state_dir=str(tmp_path / 'harvest'),
        inventory=dict(kind='gateway-sqlite', owner='fixture-being', database=str(database),
                       exclude_titles=['SabioGPT'], sleep_topic='Sueño'),
        budget=dict(max_sessions_per_night=6, min_completed_turns=2),
        window=dict(hold_hours=6),
        routing=dict(
            dmk=dict(command=['dmk', 'memoryctl.py'], shelf='library'),
            skills=dict(repo='AlterMundi/Skills', outbox=str(tmp_path / 'skills-outbox')),
            context=dict(outbox=str(tmp_path / 'context-outbox')),
            experiments=[dict(name='integradora-replicability', log=str(experiment_log))]))


def test_plan_selects_owned_deltas_and_explains_every_skip(profile):
    plan = harvest.plan(profile, now=NOW)
    asked = {r['title']: r for r in plan['requests']}
    assert set(asked) == {'Studio', 'Refactor'}
    assert asked['Studio']['new_turns'] == 2  # the failed turn is not learning evidence
    assert asked['Refactor']['busy_now'] is True  # still planned; the Gateway hold waits for idle
    assert asked['Studio']['since'] == '2026-11-28T07:00:00+00:00'  # first harvest: last 7 days only
    reasons = {s['title']: s['reason'] for s in plan['skipped']}
    assert 'excluded' in reasons['SabioGPT'] and 'excluded' in reasons['Sueño']
    assert 'only 1 new turn' in reasons['Lonely']
    assert 'Quiet' not in reasons  # no activity, nothing to say
    report = (Path(profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()
    assert 'Studio' in report and 'held until idle' in report and 'tribal knowledge' in report


def test_same_delta_is_asked_once_and_new_activity_gets_a_new_request(profile):
    first = harvest.plan(profile, now=NOW)
    general = next(r for r in first['requests'] if r['title'] == 'Studio')
    again = harvest.plan(profile, now=NOW)
    assert 'Studio' not in {r['title'] for r in again['requests']}
    assert any(s['title'] == 'Studio' and 'already asked' in s['reason'] for s in again['skipped'])
    assert general['request_id'] == harvest.request_id('fixture-being', 1, 11)

    harvest.ingest(profile, general['request_id'], (FIXTURES / 'answer-general.md').read_text(), now=NOW)
    with sqlite3.connect(profile['inventory']['database']) as con:
        con.executemany('INSERT INTO turns VALUES (?,?,?,?,?)', [
            (13, 1, 'completed', None, '2026-12-05T05:00:00+00:00'),
            (14, 1, 'completed', None, '2026-12-05T06:00:00+00:00')])
    later = harvest.plan(profile, now=NOW + dt.timedelta(days=1))
    follow_up = next(r for r in later['requests'] if r['title'] == 'Studio')
    assert follow_up['since_turn'] == 11 and follow_up['new_turns'] == 2
    assert follow_up['request_id'] != general['request_id']
    assert follow_up['since'].startswith('2026-12-04T11:02')


def test_first_harvest_only_covers_the_recent_lookback(profile):
    profile['budget']['initial_lookback_days'] = 1  # cutoff 2026-12-04T07:00Z
    with sqlite3.connect(profile['inventory']['database']) as con:
        con.executemany('INSERT INTO turns VALUES (?,?,?,?,?)', [
            (1, 3, 'completed', None, '2026-10-01T10:00:00+00:00'),
            (2, 3, 'completed', None, '2026-10-02T10:00:00+00:00')])
    plan = harvest.plan(profile, now=NOW)
    assert 'Quiet' not in {r['title'] for r in plan['requests']}
    assert {r['title']: r['new_turns'] for r in plan['requests']}['Studio'] == 2


def test_dry_run_never_records_a_pending_request(profile):
    profile['mode'] = 'dry-run'
    plan = harvest.plan(profile, now=NOW)
    assert plan['requests']
    assert harvest.load_cursors(Path(profile['state_dir']) / 'cursors.json')['sessions'] == {}
    with pytest.raises(ValueError, match='unknown or already answered'):
        harvest.ingest(profile, plan['requests'][0]['request_id'], 'nothing new', now=NOW)
    assert 'nothing was sent' in (Path(profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()


def test_controller_calls_are_attributed_low_priority_and_never_steer_into_work(profile):
    plan = harvest.plan(profile, now=NOW)
    calls = harvest.controller_calls(profile, plan, parent_instruction='instr-1', now=NOW)
    assert {c['operation'] for c in calls} == {'session_request'}
    for call in calls:
        args = call['arguments']
        assert args['parent_instruction'] == 'instr-1' and args['report_to_topic'] is False
        assert args['hold']['start'] == {'all': [{'idle': 'target'}, {'capacity': 'target'}]}
        assert args['hold']['expires_at'] == '2026-12-05T13:00:00Z'
        assert 'low priority' in args['text'] and 'never needs to interrupt' in args['text']


def test_budget_and_quota_bound_the_night(profile, tmp_path):
    profile['budget']['max_sessions_per_night'] = 1
    plan = harvest.plan(profile, now=NOW)
    assert [r['title'] for r in plan['requests']] == ['Refactor']  # most new activity first
    assert any('per-night session budget' in s['reason'] for s in plan['skipped'])

    status = tmp_path / 'pool.json'
    status.write_text(json.dumps({'remaining_fraction': 0.1}))
    profile['quota'] = dict(status_file=str(status), min_remaining_fraction=0.25)
    profile['state_dir'] = str(tmp_path / 'other')
    blocked = harvest.plan(profile, now=NOW)
    assert blocked['quota']['state'] == 'insufficient'
    assert blocked['requests'] == [] and blocked['deferred_by_quota']


def test_inventory_must_be_the_owners_own_store(profile, tmp_path):
    profile['inventory']['owner'] = 'another-being'
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(profile))
    with pytest.raises(ValueError, match="owner's own Gateway store"):
        harvest.load_profile(path)


def test_answers_route_with_provenance_and_withhold_secrets(profile):
    plan = harvest.plan(profile, now=NOW)
    general = next(r for r in plan['requests'] if r['title'] == 'Studio')
    refactor = next(r for r in plan['requests'] if r['title'] == 'Refactor')
    record = harvest.ingest(profile, general['request_id'], (FIXTURES / 'answer-general.md').read_text(), now=NOW)
    assert len(record['items']) == 5 and record['items'][4]['secret_withheld']
    assert 'abcd1234' not in json.dumps(record)
    assert harvest.ingest(profile, refactor['request_id'], (FIXTURES / 'answer-refactor.md').read_text(), now=NOW)['items'] == []
    with pytest.raises(ValueError):
        harvest.ingest(profile, general['request_id'], 'nothing new', now=NOW)

    effects = {e['item']: e for e in harvest.consolidate(profile) if e['request_id'] == general['request_id']}
    dmk = effects[0]
    assert dmk['action'] == 'add-text' and dmk['argv'][:3] == ['dmk', 'memoryctl.py', 'add-text']
    metadata = json.loads(dmk['argv'][dmk['argv'].index('--metadata-json') + 1])
    assert metadata['session_id'] == 1 and metadata['source'] == 'session-harvest'
    assert '--if-revision' not in dmk['argv']  # always a new record, never an overwrite
    assert effects[1]['action'] == 'skill-proposal' and effects[1]['skill'] == 'daimon-gateway'
    assert effects[2]['action'] == 'context-proposal' and 'Corrects:' in effects[2]['body']
    assert effects[3]['action'] == 'append-log'
    assert effects[4]['action'] == 'hold'
    assert not any(e.get('performed') for e in effects.values())  # consolidate is a dry run by default


def test_apply_performs_each_effect_once(profile):
    plan = harvest.plan(profile, now=NOW)
    general = next(r for r in plan['requests'] if r['title'] == 'Studio')
    harvest.ingest(profile, general['request_id'], (FIXTURES / 'answer-general.md').read_text(), now=NOW)
    calls = []
    effects = harvest.consolidate(profile, apply=True, runner=lambda argv, **kw: calls.append(argv))
    assert sum(1 for e in effects if e.get('performed')) == 4
    assert len(calls) == 1
    routing = profile['routing']
    assert len(list(Path(routing['skills']['outbox']).iterdir())) == 1
    assert len(list(Path(routing['context']['outbox']).iterdir())) == 1
    log = Path(routing['experiments'][0]['log']).read_text()
    assert 'Emma writes on behalf of Jesi' in log
    again = harvest.consolidate(profile, apply=True, runner=lambda argv, **kw: calls.append(argv))
    assert [e['action'] for e in again] == ['hold'] and len(calls) == 1


def test_malformed_answers_are_rejected_before_any_cursor_moves(profile):
    plan = harvest.plan(profile, now=NOW)
    general = next(r for r in plan['requests'] if r['title'] == 'Studio')
    for raw in ('I learned a lot.',
                '<harvest>{"items":[{"kind":"gossip","text":"x","destination":"dmk"}]}</harvest>',
                '<harvest>{"items":[{"kind":"practice","text":"x","destination":"skill_change"}]}</harvest>'):
        with pytest.raises(ValueError):
            harvest.ingest(profile, general['request_id'], raw, now=NOW)
    cursor = harvest.load_cursors(Path(profile['state_dir']) / 'cursors.json')['sessions']['1']
    assert cursor['pending_request']['request_id'] == general['request_id']
    assert 'through_turn' not in cursor


# New-core entries: core.sqlite (daimon-core store schema v1) plus native transcripts.

CLAUDE_NATIVE = 'bbbbbbbb-0000-4000-8000-000000000002'
CODEX_NATIVE = '01a29000-0000-7000-8000-000000000003'
AGY_NATIVE = 'cccccccc-0000-4000-8000-000000000004'


def make_entry(root, name, store_sql, conversation, harness, *, being='Fixture-Being', adapter_args=(),
               flag_store=None):
    entry_dir = root / f'daimon-{name}'
    core = entry_dir / 'core'
    core.mkdir(parents=True)
    with closing(sqlite3.connect(core / 'core.sqlite')) as con:
        con.executescript((FIXTURES / store_sql).read_text())
    (entry_dir / 'entry.json').write_text(json.dumps(dict(
        dir=str(core), being=being,
        adapter=dict(program='/fixture/adapter', args=list(adapter_args)),
        conversation=dict(id=conversation[0], name=conversation[1], harness=harness),
        **({'flag_store': str(flag_store)} if flag_store else {}))))
    return entry_dir


def write(path, text='{}\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def core_profile(profile, tmp_path):
    states = tmp_path / 'state'
    make_entry(states, 'coreclaude', 'core-claude.sql', ('100:1', 'CoreClaude'), 'claude')
    make_entry(states, 'corecodex', 'core-codex.sql', ('100:2', 'CoreCodex'), 'codex')
    agy_state = tmp_path / 'agy-state'
    make_entry(states, 'coreagy', 'core-agy.sql', ('100:3', 'CoreAgy'), 'antigravity',
               adapter_args=['--state-dir', str(agy_state), '--native', '/fixture/agy'])
    # Claude keeps one transcript per account config dir that served the session; the newest wins.
    older = write(tmp_path / 'claude' / 'seat-a' / 'projects' / '-ws' / f'{CLAUDE_NATIVE}.jsonl')
    os.utime(older, (1, 1))
    write(tmp_path / 'claude' / 'seat-b' / 'projects' / '-ws' / f'{CLAUDE_NATIVE}.jsonl', '{}\n{}\n')
    write(tmp_path / 'codex' / 'sessions' / '2026' / '12' / '04' / f'rollout-2026-12-04T10-00-00-{CODEX_NATIVE}.jsonl')
    write(agy_state / 'agy-sdk' / 'app' / 'brain' / AGY_NATIVE / '.system_generated' / 'logs' / 'transcript.jsonl')
    gateway = profile['inventory']
    profile['inventory'] = [gateway, dict(
        kind='core-entries', owner='fixture-being', sleep_topic='Sueño', exclude_titles=['SabioGPT'],
        transcript_roots=dict(claude=[str(tmp_path / 'claude' / '*' / 'projects')],
                              codex=[str(tmp_path / 'codex' / 'sessions')]),
        entries=[dict(entry=str(states / 'daimon-coreclaude' / 'entry.json')),
                 dict(entry=str(states / 'daimon-corecodex')),
                 dict(entry=str(states / 'daimon-coreagy'), name='agy'),
                 dict(entry=str(states / 'daimon-integradora'))])]
    return profile


def test_core_entries_join_the_gateway_store_in_one_plan(core_profile, tmp_path):
    plan = harvest.plan(core_profile, now=NOW)
    asked = {r['title']: r for r in plan['requests']}
    assert [r['title'] for r in plan['requests']] == ['Refactor', 'CoreCodex', 'Studio', 'CoreClaude']
    claude = asked['CoreClaude']
    # Refused, interrupted and running turns are not evidence; the continuation is.
    assert claude['session_id'] == 'core:coreclaude:100:1~2' and claude['new_turns'] == 2
    assert claude['through_turn'] == 12 and claude['through_at'] == '2026-12-04T13:00:00+00:00'
    assert claude['busy_now'] is True and claude['selector'] == 'CoreClaude'
    assert claude['transcript'].endswith(f'seat-b/projects/-ws/{CLAUDE_NATIVE}.jsonl')
    codex = asked['CoreCodex']
    assert codex['new_turns'] == 3  # the November turn is outside the first-harvest lookback
    assert codex['transcript'].endswith(f'rollout-2026-12-04T10-00-00-{CODEX_NATIVE}.jsonl')
    assert codex['request_id'] == harvest.request_id('fixture-being', 'core:corecodex:100:2~1', 8)
    reasons = {(s['source'], s['title']): s['reason'] for s in plan['skipped']}
    assert 'archived native session' in reasons[('coreclaude', 'CoreClaude')]
    assert 'only 1 new turn' in reasons[('agy', 'CoreAgy')]
    assert plan['sources']['coreclaude'] == dict(sessions=2, completed_turns=4)
    assert plan['sources']['gateway']['sessions'] == 6
    assert any(n.startswith('integradora: no entry at') for n in plan['notes'])  # future entry: a note, not a failure
    assert len(plan['notes']) == 1  # every registered transcript was found
    report = (Path(core_profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()
    assert '## Sources' in report and 'integradora: no entry' in report and 'CoreCodex' in report
    calls = harvest.controller_calls(core_profile, plan, parent_instruction='instr-1', now=NOW)
    assert {c['arguments']['selector'] for c in calls} == {'Refactor', 'Studio', 'CoreCodex', 'CoreClaude'}


def test_core_session_cursor_advances_and_the_same_delta_is_asked_once(core_profile):
    first = harvest.plan(core_profile, now=NOW)
    codex = next(r for r in first['requests'] if r['title'] == 'CoreCodex')
    again = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in {r['title'] for r in again['requests']}
    record = harvest.ingest(core_profile, codex['request_id'], 'nothing new', now=NOW)
    assert record['session_id'] == 'core:corecodex:100:2~1' and record['through_turn'] == 8
    cursors = harvest.load_cursors(Path(core_profile['state_dir']) / 'cursors.json')['sessions']
    assert cursors['core:corecodex:100:2~1']['through_turn'] == 8
    later = harvest.plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in {r['title'] for r in later['requests'] + later['skipped']}


def test_core_exclusions_and_foreign_or_unreadable_entries_are_skipped_with_notes(core_profile, tmp_path):
    core = core_profile['inventory'][1]
    core['exclude_titles'].append('CoreCodex')
    foreign = make_entry(tmp_path / 'state', 'foreign', 'core-codex.sql', ('200:1', 'Foreign'), 'codex',
                         being='another-being')
    broken = tmp_path / 'state' / 'daimon-broken'
    write(broken / 'entry.json', '{"dir": ')
    core['entries'] += [dict(entry=str(foreign)), dict(entry=str(broken))]
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in {r['title'] for r in plan['requests']}
    assert any(s['title'] == 'CoreCodex' and 'excluded' in s['reason'] for s in plan['skipped'])
    assert 'Foreign' not in {r['title'] for r in plan['requests'] + plan['skipped']}
    assert any(n.startswith('foreign: entry belongs to another-being') for n in plan['notes'])
    assert any(n.startswith('broken: unreadable') for n in plan['notes'])
    assert 'CoreClaude' in {r['title'] for r in plan['requests']}  # the rest of the night goes on


def test_missing_native_transcript_is_noted_but_does_not_block(core_profile):
    core_profile['inventory'][1]['transcript_roots']['claude'] = ['/nonexistent/projects']
    plan = harvest.plan(core_profile, now=NOW)
    claude = next(r for r in plan['requests'] if r['title'] == 'CoreClaude')
    assert 'transcript' not in claude
    assert any('native transcript of 100:1~2' in n and CLAUDE_NATIVE in n for n in plan['notes'])


def test_core_store_is_read_without_writing_beside_it(core_profile, tmp_path):
    database = tmp_path / 'state' / 'daimon-coreclaude' / 'core' / 'core.sqlite'
    with closing(sqlite3.connect(database)) as con:
        con.execute('PRAGMA journal_mode=WAL')
    before = sorted(p.name for p in database.parent.iterdir()), database.read_bytes()
    harvest.plan(core_profile, now=NOW)
    assert (sorted(p.name for p in database.parent.iterdir()), database.read_bytes()) == before
    assert not database.with_name('core.sqlite-wal').exists()


def test_live_core_store_reads_committed_wal_pages(core_profile, tmp_path):
    database = tmp_path / 'state' / 'daimon-corecodex' / 'core' / 'core.sqlite'
    writer = sqlite3.connect(database)
    try:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute("INSERT INTO docs VALUES ('turn','t-e0000000009',?)", (json.dumps(dict(
            id='t-e0000000009', session='100:2~1', conversation='100:2', kind=dict(kind='originals'),
            state=dict(state='finished', result=dict(result='completed', parts=[]), at=1796396400000))),))
        writer.commit()
        assert database.with_name('core.sqlite-wal').exists()
        plan = harvest.plan(core_profile, now=NOW)
    finally:
        writer.close()
    assert next(r for r in plan['requests'] if r['title'] == 'CoreCodex')['new_turns'] == 4


def test_profile_sources_are_validated(core_profile, tmp_path):
    path = tmp_path / 'profile.json'
    core_profile['inventory'][1]['owner'] = 'another-being'
    path.write_text(json.dumps(core_profile))
    with pytest.raises(ValueError, match="owner's own"):
        harvest.load_profile(path)
    core_profile['inventory'][1]['owner'] = 'fixture-being'
    core_profile['inventory'].append(dict(core_profile['inventory'][0]))
    path.write_text(json.dumps(core_profile))
    with pytest.raises(ValueError, match='at most one Gateway store'):
        harvest.load_profile(path)
    core_profile['inventory'] = core_profile['inventory'][1:2]
    core_profile['inventory'][0]['entries'].append(dict(entry='/elsewhere/daimon-corecodex'))
    path.write_text(json.dumps(core_profile))
    with pytest.raises(ValueError, match='unique'):
        harvest.load_profile(path)
    core_profile['inventory'][0]['entries'].pop()
    path.write_text(json.dumps(core_profile))
    assert harvest.load_profile(path)['inventory'][0]['kind'] == 'core-entries'  # core entries alone are enough


def test_gateway_epoch_timestamps_parse():
    assert harvest.parse_time('@1796378400') == dt.datetime(2026, 12, 4, 10, 0, tzinfo=dt.timezone.utc)
    assert harvest.parse_time('2026-12-04T10:00:00.123456789Z').microsecond == 123456


# Review findings on #137 (SabioAstra, 2026-12-21): each test reproduces one finding.

def add_gateway_alias(profile, *, title='CoreCodex', chat=100, thread=2):
    """The Gateway topic that the new-core conversation 100:2 replaced, with recent turns of its own."""
    with closing(sqlite3.connect(profile['inventory'][0]['database'])) as con:
        con.execute('ALTER TABLE sessions ADD COLUMN chat_id INTEGER NOT NULL DEFAULT 0')
        con.execute('ALTER TABLE sessions ADD COLUMN thread_id INTEGER NOT NULL DEFAULT 0')
        con.execute('UPDATE sessions SET thread_id = id')
        con.execute('INSERT INTO sessions VALUES (7, ?, 0, ?, ?)', (title, chat, thread))
        con.executemany('INSERT INTO turns VALUES (?,?,?,?,?)', [
            (70, 7, 'completed', None, '2026-12-04T08:00:00+00:00'),
            (71, 7, 'completed', None, '2026-12-04T08:30:00+00:00')])
        con.commit()


def make_flag_store(path, owners):
    with closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE owners(conversation TEXT PRIMARY KEY, engine TEXT NOT NULL, revision INTEGER NOT NULL,'
                    ' position INTEGER NOT NULL, changed_at INTEGER NOT NULL)')
        con.executemany('INSERT INTO owners VALUES (?,?,0,0,0)', owners)
        con.commit()
    return path


def asked_titles(plan):
    return [r['title'] for r in plan['requests']]


def test_gateway_topic_and_core_conversation_are_one_destination(core_profile):
    add_gateway_alias(core_profile)
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)  # never two requests to one conversation
    deferred = [s for s in plan['skipped'] if s['title'] == 'CoreCodex']
    assert {s['source'] for s in deferred} == {'gateway', 'corecodex'}
    assert all(s['reason'].startswith('deferred') for s in deferred)  # owner unknown: neither is asked


def test_engine_flag_decides_the_active_destination(core_profile, tmp_path):
    add_gateway_alias(core_profile)
    flags = make_flag_store(tmp_path / 'flag.sqlite', [('100:2', 'new')])
    entry_path = tmp_path / 'state' / 'daimon-corecodex' / 'entry.json'
    entry = json.loads(entry_path.read_text())
    entry_path.write_text(json.dumps(dict(entry, flag_store=str(flags))))
    plan = harvest.plan(core_profile, now=NOW)
    codex = [r for r in plan['requests'] if r['title'] == 'CoreCodex']
    assert [r['session_id'] for r in codex] == ['core:corecodex:100:2~1']
    assert any(s['session_id'] == 7 and 'served by the new core' in s['reason'] for s in plan['skipped'])


def test_exclusions_apply_across_sources_and_aliases(core_profile):
    add_gateway_alias(core_profile)
    core_profile['inventory'][1]['exclude_titles'].append('CoreCodex')  # excluded on the core source only
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert any(s['session_id'] == 7 and 'excluded' in s['reason'] for s in plan['skipped'])


def test_selector_override_cannot_reach_the_sleep_conversation(core_profile):
    core_profile['inventory'][1]['entries'][1]['selector'] = 'sueño '
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert all(norm != 'sueño' for norm in (str(r.get('selector', '')).strip().casefold() for r in plan['requests']))
    assert any(s['title'] == 'CoreCodex' and 'excluded' in s['reason'] for s in plan['skipped'])


def test_store_copied_with_wal_but_without_shm_is_refused(core_profile, tmp_path):
    live = tmp_path / 'state' / 'daimon-corecodex' / 'core' / 'core.sqlite'
    writer = sqlite3.connect(live)
    try:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        body = json.loads(writer.execute("SELECT body FROM docs WHERE kind='session'").fetchone()[0])
        body['state'] = {'state': 'archived'}  # committed only in the WAL
        writer.execute("UPDATE docs SET body=? WHERE kind='session'", (json.dumps(body),))
        writer.commit()
        copy = tmp_path / 'copy' / 'core'
        copy.mkdir(parents=True)
        for suffix in ('', '-wal'):
            copy.joinpath('core.sqlite' + suffix).write_bytes(live.with_name('core.sqlite' + suffix).read_bytes())
    finally:
        writer.close()
    entry_path = tmp_path / 'state' / 'daimon-corecodex' / 'entry.json'
    entry_path.write_text(json.dumps(dict(json.loads(entry_path.read_text()), dir=str(copy))))
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)  # the archived session is never asked again
    assert any(n.startswith('corecodex: unreadable') and 'incomplete WAL sidecar pair' in n for n in plan['notes'])
    assert not copy.joinpath('core.sqlite-shm').exists()


def test_entry_of_the_wrong_json_shape_is_a_note(core_profile, tmp_path):
    for name, text in (('array', '[]'), ('dirless', '{"being": "fixture-being", "dir": 7}')):
        write(tmp_path / 'state' / f'daimon-{name}' / 'entry.json', text)
        core_profile['inventory'][1]['entries'].append(dict(entry=str(tmp_path / 'state' / f'daimon-{name}')))
    plan = harvest.plan(core_profile, now=NOW)
    assert any(n.startswith('array: unreadable') for n in plan['notes'])
    assert any(n.startswith('dirless: unreadable') for n in plan['notes'])
    assert 'CoreClaude' in asked_titles(plan)


def add_codex_turn(tmp_path, ordinal, at_ms):
    with closing(sqlite3.connect(tmp_path / 'state' / 'daimon-corecodex' / 'core' / 'core.sqlite')) as con:
        turn = f't-e{ordinal:010d}'
        con.execute("INSERT INTO docs VALUES ('turn', ?, ?)", (turn, json.dumps(dict(
            id=turn, session='100:2~1', conversation='100:2', kind=dict(kind='originals'),
            state=dict(state='finished', result=dict(result='completed', parts=[]), at=at_ms)))))
        con.commit()


def test_pending_request_survives_new_turns_until_answered(core_profile, tmp_path):
    first = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    add_codex_turn(tmp_path, 9, 1796396400000)
    add_codex_turn(tmp_path, 10, 1796397000000)
    again = harvest.plan(core_profile, now=NOW + dt.timedelta(hours=1))
    assert 'CoreCodex' not in asked_titles(again)
    assert any(s['title'] == 'CoreCodex' and 'asked through turn 8' in s['reason'] for s in again['skipped'])
    record = harvest.ingest(core_profile, first['request_id'], 'nothing new', now=NOW)  # the original answer counts
    assert record['through_turn'] == 8
    follow_up = next(r for r in harvest.plan(core_profile, now=NOW + dt.timedelta(days=1))['requests']
                     if r['title'] == 'CoreCodex')
    assert (follow_up['since_turn'], follow_up['through_turn']) == (8, 10)


def test_explicit_expiry_allows_a_new_request_and_keeps_the_late_answer(core_profile, tmp_path):
    first = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    add_codex_turn(tmp_path, 9, 1796396400000)
    harvest.expire(core_profile, first['request_id'], now=NOW)
    second = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert second['through_turn'] == 9 and second['request_id'] != first['request_id']
    late = harvest.ingest(core_profile, first['request_id'], 'nothing new', now=NOW)
    assert late['through_turn'] == 8
    assert harvest.ingest(core_profile, second['request_id'], 'nothing new', now=NOW)['through_turn'] == 9
    cursor = harvest.load_cursors(Path(core_profile['state_dir']) / 'cursors.json')['sessions']['core:corecodex:100:2~1']
    assert cursor['through_turn'] == 9 and 'pending_request' not in cursor and 'expired_requests' not in cursor
    with pytest.raises(ValueError, match='no pending'):
        harvest.expire(core_profile, first['request_id'], now=NOW)


def test_rollback_to_gateway_only_withholds_saved_core_calls(core_profile):
    planned = harvest.plan(core_profile, now=NOW)
    codex = next(r for r in planned['requests'] if r['title'] == 'CoreCodex')
    core_profile['inventory'] = core_profile['inventory'][0]  # the original single-store profile
    calls = harvest.controller_calls(core_profile, planned, parent_instruction='i', now=NOW)
    assert {c['arguments']['selector'] for c in calls} == {'Refactor', 'Studio'}
    withheld = []
    harvest.controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert {w['title'] for w in withheld} == {'CoreCodex', 'CoreClaude'}
    assert harvest.ingest(core_profile, codex['request_id'], 'nothing new', now=NOW)['through_turn'] == 8


def test_emission_revalidates_exclusions_and_pending_requests(core_profile):
    planned = harvest.plan(core_profile, now=NOW)
    core_profile['inventory'][1]['exclude_titles'].append('CoreClaude')
    general = next(r for r in planned['requests'] if r['title'] == 'Studio')
    harvest.expire(core_profile, general['request_id'], now=NOW)
    withheld = []
    calls = harvest.controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert {c['arguments']['selector'] for c in calls} == {'Refactor', 'CoreCodex'}
    reasons = {w['title']: w['reason'] for w in withheld}
    assert 'excluded' in reasons['CoreClaude'] and 'pending request' in reasons['Studio']


# Review round 2 on #137 (SabioAstra, sabioastra-dmk-137-r2.md): each test reproduces one case.

def set_flag(path, owners):
    with closing(sqlite3.connect(path)) as con:
        con.execute('DELETE FROM owners')
        con.executemany('INSERT INTO owners VALUES (?,?,0,0,0)', owners)
        con.commit()


def point_flag_store(tmp_path, entry, flags):
    entry_path = tmp_path / 'state' / f'daimon-{entry}' / 'entry.json'
    entry_path.write_text(json.dumps(dict(json.loads(entry_path.read_text()), flag_store=str(flags))))


def cursor_sessions(profile):
    return harvest.load_cursors(Path(profile['state_dir']) / 'cursors.json')['sessions']


@pytest.mark.parametrize('selector', ['#Sueño', '/self#Sueño', '#sueño'])
def test_prefixed_selectors_cannot_reach_the_sleep_conversation(core_profile, selector):
    planned = harvest.plan(core_profile, now=NOW)
    core_profile['inventory'][1]['entries'][1]['selector'] = selector
    withheld = []
    calls = harvest.controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert all(c['arguments']['selector'] != selector for c in calls)
    assert any(w['title'] == 'CoreCodex' for w in withheld)
    fresh = harvest.plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in asked_titles(fresh)
    assert any(s['title'] == 'CoreCodex' and 'excluded' in s['reason'] for s in fresh['skipped'])


def test_thread_selector_reaching_an_excluded_target_is_excluded(core_profile):
    add_gateway_alias(core_profile, title='GatewayCodex')
    core_profile['destinations'] = dict(chat='0', targets=[dict(thread=4, name='Arbiter')])
    core_profile['inventory'][1]['entries'][1]['selector'] = 'T4'
    plan = harvest.plan(core_profile, now=NOW)
    assert all(r.get('selector') != 'T4' for r in plan['requests'])
    assert any(s['title'] == 'CoreCodex' and 'excluded' in s['reason'] for s in plan['skipped'])
    assert 't4' not in {r.get('selector') for r in plan['requests']}  # SabioGPT, thread 4, stays excluded


def test_two_gateway_sessions_with_one_title_are_ambiguous(profile):
    with closing(sqlite3.connect(profile['inventory']['database'])) as con:
        con.execute("INSERT INTO sessions VALUES (8, 'Refactor', 0)")
        con.executemany('INSERT INTO turns VALUES (?,?,?,?,?)', [
            (80, 8, 'completed', None, '2026-12-04T15:00:00+00:00'),
            (81, 8, 'completed', None, '2026-12-04T16:00:00+00:00')])
        con.commit()
    plan = harvest.plan(profile, now=NOW)
    assert 'Refactor' not in asked_titles(plan)
    assert sum('ambiguous' in s['reason'] for s in plan['skipped'] if s['title'] == 'Refactor') == 2
    assert asked_titles(plan) == ['Studio']


def test_general_alias_and_configured_names_resolve_before_titles(core_profile):
    core_profile['destinations'] = dict(chat='100', general=1, targets=[dict(thread=2, name='CoreClaude')])
    entries = core_profile['inventory'][1]['entries']
    entries[0]['selector'] = 'general'  # CoreClaude is 100:1, the configured general conversation
    plan = harvest.plan(core_profile, now=NOW)
    asked = {r['title']: r for r in plan['requests']}
    assert asked['CoreClaude'].get('destination') == '100:1' and asked['CoreClaude']['selector'] == 'general'
    # CoreCodex's whole title is fine, but the configured name 'CoreClaude' names thread 2 first.
    entries[0]['selector'] = 'CoreClaude'
    again = harvest.plan(core_profile, now=NOW + dt.timedelta(days=1))
    reasons = {s['title']: s['reason'] for s in again['skipped']}
    assert 'CoreClaude' not in asked_titles(again) and 'reaches 100:2' in reasons['CoreClaude']


def test_owner_change_from_old_to_new_does_not_ask_the_conversation_twice(core_profile, tmp_path):
    add_gateway_alias(core_profile)
    flags = make_flag_store(tmp_path / 'flag.sqlite', [('100:2', 'old')])
    point_flag_store(tmp_path, 'corecodex', flags)
    first = harvest.plan(core_profile, now=NOW)
    assert [r['session_id'] for r in first['requests'] if r['title'] == 'CoreCodex'] == [7]
    set_flag(flags, [('100:2', 'new')])
    second = harvest.plan(core_profile, now=NOW + dt.timedelta(hours=1))
    assert 'CoreCodex' not in asked_titles(second)
    assert any(s['session_id'] == 'core:corecodex:100:2~1' and 'still pending for this conversation' in s['reason']
               for s in second['skipped'])
    pending = [k for k, v in cursor_sessions(core_profile).items() if v.get('pending_request')
               and v['pending_request']['destination'] == '100:2']
    assert pending == ['7']


def test_fresh_plan_after_rollback_respects_the_pending_core_request(core_profile, tmp_path):
    add_gateway_alias(core_profile)
    flags = make_flag_store(tmp_path / 'flag.sqlite', [('100:2', 'new')])
    point_flag_store(tmp_path, 'corecodex', flags)
    planned = harvest.plan(core_profile, now=NOW)
    assert [r['session_id'] for r in planned['requests'] if r['title'] == 'CoreCodex'] == ['core:corecodex:100:2~1']
    core_profile['inventory'] = core_profile['inventory'][0]  # rollback: Gateway store alone
    calls = harvest.controller_calls(core_profile, planned, parent_instruction='i', now=NOW)
    assert 'CoreCodex' not in {c['arguments']['selector'] for c in calls}
    fresh = harvest.plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in asked_titles(fresh)
    gateway_alias = next(s for s in fresh['skipped'] if s['session_id'] == 7)
    assert 'pending' in gateway_alias['reason'] or 'engine flag' in gateway_alias['reason']


def test_contrary_owner_blocks_a_single_core_candidate(core_profile, tmp_path):
    flags = make_flag_store(tmp_path / 'flag.sqlite', [('100:2', 'new')])
    point_flag_store(tmp_path, 'corecodex', flags)
    planned = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' in asked_titles(planned)
    set_flag(flags, [('100:2', 'old')])
    withheld = []
    calls = harvest.controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert 'CoreCodex' not in {c['arguments']['selector'] for c in calls}
    assert any(w['title'] == 'CoreCodex' and 'old engine' in w['reason'] for w in withheld)
    core_profile['mode'] = 'dry-run'
    fresh = harvest.plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert any(s['title'] == 'CoreCodex' and 'served by the old engine' in s['reason'] for s in fresh['skipped'])


def make_arbiter(tmp_path, entry='corecodex'):
    with closing(sqlite3.connect(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite')) as con:
        body = json.loads(con.execute("SELECT body FROM docs WHERE kind='conversation'").fetchone()[0])
        con.execute("UPDATE docs SET body=? WHERE kind='conversation'", (json.dumps(dict(body, arbiter=True)),))
        con.commit()


def break_sidecars(tmp_path, entry='corecodex'):
    write(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite-wal', '')


@pytest.mark.parametrize('with_flag', [True, False])
def test_unreadable_entry_keeps_its_conversation_held(core_profile, tmp_path, with_flag):
    add_gateway_alias(core_profile)
    make_arbiter(tmp_path)
    if with_flag:
        point_flag_store(tmp_path, 'corecodex', make_flag_store(tmp_path / 'flag.sqlite', [('100:2', 'new')]))
    first = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(first)
    break_sidecars(tmp_path)
    second = harvest.plan(core_profile, now=NOW + dt.timedelta(hours=1))
    assert any(n.startswith('corecodex: unreadable') for n in second['notes'])
    assert 'CoreCodex' not in asked_titles(second)  # not through Gateway session 7 either
    assert any(s['session_id'] == 7 for s in second['skipped'])


def test_legacy_pending_record_is_reconciled_across_sources(core_profile, tmp_path):
    add_gateway_alias(core_profile)
    point_flag_store(tmp_path, 'corecodex', make_flag_store(tmp_path / 'flag.sqlite', [('100:2', 'new')]))
    state = Path(core_profile['state_dir'])
    state.mkdir(parents=True)
    legacy = dict(request_id='legacy-0000-request', through_turn=71, through_at='2026-12-04T08:30:00+00:00',
                  planned_at='2026-12-04T09:00:00+00:00')  # v3.9 record: no destination, no range
    (state / 'cursors.json').write_text(json.dumps(dict(schema=harvest.CURSOR_SCHEMA, sessions={
        '7': dict(pending_request=legacy), '99': dict(pending_request=dict(legacy, request_id='orphan-00-request'))})))
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert any(s['title'] == 'CoreCodex' and 'legacy-0' in s['reason'] for s in plan['skipped'])
    assert any('orphan-0' in n and 'cannot be mapped' in n for n in plan['notes'])
    assert harvest.ingest(core_profile, 'legacy-0000-request', 'nothing new', now=NOW)['since_turn'] == 0


def test_expire_then_replan_without_new_turns_gets_a_distinct_id(core_profile):
    first = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, first['request_id'], now=NOW)
    second = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert second['request_id'] != first['request_id'] and second['through_turn'] == first['through_turn']
    replanned = harvest.plan(core_profile, now=NOW)  # an ordinary replan keeps the renewed ID
    assert any(s['title'] == 'CoreCodex' and second['request_id'][:8] in s['reason'] for s in replanned['skipped'])
    harvest.ingest(core_profile, second['request_id'], 'nothing new', now=NOW)
    harvest.ingest(core_profile, first['request_id'], 'nothing new', now=NOW)
    cursor = cursor_sessions(core_profile)['core:corecodex:100:2~1']
    assert 'pending_request' not in cursor and 'expired_requests' not in cursor and cursor['through_turn'] == 8


def test_late_answer_keeps_its_own_turn_range(core_profile, tmp_path):
    first = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, first['request_id'], now=NOW)
    add_codex_turn(tmp_path, 9, 1796396400000)
    second = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    newer = harvest.ingest(core_profile, second['request_id'], 'nothing new', now=NOW)
    late = harvest.ingest(core_profile, first['request_id'], 'nothing new', now=NOW)
    assert (newer['since_turn'], newer['through_turn']) == (0, 9)
    assert (late['since_turn'], late['through_turn']) == (first['since_turn'], 8) == (0, 8)
    cursor = cursor_sessions(core_profile)['core:corecodex:100:2~1']
    assert cursor['through_turn'] == 9 and 'expired_requests' not in cursor


def test_out_of_range_turn_time_is_a_per_entry_note(core_profile, tmp_path):
    add_codex_turn(tmp_path, 9, 1e250)
    plan = harvest.plan(core_profile, now=NOW)
    assert any(n.startswith('corecodex: unreadable') and 'out of range' in n for n in plan['notes'])
    assert 'CoreClaude' in asked_titles(plan) and 'CoreCodex' not in asked_titles(plan)
