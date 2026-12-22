"""Sleep-window session harvest: planning, idempotent deltas, ingestion and routing."""
import datetime as dt
import json
import re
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
    owner = attribution_files(tmp_path)
    runtime = write(tmp_path / 'runtime' / 'memoryctl.py', '# the bound runtime (never run by these tests)\n')
    return dict(
        schema=harvest.PROFILE_SCHEMA, being='fixture-being', mode='live',
        state_dir=str(tmp_path / 'harvest'),
        inventory=dict(kind='gateway-sqlite', owner='fixture-being', database=str(database),
                       exclude_titles=['SabioGPT'], sleep_topic='Sueño'),
        budget=dict(max_sessions_per_night=6, min_completed_turns=2),
        window=dict(hold_hours=6),
        routing=dict(
            dmk=dict(memoryctl=str(runtime), shelf='library', **owner),
            skills=dict(repo='AlterMundi/Skills', outbox=str(tmp_path / 'skills-outbox')),
            context=dict(outbox=str(tmp_path / 'context-outbox')),
            experiments=[dict(name='integradora-replicability', log=str(experiment_log))]))


FIXTURE_BEING = 'dm:being:v1:' + 'f' * 43
OTHER_BEING = 'dm:being:v1:' + 'o' * 43


def registry(beings, overrides=None):
    """An owner labels registry as daimon-matrix validates it (exactly these three keys)."""
    return json.dumps(dict(schema='dm.labels.registry/v1', beings=beings, overrides=overrides or {}))


def attribution_files(tmp_path, *, being_ref=FIXTURE_BEING, kind='codex', name='fixture', tag=''):
    """The owner's binding (pool and being) and labels registry, as the harvest reads them."""
    binding = tmp_path / f'binding{tag}.json'
    binding.write_text(json.dumps(dict(
        schema='hmk.deep-recall.binding/v1', being_ref=being_ref, body_ref=f'{kind}:host:fixture',
        pools=[dict(name='main', database=str(tmp_path / 'pool' / 'library.db'))])))
    binding.chmod(0o600)  # the reader's rule: owner-local, not writable by others
    labels = tmp_path / f'labels{tag}.json'
    labels.write_text(registry({being_ref: name}))
    return dict(binding=str(binding), labels=str(labels))


def test_plan_selects_owned_deltas_and_explains_every_skip(profile):
    plan = harvest._plan(profile, now=NOW)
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
    first = harvest._plan(profile, now=NOW)
    general = next(r for r in first['requests'] if r['title'] == 'Studio')
    again = harvest._plan(profile, now=NOW)
    assert 'Studio' not in {r['title'] for r in again['requests']}
    assert any(s['title'] == 'Studio' and 'already asked' in s['reason'] for s in again['skipped'])
    assert general['request_id'] == harvest.request_id('fixture-being', 1, 11)

    harvest.ingest(profile, general['request_id'], (FIXTURES / 'answer-general.md').read_text(), now=NOW)
    with sqlite3.connect(profile['inventory']['database']) as con:
        con.executemany('INSERT INTO turns VALUES (?,?,?,?,?)', [
            (13, 1, 'completed', None, '2026-12-05T05:00:00+00:00'),
            (14, 1, 'completed', None, '2026-12-05T06:00:00+00:00')])
    later = harvest._plan(profile, now=NOW + dt.timedelta(days=1))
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
    plan = harvest._plan(profile, now=NOW)
    assert 'Quiet' not in {r['title'] for r in plan['requests']}
    assert {r['title']: r['new_turns'] for r in plan['requests']}['Studio'] == 2


def test_dry_run_never_records_a_pending_request(profile):
    profile['mode'] = 'dry-run'
    plan = harvest._plan(profile, now=NOW)
    assert plan['requests']
    assert harvest.load_cursors(Path(profile['state_dir']) / 'cursors.json')['sessions'] == {}
    with pytest.raises(ValueError, match='unknown or already answered'):
        harvest.ingest(profile, plan['requests'][0]['request_id'], 'nothing new', now=NOW)
    assert 'nothing was sent' in (Path(profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()


def test_controller_calls_are_attributed_low_priority_and_never_steer_into_work(profile):
    plan = harvest._plan(profile, now=NOW)
    calls = harvest._controller_calls(profile, plan, parent_instruction='instr-1', now=NOW)
    assert {c['operation'] for c in calls} == {'session_request'}
    for call in calls:
        args = call['arguments']
        assert args['parent_instruction'] == 'instr-1' and args['report_to_topic'] is False
        assert args['hold']['start'] == {'all': [{'idle': 'target'}, {'capacity': 'target'}]}
        assert args['hold']['expires_at'] == '2026-12-05T13:00:00Z'
        assert 'low priority' in args['text'] and 'never needs to interrupt' in args['text']


def test_budget_and_quota_bound_the_night(profile, tmp_path):
    profile['budget']['max_sessions_per_night'] = 1
    plan = harvest._plan(profile, now=NOW)
    assert [r['title'] for r in plan['requests']] == ['Refactor']  # most new activity first
    assert any('per-night session budget' in s['reason'] for s in plan['skipped'])

    status = tmp_path / 'pool.json'
    status.write_text(json.dumps({'remaining_fraction': 0.1}))
    profile['quota'] = dict(status_file=str(status), min_remaining_fraction=0.25)
    profile['state_dir'] = str(tmp_path / 'other')
    blocked = harvest._plan(profile, now=NOW)
    assert blocked['quota']['state'] == 'insufficient'
    assert blocked['requests'] == [] and blocked['deferred_by_quota']


def test_inventory_must_be_the_owners_own_store(profile, tmp_path):
    profile['inventory']['owner'] = 'another-being'
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(profile))
    with pytest.raises(ValueError, match="owner's own Gateway store"):
        harvest.load_profile(path)


def test_answers_route_with_provenance_and_withhold_secrets(profile):
    plan = harvest._plan(profile, now=NOW)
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
    assert dmk['action'] == 'add-text'
    assert dmk['argv'][1:4] == ['-B', profile['routing']['dmk']['memoryctl'], 'add-text']  # the runtime, directly
    metadata = json.loads(dmk['argv'][dmk['argv'].index('--metadata-json') + 1])
    assert metadata['source_version'] == 'dmk-session-harvest/v1' and 'session:1' in metadata['evidence']
    assert metadata['source_event_id'] == f"{general['request_id']}#1" and metadata['mode'] == 'reported'
    assert '--create-only' in dmk['argv'] and general['request_id'] in dmk['title']
    import native_records
    assert native_records.metadata(metadata) == metadata  # DMK accepts its own harvest's provenance
    assert '--if-revision' not in dmk['argv']  # always a new record, never an overwrite
    assert effects[1]['action'] == 'skill-proposal' and effects[1]['skill'] == 'daimon-gateway'
    assert effects[2]['action'] == 'context-proposal' and 'Corrects:' in effects[2]['body']
    assert effects[3]['action'] == 'append-log'
    assert effects[4]['action'] == 'hold'
    assert not any(e.get('performed') for e in effects.values())  # consolidate is a dry run by default


def test_apply_performs_each_effect_once(profile):
    plan = harvest._plan(profile, now=NOW)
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
    plan = harvest._plan(profile, now=NOW)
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
    with closing(sqlite3.connect(profile['inventory']['database'])) as con:
        con.executescript((FIXTURES / 'receiver.sql').read_text())
    flags = flag_path(tmp_path)
    flags.parent.mkdir()
    make_flag_store(flags, [('100:1', 'new'), ('100:2', 'new'), ('100:3', 'new')])
    make_entry(states, 'coreclaude', 'core-claude.sql', ('100:1', 'CoreClaude'), 'claude', flag_store=flags)
    make_entry(states, 'corecodex', 'core-codex.sql', ('100:2', 'CoreCodex'), 'codex', flag_store=flags)
    agy_state = tmp_path / 'agy-state'
    make_entry(states, 'coreagy', 'core-agy.sql', ('100:3', 'CoreAgy'), 'antigravity',
               adapter_args=['--state-dir', str(agy_state), '--native', '/fixture/agy'], flag_store=flags)
    # The receiving Gateway: the core conversations' topics are configured targets.
    profile['destinations'] = dict(human=100, chat=100, general=8, targets=[
        dict(thread=1, name='CoreClaude'), dict(thread=2, name='CoreCodex'), dict(thread=3, name='CoreAgy')])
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
    plan = harvest._plan(core_profile, now=NOW)
    asked = {r['title']: r for r in plan['requests']}
    assert [r['title'] for r in plan['requests']] == ['Refactor', 'CoreCodex', 'Studio', 'CoreClaude']
    claude = asked['CoreClaude']
    # Refused, interrupted and running turns are not evidence; the continuation is.
    assert claude['session_id'] == 'core:coreclaude:100:1~2' and claude['new_turns'] == 2
    assert claude['through_turn'] == 12 and claude['through_at'] == '2026-12-04T13:00:00+00:00'
    assert claude['busy_now'] is True and claude['selector'] == 't1'  # a confirmed target, by thread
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
    calls = harvest._controller_calls(core_profile, plan, parent_instruction='instr-1', now=NOW)
    assert {c['arguments']['selector'] for c in calls} == {'t12', 't11', 't2', 't1'}


def test_core_session_cursor_advances_and_the_same_delta_is_asked_once(core_profile):
    first = harvest._plan(core_profile, now=NOW)
    codex = next(r for r in first['requests'] if r['title'] == 'CoreCodex')
    again = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in {r['title'] for r in again['requests']}
    record = harvest.ingest(core_profile, codex['request_id'], 'nothing new', now=NOW)
    assert record['session_id'] == 'core:corecodex:100:2~1' and record['through_turn'] == 8
    cursors = harvest.load_cursors(Path(core_profile['state_dir']) / 'cursors.json')['sessions']
    assert cursors['core:corecodex:100:2~1']['through_turn'] == 8
    later = harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in {r['title'] for r in later['requests'] + later['skipped']}


def test_core_exclusions_and_foreign_or_unreadable_entries_are_skipped_with_notes(core_profile, tmp_path):
    core = core_profile['inventory'][1]
    core['exclude_titles'].append('CoreCodex')
    foreign = make_entry(tmp_path / 'state', 'foreign', 'core-codex.sql', ('200:1', 'Foreign'), 'codex',
                         being='another-being')
    broken = tmp_path / 'state' / 'daimon-broken'
    write(broken / 'entry.json', '{"dir": ')
    core['entries'] += [dict(entry=str(foreign)), dict(entry=str(broken))]
    plan = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in {r['title'] for r in plan['requests']}
    assert any(s['title'] == 'CoreCodex' and 'excluded' in s['reason'] for s in plan['skipped'])
    assert 'Foreign' not in {r['title'] for r in plan['requests'] + plan['skipped']}
    assert any(n.startswith('foreign: entry belongs to another-being') for n in plan['notes'])
    assert any(n.startswith('broken: unreadable') for n in plan['notes'])
    assert 'CoreClaude' in {r['title'] for r in plan['requests']}  # the rest of the night goes on


def test_missing_native_transcript_is_noted_but_does_not_block(core_profile):
    core_profile['inventory'][1]['transcript_roots']['claude'] = ['/nonexistent/projects']
    plan = harvest._plan(core_profile, now=NOW)
    claude = next(r for r in plan['requests'] if r['title'] == 'CoreClaude')
    assert 'transcript' not in claude
    assert any('native transcript of 100:1~2' in n and CLAUDE_NATIVE in n for n in plan['notes'])


def test_core_store_is_read_without_writing_beside_it(core_profile, tmp_path):
    database = tmp_path / 'state' / 'daimon-coreclaude' / 'core' / 'core.sqlite'
    with closing(sqlite3.connect(database)) as con:
        con.execute('PRAGMA journal_mode=WAL')
    before = sorted(p.name for p in database.parent.iterdir()), database.read_bytes()
    harvest._plan(core_profile, now=NOW)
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
        plan = harvest._plan(core_profile, now=NOW)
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

def flag_path(tmp_path):
    return tmp_path / 'flags' / 'flag.sqlite'


def add_gateway_alias(profile, *, title='CoreCodex', chat=100, thread=2):
    """The Gateway topic that the new-core conversation 100:2 replaced, with recent turns of its own."""
    database = gateway_db(profile)
    with closing(sqlite3.connect(database)) as con:
        con.execute('INSERT INTO sessions(id, session_title, busy, chat_id, thread_id, codex_thread_id) '
                    'VALUES (7, ?, 0, ?, ?, ?)', (title, chat, thread, 'native-7'))
        con.executemany('INSERT INTO turns VALUES (?,?,?,?,?)', [
            (70, 7, 'completed', None, '2026-12-04T08:00:00+00:00'),
            (71, 7, 'completed', None, '2026-12-04T08:30:00+00:00')])
        con.commit()


def gateway_db(profile):
    inventory = profile['inventory']
    return (inventory[0] if isinstance(inventory, list) else inventory)['database']


def make_flag_store(path, owners):
    with closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE owners(conversation TEXT PRIMARY KEY, engine TEXT NOT NULL, revision INTEGER NOT NULL,'
                    ' position INTEGER NOT NULL, changed_at INTEGER NOT NULL)')
        con.executemany('INSERT INTO owners VALUES (?,?,0,0,0)', owners)
        con.commit()
    return path


def asked_titles(plan):
    return [r['title'] for r in plan['requests']]


def test_gateway_topic_and_core_conversation_are_one_destination(core_profile, tmp_path):
    add_gateway_alias(core_profile)
    flag_path(tmp_path).unlink()  # ownership unavailable
    plan = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)  # never two requests to one conversation
    deferred = [s for s in plan['skipped'] if s['title'] == 'CoreCodex']
    assert {s['source'] for s in deferred} == {'gateway', 'corecodex'}
    assert all(s['reason'].startswith('deferred') for s in deferred)  # owner unknown: neither is asked


def test_engine_flag_decides_the_active_destination(core_profile, tmp_path):
    add_gateway_alias(core_profile)  # the fixture's flag gives 100:2 to the new core
    plan = harvest._plan(core_profile, now=NOW)
    codex = [r for r in plan['requests'] if r['title'] == 'CoreCodex']
    assert [r['session_id'] for r in codex] == ['core:corecodex:100:2~1']
    assert any(s['session_id'] == 7 and 'served by the new core' in s['reason'] for s in plan['skipped'])


def test_exclusions_apply_across_sources_and_aliases(core_profile):
    add_gateway_alias(core_profile)
    core_profile['inventory'][1]['exclude_titles'].append('CoreCodex')  # excluded on the core source only
    plan = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert any(s['session_id'] == 7 and 'excluded' in s['reason'] for s in plan['skipped'])


def test_selector_override_cannot_reach_the_sleep_conversation(core_profile):
    core_profile['inventory'][1]['entries'][1]['selector'] = 'sueño '
    plan = harvest._plan(core_profile, now=NOW)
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
    plan = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)  # the archived session is never asked again
    assert any(n.startswith('corecodex: unreadable') and 'incomplete WAL sidecar pair' in n for n in plan['notes'])
    assert not copy.joinpath('core.sqlite-shm').exists()


def test_entry_of_the_wrong_json_shape_is_a_note(core_profile, tmp_path):
    for name, text in (('array', '[]'), ('dirless', '{"being": "fixture-being", "dir": 7}')):
        write(tmp_path / 'state' / f'daimon-{name}' / 'entry.json', text)
        core_profile['inventory'][1]['entries'].append(dict(entry=str(tmp_path / 'state' / f'daimon-{name}')))
    plan = harvest._plan(core_profile, now=NOW)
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
    first = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    add_codex_turn(tmp_path, 9, 1796396400000)
    add_codex_turn(tmp_path, 10, 1796397000000)
    again = harvest._plan(core_profile, now=NOW + dt.timedelta(hours=1))
    assert 'CoreCodex' not in asked_titles(again)
    assert any(s['title'] == 'CoreCodex' and 'asked through turn 8' in s['reason'] for s in again['skipped'])
    record = harvest.ingest(core_profile, first['request_id'], 'nothing new', now=NOW)  # the original answer counts
    assert record['through_turn'] == 8
    follow_up = next(r for r in harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))['requests']
                     if r['title'] == 'CoreCodex')
    assert (follow_up['since_turn'], follow_up['through_turn']) == (8, 10)


def test_explicit_expiry_allows_a_new_request_and_keeps_the_late_answer(core_profile, tmp_path):
    first = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    add_codex_turn(tmp_path, 9, 1796396400000)
    harvest.expire(core_profile, first['request_id'], now=NOW)
    second = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert second['through_turn'] == 9 and second['request_id'] != first['request_id']
    late = harvest.ingest(core_profile, first['request_id'], 'nothing new', now=NOW)
    assert late['through_turn'] == 8
    assert harvest.ingest(core_profile, second['request_id'], 'nothing new', now=NOW)['through_turn'] == 9
    cursor = harvest.load_cursors(Path(core_profile['state_dir']) / 'cursors.json')['sessions']['core:corecodex:100:2~1']
    assert cursor['through_turn'] == 9 and 'pending_request' not in cursor and 'expired_requests' not in cursor
    with pytest.raises(ValueError, match='no pending'):
        harvest.expire(core_profile, first['request_id'], now=NOW)


def test_rollback_to_gateway_only_withholds_saved_core_calls(core_profile):
    planned = harvest._plan(core_profile, now=NOW)
    codex = next(r for r in planned['requests'] if r['title'] == 'CoreCodex')
    core_profile['inventory'] = core_profile['inventory'][0]  # the original single-store profile
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW)
    assert {c['arguments']['selector'] for c in calls} == {'t12', 't11'}
    withheld = []
    harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert {w['title'] for w in withheld} == {'CoreCodex', 'CoreClaude'}
    assert harvest.ingest(core_profile, codex['request_id'], 'nothing new', now=NOW)['through_turn'] == 8


def test_emission_revalidates_exclusions_and_pending_requests(core_profile):
    planned = harvest._plan(core_profile, now=NOW)
    core_profile['inventory'][1]['exclude_titles'].append('CoreClaude')
    general = next(r for r in planned['requests'] if r['title'] == 'Studio')
    harvest.expire(core_profile, general['request_id'], now=NOW)
    withheld = []
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert {c['arguments']['selector'] for c in calls} == {'t12', 't2'}
    reasons = {w['title']: w['reason'] for w in withheld}
    assert 'excluded' in reasons['CoreClaude'] and 'pending request' in reasons['Studio']


# Review round 2 on #137 (SabioAstra, sabioastra-dmk-137-r2.md): each test reproduces one case.

def set_owner(path, key, engine):
    with closing(sqlite3.connect(path)) as con:
        if engine is None:
            con.execute('DELETE FROM owners WHERE conversation=?', (key,))
        else:
            con.execute('INSERT OR REPLACE INTO owners VALUES (?,?,0,0,0)', (key, engine))
        con.commit()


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
    planned = harvest._plan(core_profile, now=NOW)
    core_profile['inventory'][1]['entries'][1]['selector'] = selector
    withheld = []
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert all(c['arguments']['selector'] != selector for c in calls)
    assert any(w['title'] == 'CoreCodex' for w in withheld)
    fresh = harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in asked_titles(fresh)
    assert any(s['title'] == 'CoreCodex' and 'excluded' in s['reason'] for s in fresh['skipped'])


def test_thread_selector_reaching_an_excluded_target_is_excluded(core_profile):
    core_profile['inventory'][1]['entries'][1]['selector'] = 'T14'  # SabioGPT's topic (session 4, thread 14)
    plan = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert any(s['title'] == 'CoreCodex' and 'excluded' in s['reason'] for s in plan['skipped'])


def test_two_gateway_sessions_with_one_title_are_ambiguous(profile):
    with closing(sqlite3.connect(profile['inventory']['database'])) as con:
        con.execute("INSERT INTO sessions VALUES (8, 'Refactor', 0)")
        con.executemany('INSERT INTO turns VALUES (?,?,?,?,?)', [
            (80, 8, 'completed', None, '2026-12-04T15:00:00+00:00'),
            (81, 8, 'completed', None, '2026-12-04T16:00:00+00:00')])
        con.commit()
    plan = harvest._plan(profile, now=NOW)
    assert 'Refactor' not in asked_titles(plan)
    assert sum('ambiguous' in s['reason'] for s in plan['skipped'] if s['title'] == 'Refactor') == 2
    assert asked_titles(plan) == ['Studio']


def test_general_alias_and_configured_names_resolve_before_titles(core_profile):
    core_profile['destinations']['general'] = 1  # CoreClaude's topic is the general conversation
    plan = harvest._plan(core_profile, now=NOW)
    asked = {r['title']: r for r in plan['requests']}
    assert asked['CoreClaude'].get('destination') == '100:1' and asked['CoreClaude']['selector'] == 'general'
    # A configured target name comes before whole titles: 'CoreClaude' now names thread 2.
    core_profile['destinations']['general'] = 8
    core_profile['destinations']['targets'][0]['name'] = 'ClaudeTopic'
    core_profile['destinations']['targets'][1]['name'] = 'CoreClaude'
    core_profile['inventory'][1]['entries'][0]['selector'] = 'CoreClaude'
    core_profile['state_dir'] += '-2'
    again = harvest._plan(core_profile, now=NOW)
    reasons = {s['title']: s['reason'] for s in again['skipped']}
    assert 'CoreClaude' not in asked_titles(again) and 'reaches 100:2' in reasons['CoreClaude']


def test_owner_change_from_old_to_new_does_not_ask_the_conversation_twice(core_profile, tmp_path):
    add_gateway_alias(core_profile)
    flags = flag_path(tmp_path)
    set_owner(flags, '100:2', 'old')
    first = harvest._plan(core_profile, now=NOW)
    assert [r['session_id'] for r in first['requests'] if r['title'] == 'CoreCodex'] == [7]
    set_owner(flags, '100:2', 'new')
    second = harvest._plan(core_profile, now=NOW + dt.timedelta(hours=1))
    assert 'CoreCodex' not in asked_titles(second)
    assert any(s['session_id'] == 'core:corecodex:100:2~1' and 'still pending for this conversation' in s['reason']
               for s in second['skipped'])
    pending = [k for k, v in cursor_sessions(core_profile).items() if v.get('pending_request')
               and v['pending_request']['destination'] == '100:2']
    assert pending == ['7']


def test_fresh_plan_after_rollback_respects_the_pending_core_request(core_profile, tmp_path):
    add_gateway_alias(core_profile)
    flags = flag_path(tmp_path)
    planned = harvest._plan(core_profile, now=NOW)
    assert [r['session_id'] for r in planned['requests'] if r['title'] == 'CoreCodex'] == ['core:corecodex:100:2~1']
    core_profile['inventory'] = core_profile['inventory'][0]  # rollback: Gateway store alone
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW)
    assert 'CoreCodex' not in {c['arguments']['selector'] for c in calls}
    fresh = harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in asked_titles(fresh)
    gateway_alias = next(s for s in fresh['skipped'] if s['session_id'] == 7)
    assert 'pending' in gateway_alias['reason'] or 'engine flag' in gateway_alias['reason']


def test_contrary_owner_blocks_a_single_core_candidate(core_profile, tmp_path):
    flags = flag_path(tmp_path)
    planned = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' in asked_titles(planned)
    set_owner(flags, '100:2', 'old')
    withheld = []
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert 'CoreCodex' not in {c['arguments']['selector'] for c in calls}
    assert any(w['title'] == 'CoreCodex' and 'old engine' in w['reason'] for w in withheld)
    core_profile['mode'] = 'dry-run'
    fresh = harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))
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
    first = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(first)
    break_sidecars(tmp_path)
    if not with_flag:
        flag_path(tmp_path).unlink()
    second = harvest._plan(core_profile, now=NOW + dt.timedelta(hours=1))
    assert any(n.startswith('corecodex: unreadable') for n in second['notes'])
    assert 'CoreCodex' not in asked_titles(second)  # not through Gateway session 7 either
    assert any(s['session_id'] == 7 for s in second['skipped'])


def test_legacy_pending_record_is_reconciled_across_sources(core_profile, tmp_path):
    add_gateway_alias(core_profile)
    state = Path(core_profile['state_dir'])
    state.mkdir(parents=True)
    legacy = dict(request_id='legacy-0000-request', through_turn=71, through_at='2026-12-04T08:30:00+00:00',
                  planned_at='2026-12-04T09:00:00+00:00')  # v3.9 record: no destination, no range
    (state / 'cursors.json').write_text(json.dumps(dict(schema=harvest.CURSOR_SCHEMA, sessions={
        '7': dict(pending_request=legacy), '99': dict(pending_request=dict(legacy, request_id='orphan-00-request'))})))
    plan = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert any(s['title'] == 'CoreCodex' and 'legacy-0' in s['reason'] for s in plan['skipped'])
    assert any('orphan-0' in n and 'cannot be mapped' in n for n in plan['notes'])
    legacy_answer = harvest.ingest(core_profile, 'legacy-0000-request', 'nothing new', now=NOW)
    assert legacy_answer['since_turn'] is None and 'unavailable' in legacy_answer['provenance']  # never a cursor guess


def test_expire_then_replan_without_new_turns_gets_a_distinct_id(core_profile):
    first = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, first['request_id'], now=NOW)
    second = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert second['request_id'] != first['request_id'] and second['through_turn'] == first['through_turn']
    replanned = harvest._plan(core_profile, now=NOW)  # an ordinary replan keeps the renewed ID
    assert any(s['title'] == 'CoreCodex' and second['request_id'][:8] in s['reason'] for s in replanned['skipped'])
    harvest.ingest(core_profile, second['request_id'], 'nothing new', now=NOW)
    harvest.ingest(core_profile, first['request_id'], 'nothing new', now=NOW)
    cursor = cursor_sessions(core_profile)['core:corecodex:100:2~1']
    assert 'pending_request' not in cursor and 'expired_requests' not in cursor and cursor['through_turn'] == 8


def test_late_answer_keeps_its_own_turn_range(core_profile, tmp_path):
    first = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, first['request_id'], now=NOW)
    add_codex_turn(tmp_path, 9, 1796396400000)
    second = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    newer = harvest.ingest(core_profile, second['request_id'], 'nothing new', now=NOW)
    late = harvest.ingest(core_profile, first['request_id'], 'nothing new', now=NOW)
    assert (newer['since_turn'], newer['through_turn']) == (0, 9)
    assert (late['since_turn'], late['through_turn']) == (first['since_turn'], 8) == (0, 8)
    cursor = cursor_sessions(core_profile)['core:corecodex:100:2~1']
    assert cursor['through_turn'] == 9 and 'expired_requests' not in cursor


def test_out_of_range_turn_time_is_a_per_entry_note(core_profile, tmp_path):
    add_codex_turn(tmp_path, 9, 1e250)
    plan = harvest._plan(core_profile, now=NOW)
    assert any(n.startswith('corecodex: unreadable') and 'out of range' in n for n in plan['notes'])
    assert 'CoreClaude' in asked_titles(plan) and 'CoreCodex' not in asked_titles(plan)


# Review round 3 on #137 (SabioAstra, sabioastra-dmk-137-r3.md): each test reproduces one probe.

def enroll(profile, topic, name, *, creation='creation-1'):
    """An enrollment as the Gateway records it: a creation, its target topic's session and the name."""
    with closing(sqlite3.connect(gateway_db(profile))) as con:
        con.execute('INSERT OR IGNORE INTO interaction_creations VALUES (?, ?)', (creation, '{}'))
        session = con.execute('SELECT id FROM sessions WHERE chat_id=100 AND thread_id=?', (topic,)).fetchone()[0]
        con.execute('INSERT INTO interaction_enrollments VALUES (?,?,?,?,?,?,?)',
                    (creation, session, 100, 100, 8, topic, name))
        con.commit()


def codex_alias_profile(core_profile):
    core_profile['destinations']['targets'][1]['name'] = 'CodexAlias'
    return core_profile


def test_enrolled_name_cannot_redirect_a_saved_or_fresh_plan(core_profile):
    codex_alias_profile(core_profile)
    planned = harvest._plan(core_profile, now=NOW)
    codex = next(r for r in planned['requests'] if r['title'] == 'CoreCodex')
    assert codex['selector'] == 't2'  # a confirmed target is addressed by thread, never by a name
    enroll(core_profile, 14, 'CoreCodex')  # the receiver now resolves the name CoreCodex to excluded 100:14
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW)
    assert {c['arguments']['selector'] for c in calls if c['arguments']['request_id'] == codex['request_id']} == {'t2'}
    core_profile['mode'] = 'dry-run'
    fresh = harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert all(r['selector'] != 'CoreCodex' for r in fresh['requests'])


def test_configured_name_redirected_by_an_enrollment_is_held(core_profile):
    core_profile['inventory'][1]['entries'][1]['selector'] = 'CoreCodex'
    planned = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' in asked_titles(planned)
    enroll(core_profile, 14, 'CoreCodex')
    withheld = []
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert 'CoreCodex' not in {c['arguments']['selector'] for c in calls}
    assert any(w['title'] == 'CoreCodex' for w in withheld)
    core_profile['mode'] = 'dry-run'
    fresh = harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in asked_titles(fresh)


def test_targets_come_from_the_receiver_not_the_harvested_sessions(core_profile):
    core_profile['destinations']['targets'] = core_profile['destinations']['targets'][:1]  # only CoreClaude configured
    plan = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert any(s['title'] == 'CoreCodex' and 'not a confirmed target' in s['reason'] for s in plan['skipped'])
    with closing(sqlite3.connect(gateway_db(core_profile))) as con:  # the Gateway owns topic 2 (new-topic harness)
        con.execute("INSERT INTO sessions(id, session_title, busy, chat_id, thread_id) VALUES (30, 'CoreCodex', 0, 100, 2)")
        con.execute("INSERT INTO new_topic_harness VALUES (30, 'claude', 'x')")
        con.commit()
    core_profile['state_dir'] += '-2'
    again = harvest._plan(core_profile, now=NOW)
    assert next(r for r in again['requests'] if r['title'] == 'CoreCodex')['selector'] == 't2'


def test_missing_owner_row_means_the_old_engine(core_profile, tmp_path):
    planned = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' in asked_titles(planned)
    set_owner(flag_path(tmp_path), '100:2', None)  # Owner::DEFAULT is Old
    withheld = []
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert 't2' not in {c['arguments']['selector'] for c in calls}
    assert any(w['title'] == 'CoreCodex' and 'old engine' in w['reason'] for w in withheld)


def test_missing_flag_store_generates_nothing(core_profile, tmp_path):
    planned = harvest._plan(core_profile, now=NOW)
    flag_path(tmp_path).unlink()
    withheld = []
    assert harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld) == []
    assert all('engine flag unavailable' in w['reason'] for w in withheld)
    core_profile['mode'] = 'dry-run'
    assert harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))['requests'] == []


def test_core_question_without_flag_integration_is_held(core_profile, tmp_path):
    for name in ('coreclaude', 'corecodex', 'coreagy'):
        entry_path = tmp_path / 'state' / f'daimon-{name}' / 'entry.json'
        entry = json.loads(entry_path.read_text())
        entry.pop('flag_store')
        entry_path.write_text(json.dumps(entry))
    plan = harvest._plan(core_profile, now=NOW)
    assert asked_titles(plan) == ['Refactor', 'Studio']  # Gateway topics keep the old behaviour
    assert any(s['title'] == 'CoreCodex' and 'no engine flag configured' in s['reason'] for s in plan['skipped'])


@pytest.mark.parametrize('damage', ['remove-store', 'empty-store'])
def test_owned_entry_without_a_readable_session_keeps_its_key_and_flag(core_profile, tmp_path, damage):
    add_gateway_alias(core_profile)  # Gateway session 7 is the old topic of 100:2
    for name in ('coreclaude', 'coreagy'):  # only the CoreCodex entry names the flag store
        entry_path = tmp_path / 'state' / f'daimon-{name}' / 'entry.json'
        entry = json.loads(entry_path.read_text())
        entry.pop('flag_store')
        entry_path.write_text(json.dumps(entry))
    database = tmp_path / 'state' / 'daimon-corecodex' / 'core' / 'core.sqlite'
    if damage == 'remove-store':
        database.unlink()
    else:
        with closing(sqlite3.connect(database)) as con:
            con.execute("DELETE FROM docs WHERE kind IN ('session', 'turn')")
            con.commit()
    plan = harvest._plan(core_profile, now=NOW)  # first inventory: no earlier plan to remember
    assert 'CoreCodex' not in asked_titles(plan)
    assert any(s['session_id'] == 7 and 'served by the new core' in s['reason'] for s in plan['skipped'])


def legacy_cursor(state, sessions):
    state.mkdir(parents=True, exist_ok=True)
    (state / 'cursors.json').write_text(json.dumps(dict(schema=harvest.CURSOR_SCHEMA, sessions=sessions)))


def test_legacy_pending_mapping_survives_removing_its_source(core_profile):
    add_gateway_alias(core_profile)
    legacy = dict(request_id='legacy-0000-request', through_turn=71, through_at='2026-12-04T08:30:00+00:00',
                  planned_at='2026-12-04T09:00:00+00:00')
    legacy_cursor(Path(core_profile['state_dir']), {'7': dict(pending_request=legacy)})
    first = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(first)
    core_profile['inventory'] = core_profile['inventory'][1:]  # the Gateway source is removed
    second = harvest._plan(core_profile, now=NOW + dt.timedelta(hours=1))
    assert 'CoreCodex' not in asked_titles(second)
    assert any(s['title'] == 'CoreCodex' and 'legacy-0' in s['reason'] for s in second['skipped'])
    assert not second['unmapped_pending']


def test_unmapped_pending_records_stay_visible(core_profile):
    legacy_cursor(Path(core_profile['state_dir']), {'99': dict(pending_request=dict(
        request_id='orphan-00-request', through_turn=5, through_at='2026-12-04T08:30:00+00:00'))})
    plan = harvest._plan(core_profile, now=NOW)
    assert plan['unmapped_pending'] == [dict(session_id='99', request_id='orphan-00-request')]
    report = (Path(core_profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()
    assert 'orphan-0' in report


def test_base_format_request_keeps_its_range_through_expiry(profile):
    """A pending request written by the released v3.9 harvest (954c652): no range, no destination."""
    state = Path(profile['state_dir'])
    old_id = harvest.request_id('fixture-being', 1, 11)
    night = state / 'nights' / '2026-12-05'
    night.mkdir(parents=True)
    (night / 'plan.json').write_text(json.dumps(dict(schema=harvest.PLAN_SCHEMA, requests=[dict(
        session_id=1, request_id=old_id, since_turn=0, since='2026-11-28T07:00:00+00:00', through_turn=11)])))
    legacy_cursor(state, {'1': dict(pending_request=dict(
        request_id=old_id, through_turn=11, through_at='2026-12-04T11:02:00+00:00', planned_at=NOW.isoformat()))})
    harvest.expire(profile, old_id, now=NOW)
    with closing(sqlite3.connect(profile['inventory']['database'])) as con:
        con.execute("INSERT INTO turns VALUES (13, 1, 'completed', NULL, '2026-12-05T05:00:00+00:00')")
        con.commit()
    newer = next(r for r in harvest._plan(profile, now=NOW + dt.timedelta(hours=1))['requests'] if r['title'] == 'Studio')
    first = harvest.ingest(profile, newer['request_id'], 'nothing new', now=NOW)
    late = harvest.ingest(profile, old_id, 'nothing new', now=NOW)
    assert (first['since_turn'], first['through_turn']) == (0, 13)
    assert (late['since_turn'], late['through_turn']) == (0, 11)
    assert harvest.load_cursors(state / 'cursors.json')['sessions']['1']['through_turn'] == 13


def test_unrecoverable_range_is_marked_not_inferred(profile):
    state = Path(profile['state_dir'])
    old_id = harvest.request_id('fixture-being', 1, 11)
    legacy_cursor(state, {'1': dict(through_turn=10, pending_request=dict(
        request_id=old_id, through_turn=11, through_at='2026-12-04T11:02:00+00:00'))})
    harvest.expire(profile, old_id, now=NOW)
    late = harvest.ingest(profile, old_id, 'nothing new', now=NOW)
    assert late['since_turn'] is None and 'unavailable' in late['provenance']


def test_expired_request_without_renewal_counter_is_never_reused(core_profile):
    """A state written by ba987d0: an expired request and no renewals counter."""
    old_id = harvest.request_id('fixture-being', 'core:corecodex:100:2~1', 8)
    legacy_cursor(Path(core_profile['state_dir']), {'core:corecodex:100:2~1': dict(expired_requests=[dict(
        request_id=old_id, through_turn=8, through_at='2026-12-04T14:00:00+00:00', expired_at=NOW.isoformat())])})
    codex = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert codex['request_id'] != old_id
    harvest.ingest(core_profile, codex['request_id'], 'nothing new', now=NOW)
    harvest.ingest(core_profile, old_id, 'nothing new', now=NOW)  # both answers are recorded


# Review round 4 on #137 (SabioAstra, sabioastra-dmk-137-r4.md) and the adversarial pass that followed.

@pytest.mark.parametrize('spelling, thread', [
    ('t2', 2), ('T2', 2), ('t+2', 2), ('t002', 2), ('t-0', 0), ('t9223372036854775807', 2 ** 63 - 1),
    ('t٢', None), ('t２', None), ('t 2', None), ('t2 ', None), ('t1_0', None), ('t', None), ('t+', None),
    ('t9223372036854775808', None), ('2', None), ('general', None),
    # Review round 5: leading zeroes past Python's int() digit limit are still topic 2.
    ('t' + '0' * 4500 + '2', 2), ('t-' + '0' * 4500 + '9223372036854775808', -2 ** 63),
    ('t' + '1' * 4500, None)])
def test_thread_selectors_parse_with_the_receivers_ascii_i64_grammar(spelling, thread):
    assert harvest.thread_selector(spelling) == thread


@pytest.mark.parametrize('title, selectable', [
    ('Wiggle Stash', True), ('é' * 64, True), ('é' * 65, False),  # Rust str::len counts UTF-8 bytes
    ('bad\x7fname', False), ('bad\x85name', False),  # DEL and C1 controls are char::is_control
    ('t٢', True), ('t9223372036854775808', True), ('t2', False), ('GENERAL', False), ('ǴENERAL', True)])
def test_whole_title_rule_matches_the_receiver(title, selectable):
    assert harvest.selectable_whole_title(title) is selectable


def display_title(profile, topic, title):
    with closing(sqlite3.connect(gateway_db(profile))) as con:
        con.execute('INSERT INTO sessions(id, session_title, busy, chat_id, thread_id) VALUES (?, ?, 0, 100, ?)',
                    (40 + topic, title, topic))
        con.commit()


def test_override_is_a_constraint_and_only_the_canonical_selector_goes_on_the_wire(core_profile):
    """Her probe: 100:2 configured as CodexAlias, displayed as CoreCodex, overridden as CoreCodex."""
    core_profile['destinations']['targets'][1]['name'] = 'CodexAlias'
    display_title(core_profile, 2, 'CoreCodex')
    core_profile['inventory'][1]['entries'][1]['selector'] = 'CoreCodex'
    planned = harvest._plan(core_profile, now=NOW)
    codex = next(r for r in planned['requests'] if r['title'] == 'CoreCodex')
    assert codex['selector'] == 't2'
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW)
    assert 'CoreCodex' not in {c['arguments']['selector'] for c in calls}
    enroll(core_profile, 14, 'CoreCodex')  # the name now reaches excluded 100:14
    withheld = []
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert codex['request_id'] not in {c['arguments']['request_id'] for c in calls}  # stale constraint refused
    assert any(w['title'] == 'CoreCodex' for w in withheld)


@pytest.mark.parametrize('override', ['T2', 't+2', 't002', '#t2', '/self#T02'])
def test_equivalent_thread_spellings_emit_the_canonical_selector(core_profile, override):
    core_profile['inventory'][1]['entries'][1]['selector'] = override
    codex = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert codex['selector'] == 't2'


def test_unicode_digit_override_is_a_name_at_the_receiver(core_profile):
    """Her probe: `t٢` names enrolled, excluded 100:14 at the Gateway, not thread 2."""
    enroll(core_profile, 14, 't٢')
    core_profile['inventory'][1]['entries'][1]['selector'] = 't٢'
    planned = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(planned)
    assert any(s['title'] == 'CoreCodex' and 'excluded' in s['reason'] for s in planned['skipped'])
    assert all(c['arguments']['selector'] != 't٢' for c in
               harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW))


def test_unicode_digit_exclusion_excludes_what_the_receiver_names(core_profile):
    enroll(core_profile, 12, 't٢')  # Refactor's topic is enrolled under the name `t٢`
    core_profile['inventory'][0]['exclude_titles'].append('t٢')
    plan = harvest._plan(core_profile, now=NOW)
    assert 'Refactor' not in asked_titles(plan) and 'CoreCodex' in asked_titles(plan)


def test_saved_plan_with_a_name_selector_requires_a_new_plan(core_profile):
    """A plan saved by an earlier version carries the name it would have sent."""
    core_profile['inventory'][1]['entries'][1]['selector'] = 'CoreCodex'
    planned = harvest._plan(core_profile, now=NOW)
    for item in planned['requests']:
        if item['title'] == 'CoreCodex':
            item['selector'] = 'CoreCodex'
    withheld = []
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert 'CoreCodex' not in {c['arguments']['selector'] for c in calls}
    assert any(w['title'] == 'CoreCodex' and 'new plan is required' in w['reason'] for w in withheld)


def test_mapping_learned_while_revalidating_survives_removing_its_source(core_profile):
    """Her probe: the first operation after an upgrade is `requests` for a plan the old version saved."""
    add_gateway_alias(core_profile)
    old_id = harvest.request_id('fixture-being', 7, 71)
    state = Path(core_profile['state_dir'])
    night = state / 'nights' / '2026-12-05'
    night.mkdir(parents=True)
    (night / 'plan.json').write_text(json.dumps(dict(schema=harvest.PLAN_SCHEMA, requests=[dict(
        session_id=7, title='CoreCodex', request_id=old_id, since_turn=0, through_turn=71, text='q')])))
    legacy_cursor(state, {'7': dict(pending_request=dict(
        request_id=old_id, through_turn=71, through_at='2026-12-04T08:30:00+00:00', planned_at=NOW.isoformat()))})
    withheld = []
    harvest._controller_calls(core_profile, json.loads((night / 'plan.json').read_text()),
                             parent_instruction='i', now=NOW, withheld=withheld)
    assert withheld and withheld[0]['session_id'] == 7  # New-owned: correctly withheld
    core_profile['inventory'] = core_profile['inventory'][1:]  # the Gateway source is removed
    later = harvest._plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in asked_titles(later)
    assert not later['unmapped_pending']
    cursor = harvest.load_cursors(state / 'cursors.json')['sessions']['7']['pending_request']
    assert cursor['request_id'] == old_id and 'since_turn' not in cursor  # the original record is untouched


def test_flag_disagreement_holds_only_that_conversation(core_profile, tmp_path):
    other = make_flag_store(tmp_path / 'flags' / 'other.sqlite', [('100:1', 'new'), ('100:2', 'old'), ('100:3', 'new')])
    entry_path = tmp_path / 'state' / 'daimon-coreagy' / 'entry.json'
    entry_path.write_text(json.dumps(dict(json.loads(entry_path.read_text()), flag_store=str(other))))
    plan = harvest._plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan) and {'CoreClaude', 'Refactor', 'Studio'} <= set(asked_titles(plan))
    assert any(s['title'] == 'CoreCodex' and 'disagree' in s['reason'] for s in plan['skipped'])


# Adversarial matrix (round 5): paths that already held, kept as guards.

def owner_title(profile, topic, title):
    with closing(sqlite3.connect(gateway_db(profile))) as con:
        con.execute('INSERT OR REPLACE INTO bot_state VALUES (?, ?)', (f'session_title_owner:100:{topic}', title))
        con.commit()


def test_owner_rename_after_planning_keeps_the_canonical_target(core_profile):
    planned = harvest._plan(core_profile, now=NOW)
    owner_title(core_profile, 2, 'Renamed')
    calls = harvest._controller_calls(core_profile, planned, parent_instruction='i', now=NOW)
    assert 't2' in {c['arguments']['selector'] for c in calls}


def test_legacy_title_rename_after_planning_withholds_the_saved_call(profile):
    planned = harvest._plan(profile, now=NOW)
    with closing(sqlite3.connect(profile['inventory']['database'])) as con:
        con.execute("UPDATE sessions SET session_title='Refactoring' WHERE id=2")
        con.commit()
    withheld = []
    calls = harvest._controller_calls(profile, planned, parent_instruction='i', now=NOW, withheld=withheld)
    assert 'Refactor' not in {c['arguments']['selector'] for c in calls}
    assert any(w['title'] == 'Refactor' for w in withheld)


@pytest.mark.parametrize('spelling', ['/self#refactor', '#REFACTOR', ' Refactor ', 't12', 't012', 'T+12'])
def test_exclusion_spellings_reach_the_same_conversation(core_profile, spelling):
    core_profile['inventory'][1]['exclude_titles'].append(spelling)
    assert 'Refactor' not in asked_titles(harvest._plan(core_profile, now=NOW))


def test_expired_request_is_never_sent_from_the_saved_plan(core_profile):
    planned = harvest._plan(core_profile, now=NOW)
    codex = next(r for r in planned['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, codex['request_id'], now=NOW)
    renewed = harvest._plan(core_profile, now=NOW + dt.timedelta(hours=1))
    for saved in (planned, renewed):
        calls = harvest._controller_calls(core_profile, saved, parent_instruction='i', now=NOW)
        ids = [c['arguments']['request_id'] for c in calls]
        assert codex['request_id'] not in ids
    assert [c['arguments']['selector'] for c in harvest._controller_calls(
        core_profile, renewed, parent_instruction='i', now=NOW)].count('t2') == 1


def test_lowercase_name_override_resolves_and_emits_the_target(core_profile):
    core_profile['inventory'][1]['entries'][1]['selector'] = 'corecodex'
    codex = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert codex['selector'] == 't2'


def test_whitespace_padded_override_does_not_resolve(core_profile):
    core_profile['inventory'][1]['entries'][1]['selector'] = ' t2'
    plan = harvest._plan(core_profile, now=NOW)
    assert any(s['title'] == 'CoreCodex' and 'does not resolve' in s['reason'] for s in plan['skipped'])


def real_pool(tmp_path):
    """A fresh native pool and a runner that uses the real memoryctl against it."""
    import subprocess, sys
    db = tmp_path / 'pool' / 'library.db'
    db.parent.mkdir()
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path), 'HMK_DB_PATH': str(db),
           'HMK_AGENT_MEMORY_BASE': str(db.parent), 'HMK_WORKSPACE_ROOT': str(tmp_path)}
    memoryctl = str(Path(__file__).resolve().parents[1] / 'scripts' / 'memoryctl.py')
    subprocess.run([sys.executable, '-B', memoryctl, 'init'], env=env, check=True, capture_output=True)
    def run(argv, **kw):
        # The harvest points the writer at the binding's pool; it must be this pool.
        assert kw.get('env', {}).get('HMK_DB_PATH', str(db)) == str(db)
        return subprocess.run(argv, env=env, check=True, capture_output=True, text=True)
    return db, memoryctl, run


def harvest_rows(db):
    with closing(sqlite3.connect(db)) as con:
        return con.execute("SELECT title, revision, record_uid, raw, source_metadata_json FROM chapters "
                           "WHERE tags_json LIKE '%session-harvest%' ORDER BY id").fetchall()


ONE_PRACTICE = '<harvest>{{"items":[{{"kind":"practice","text":"{}","destination":"dmk"}}]}}</harvest>'


def test_harvested_records_are_written_by_the_real_memoryctl(profile, tmp_path):
    """DMK refused the harvest's earlier provenance keys (unsupported native source metadata)."""
    db, memoryctl, run = real_pool(tmp_path)
    profile['routing']['dmk'].update(memoryctl=memoryctl)
    general = next(r for r in harvest._plan(profile, now=NOW)['requests'] if r['title'] == 'Studio')
    harvest.ingest(profile, general['request_id'], (FIXTURES / 'answer-general.md').read_text(), now=NOW)
    effects = harvest.consolidate(profile, apply=True, runner=run)
    assert any(e.get('performed') and e['action'] == 'add-text' for e in effects)
    [(title, revision, _, _, meta)] = harvest_rows(db)
    meta = json.loads(meta)
    assert general['request_id'] in title and revision == 1
    assert meta['source_event_id'] == f"{general['request_id']}#1"
    # The fixture Gateway records no harness for its turns: no body is claimed.
    assert 'source_instance' not in meta and 'body:unknown' in meta['evidence']


def test_a_late_answer_and_a_current_answer_stay_two_records(core_profile, tmp_path):
    """SabioAstra on #138: plan A, expire A, plan B next day, late answer to A and answer to B."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    first = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, first['request_id'], now=NOW)
    later = NOW + dt.timedelta(days=1)
    second = next(r for r in harvest._plan(core_profile, now=later)['requests'] if r['title'] == 'CoreCodex')
    assert second['request_id'] != first['request_id']
    answer_in_core(core_profile, first['request_id'], ONE_PRACTICE.format('late A'), 'codex', now=later)
    harvest.consolidate(core_profile, apply=True, runner=run)
    answer_in_core(core_profile, second['request_id'], ONE_PRACTICE.format('current B'), 'codex', now=later)
    harvest.consolidate(core_profile, apply=True, runner=run)
    rows = harvest_rows(db)
    assert sorted(r[3] for r in rows) == ['current B', 'late A']
    assert [r[1] for r in rows] == [1, 1] and len({r[2] for r in rows}) == 2
    assert {json.loads(r[4])['source_instance'] for r in rows} == {'fixture.codex@host'}


def test_a_retry_after_a_lost_checkpoint_acknowledges_only_the_exact_write(core_profile, tmp_path):
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.ingest(core_profile, asked['request_id'], ONE_PRACTICE.format('once'), now=NOW)
    harvest.consolidate(core_profile, apply=True, runner=run)
    answer_file = Path(core_profile['state_dir']) / 'answers' / f"{asked['request_id']}.json"
    answer = json.loads(answer_file.read_text())
    answer['consolidated'] = []  # the write committed, its checkpoint did not
    answer_file.write_text(json.dumps(answer))
    again = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e.get('performed') for e in again if e['action'] == 'add-text'] == [True]
    assert len(harvest_rows(db)) == 1 and harvest_rows(db)[0][1] == 1
    # A different record under the item's title is held, never overwritten or acknowledged.
    title = harvest_rows(db)[0][0]
    with closing(sqlite3.connect(db)) as con:
        con.execute("UPDATE chapters SET raw='someone else' WHERE title=?", (title,))
        con.commit()
    answer['consolidated'] = []
    answer_file.write_text(json.dumps(answer))
    held = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e['action'] for e in held] == ['hold'] and 'different record' in held[0]['reason']
    assert json.loads(answer_file.read_text())['consolidated'] == []
    assert harvest_rows(db)[0][3] == 'someone else'


def core_store(profile, entry='corecodex'):
    return Path(profile['state_dir']).parent / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite'


def put_docs(store, *docs):
    with closing(sqlite3.connect(store)) as con:
        con.executemany('INSERT OR REPLACE INTO docs VALUES (?, ?, ?)',
                        [(kind, doc['id'], json.dumps(doc)) for kind, doc in docs])
        con.commit()


def harvest_original(request, *, conversation='100:2', author=None, oid=None, wake='routine', surface='internal'):
    """The original the core ingress writes for a harvest question (DaimonApp #1878)."""
    return 'original', dict(id=oid or f'o-{request[:12]}', conversation=conversation,
                            author=author or dict(kind='module', name='harvest'), surface='internal',
                            text='question', return_address=dict(surface=surface, conversation=conversation,
                                                                 message=None),
                            dedup=harvest.harvest_dedup(request), **({'wake': wake} if wake else {}))


TURNS = iter(range(900, 10 ** 6))


def answering_turn(oid, text, *, session='100:2~1', conversation='100:2', originals=None, state='finished',
                   result='completed', surface='internal', covers=None, extra=()):
    """A turn of the conversation that carried the question, and its delivery."""
    tid = f't-e{next(TURNS):010d}'
    turn = dict(id=tid, session=session, conversation=conversation, kind=dict(kind='originals'),
                originals=originals if originals is not None else [oid],
                state=dict(state=state, **({'result': dict(result=result, parts=[]), 'at': 1796500000000}
                                           if state == 'finished' else {})))
    delivery = core_delivery(tid, text, covers=covers if covers is not None else [oid], surface=surface,
                             conversation=conversation)
    return [('turn', turn), ('delivery', delivery)] + [('delivery', dict(d, turn=tid)) for d in extra]


DELIVERIES = iter(range(1, 10 ** 6))


def core_delivery(tid, text, *, covers, kind='answer', part=0, parts=1, surface='internal', conversation='100:2',
                  state=None, **more):
    """A delivery as daimon-core writes it (model.rs Delivery): an internal one is published at once."""
    return dict(id=f'd-e{next(DELIVERIES):010d}', turn=tid, covers=covers, part=part, parts=parts, kind=kind,
                text=text, destination=dict(surface=surface, conversation=conversation, message=None),
                audience=dict(kind='participants'), created_at=1796500000000,
                state=state or dict(state='published', message=None, at=1796500000000), **more)


def answer_in_core(profile, request, text, harness, *, now=NOW, entry='corecodex', conversation='100:2'):
    """The answering conversation answers on `harness`; the harvest reads it from the core record."""
    session = f'{conversation}~{harness}'
    oid = f'o-{request[:12]}'
    put_docs(core_store(profile, entry), harvest_original(request, conversation=conversation),
             ('session', dict(id=session, conversation=conversation, harness=harness, revision=1,
                              state=dict(state='archived'))),
             *answering_turn(oid, text, session=session, conversation=conversation))
    found = harvest.collect_answer(profile, request, now=now)
    assert found['state'] == 'answered', found
    return found['record']


def lose_checkpoint(answer_file):
    answer = json.loads(answer_file.read_text())
    answer['consolidated'] = []  # the write committed, its checkpoint did not
    answer_file.write_text(json.dumps(answer))


def test_a_retry_never_acknowledges_a_record_with_another_body(core_profile, tmp_path):
    """SabioAstra #138 r2 (1): same title, text and event ID, but another body, or a later
    metadata-only correction: held, never acknowledged, never overwritten."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('line one\\r\\nline two'), 'codex', now=NOW)
    harvest.consolidate(core_profile, apply=True, runner=run)
    answer_file = Path(core_profile['state_dir']) / 'answers' / f"{asked['request_id']}.json"
    # The writer stored the internal CRLF as LF: the exact retry is still acknowledged.
    lose_checkpoint(answer_file)
    again = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e.get('performed') for e in again if e['action'] == 'add-text'] == [True]
    title, _, uid, raw, meta = harvest_rows(db)[0]
    assert raw == 'line one\nline two'
    for change in (dict(source_instance='fixture.claude@host'), dict(source_instance=None),
                   dict(evidence=['body:claude'])):
        stored = dict(json.loads(meta), **change)
        stored = {k: v for k, v in stored.items() if v is not None}
        with closing(sqlite3.connect(db)) as con:
            con.execute("UPDATE chapters SET source_metadata_json=?, revision=2 WHERE record_uid=?",
                        (json.dumps(stored), uid))
            con.commit()
        lose_checkpoint(answer_file)
        held = harvest.consolidate(core_profile, apply=True, runner=run)
        assert [e['action'] for e in held] == ['hold'] and 'different record' in held[0]['reason'], change
        assert json.loads(answer_file.read_text())['consolidated'] == []
        assert len(harvest_rows(db)) == 1 and json.loads(harvest_rows(db)[0][4]) == stored


def test_the_label_is_fixed_when_the_answer_is_accepted(core_profile, tmp_path):
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    record = answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('kept'), 'codex', now=NOW)
    assert record['source_instance'] == 'fixture.codex@host'
    # A later registry or binding change never relabels an accepted answer.
    core_profile['routing']['dmk'].update(attribution_files(tmp_path, name='renamed', tag='-later'))
    harvest.consolidate(core_profile, apply=True, runner=run)
    assert json.loads(harvest_rows(db)[0][4])['source_instance'] == 'fixture.codex@host'


def test_a_harness_switch_mid_request_names_the_body_that_answered(core_profile, tmp_path):
    """SabioAstra #138 r2 (2): asked on Codex, the conversation moved to Claude before answering."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert asked['harness'] == 'codex'  # the asked range ran on Codex
    on_b = answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('answered on B'), 'claude', now=NOW)
    assert on_b['source_instance'] == 'fixture.claude@host' and on_b['range_harness'] == 'codex'
    harvest.consolidate(core_profile, apply=True, runner=run)
    meta = json.loads(harvest_rows(db)[0][4])
    assert meta['source_instance'] == 'fixture.claude@host'
    assert 'body:claude' in meta['evidence'] and 'range-body:codex' in meta['evidence']


def test_a_late_reply_from_the_old_body_and_an_unlinked_answer(core_profile, tmp_path):
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    first = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, first['request_id'], now=NOW)
    later = NOW + dt.timedelta(days=1)
    second = next(r for r in harvest._plan(core_profile, now=later)['requests'] if r['title'] == 'CoreCodex')
    # A late reply produced on A (Codex) keeps A; an answer the collector cannot link keeps no body,
    # even though the profile and the asked range both say Codex.
    late = answer_in_core(core_profile, first['request_id'], ONE_PRACTICE.format('late from A'), 'codex', now=later)
    unlinked = harvest.ingest(core_profile, second['request_id'], ONE_PRACTICE.format('unlinked'), now=later)
    assert late['source_instance'] == 'fixture.codex@host'
    assert unlinked['source_instance'] is None and unlinked['harness'] is None
    harvest.consolidate(core_profile, apply=True, runner=run)
    metas = {r[3]: json.loads(r[4]) for r in harvest_rows(db)}
    assert metas['late from A']['source_instance'] == 'fixture.codex@host'
    assert 'source_instance' not in metas['unlinked'] and 'body:unknown' in metas['unlinked']['evidence']


def test_a_pool_whose_being_has_no_registry_name_is_held(core_profile, tmp_path):
    core_profile['routing']['dmk'].update(attribution_files(tmp_path, being_ref=OTHER_BEING, tag='-x'))
    labels = Path(core_profile['routing']['dmk']['labels'])
    labels.write_text(registry({FIXTURE_BEING: 'fixture'}))
    asked = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    record = answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('whose?'), 'codex', now=NOW)
    assert record['source_instance'] is None and 'labels_being_name_missing' in record['attribution_hold']
    calls = []
    effects = harvest.consolidate(core_profile, apply=True, runner=lambda argv, **kw: calls.append(argv))
    assert [e['action'] for e in effects] == ['hold'] and calls == []


def test_a_legacy_pending_request_gets_no_body_from_the_current_profile(core_profile):
    asked = next(r for r in harvest._plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    cursor_file = Path(core_profile['state_dir']) / 'cursors.json'
    state = json.loads(cursor_file.read_text())
    state['sessions'][asked['session_id']]['pending_request'].pop('harness')  # planned by an older reader
    cursor_file.write_text(json.dumps(state))
    record = harvest.ingest(core_profile, asked['request_id'], ONE_PRACTICE.format('old'), now=NOW)
    assert record['source_instance'] is None and record['harness'] is None and record['range_harness'] is None


def test_a_gateway_delta_names_its_harness_only_when_every_turn_records_the_same(profile):
    session = dict(source='gateway', turn_harness={1: 'claude', 2: 'claude', 3: 'codex'})
    assert harvest.recorded_harness(session, [(1, 't'), (2, 't')]) == 'claude'
    assert harvest.recorded_harness(session, [(2, 't'), (3, 't')]) is None
    assert harvest.recorded_harness(session, [(4, 't')]) is None
    assert harvest.recorded_harness(dict(source='core', harness='Bad Name'), [(1, 't')]) is None


# --- Harvest ingest on the core ingress `harvest` path (arbiter conditions on the split of #138) ---

def codex_request(core_profile, now=NOW):
    return next(r for r in harvest.plan(core_profile, now=now)['requests'] if r['title'] == 'CoreCodex')


def test_the_ingress_item_is_the_harvest_routine_for_the_requests_conversation(core_profile):
    asked = codex_request(core_profile)
    item = harvest.ingress_item(core_profile, asked['request_id'])
    assert item['conversation'] == '100:2' and item['entry'] == 'corecodex'
    assert item['dedup'] == item['payload']['dedup'] == f"harvest:{asked['request_id']}"
    assert item['payload']['module'] == 'harvest' and 'harvest' in item['payload']['text']
    with pytest.raises(ValueError):
        harvest.ingress_item(core_profile, 'no-such-request')


def test_a_live_plan_asks_no_gateway_topic(core_profile):
    """Decided 2026-12-22: old-engine topics are asked once they move to the new core."""
    planned = harvest.plan(core_profile, now=NOW)
    assert {r['source'] for r in planned['requests']} == {'corecodex', 'coreclaude'}
    waits = {s['title'] for s in planned['skipped'] if s['reason'] == harvest.GATEWAY_WAITS}
    assert waits == {'Studio', 'Refactor'}
    cursors = json.loads((Path(core_profile['state_dir']) / 'cursors.json').read_text())['sessions']
    assert all(key.startswith('core:') for key, v in cursors.items() if v.get('pending_request'))
    with pytest.raises(harvest.HarvestDisabled):
        harvest.controller_calls(core_profile, planned, parent_instruction='i')


def test_requests_and_the_answering_harness_option_are_refused_by_the_cli(core_profile, tmp_path, capsys):
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(core_profile))
    assert harvest.main(['requests', '--profile', str(path), '--parent-instruction', 'i']) == 3
    asked = codex_request(core_profile)
    answer = write(tmp_path / 'answer.md', ONE_PRACTICE.format('x'))
    with pytest.raises(SystemExit) as refused:
        harvest.main(['ingest', '--profile', str(path), '--request-id', asked['request_id'],
                      '--answer-file', str(answer), '--answering-harness', 'codex'])
    assert refused.value.code == 2
    with pytest.raises(TypeError):
        harvest.ingest(core_profile, asked['request_id'], ONE_PRACTICE.format('x'), answering_harness='codex')


def test_collect_names_the_body_only_from_the_core_record(core_profile, tmp_path, capsys):
    asked = codex_request(core_profile)
    rid = asked['request_id']
    store = core_store(core_profile)
    assert harvest.collect_answer(core_profile, rid)['state'] == 'pending'  # not admitted yet
    put_docs(store, harvest_original(rid))
    found = harvest.collect_answer(core_profile, rid)
    assert (found['state'], found['linked_turns']) == ('pending', 0)
    oid = f'o-{rid[:12]}'
    put_docs(store, *answering_turn(oid, '', state='running'))
    assert harvest.collect_answer(core_profile, rid)['state'] == 'pending'  # a linked turn is unfinished
    put_docs(store, ('session', dict(id='100:2~claude', conversation='100:2', harness='claude',
                                     state=dict(state='open'))))
    with closing(sqlite3.connect(store)) as con:
        con.execute("DELETE FROM docs WHERE kind IN ('turn', 'delivery') AND body LIKE ?", (f'%{oid}%',))
        con.commit()
    put_docs(store, *answering_turn(oid, ONE_PRACTICE.format('from the record'), session='100:2~claude'))
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(core_profile))
    assert harvest.main(['collect', '--profile', str(path), '--request-id', rid]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['state'] == 'answered' and out['harness'] == 'claude' and out['linked_turns'] == 1
    assert out['source_instance'] == 'fixture.claude@host'  # the record's harness, not the asked range's codex
    answer = json.loads((Path(core_profile['state_dir']) / 'answers' / f'{rid}.json').read_text())
    assert answer['answered_by']['original'] == oid and answer['range_harness'] == 'codex'
    [effect] = [e for e in harvest.consolidate(core_profile) if e['action'] == 'add-text']
    assert f"turn:{answer['answered_by']['turn']}" in effect['metadata']['evidence']
    with pytest.raises(ValueError):
        harvest.collect_answer(core_profile, rid)  # answered once


@pytest.mark.parametrize('case', ['two-completed', 'refused', 'mixed-alert', 'covers-another', 'telegram',
                                  'wrong-author', 'not-routine', 'other-conversation', 'two-originals',
                                  'no-harness', 'no-text'])
def test_collect_holds_anything_but_one_exclusive_completed_internal_answer(core_profile, case):
    asked = codex_request(core_profile)
    rid = asked['request_id']
    oid = f'o-{rid[:12]}'
    store = core_store(core_profile)
    original = harvest_original(rid, author=dict(kind='human', id='100') if case == 'wrong-author' else None,
                                wake=None if case == 'not-routine' else 'routine')
    docs = [original]
    alert = ('original', dict(id='o-alert', conversation='100:2', author=dict(kind='module', name='alerts'),
                              dedup='alert:1', wake='routine'))
    answer = ONE_PRACTICE.format('x')
    if case == 'two-completed':
        docs += answering_turn(oid, answer) + answering_turn(oid, answer)
    elif case == 'refused':
        docs += answering_turn(oid, answer, result='refused')
    elif case == 'mixed-alert':  # SabioAstra r4: one turn answering the harvest and an alert together
        docs += [alert] + answering_turn(oid, answer, originals=[oid, 'o-alert'], covers=[oid, 'o-alert'])
    elif case == 'covers-another':
        docs += [alert] + answering_turn(oid, answer, covers=[oid, 'o-alert'])
    elif case == 'telegram':
        docs += answering_turn(oid, answer, surface='telegram')
    elif case == 'other-conversation':
        docs += [('session', dict(id='100:1~x', conversation='100:1', harness='claude'))]
        docs += answering_turn(oid, answer, session='100:1~x', conversation='100:1')
    elif case == 'two-originals':
        docs += [harvest_original(rid, oid='o-twin')] + answering_turn(oid, answer)
    elif case == 'no-harness':
        docs += [('session', dict(id='100:2~n', conversation='100:2'))] + answering_turn(oid, answer, session='100:2~n')
    elif case == 'no-text':
        docs += answering_turn(oid, '  ')
    else:
        docs += answering_turn(oid, answer)
    put_docs(store, *docs)
    found = harvest.collect_answer(core_profile, rid)
    assert found['state'] == 'held', found
    assert 'record' not in found and not (Path(core_profile['state_dir']) / 'answers' / f'{rid}.json').exists()
    cursors = json.loads((Path(core_profile['state_dir']) / 'cursors.json').read_text())['sessions']
    assert cursors[asked['session_id']]['pending_request']['request_id'] == rid  # still asked, nothing moved


def test_a_turn_that_only_answered_the_harvest_is_not_new_work(core_profile):
    asked = codex_request(core_profile)
    answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('learned'), 'codex')
    replanned = harvest.plan(core_profile, now=NOW + dt.timedelta(days=1))
    assert 'CoreCodex' not in {r['title'] for r in replanned['requests']}


def test_a_retry_compares_every_supplied_field_reported_at_included(core_profile, tmp_path):
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = codex_request(core_profile)
    answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('timed'), 'codex')
    harvest.consolidate(core_profile, apply=True, runner=run)
    answer_file = Path(core_profile['state_dir']) / 'answers' / f"{asked['request_id']}.json"
    _, _, uid, _, meta = harvest_rows(db)[0]
    lose_checkpoint(answer_file)
    assert [e.get('performed') for e in harvest.consolidate(core_profile, apply=True, runner=run)
            if e['action'] == 'add-text'] == [True]  # the exact write is acknowledged
    for change in (dict(reported_at=json.loads(meta)['reported_at'] + 60), dict(reported_at=None),
                   dict(subject='project')):
        stored = {k: v for k, v in dict(json.loads(meta), **change).items() if v is not None}
        with closing(sqlite3.connect(db)) as con:
            con.execute("UPDATE chapters SET source_metadata_json=? WHERE record_uid=?", (json.dumps(stored), uid))
            con.commit()
        lose_checkpoint(answer_file)
        held = harvest.consolidate(core_profile, apply=True, runner=run)
        assert [e['action'] for e in held] == ['hold'] and 'different record' in held[0]['reason'], change


def test_the_writer_is_the_bound_runtime_called_directly_whatever_the_environment(core_profile, tmp_path,
                                                                                    monkeypatch):
    """SabioAstra #138 r3 finding 1: scripts/dmk sources its workspace .env after receiving its
    environment. Two real pools: the binding names A; the inherited environment, HMK_ENV_FILE and the
    runtime workspace's .env all name B. The harvest writes A only. A fixed historical control (the
    pre-#142 wrapper order: environment received, then the workspace .env sourced) given A writes B."""
    import shutil, subprocess, sys
    pools = {}
    for name in 'AB':
        db = tmp_path / name / 'library.db'
        db.parent.mkdir()
        subprocess.run([sys.executable, '-B', str(Path(__file__).resolve().parents[1] / 'scripts' / 'memoryctl.py'),
                        'init'], env={'PATH': '/usr/bin:/bin', 'HMK_DB_PATH': str(db),
                                      'HMK_AGENT_MEMORY_BASE': str(db.parent)}, check=True, capture_output=True)
        pools[name] = db
    workspace = tmp_path / 'runtime-workspace'
    shutil.copytree(Path(__file__).resolve().parents[1] / 'scripts', workspace / 'scripts',
                    ignore=shutil.ignore_patterns('__pycache__'))
    env_b = f"HMK_DB_PATH={pools['B']}\nHMK_AGENT_MEMORY_BASE={pools['B'].parent}\n"
    write(workspace / '.env', env_b)
    write(tmp_path / 'b.env', env_b)
    binding = Path(core_profile['routing']['dmk']['binding'])
    value = json.loads(binding.read_text())
    value['pools'] = [dict(name='main', database=str(pools['A']))]
    binding.write_text(json.dumps(value))
    for key, val in dict(HMK_DB_PATH=str(pools['B']), HMK_AGENT_MEMORY_BASE=str(pools['B'].parent),
                         HMK_ENV_FILE=str(tmp_path / 'b.env'), HMK_WORKSPACE_ROOT=str(workspace)).items():
        monkeypatch.setenv(key, val)
    monkeypatch.chdir(workspace)
    core_profile['routing']['dmk'].update(memoryctl=str(workspace / 'scripts' / 'memoryctl.py'))
    asked = codex_request(core_profile)
    answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('only in A'), 'codex')
    effects = harvest.consolidate(core_profile, apply=True, runner=subprocess.run)
    assert [e.get('performed') for e in effects if e['action'] == 'add-text'] == [True]
    assert [r[3] for r in harvest_rows(pools['A'])] == ['only in A'] and harvest_rows(pools['B']) == []
    # Fixed historical control, independent of today's scripts/dmk (#142 keeps the caller's pool):
    # a wrapper that sources the workspace .env after receiving its environment redirects the write.
    historical = write(tmp_path / 'historical-dmk', '#!/bin/bash\nset -e\nset -a\n. "$HMK_WORKSPACE_ROOT/.env"\n'
                       'set +a\nexec "$PYTHON" -B "$HMK_WORKSPACE_ROOT/scripts/$1" "${@:2}"\n')
    historical.chmod(0o700)
    subprocess.run([str(historical), 'memoryctl.py', 'add-text', '--create-only', '--shelf', 'library', '--title',
                    'Historical wrapper', '--raw', 'via a pre-#142 wrapper', '--tags', 'session-harvest'],
                   env=dict(os.environ, PYTHON=sys.executable, HMK_DB_PATH=str(pools['A']),
                            HMK_AGENT_MEMORY_BASE=str(pools['A'].parent)), check=True, capture_output=True)
    assert [r[3] for r in harvest_rows(pools['B'])] == ['via a pre-#142 wrapper']
    assert [r[3] for r in harvest_rows(pools['A'])] == ['only in A']


def test_a_command_or_a_relative_runtime_is_held_not_run(core_profile):
    asked = codex_request(core_profile)
    answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('x'), 'codex')
    dmk = core_profile['routing']['dmk']
    for change in (dict(command=['dmk', 'memoryctl.py']), dict(command=['dmk', 'memoryctl.py'], memoryctl=__file__),
                   dict(memoryctl='scripts/memoryctl.py'),
                   dict(memoryctl='/nowhere/memoryctl.py'), dict(memoryctl=__file__)):
        routing = dict(dmk, **change)
        if change.get('memoryctl') == __file__ and 'command' in change:
            routing['memoryctl'] = dmk['memoryctl']  # a valid runtime beside a command: still refused
        core_profile['routing']['dmk'] = routing
        calls = []
        effects = harvest.consolidate(core_profile, apply=True, runner=lambda argv, **kw: calls.append(argv))
        assert [e['action'] for e in effects] == ['hold'] and calls == [], change
    core_profile['routing']['dmk'] = dmk


LIVE_SHAPE = '{"schema": "dm.labels.registry/v1", "beings": {"%s": "fixture"}, "overrides": {}}'


@pytest.mark.parametrize('content, hold', [
    (LIVE_SHAPE % FIXTURE_BEING, None),  # the owner's live registry, byte for byte but the ref
    (json.dumps(dict(schema='dm.labels.registry/v1', beings={FIXTURE_BEING: 'fixture'})), 'labels_registry_invalid'),
    (json.dumps(dict(schema='dm.labels.registry/v1', beings={FIXTURE_BEING: 'fixture'}, overrides={}, x=1)),
     'labels_registry_invalid'),
    (registry({'dm:being:v1:short': 'fixture'}), 'labels_registry_invalid'),
    (registry({FIXTURE_BEING: 'Fixture'}), 'labels_registry_invalid'),
    (registry({FIXTURE_BEING: 'fixture', OTHER_BEING: 'fixture'}), 'labels_being_name_duplicated'),
    (registry({FIXTURE_BEING: 'fixture'}, {'embodiment:x': {'model': 'y'}}), 'labels_registry_invalid'),
    (registry({FIXTURE_BEING: 'fixture'}, {'embodiment:x': {'host': 'elsewhere'}}), 'labels_override_unresolved'),
])
def test_the_registry_is_validated_as_daimon_matrix_validates_it(core_profile, content, hold):
    Path(core_profile['routing']['dmk']['labels']).write_text(content)
    asked = codex_request(core_profile)
    record = answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('x'), 'codex')
    if hold is None:
        assert record['source_instance'] == 'fixture.codex@host' and 'attribution_hold' not in record
    else:
        assert record['source_instance'] is None and hold in record['attribution_hold']


@pytest.mark.skipif(not os.environ.get('DM_LABELS_REGISTRY'), reason='DM_LABELS_REGISTRY names no live registry')
def test_the_live_registry_validates():
    harvest.validate_registry(json.loads(Path(os.environ['DM_LABELS_REGISTRY']).read_text()))


# --- SabioAstra #140 review: the pool resolved once; only the final answer's own reply ---

def relative_binding(core_profile, tmp_path, database='pool/library.db', mode=0o600):
    path = tmp_path / 'relative-binding.json'
    path.write_text(json.dumps(dict(schema='hmk.deep-recall.binding/v1', being_ref=FIXTURE_BEING,
                                    body_ref='codex:host:fixture', pools=[dict(name='main', database=database)])))
    path.chmod(mode)
    core_profile['routing']['dmk']['binding'] = str(path)


def two_cwd_pools(tmp_path):
    import subprocess, sys
    memoryctl = str(Path(__file__).resolve().parents[1] / 'scripts' / 'memoryctl.py')
    roots = {}
    for name in 'AB':
        root = tmp_path / f'cwd-{name}'
        db = root / 'pool' / 'library.db'
        db.parent.mkdir(parents=True)
        subprocess.run([sys.executable, '-B', memoryctl, 'init'], env={'PATH': '/usr/bin:/bin', 'HMK_DB_PATH': str(db),
                       'HMK_AGENT_MEMORY_BASE': str(db.parent)}, check=True, capture_output=True)
        roots[name] = root
    return roots, memoryctl


def test_a_relative_binding_is_held_at_acceptance_and_writes_nowhere(core_profile, tmp_path, monkeypatch):
    """Blocker 1: accepted in A with `pool/library.db`, consolidated from B, it was written to B."""
    import subprocess
    roots, memoryctl = two_cwd_pools(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = memoryctl
    relative_binding(core_profile, tmp_path)
    asked = codex_request(core_profile)
    monkeypatch.chdir(roots['A'])
    with pytest.raises(harvest.PathRejected, match='binding pools'):
        answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('whose pool?'), 'codex')
    cursors = json.loads((Path(core_profile['state_dir']) / 'cursors.json').read_text())['sessions']
    assert cursors[asked['session_id']]['pending_request']['request_id'] == asked['request_id']  # not consumed
    monkeypatch.chdir(roots['B'])
    assert harvest.consolidate(core_profile, apply=True, runner=subprocess.run) == []
    assert harvest_rows(roots['A'] / 'pool' / 'library.db') == harvest_rows(roots['B'] / 'pool' / 'library.db') == []


@pytest.mark.parametrize('flaw', ['group-writable', 'duplicate-database', 'no-schema', 'tilde'])
def test_a_binding_the_reader_refuses_writes_and_acknowledges_nothing(core_profile, tmp_path, flaw):
    db = str(tmp_path / 'pool' / 'library.db')
    pools = [dict(name='main', database=db)] + ([dict(name='other', database=db)] if flaw == 'duplicate-database' else [])
    path = tmp_path / 'flawed-binding.json'
    path.write_text(json.dumps(dict(schema=None if flaw == 'no-schema' else 'hmk.deep-recall.binding/v1',
                                    being_ref=FIXTURE_BEING, body_ref='codex:host:fixture',
                                    pools=[dict(name='main', database='~/pool/library.db')] if flaw == 'tilde'
                                    else pools)))
    path.chmod(0o620 if flaw == 'group-writable' else 0o600)
    core_profile['routing']['dmk']['binding'] = str(path)
    asked = codex_request(core_profile)
    if flaw == 'tilde':
        with pytest.raises(harvest.PathRejected):
            answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('x'), 'codex')
        return
    record = answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('x'), 'codex')
    assert record['pool'] is None and record['attribution_hold']
    calls = []
    effects = harvest.consolidate(core_profile, apply=True, runner=lambda argv, **kw: calls.append(argv))
    assert [e['action'] for e in effects] == ['hold'] and calls == []


def test_a_retained_relative_pool_is_never_resolved_for_a_write_or_a_retry(core_profile, tmp_path, monkeypatch):
    """An answer an earlier reader accepted with a relative database, after a lost checkpoint, from
    another working directory: held before the write and before the retry lookup."""
    roots, memoryctl = two_cwd_pools(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = memoryctl
    asked = codex_request(core_profile)
    answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('retained'), 'codex')
    answer_file = Path(core_profile['state_dir']) / 'answers' / f"{asked['request_id']}.json"
    answer = json.loads(answer_file.read_text())
    answer['pool']['database'] = 'pool/library.db'
    answer_file.write_text(json.dumps(answer))
    monkeypatch.chdir(roots['B'])
    for _ in range(2):
        calls = []
        with pytest.raises(harvest.PathRejected, match='state answer pool.database'):
            harvest.consolidate(core_profile, apply=True, runner=lambda argv, **kw: calls.append((argv, kw)))
        assert calls == []
        lose_checkpoint(answer_file)
    assert harvest_rows(roots['B'] / 'pool' / 'library.db') == []


def deliveries_case(rid, case):
    """Production-shaped deliveries of one completed harvest-only turn (daimon-core model.rs)."""
    oid = f'o-{rid[:12]}'
    final = ONE_PRACTICE.format('final answer')
    draft = ONE_PRACTICE.format('draft')
    covered = dict(covers=[oid])
    if case == 'uncovered-draft-first':  # SabioAstra: a progress text with empty coverage, then the answer
        return draft, [core_delivery(None, draft, covers=[], kind='progress'),
                       core_delivery(None, final, **covered)]
    if case == 'empty-coverage':
        return final, [core_delivery(None, final, covers=[])]
    if case == 'duplicate-part':
        return final, [core_delivery(None, draft, **covered), core_delivery(None, final, **covered)]
    if case == 'other-internal-conversation':
        return final, [core_delivery(None, final, conversation='100:9', **covered)]
    if case == 'incomplete':
        return final, [core_delivery(None, final, parts=2, **covered)]
    if case == 'covered-progress':
        return final, [core_delivery(None, draft, kind='progress', **covered), core_delivery(None, final, **covered)]
    if case == 'not-published':
        return final, [core_delivery(None, final, state=dict(state='pending'), **covered)]
    if case == 'late':
        return final, [core_delivery(None, final, late='late-1', **covered)]
    if case == 'file':
        return final, [core_delivery(None, final, **covered), core_delivery(None, 'a.png', kind='file', **covered)]
    raise AssertionError(case)


@pytest.mark.parametrize('case', ['uncovered-draft-first', 'empty-coverage', 'duplicate-part',
                                  'other-internal-conversation', 'incomplete', 'covered-progress',
                                  'not-published', 'late', 'file'])
def test_only_the_final_answer_s_own_complete_reply_is_recorded(core_profile, tmp_path, case):
    """Blocker 2: an uncovered internal draft was stored in place of the final answer."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = memoryctl
    asked = codex_request(core_profile)
    rid = asked['request_id']
    oid = f'o-{rid[:12]}'
    _, deliveries = deliveries_case(rid, case)
    turn_docs = answering_turn(oid, 'unused')[:1]
    tid = turn_docs[0][1]['id']
    put_docs(core_store(core_profile), harvest_original(rid), *turn_docs,
             *[('delivery', dict(d, turn=tid)) for d in deliveries])
    found = harvest.collect_answer(core_profile, rid)
    assert found['state'] == 'held', found
    harvest.consolidate(core_profile, apply=True, runner=run)
    assert harvest_rows(db) == []
    cursors = json.loads((Path(core_profile['state_dir']) / 'cursors.json').read_text())['sessions']
    assert cursors[asked['session_id']]['pending_request']['request_id'] == rid


def test_a_notice_sharing_the_part_index_is_not_answer_text_and_parts_join_in_order(core_profile, tmp_path):
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = memoryctl
    asked = codex_request(core_profile)
    rid = asked['request_id']
    oid = f'o-{rid[:12]}'
    turn_docs = answering_turn(oid, 'unused')[:1]
    tid = turn_docs[0][1]['id']
    head = 'Here is what I learned.'
    block = ONE_PRACTICE.format('in part two')
    put_docs(core_store(core_profile), harvest_original(rid), *turn_docs,
             ('delivery', core_delivery(tid, block, covers=[oid], part=1, parts=2)),
             ('delivery', core_delivery(tid, head, covers=[oid], part=0, parts=2)),
             ('delivery', core_delivery(tid, 'The harness stopped early.', covers=[oid], kind='notice')))
    found = harvest.collect_answer(core_profile, rid)
    assert found['state'] == 'answered', found
    assert found['text'] == f'{head}\n\n{block}' and 'stopped early' not in found['text']
    harvest.consolidate(core_profile, apply=True, runner=run)
    assert [r[3] for r in harvest_rows(db)] == ['in part two']


# --- SabioAstra #140 r2: every path input is refused unless absolute (never expanded or resolved) ---

def save_profile(profile, tmp_path, name='profile.json'):
    path = tmp_path / name
    path.write_text(json.dumps(profile))
    return str(path)


def pending_of(profile, asked):
    cursors = json.loads((Path(profile['state_dir']) / 'cursors.json').read_text())['sessions']
    return cursors[asked['session_id']].get('pending_request', {}).get('request_id')


@pytest.mark.parametrize('selector', ['binding', 'labels'])
def test_a_home_relative_binding_or_registry_is_refused_not_expanded(core_profile, tmp_path, monkeypatch, capsys,
                                                                     selector):
    """SabioAstra r2: `~/binding.json` wrote to another home's pool; `~/labels.json` changed the label.
    Decoys sit exactly where the expansion would land: another home with its own valid binding (pool B)
    and registry (name `beta`)."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = memoryctl
    asked = codex_request(core_profile)
    rid = asked['request_id']
    oid = f'o-{rid[:12]}'
    put_docs(core_store(core_profile), harvest_original(rid), *answering_turn(oid, ONE_PRACTICE.format('mine')))
    decoy = tmp_path / 'decoy-home'
    decoy_db = decoy / 'pool' / 'library.db'
    decoy_db.parent.mkdir(parents=True)
    files = attribution_files(decoy, name='beta')
    binding = json.loads(Path(files['binding']).read_text())
    binding['pools'][0]['database'] = str(decoy_db)
    Path(files['binding']).write_text(json.dumps(binding))
    os.replace(files['binding'], decoy / 'binding.json')
    os.replace(files['labels'], decoy / 'labels.json')
    monkeypatch.setenv('HOME', str(decoy))
    core_profile['routing']['dmk'][selector] = f'~/{selector}.json'
    profile_path = save_profile(core_profile, tmp_path)
    for command in (['collect', '--request-id', rid], ['consolidate', '--apply']):
        assert harvest.main([command[0], '--profile', profile_path, *command[1:]]) == 2
        assert f'routing.dmk.{selector} must be an absolute path' in capsys.readouterr().err
    assert pending_of(core_profile, asked) == rid  # the question is not consumed
    assert not (Path(core_profile['state_dir']) / 'answers').exists()
    assert harvest_rows(db) == [] and not decoy_db.exists()
    for variant in ('~', '~compaii/x.json', f'~{os.environ.get("USER", "u")}/{selector}.json'):
        core_profile['routing']['dmk'][selector] = variant
        with pytest.raises(harvest.PathRejected):
            harvest.load_profile(save_profile(core_profile, tmp_path))


@pytest.mark.parametrize('where', ['entry', 'entry-dir'])
def test_a_relative_core_entry_or_store_is_refused_before_another_copy_is_read(core_profile, tmp_path,
                                                                               monkeypatch, capsys, where):
    """SabioAstra r2: a relative inventory entry, or a relative `dir` in an absolute entry.json, read
    another copy of the Topic (same Topic, session and request; a different answer). The decoy copy sits
    where the relative path would resolve from the collecting process's working directory."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = memoryctl
    asked = codex_request(core_profile)
    rid = asked['request_id']
    oid = f'o-{rid[:12]}'
    real_store = core_store(core_profile)
    put_docs(real_store, harvest_original(rid), *answering_turn(oid, ONE_PRACTICE.format('the real Topic')))
    cwd = tmp_path / 'elsewhere'
    entry_dir = Path(core_profile['inventory'][1]['entries'][1]['entry'])  # states/daimon-corecodex
    import shutil
    shutil.copytree(entry_dir, cwd / 'daimon-corecodex')
    decoy_store = cwd / 'daimon-corecodex' / 'core' / 'core.sqlite'
    with closing(sqlite3.connect(decoy_store)) as con:
        con.execute("UPDATE docs SET body=replace(body, 'the real Topic', 'another copy') WHERE kind='delivery'")
        con.commit()
    entry_json = cwd / 'daimon-corecodex' / 'entry.json'
    decoy_entry = json.loads(entry_json.read_text())
    decoy_entry['dir'] = str(decoy_store.parent)
    entry_json.write_text(json.dumps(decoy_entry))
    monkeypatch.chdir(cwd)
    if where == 'entry':
        core_profile['inventory'][1]['entries'][1]['entry'] = 'daimon-corecodex'
        reason = 'entries[].entry must be an absolute path'
    else:
        real_entry = entry_dir / 'entry.json'
        value = json.loads(real_entry.read_text())
        value['dir'] = 'daimon-corecodex/core'
        real_entry.write_text(json.dumps(value))
        reason = 'entry.json dir must be an absolute path'
    profile_path = save_profile(core_profile, tmp_path)
    for command in (['collect', '--request-id', rid], ['ingress', '--request-id', rid], ['plan']):
        assert harvest.main([command[0], '--profile', profile_path, *command[1:]]) == 2, command
        assert reason in capsys.readouterr().err
    assert pending_of(core_profile, asked) == rid
    assert not (Path(core_profile['state_dir']) / 'answers').exists()
    harvest.consolidate(core_profile, apply=True, runner=run) if where == 'entry-dir' else None
    assert harvest_rows(db) == []


BAD_PATHS = ('relative/x', '~/x', '~someone/x', '.', '')


def path_input_mutators(core_profile, tmp_path):
    """One way to give each path input of the harvest a bad value, and how the harvest is run."""
    profile = core_profile
    core = profile['inventory'][1]
    codex_entry = Path(core['entries'][1]['entry']) / 'entry.json'
    agy_entry = Path(core['entries'][2]['entry']) / 'entry.json'

    def set_profile(update):
        def apply(bad):
            update(profile, bad)
            return ['plan', '--profile', save_profile(profile, tmp_path)]
        return apply

    def set_entry(path, update):
        def apply(bad):
            value = json.loads(path.read_text())
            update(value, bad)
            path.write_text(json.dumps(value))
            return ['plan', '--profile', save_profile(profile, tmp_path)]
        return apply

    def set_binding(bad):
        value = json.loads(Path(profile['routing']['dmk']['binding']).read_text())
        value['pools'][0]['database'] = bad
        binding = tmp_path / 'bad-binding.json'  # this case's own copy
        binding.write_text(json.dumps(value))
        binding.chmod(0o600)
        profile['routing']['dmk']['binding'] = str(binding)
        return 'collect'

    def set_known(bad):
        path = Path(profile['state_dir']) / 'destinations.json'
        value = json.loads(path.read_text())
        value['flag_stores'] = [bad]
        path.write_text(json.dumps(value))
        return ['plan', '--profile', save_profile(profile, tmp_path)]

    def set_answer(bad):
        return 'answer'

    def answer_file(bad):
        return ['ingest', '--profile', save_profile(profile, tmp_path), '--request-id', 'x', '--answer-file', bad]

    def entry(i):
        return core['entries'][i]

    return {
        'cli --profile': lambda bad: ['plan', '--profile', bad],
        'cli --answer-file': answer_file,
        'profile state_dir': set_profile(lambda p, bad: p.update(state_dir=bad)),
        'profile inventory[].database': set_profile(lambda p, bad: p['inventory'][0].update(database=bad)),
        'profile inventory[].flag_store': set_profile(lambda p, bad: p['inventory'][1].update(flag_store=bad)),
        'profile inventory[].transcript_roots[]':
            set_profile(lambda p, bad: p['inventory'][1]['transcript_roots'].update(claude=[bad])),
        'profile inventory[].entries[].entry': set_profile(lambda p, bad: entry(0).update(entry=bad)),
        'profile inventory[].entries[].transcript_roots[]':
            set_profile(lambda p, bad: entry(0).update(transcript_roots=dict(claude=[bad]))),
        'profile destinations.database': set_profile(lambda p, bad: p['destinations'].update(database=bad)),
        'profile quota.status_file': set_profile(lambda p, bad: p.update(quota=dict(status_file=bad))),
        'profile routing.dmk.binding': set_profile(lambda p, bad: p['routing']['dmk'].update(binding=bad)),
        'profile routing.dmk.labels': set_profile(lambda p, bad: p['routing']['dmk'].update(labels=bad)),
        'profile routing.dmk.memoryctl': set_profile(lambda p, bad: p['routing']['dmk'].update(memoryctl=bad)),
        'profile routing.skills.outbox': set_profile(lambda p, bad: p['routing']['skills'].update(outbox=bad)),
        'profile routing.context.outbox': set_profile(lambda p, bad: p['routing']['context'].update(outbox=bad)),
        'profile routing.experiments[].log': set_profile(lambda p, bad: p['routing']['experiments'][0].update(log=bad)),
        'entry.json dir': set_entry(codex_entry, lambda v, bad: v.update(dir=bad)),
        'entry.json flag_store': set_entry(codex_entry, lambda v, bad: v.update(flag_store=bad)),
        'entry.json adapter --state-dir':
            set_entry(agy_entry, lambda v, bad: v['adapter'].update(args=['--state-dir', bad])),
        'binding pools[].database': set_binding,
        'state destinations.json flag_stores[]': set_known,
        'state answer pool.database': set_answer,
    }


@pytest.mark.parametrize('bad', BAD_PATHS)
def test_every_path_input_refuses_a_value_that_is_not_absolute(core_profile, tmp_path, monkeypatch, capsys, bad):
    """The full list (session_harvest.PATH_INPUTS): each input, given a relative, `~`, `~user`, `.` or
    empty value, is refused with its name and exit 2 (or PathRejected) before it is used."""
    import copy
    monkeypatch.chdir(tmp_path)
    pristine = copy.deepcopy(core_profile)
    assert set(path_input_mutators(core_profile, tmp_path)) == set(harvest.PATH_INPUTS)
    for name in harvest.PATH_INPUTS:
        profile = copy.deepcopy(pristine)
        root = tmp_path / f'case-{harvest.PATH_INPUTS.index(name)}'
        root.mkdir()
        # A fresh copy of the entries and state for every input.
        import shutil
        shutil.copytree(tmp_path / 'state', root / 'state')
        for copied in (root / 'state').glob('*/entry.json'):  # each copy names its own store
            copied.write_text(copied.read_text().replace(str(tmp_path / 'state'), str(root / 'state')))
        text = json.dumps(profile).replace(str(tmp_path / 'state'), str(root / 'state'))
        text = text.replace(str(tmp_path / 'harvest'), str(root / 'harvest'))
        profile = json.loads(text)
        asked = codex_request(profile)
        mutate = path_input_mutators(profile, root)[name]
        run = mutate(bad)
        if run == 'collect':
            oid = f"o-{asked['request_id'][:12]}"
            put_docs(core_store(profile), harvest_original(asked['request_id']),
                     *answering_turn(oid, ONE_PRACTICE.format('x')))
            try:
                found = harvest.collect_answer(profile, asked['request_id'])
            except harvest.PathRejected as refused:
                assert name.split(' ', 1)[1] in str(refused), (name, refused)
            else:
                raise AssertionError((name, bad, found))
            assert pending_of(profile, asked) == asked['request_id'], name
        elif run == 'answer':
            oid = f"o-{asked['request_id'][:12]}"
            put_docs(core_store(profile), harvest_original(asked['request_id']),
                     *answering_turn(oid, ONE_PRACTICE.format('x')))
            found = harvest.collect_answer(profile, asked['request_id'])
            assert found['state'] == 'answered', found
            answer = Path(profile['state_dir']) / 'answers' / f"{asked['request_id']}.json"
            value = json.loads(answer.read_text())
            value['pool']['database'] = bad
            answer.write_text(json.dumps(value))
            calls = []
            with pytest.raises(harvest.PathRejected, match='state answer pool.database'):
                harvest.consolidate(profile, apply=True, runner=lambda argv, **kw: calls.append(argv))
            assert calls == [], name
        else:
            assert harvest.main(run) == 2, (name, bad)
            assert 'must be an absolute path' in capsys.readouterr().err, name


@pytest.mark.parametrize('case', ['delivery-message', 'both-other-conversation'])
def test_the_whole_internal_address_must_be_the_requested_conversation(core_profile, case):
    """SabioAstra r2 follow-up: a delivery differing only in `message`, or an original and delivery agreeing
    on another return conversation than the pending one, are held."""
    asked = codex_request(core_profile)
    rid = asked['request_id']
    oid = f'o-{rid[:12]}'
    original = harvest_original(rid, conversation='100:9' if case == 'both-other-conversation' else '100:2')
    original[1]['conversation'] = '100:2'
    turn_docs = answering_turn(oid, 'unused')[:1]
    tid = turn_docs[0][1]['id']
    delivery = core_delivery(tid, ONE_PRACTICE.format('x'), covers=[oid],
                             conversation='100:9' if case == 'both-other-conversation' else '100:2')
    if case == 'delivery-message':
        delivery['destination']['message'] = 'm-1'
    put_docs(core_store(core_profile), original, *turn_docs, ('delivery', delivery))
    found = harvest.collect_answer(core_profile, rid)
    assert found['state'] == 'held', found
