"""Sleep-window session harvest: planning, idempotent deltas, ingestion and routing."""
import datetime as dt
import json
import subprocess
import sys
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
    return make_profile(tmp_path)


def make_profile(tmp_path):
    """A live profile over the owner's own new-core entries only: no old-engine store anywhere."""
    experiment_log = tmp_path / 'integradora-learning-log.md'
    experiment_log.write_text('# Integradora replicability: learning log\n')
    owner = attribution_files(tmp_path)
    runtime = write(tmp_path / 'runtime' / 'memoryctl.py', '# the bound runtime (never run by these tests)\n')
    states = tmp_path / 'state'
    flags = flag_path(tmp_path)
    flags.parent.mkdir()
    make_flag_store(flags, [('100:1', 'new'), ('100:2', 'new'), ('100:3', 'new')])
    make_entry(states, 'coreclaude', 'core-claude.sql', ('100:1', 'CoreClaude'), 'claude', flag_store=flags)
    make_entry(states, 'corecodex', 'core-codex.sql', ('100:2', 'CoreCodex'), 'codex', flag_store=flags)
    agy_state = tmp_path / 'agy-state'
    make_entry(states, 'coreagy', 'core-agy.sql', ('100:3', 'CoreAgy'), 'antigravity',
               adapter_args=['--state-dir', str(agy_state), '--native', '/fixture/agy'], flag_store=flags)
    # Claude keeps one transcript per account config dir that served the session; the newest wins.
    older = write(tmp_path / 'claude' / 'seat-a' / 'projects' / '-ws' / f'{CLAUDE_NATIVE}.jsonl')
    os.utime(older, (1, 1))
    write(tmp_path / 'claude' / 'seat-b' / 'projects' / '-ws' / f'{CLAUDE_NATIVE}.jsonl', '{}\n{}\n')
    write(tmp_path / 'codex' / 'sessions' / '2026' / '12' / '04' / f'rollout-2026-12-04T10-00-00-{CODEX_NATIVE}.jsonl')
    write(agy_state / 'agy-sdk' / 'app' / 'brain' / AGY_NATIVE / '.system_generated' / 'logs' / 'transcript.jsonl')
    return dict(
        schema=harvest.PROFILE_SCHEMA, being='fixture-being', mode='live',
        state_dir=str(tmp_path / 'harvest'),
        inventory=[dict(
            kind='core-entries', owner='fixture-being',
            transcript_roots=dict(claude=[str(tmp_path / 'claude' / 'seat-a' / 'projects'),
                                          str(tmp_path / 'claude' / 'seat-b' / 'projects')],
                                  codex=[str(tmp_path / 'codex' / 'sessions')]),
            entries=[dict(entry=str(states / 'daimon-coreclaude' / 'entry.json'), conversation='100:1'),
                     dict(entry=str(states / 'daimon-corecodex'), conversation='100:2'),
                     dict(entry=str(states / 'daimon-coreagy'), name='agy', conversation='100:3')])],
        budget=dict(max_sessions_per_night=6, min_completed_turns=2),
        window=dict(hold_hours=6),
        routing=dict(
            dmk=dict(memoryctl=str(runtime), shelf='library', **owner),
            skills=dict(repo='AlterMundi/Skills', outbox=str(tmp_path / 'skills-outbox')),
            context=dict(outbox=str(tmp_path / 'context-outbox')),
            experiments=[dict(name='integradora-replicability', log=str(experiment_log))]))


@pytest.fixture
def core_profile(profile):
    return profile


FIXTURE_BEING = 'dm:being:v1:' + 'f' * 43
OTHER_BEING = 'dm:being:v1:' + 'o' * 43


def registry(beings, overrides=None, **more):
    """An owner labels registry as daimon-matrix validates it (these three keys, and display_names where there is one)."""
    return json.dumps(dict(schema='dm.labels.registry/v1', beings=beings, overrides=overrides or {}, **more))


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


def test_dry_run_never_records_a_pending_request(profile):
    profile['mode'] = 'dry-run'
    plan = harvest.plan(profile, now=NOW)
    assert plan['requests']
    assert harvest.load_cursors(Path(profile['state_dir']) / 'cursors.json')['sessions'] == {}
    with pytest.raises(ValueError, match='unknown or already answered'):
        harvest.ingest(profile, plan['requests'][0]['request_id'], 'nothing new', now=NOW)
    assert 'nothing was sent' in (Path(profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()


def test_budget_and_quota_bound_the_night(profile, tmp_path):
    profile['budget']['max_sessions_per_night'] = 1
    plan = harvest.plan(profile, now=NOW)
    assert [r['title'] for r in plan['requests']] == ['CoreCodex']  # most new activity first
    assert any('per-night session budget' in s['reason'] for s in plan['skipped'])

    status = tmp_path / 'pool.json'
    status.write_text(json.dumps({'remaining_fraction': 0.1}))
    profile['quota'] = dict(status_file=str(status), min_remaining_fraction=0.25)
    profile['state_dir'] = str(tmp_path / 'other')
    blocked = harvest.plan(profile, now=NOW)
    assert blocked['quota']['state'] == 'insufficient'
    assert blocked['requests'] == [] and blocked['deferred_by_quota']


def test_answers_route_with_provenance_and_withhold_secrets(profile):
    plan = harvest.plan(profile, now=NOW)
    general = next(r for r in plan['requests'] if r['title'] == 'CoreCodex')
    refactor = next(r for r in plan['requests'] if r['title'] == 'CoreClaude')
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
    metadata = json.loads(next(a for a in dmk['argv'] if a.startswith('--metadata-json='))[len('--metadata-json='):])
    assert metadata['source_version'] == 'dmk-session-harvest/v1' and 'session:core:corecodex:100:2~1' in metadata['evidence']
    assert metadata['source_event_id'] == f"{general['request_id']}#1" and metadata['mode'] == 'reported'
    assert '--once' in dmk['argv'] and general['request_id'] not in dmk['title']  # says what, not where
    assert dmk['title'] == record['items'][0]['title'] and f"--title={dmk['title']}" in dmk['argv']
    import native_records
    assert native_records.metadata(metadata) == metadata  # DMK accepts its own harvest's provenance
    assert '--if-revision' not in dmk['argv']  # always a new record, never an overwrite
    assert effects[1]['action'] == 'skill-proposal' and effects[1]['skill'] == 'daimon-gateway'
    assert effects[2]['action'] == 'context-proposal' and 'Corrects:' in effects[2]['body']
    assert effects[3]['action'] == 'append-log'
    assert effects[4]['action'] == 'hold'
    assert not any(e.get('performed') for e in effects.values())  # consolidate is a dry run by default


def test_apply_performs_each_effect_once(profile):
    plan = harvest.plan(profile, now=NOW)
    general = next(r for r in plan['requests'] if r['title'] == 'CoreCodex')
    harvest.ingest(profile, general['request_id'], (FIXTURES / 'answer-general.md').read_text(), now=NOW)
    calls = []

    def runner(argv, **kw):  # the possible-duplicate search finds nothing; writes are recorded
        if 'search' in argv:
            return subprocess.CompletedProcess(argv, 0, stdout='[]', stderr='')
        calls.append(argv)
    effects = harvest.consolidate(profile, apply=True, runner=runner)
    assert sum(1 for e in effects if e.get('performed')) == 4
    assert len(calls) == 1
    routing = profile['routing']
    assert len(list(Path(routing['skills']['outbox']).iterdir())) == 1
    assert len(list(Path(routing['context']['outbox']).iterdir())) == 1
    log = Path(routing['experiments'][0]['log']).read_text()
    assert 'Emma writes on behalf of Jesi' in log
    again = harvest.consolidate(profile, apply=True, runner=runner)
    assert [e['action'] for e in again] == ['hold'] and len(calls) == 1


def test_malformed_answers_are_rejected_before_any_cursor_moves(profile):
    plan = harvest.plan(profile, now=NOW)
    general = next(r for r in plan['requests'] if r['title'] == 'CoreCodex')
    for raw in ('I learned a lot.',
                '<harvest>{"items":[{"kind":"gossip","text":"x","destination":"dmk"}]}</harvest>',
                '<harvest>{"items":[{"kind":"practice","text":"x","destination":"skill_change"}]}</harvest>'):
        with pytest.raises(ValueError):
            harvest.ingest(profile, general['request_id'], raw, now=NOW)
    cursor = harvest.load_cursors(Path(profile['state_dir']) / 'cursors.json')['sessions']['core:corecodex:100:2~1']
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


def test_core_entries_are_the_whole_plan(core_profile, tmp_path):
    plan = harvest.plan(core_profile, now=NOW)
    asked = {r['title']: r for r in plan['requests']}
    assert [r['title'] for r in plan['requests']] == ['CoreCodex', 'CoreClaude']
    claude = asked['CoreClaude']
    # Refused, interrupted and running turns are not evidence; the continuation is.
    assert claude['session_id'] == 'core:coreclaude:100:1~2' and claude['new_turns'] == 2
    assert claude['through_turn'] == 12 and claude['through_at'] == '2026-12-04T13:00:00+00:00'
    assert claude['destination'] == '100:1' and 'selector' not in claude
    assert claude['transcript'].endswith(f'seat-b/projects/-ws/{CLAUDE_NATIVE}.jsonl')
    codex = asked['CoreCodex']
    assert codex['new_turns'] == 3  # the November turn is outside the first-harvest lookback
    assert codex['transcript'].endswith(f'rollout-2026-12-04T10-00-00-{CODEX_NATIVE}.jsonl')
    assert codex['request_id'] == harvest.request_id('fixture-being', 'core:corecodex:100:2~1', 8)
    reasons = {(s['source'], s['title']): s['reason'] for s in plan['skipped']}
    assert 'archived native session' in reasons[('coreclaude', 'CoreClaude')]
    assert 'only 1 new turn' in reasons[('agy', 'CoreAgy')]
    assert plan['sources']['coreclaude'] == dict(sessions=2, completed_turns=4)
    assert set(plan['sources']) == {'coreclaude', 'corecodex', 'agy'}  # no Gateway source exists
    assert plan['notes'] == []  # every registered transcript was found
    report = (Path(core_profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()
    assert '## Sources' in report and 'CoreCodex' in report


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


def test_an_unnamed_topic_is_not_asked_and_a_foreign_entry_is_a_note(core_profile, tmp_path):
    core = core_profile['inventory'][0]
    core['entries'] = [e for e in core['entries'] if e['conversation'] != '100:2']  # to stop, remove the pair
    foreign = make_entry(tmp_path / 'state', 'foreign', 'core-codex.sql', ('200:1', 'Foreign'), 'codex',
                         being='another-being', flag_store=flag_path(tmp_path))
    core['entries'] += [dict(entry=str(foreign), conversation='200:1')]
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in {r['title'] for r in plan['requests'] + plan['skipped']}  # not named: not read
    assert 'Foreign' not in asked_titles(plan) and "is not fixture-being's" in held(plan, 'foreign')
    assert 'CoreClaude' in {r['title'] for r in plan['requests']}


@pytest.mark.parametrize('claude_args', [[], ['--state-dir', '/fixture/claude-state']])
def test_a_topic_that_changed_of_harness_has_its_transcript_located(core_profile, tmp_path, claude_args):
    """Its entry keeps in `adapter` the harness it began with; the current one is in `adapters`."""
    path = entry_json(tmp_path, 'coreagy')
    value = json.loads(path.read_text())
    value.update(adapters=dict(antigravity=value['adapter'], codex=dict(args=['--state-dir', '/fixture/codex-state'])),
                 adapter=dict(program='/fixture/claude', args=claude_args))
    path.write_text(json.dumps(value))
    core_profile['budget']['min_completed_turns'] = 1
    plan = harvest.plan(core_profile, now=NOW)
    asked = next(r for r in plan['requests'] if r['title'] == 'CoreAgy')
    assert asked['transcript'] == str(tmp_path / 'agy-state' / 'agy-sdk' / 'app' / 'brain' / AGY_NATIVE
                                      / '.system_generated' / 'logs' / 'transcript.jsonl')
    assert plan['notes'] == []


def test_missing_native_transcript_is_noted_but_does_not_block(core_profile):
    core_profile['inventory'][0]['transcript_roots']['claude'] = ['/nonexistent/projects']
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
    core_profile['inventory'][0]['owner'] = 'another-being'
    path.write_text(json.dumps(core_profile))
    with pytest.raises(ValueError, match="owner's own"):
        harvest.load_profile(path)
    core_profile['inventory'][0]['owner'] = 'fixture-being'
    core_profile['inventory'][0]['entries'].append(dict(entry='/elsewhere/daimon-corecodex'))
    path.write_text(json.dumps(core_profile))
    with pytest.raises(ValueError, match='unique'):
        harvest.load_profile(path)
    core_profile['inventory'][0]['entries'].pop()
    path.write_text(json.dumps(core_profile))
    assert harvest.load_profile(path)['inventory'][0]['kind'] == 'core-entries'  # core entries alone are enough


# Review findings on #137 (SabioAstra, 2026-12-21): each test reproduces one finding.

def flag_path(tmp_path):
    return tmp_path / 'flags' / 'flag.sqlite'


def make_flag_store(path, owners):
    with closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE owners(conversation TEXT PRIMARY KEY, engine TEXT NOT NULL, revision INTEGER NOT NULL,'
                    ' position INTEGER NOT NULL, changed_at INTEGER NOT NULL)')
        con.executemany('INSERT INTO owners VALUES (?,?,0,0,0)', owners)
        con.commit()
    return path


def held(plan, source):
    """The entry-level hold of one named pair, or None."""
    return next((s['reason'] for s in plan['skipped'] if s['session_id'] is None and s['source'] == source), None)


def asked_titles(plan):
    return [r['title'] for r in plan['requests']]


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
    assert 'unreadable' in held(plan, 'corecodex') and 'incomplete WAL sidecar pair' in held(plan, 'corecodex')
    assert not copy.joinpath('core.sqlite-shm').exists()


def test_an_entry_of_the_wrong_json_shape_holds_only_its_own_pair(core_profile, tmp_path):
    for name, text in (('array', '[]'), ('dirless', '{"being": "fixture-being", "dir": 7}')):
        write(tmp_path / 'state' / f'daimon-{name}' / 'entry.json', text)
        core_profile['inventory'][0]['entries'].append(dict(entry=str(tmp_path / 'state' / f'daimon-{name}'),
                                                            conversation=f'200:{len(name)}'))
    plan = harvest.plan(core_profile, now=NOW)
    assert asked_titles(plan) == ['CoreCodex', 'CoreClaude']  # the others still harvest
    assert 'entry.json' in held(plan, 'array') and held(plan, 'dirless')


def add_codex_turn(tmp_path, ordinal, at_ms, *, entry='corecodex', conversation='100:2', session='100:2~1'):
    with closing(sqlite3.connect(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite')) as con:
        turn = f't-e{ordinal:010d}'
        con.execute("INSERT INTO docs VALUES ('turn', ?, ?)", (turn, json.dumps(dict(
            id=turn, session=session, conversation=conversation, kind=dict(kind='originals'), started_at=at_ms,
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


MOVED_AT = 1796382000000  # 2026-12-04T11:00:00Z, inside the lookback of NOW


def started(tmp_path, entry, at_ms, *, session=None):
    """The turns of an entry's store, started at `at_ms` (or those of one session)."""
    with closing(sqlite3.connect(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite')) as con:
        for turn, body in con.execute("SELECT id, body FROM docs WHERE kind='turn'").fetchall():
            body = json.loads(body)
            if session in (None, body['session']):
                con.execute("UPDATE docs SET body=? WHERE kind='turn' AND id=?",
                            (json.dumps(dict(body, started_at=at_ms)), turn))
        con.commit()


def test_a_moved_topic_is_asked_only_from_its_first_turn_here(core_profile, tmp_path):
    with closing(sqlite3.connect(tmp_path / 'state' / 'daimon-corecodex' / 'core' / 'core.sqlite')) as con:
        con.execute("DELETE FROM docs WHERE kind='turn' AND json_extract(body, '$.state.at') < ?", (MOVED_AT,))
        con.commit()
    started(tmp_path, 'corecodex', MOVED_AT)
    plan = harvest.plan(core_profile, now=NOW)
    asked = next(r for r in plan['requests'] if r['title'] == 'CoreCodex')
    assert asked['since'] == '2026-12-04T11:00:00+00:00' and asked['first'] is True
    text = harvest.ingress_item(core_profile, asked['request_id'])['payload']['text']
    assert 'since 2026-12-04 11:00 UTC is worth' in text
    assert 'Nothing said before that moment is asked' in text
    report = (Path(core_profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()
    assert 'CoreCodex: the first question of its session. What was said before 2026-12-04 11:00 UTC is not asked.' in report
    # Later questions go on from the cursor, and say nothing of a first one.
    harvest.ingest(core_profile, asked['request_id'], 'nothing new', now=NOW)
    add_codex_turn(tmp_path, 9, 1796396400000)
    add_codex_turn(tmp_path, 10, 1796397000000)
    later = next(r for r in harvest.plan(core_profile, now=NOW + dt.timedelta(days=1))['requests']
                 if r['title'] == 'CoreCodex')
    assert later['since'] == asked['through_at'] and 'first' not in later


def test_a_busy_topic_never_keeps_the_place_of_a_quiet_one(core_profile, tmp_path):
    """One question per sleep: the one whose turns wait longest, answered or not."""
    core_profile['budget']['max_sessions_per_night'] = 1
    turn, day, order = 9, NOW, []
    for answered in (True, False, True, True):
        [asked] = harvest.plan(core_profile, now=day)['requests']
        order.append(asked['title'])
        if answered:
            harvest.ingest(core_profile, asked['request_id'], 'nothing new', now=day)
        else:
            harvest.expire(core_profile, asked['request_id'], now=day)
        for _ in range(5):  # CoreCodex always has the most new activity
            add_codex_turn(tmp_path, turn, int(day.timestamp() * 1000) + turn)
            turn += 1
        day += dt.timedelta(days=1)
    # CoreClaude did not answer in time: it is asked again, and only after the other one.
    assert order == ['CoreCodex', 'CoreClaude', 'CoreCodex', 'CoreClaude']


def clear_turns(tmp_path, entry):
    with closing(sqlite3.connect(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite')) as con:
        con.execute("DELETE FROM docs WHERE kind='turn'")
        con.commit()


def lived(tmp_path, entry, *days_ago, first=100):
    """Completed turns of a Topic, the given days before NOW."""
    where = dict(corecodex=('100:2', '100:2~1'), coreclaude=('100:1', '100:1~2'), coreagy=('100:3', '100:3~1'))[entry]
    for n, days in enumerate(sorted(days_ago, reverse=True)):
        add_codex_turn(tmp_path, first + n, int((NOW - dt.timedelta(days=days)).timestamp() * 1000), entry=entry,
                       conversation=where[0], session=where[1])


def test_the_oldest_unasked_turn_goes_first_then_the_most_of_them(core_profile, tmp_path):
    for entry, days in (('corecodex', [2.5, 0.3, 0.2, 0.1]), ('coreclaude', [5, 0.1]), ('coreagy', [2.2, 2.1, 2, 1, 1])):
        clear_turns(tmp_path, entry)
        lived(tmp_path, entry, *days)
    plan = harvest.plan(core_profile, now=NOW)
    # The quiet one is nearest to its edge; the other two wait since the same day, and Agy has more turns.
    assert [r['title'] for r in plan['requests']] == ['CoreClaude', 'CoreAgy', 'CoreCodex']


def test_a_question_without_an_answer_is_what_its_turns_wait_from(core_profile, tmp_path):
    """v3.23.0's rule and the ruling's in one date: a Topic that never answers leaves its place."""
    core_profile['budget'].update(max_sessions_per_night=1, initial_lookback_days=30)
    for entry, days in (('corecodex', [6, 6]), ('coreclaude', [3, 3]), ('coreagy', [1.5, 1.5])):
        clear_turns(tmp_path, entry)
        lived(tmp_path, entry, *days)
    order = []
    for day in range(6):
        [asked] = harvest.plan(core_profile, now=NOW + dt.timedelta(days=day))['requests']
        order.append(asked['title'])
        harvest.expire(core_profile, asked['request_id'], now=NOW + dt.timedelta(days=day))
    assert order == ['CoreCodex', 'CoreClaude', 'CoreAgy'] * 2


def test_an_old_expired_question_says_nothing_of_turns_answered_since(core_profile, tmp_path):
    for entry in ('coreclaude', 'coreagy'):
        clear_turns(tmp_path, entry)
    first = harvest.plan(core_profile, now=NOW)['requests'][0]
    harvest.expire(core_profile, first['request_id'], now=NOW)
    [again] = harvest.plan(core_profile, now=NOW + dt.timedelta(hours=1))['requests']
    harvest.ingest(core_profile, again['request_id'], 'nothing new', now=NOW)
    later = NOW + dt.timedelta(days=6)
    for n in (21, 22):
        add_codex_turn(tmp_path, n, int(later.timestamp() * 1000) - n)
    state = harvest.load_cursors(Path(core_profile['state_dir']) / 'cursors.json')
    topic = harvest.standing(core_profile, state, harvest.read_sessions(core_profile)[0], later)['100:2']
    assert topic['since'] == topic['unasked'][0] and (later - topic['since']).days == 0 and topic['leaves'] is None


def test_a_topic_long_in_the_core_keeps_the_lookback(core_profile, tmp_path):
    started(tmp_path, 'corecodex', 1790000000000)
    asked = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert harvest.parse_time(asked['since']) == NOW - dt.timedelta(days=7)


def test_a_new_session_does_not_ask_again_what_the_earlier_one_answered(core_profile, tmp_path):
    """CoreClaude continues in session ~2; what ~1 had harvested bounds the first question of ~2."""
    cursors = Path(core_profile['state_dir']) / 'cursors.json'
    cursors.parent.mkdir(parents=True, exist_ok=True)
    harvest.checkpoint(cursors, dict(schema=harvest.CURSOR_SCHEMA, sessions={
        'core:coreclaude:100:1~1': dict(through_turn=5, through_at='2026-12-04T09:30:00+00:00'),
        'core:corecodex:100:2~9': dict(through_turn=1, through_at='2026-12-01T09:30:00+00:00')}))
    asked = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreClaude')
    assert asked['session_id'] == 'core:coreclaude:100:1~2' and asked['since'] == '2026-12-04T09:30:00+00:00'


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


# Review round 2 on #137 (SabioAstra, sabioastra-dmk-137-r2.md): each test reproduces one case.

def set_owner(path, key, engine):
    with closing(sqlite3.connect(path)) as con:
        if engine is None:
            con.execute('DELETE FROM owners WHERE conversation=?', (key,))
        else:
            con.execute('INSERT OR REPLACE INTO owners VALUES (?,?,0,0,0)', (key, engine))
        con.commit()


def cursor_sessions(profile):
    return harvest.load_cursors(Path(profile['state_dir']) / 'cursors.json')['sessions']


def test_contrary_owner_blocks_a_single_core_candidate(core_profile, tmp_path):
    set_owner(flag_path(tmp_path), '100:2', 'old')
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert 'does not say new' in held(plan, 'corecodex')


def make_arbiter(tmp_path, entry='corecodex'):
    with closing(sqlite3.connect(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite')) as con:
        body = json.loads(con.execute("SELECT body FROM docs WHERE kind='conversation'").fetchone()[0])
        con.execute("UPDATE docs SET body=? WHERE kind='conversation'", (json.dumps(dict(body, arbiter=True)),))
        con.commit()


def test_an_arbiter_conversation_is_never_asked(core_profile, tmp_path):
    make_arbiter(tmp_path)
    plan = harvest.plan(core_profile, now=NOW)
    assert asked_titles(plan) == ['CoreClaude']
    assert any(s['title'] == 'CoreCodex' and 'arbiter' in s['reason'] for s in plan['skipped'])


def break_sidecars(tmp_path, entry='corecodex'):
    write(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite-wal', '')


@pytest.mark.parametrize('with_flag', [True, False])
def test_unreadable_entry_keeps_its_conversation_held(core_profile, tmp_path, with_flag):
    break_sidecars(tmp_path)
    if not with_flag:
        flag_path(tmp_path).unlink()
    plan = harvest.plan(core_profile, now=NOW)
    assert held(plan, 'corecodex').startswith('held: unreadable')
    assert 'CoreCodex' not in asked_titles(plan)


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


# Review round 3 on #137 (SabioAstra, sabioastra-dmk-137-r3.md): each test reproduces one probe.

def test_missing_owner_row_means_the_old_engine(core_profile, tmp_path):
    set_owner(flag_path(tmp_path), '100:2', None)  # Owner::DEFAULT is Old
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' not in asked_titles(plan)
    assert 'does not say new' in held(plan, 'corecodex')


def test_missing_flag_store_generates_nothing(core_profile, tmp_path):
    flag_path(tmp_path).unlink()
    plan = harvest.plan(core_profile, now=NOW)
    assert plan['requests'] == []
    assert 'does not say new' in held(plan, 'corecodex')


def test_core_question_without_flag_integration_is_held(core_profile, tmp_path):
    for name in ('coreclaude', 'corecodex', 'coreagy'):
        entry_path = tmp_path / 'state' / f'daimon-{name}' / 'entry.json'
        entry = json.loads(entry_path.read_text())
        entry.pop('flag_store')
        entry_path.write_text(json.dumps(entry))
    plan = harvest.plan(core_profile, now=NOW)
    assert asked_titles(plan) == [] and all('does not say new' in s['reason'] for s in plan['skipped'])


@pytest.mark.parametrize('damage', ['remove-store', 'empty-store'])
def test_entry_without_a_readable_session_is_not_asked(core_profile, tmp_path, damage):
    database = tmp_path / 'state' / 'daimon-corecodex' / 'core' / 'core.sqlite'
    if damage == 'remove-store':
        database.unlink()
    else:
        with closing(sqlite3.connect(database)) as con:
            con.execute("DELETE FROM docs WHERE kind IN ('session', 'turn')")
            con.commit()
    plan = harvest.plan(core_profile, now=NOW)
    assert asked_titles(plan) == ['CoreClaude']  # nothing else is consulted to find CoreCodex


def legacy_cursor(state, sessions):
    state.mkdir(parents=True, exist_ok=True)
    (state / 'cursors.json').write_text(json.dumps(dict(schema=harvest.CURSOR_SCHEMA, sessions=sessions)))


def test_unmapped_pending_records_stay_visible(core_profile):
    legacy_cursor(Path(core_profile['state_dir']), {'99': dict(pending_request=dict(
        request_id='orphan-00-request', through_turn=5, through_at='2026-12-04T08:30:00+00:00'))})
    plan = harvest.plan(core_profile, now=NOW)
    assert plan['unmapped_pending'] == [dict(session_id='99', request_id='orphan-00-request')]
    report = (Path(core_profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()
    assert 'orphan-0' in report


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
    codex = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    assert codex['request_id'] != old_id
    harvest.ingest(core_profile, codex['request_id'], 'nothing new', now=NOW)
    harvest.ingest(core_profile, old_id, 'nothing new', now=NOW)  # both answers are recorded


# Review round 4 on #137 (SabioAstra, sabioastra-dmk-137-r4.md) and the adversarial pass that followed.

# Adversarial matrix (round 5): paths that already held, kept as guards.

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


ONE_PRACTICE = ('<harvest>{{"items":[{{"kind":"lesson","text":"{}","destination":"dmk",'
                '"why_durable":"it holds in every project"}}]}}</harvest>')


def test_harvested_records_are_written_by_the_real_memoryctl(profile, tmp_path):
    """DMK refused the harvest's earlier provenance keys (unsupported native source metadata)."""
    db, memoryctl, run = real_pool(tmp_path)
    profile['routing']['dmk'].update(memoryctl=memoryctl)
    general = next(r for r in harvest.plan(profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.ingest(profile, general['request_id'], (FIXTURES / 'answer-general.md').read_text(), now=NOW)
    effects = harvest.consolidate(profile, apply=True, runner=run)
    assert any(e.get('performed') and e['action'] == 'add-text' for e in effects)
    [(title, revision, _, _, meta)] = harvest_rows(db)
    meta = json.loads(meta)
    assert general['request_id'] not in title and 'session' not in title and revision == 1
    assert meta['source_event_id'] == f"{general['request_id']}#1"
    # An answer file has no answering turn in the core record: no body is claimed.
    assert 'source_instance' not in meta and 'body:unknown' in meta['evidence']


def test_a_late_answer_and_a_current_answer_stay_two_files_and_only_the_first_is_written(core_profile, tmp_path):
    """SabioAstra on #138: plan A, expire A, plan B next day, late answer to A and answer to B."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    first = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, first['request_id'], now=NOW)
    later = NOW + dt.timedelta(days=1)
    second = next(r for r in harvest.plan(core_profile, now=later)['requests'] if r['title'] == 'CoreCodex')
    assert second['request_id'] != first['request_id']
    answer_in_core(core_profile, first['request_id'], ONE_PRACTICE.format('late A'), 'codex', now=later)
    harvest.consolidate(core_profile, apply=True, runner=run)
    answer_in_core(core_profile, second['request_id'], ONE_PRACTICE.format('current B'), 'codex', now=later)
    harvest.consolidate(core_profile, apply=True, runner=run)
    [row] = harvest_rows(db)  # of the one accepted second nothing is written, and no decision writes it
    assert row[3] == 'late A' and json.loads(row[4])['source_instance'] == 'fixture.codex@host'
    with pytest.raises(harvest.UnknownDuplicate):
        harvest.consolidate(core_profile, apply=True, runner=run, decisions={f"{second['request_id']}#1": 'write'})
    kept = json.loads((Path(core_profile['state_dir']) / 'answers' / f"{second['request_id']}.json").read_text())
    assert [item['text'] for item in kept['items']] == ['current B'] and kept['consolidated'] == []


def test_a_retry_after_a_lost_checkpoint_acknowledges_only_the_exact_write(core_profile, tmp_path):
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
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
                            dedup=harvest.harvest_dedup(request), phase=dict(phase='answered'),
                            **({'wake': wake} if wake else {}))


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
    asked = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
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
    asked = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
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
    asked = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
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
    first = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    harvest.expire(core_profile, first['request_id'], now=NOW)
    later = NOW + dt.timedelta(days=1)
    second = next(r for r in harvest.plan(core_profile, now=later)['requests'] if r['title'] == 'CoreCodex')
    # A late reply produced on A (Codex) keeps A; an answer the collector cannot link keeps no body,
    # even though the profile and the asked range both say Codex.
    late = answer_in_core(core_profile, first['request_id'], ONE_PRACTICE.format('late from A'), 'codex', now=later)
    unlinked = harvest.ingest(core_profile, second['request_id'], ONE_PRACTICE.format('unlinked'), now=later)
    assert late['source_instance'] == 'fixture.codex@host'
    assert unlinked['source_instance'] is None and unlinked['harness'] is None
    saved = Path(core_profile['state_dir']) / 'answers' / f"{second['request_id']}.json"
    saved.write_text(json.dumps({k: v for k, v in unlinked.items() if k != 'second_to'}))  # as the only one: both are looked at
    harvest.consolidate(core_profile, apply=True, runner=run)
    metas = {r[3]: json.loads(r[4]) for r in harvest_rows(db)}
    assert metas['late from A']['source_instance'] == 'fixture.codex@host'
    assert 'source_instance' not in metas['unlinked'] and 'body:unknown' in metas['unlinked']['evidence']


def test_a_pool_whose_being_has_no_registry_name_is_held(core_profile, tmp_path):
    core_profile['routing']['dmk'].update(attribution_files(tmp_path, being_ref=OTHER_BEING, tag='-x'))
    labels = Path(core_profile['routing']['dmk']['labels'])
    labels.write_text(registry({FIXTURE_BEING: 'fixture'}))
    asked = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    record = answer_in_core(core_profile, asked['request_id'], ONE_PRACTICE.format('whose?'), 'codex', now=NOW)
    assert record['source_instance'] is None and 'labels_being_name_missing' in record['attribution_hold']
    calls = []
    effects = harvest.consolidate(core_profile, apply=True, runner=lambda argv, **kw: calls.append(argv))
    assert [e['action'] for e in effects] == ['hold'] and calls == []


def test_a_legacy_pending_request_gets_no_body_from_the_current_profile(core_profile):
    asked = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreCodex')
    cursor_file = Path(core_profile['state_dir']) / 'cursors.json'
    state = json.loads(cursor_file.read_text())
    state['sessions'][asked['session_id']]['pending_request'].pop('harness')  # planned by an older reader
    cursor_file.write_text(json.dumps(state))
    record = harvest.ingest(core_profile, asked['request_id'], ONE_PRACTICE.format('old'), now=NOW)
    assert record['source_instance'] is None and record['harness'] is None and record['range_harness'] is None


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


def test_there_is_no_requests_command_and_no_answering_harness_option(core_profile, tmp_path, capsys):
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(core_profile))
    with pytest.raises(SystemExit) as gone:
        harvest.main(['requests', '--profile', str(path), '--parent-instruction', 'i'])
    assert gone.value.code == 2  # the Gateway `session_request` path is retired, not stubbed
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
    # A harness change: the core archives the codex session and opens a claude one in the same conversation.
    put_docs(store, ('session', dict(id='100:2~claude', conversation='100:2', harness='claude',
                                     state=dict(state='open'))),
             ('session', dict(id='100:2~1', conversation='100:2', harness='codex', native_session=CODEX_NATIVE,
                              revision=2, state=dict(state='archived'))))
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
    # How a being chose to be called is shown, and never signs.
    *((registry({FIXTURE_BEING: 'fixture', OTHER_BEING: 'other'}, display_names=names), hold) for names, hold in (
        ({FIXTURE_BEING: 'L'}, None), ({FIXTURE_BEING: 'กิตติ', OTHER_BEING: 'Ana María'}, None), ({}, None),
        ({FIXTURE_BEING: 'Fixture'}, None),
        (['L'], 'labels_registry_invalid'), ({FIXTURE_BEING: 7}, 'labels_registry_invalid'),
        ({FIXTURE_BEING: ' '}, 'labels_registry_invalid'), ({FIXTURE_BEING: 'L\n'}, 'labels_registry_invalid'),
        ({FIXTURE_BEING: 'x' * 41}, 'labels_registry_invalid'),
        ({'dm:being:v1:' + 'n' * 43: 'L'}, 'labels_registry_invalid'),
        ({FIXTURE_BEING: 'Other'}, 'labels_display_name_duplicated'),
        ({FIXTURE_BEING: 'L', OTHER_BEING: 'l'}, 'labels_display_name_duplicated'))),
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
    entry_dir = Path(core_profile['inventory'][0]['entries'][1]['entry'])  # states/daimon-corecodex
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
        core_profile['inventory'][0]['entries'][1]['entry'] = 'daimon-corecodex'
        reason = 'entries[].entry must be an absolute path'
    else:
        real_entry = entry_dir / 'entry.json'
        value = json.loads(real_entry.read_text())
        value['dir'] = 'daimon-corecodex/core'
        real_entry.write_text(json.dumps(value))
        reason = 'entry.json dir must be an absolute path'
    profile_path = save_profile(core_profile, tmp_path)
    if where == 'entry':  # a shared input: the whole command is refused
        for command in (['collect', '--request-id', rid], ['ingress', '--request-id', rid], ['plan']):
            assert harvest.main([command[0], '--profile', profile_path, *command[1:]]) == 2, command
            assert reason in capsys.readouterr().err
    else:  # the pair's own path: that pair is held, never read around; the command goes on
        for command in (['collect', '--request-id', rid], ['ingress', '--request-id', rid]):
            assert harvest.main([command[0], '--profile', profile_path, *command[1:]]) == 4, command
            assert 'path_rejected:entry.json dir' in capsys.readouterr().out
        plan = harvest.plan(dict(core_profile, state_dir=str(tmp_path / 'fresh'), mode='dry-run'), now=NOW)
        assert 'path_rejected:entry.json dir' in held(plan, 'corecodex')
    assert pending_of(core_profile, asked) == rid
    assert not (Path(core_profile['state_dir']) / 'answers').exists()
    harvest.consolidate(core_profile, apply=True, runner=run) if where == 'entry-dir' else None
    assert harvest_rows(db) == []


BAD_PATHS = ('relative/x', '~/x', '~someone/x', '.', '')


def path_input_mutators(core_profile, tmp_path):
    """One way to give each path input of the harvest a bad value, and how the harvest is run."""
    profile = core_profile
    core = profile['inventory'][0]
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
        'profile inventory[].transcript_roots[]':
            set_profile(lambda p, bad: p['inventory'][0]['transcript_roots'].update(claude=[bad])),
        'profile inventory[].entries[].entry': set_profile(lambda p, bad: entry(0).update(entry=bad)),
        'profile inventory[].entries[].transcript_roots[]':
            set_profile(lambda p, bad: entry(0).update(transcript_roots=dict(claude=[bad]))),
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
        'entry.json adapters[] --state-dir':
            set_entry(agy_entry, lambda v, bad: v.update(adapters=dict(codex=dict(args=['--state-dir', bad])))),
        'binding pools[].database': set_binding,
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
        elif name.startswith('entry.json '):  # a pair's own path holds that pair only
            assert harvest.main(run) == 0, (name, bad)
            night = max((Path(profile['state_dir']) / 'nights').iterdir())  # tonight's, after the fixture's
            planned = json.loads((night / 'plan.json').read_text())
            source = 'agy' if 'adapter' in name else 'corecodex'
            assert f'path_rejected:{name}' in held(planned, source), (name, bad)
            assert held(planned, 'coreclaude') is None, name  # the other pairs are still decided on their own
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


# SabioFable rumbo on #140 (sabiofable-rumbo-dmk-140.md): the rule, not the case.
# Every reader opens the file it is named, literally: a name with `%`, `?`, `#` or `[...]` is never decoded as
# a URI, truncated at a query or fragment, or matched as a glob, even when the misread name exists beside it.

LITERAL_NAMES = ['a%20b', 'a?b', 'a#b', 'a[1]b']


def misreadings(name):
    """The names a reader that decoded, truncated or globbed `name` would open instead."""
    from urllib.parse import unquote
    found = {unquote(name), re.split(r'[?#]', name)[0], name.replace('?', 'X'), re.sub(r'\[(.)\]', r'\1', name)}
    found.discard(name)
    return sorted(found)


def emptied_codex_store(path):
    """A core store of the same conversation with no turns: read by mistake, CoreCodex has nothing to ask."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as con:
        con.executescript((FIXTURES / 'core-codex.sql').read_text())
        con.execute("DELETE FROM docs WHERE kind='turn'")
        con.commit()


def rewrite_entry(path, **changes):
    path.write_text(json.dumps(dict(json.loads(path.read_text()), **changes)))


@pytest.mark.parametrize('name', LITERAL_NAMES)
def test_the_core_store_named_is_the_store_read(core_profile, tmp_path, name):
    entry_dir = tmp_path / 'state' / 'daimon-corecodex'
    literal = entry_dir / name
    (entry_dir / 'core').rename(literal)
    rewrite_entry(entry_dir / 'entry.json', dir=str(literal))
    for decoy in misreadings(name):
        target = entry_dir / decoy
        emptied_codex_store(target if decoy == re.split(r'[?#]', name)[0] else target / 'core.sqlite')
    asked = codex_request(core_profile)
    assert asked['new_turns'] == 3
    oid = f"o-{asked['request_id'][:12]}"
    put_docs(literal / 'core.sqlite', harvest_original(asked['request_id']),
             *answering_turn(oid, ONE_PRACTICE.format('literal')))
    assert harvest.collect_answer(core_profile, asked['request_id'])['state'] == 'answered'


@pytest.mark.parametrize('name', LITERAL_NAMES)
def test_the_flag_store_named_is_the_flag_store_read(core_profile, tmp_path, name):
    flags = flag_path(tmp_path).parent
    literal = flags / name
    flag_path(tmp_path).rename(literal)
    for decoy in misreadings(name):
        make_flag_store(flags / decoy, [('100:1', 'old'), ('100:2', 'old'), ('100:3', 'old')])
    for entry in ('coreclaude', 'corecodex', 'coreagy'):
        rewrite_entry(tmp_path / 'state' / f'daimon-{entry}' / 'entry.json', flag_store=str(literal))
    assert asked_titles(harvest.plan(core_profile, now=NOW)) == ['CoreCodex', 'CoreClaude']


@pytest.mark.parametrize('name', LITERAL_NAMES)
def test_the_transcript_root_named_is_the_root_searched(core_profile, tmp_path, name):
    literal = tmp_path / 'claude' / name / 'projects'
    literal.parent.mkdir()
    (tmp_path / 'claude' / 'seat-b' / 'projects').rename(literal)
    for decoy in misreadings(name):  # newer than the real transcript: a globbed root would pick it
        write(tmp_path / 'claude' / decoy / 'projects' / '-ws' / f'{CLAUDE_NATIVE}.jsonl', '{}\n' * 9)
    core_profile['inventory'][0]['transcript_roots']['claude'] = [str(literal)]
    claude = next(r for r in harvest.plan(core_profile, now=NOW)['requests'] if r['title'] == 'CoreClaude')
    assert claude['transcript'] == str(literal / '-ws' / f'{CLAUDE_NATIVE}.jsonl')


@pytest.mark.parametrize('name', LITERAL_NAMES)
def test_the_entry_named_is_the_entry_read(core_profile, tmp_path, name):
    original = tmp_path / 'state' / 'daimon-corecodex' / 'entry.json'
    literal = write(tmp_path / 'entries' / name / 'entry.json', original.read_text())
    for decoy in misreadings(name):
        write(tmp_path / 'entries' / decoy / 'entry.json',
              json.dumps(dict(json.loads(original.read_text()), being='another-being')))
    core_profile['inventory'][0]['entries'][1] = dict(entry=str(literal.parent), name='corecodex', conversation='100:2')
    plan = harvest.plan(core_profile, now=NOW)
    assert 'CoreCodex' in asked_titles(plan) and not any('another-being' in n for n in plan['notes'])


@pytest.mark.parametrize('name', LITERAL_NAMES)
def test_the_profile_binding_and_registry_named_are_the_files_read(core_profile, tmp_path, capsys, name):
    files = tmp_path / 'named' / name
    files.mkdir(parents=True)
    dmk = core_profile['routing']['dmk']
    binding = files / 'binding.json'
    binding.write_text(Path(dmk['binding']).read_text())
    binding.chmod(0o600)
    (files / 'labels.json').write_text(Path(dmk['labels']).read_text())
    dmk.update(binding=str(binding), labels=str(files / 'labels.json'))
    for decoy in misreadings(name):
        other = tmp_path / 'named' / decoy
        other.mkdir()
        decoy_binding = json.loads(binding.read_text())
        decoy_binding.update(being_ref=OTHER_BEING, body_ref='claude:elsewhere:decoy')
        (other / 'binding.json').write_text(json.dumps(decoy_binding))
        (other / 'binding.json').chmod(0o600)
        (other / 'labels.json').write_text(registry({FIXTURE_BEING: 'decoy', OTHER_BEING: 'decoy'}))
        write(other / 'profile.json', json.dumps(dict(core_profile, state_dir=str(tmp_path / 'decoy-state'))))
    owner = harvest.pool_owner(core_profile)
    assert (owner['being'], owner['being_ref'], owner['host']) == ('fixture', FIXTURE_BEING, 'host')
    assert harvest.main(['plan', '--profile', save_profile(core_profile, files)]) == 0
    assert (Path(core_profile['state_dir']) / 'cursors.json').exists() and not (tmp_path / 'decoy-state').exists()


def gateway_like_store(path, conversations):
    """An old-engine store with recent turns for the same Telegram topics: it must never address anything."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as con:
        con.executescript('''
            CREATE TABLE sessions(id INTEGER PRIMARY KEY, session_title TEXT, busy INTEGER, chat_id INTEGER,
                                  thread_id INTEGER, codex_thread_id TEXT);
            CREATE TABLE turns(id INTEGER PRIMARY KEY, session_id INTEGER, status TEXT, error TEXT, created_at TEXT);
            CREATE TABLE bot_state(key TEXT PRIMARY KEY, value TEXT);''')
        for i, (key, title) in enumerate(conversations, 1):
            chat, thread = key.split(':')
            con.execute('INSERT INTO sessions VALUES (?,?,0,?,?,?)', (i, title, chat, thread, f'native-{i}'))
            con.executemany('INSERT INTO turns VALUES (?,?,?,NULL,?)',
                            [(i * 100 + n, i, 'completed', f'2026-12-04T0{n}:00:00+00:00') for n in range(1, 8)])
            con.execute('INSERT INTO bot_state VALUES (?,?)', (f'session_title_owner:{key}', title))
        con.commit()


def addressing(plan):
    return [(r['title'], r['destination'], r['session_id'], r['request_id']) for r in plan['requests']]


def test_with_two_core_topics_no_other_database_changes_the_addressee(core_profile, tmp_path):
    baseline = harvest.plan(core_profile, now=NOW)
    assert addressing(baseline) == [
        ('CoreCodex', '100:2', 'core:corecodex:100:2~1', harvest.request_id('fixture-being', 'core:corecodex:100:2~1', 8)),
        ('CoreClaude', '100:1', 'core:coreclaude:100:1~2', harvest.request_id('fixture-being', 'core:coreclaude:100:1~2', 12))]
    # Old-engine stores that know the same Topics (and an unrelated one, with more activity) everywhere the
    # harvest looks: beside the entries, in the core directories, in the flag directory and in the state dir.
    topics = [('100:1', 'CoreCodex'), ('100:2', 'CoreClaude'), ('100:7', 'Busier')]
    core_profile['state_dir'] = str(tmp_path / 'second-night')
    for where in [tmp_path / 'state' / 'daimon-corecodex' / 'gateway.sqlite',
                  tmp_path / 'state' / 'daimon-coreclaude' / 'core' / 'state.db',
                  flag_path(tmp_path).parent / 'gateway.sqlite',
                  Path(core_profile['state_dir']) / 'gateway.sqlite']:
        gateway_like_store(where, topics)
    core_profile['inventory'][0]['database'] = str(tmp_path / 'state' / 'daimon-corecodex' / 'gateway.sqlite')
    again = harvest.plan(core_profile, now=NOW)
    assert addressing(again) == addressing(baseline)
    assert again['skipped'] == baseline['skipped'] and set(again['sources']) == set(baseline['sources'])


@pytest.mark.parametrize('where', ['profile', 'inventory', 'entry'])
@pytest.mark.parametrize('key', harvest.RETIRED_KEYS)
def test_retired_gateway_addressing_is_refused_not_ignored(core_profile, tmp_path, where, key):
    target = {'profile': core_profile, 'inventory': core_profile['inventory'][0],
              'entry': core_profile['inventory'][0]['entries'][1]}[where]
    target[key] = {'database': '/srv/gateway.sqlite'} if key in ('destinations', 'selector') else ['General']
    with pytest.raises(ValueError, match='retired keys .* entry \\+ conversation pair'):
        harvest.load_profile(save_profile(core_profile, tmp_path))


@pytest.mark.parametrize('where', ['source', 'entry'])
def test_a_scalar_transcript_root_is_refused_at_load(core_profile, tmp_path, where):
    target = core_profile['inventory'][0] if where == 'source' else core_profile['inventory'][0]['entries'][1]
    target['transcript_roots'] = dict(claude=str(tmp_path / 'claude' / 'seat-b' / 'projects'))
    with pytest.raises(ValueError, match='list of absolute directories'):
        harvest.load_profile(save_profile(core_profile, tmp_path))


# SabioFable's rumbo on eligibility (sabiofable-rumbo-dmk-140-elegibilidad.md): eligibility is declared,
# sessions only answer. The deciding function receives no sessions.

def one_question(core_profile):
    """Two eligible core Topics, a budget of one: the plan picks 100:2."""
    core_profile['budget']['max_sessions_per_night'] = 1
    [asked] = harvest.plan(core_profile, now=NOW)['requests']
    assert (asked['title'], asked['destination']) == ('CoreCodex', '100:2')
    return asked


def conversation_body(tmp_path, entry='corecodex'):
    with closing(sqlite3.connect(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite')) as con:
        row = con.execute("SELECT body FROM docs WHERE kind='conversation'").fetchone()
    return json.loads(row[0]) if row else None


def put_conversation(tmp_path, body, entry='corecodex'):
    with closing(sqlite3.connect(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite')) as con:
        con.execute("DELETE FROM docs WHERE kind='conversation' AND id=?", (body['id'],))
        con.execute("INSERT INTO docs VALUES ('conversation', ?, ?)", (body['id'], json.dumps(body)))
        con.commit()


def drop_conversation_record(tmp_path, entry='corecodex'):
    with closing(sqlite3.connect(tmp_path / 'state' / f'daimon-{entry}' / 'core' / 'core.sqlite')) as con:
        con.execute("DELETE FROM docs WHERE kind='conversation'")
        con.commit()


def set_home(tmp_path, entry, key):
    path = tmp_path / 'state' / f'daimon-{entry}' / 'entry.json'
    value = json.loads(path.read_text())
    value['conversation']['id'] = key
    if key is None:  # absent, not null
        value['conversation'].pop('id')
    path.write_text(json.dumps(value))


def contradiction(core_profile, tmp_path, case):
    """Introduce one contradiction about the 100:2 pair; return a function that lifts it."""
    original = conversation_body(tmp_path)
    if case == 'unnamed':
        entries = core_profile['inventory'][0]['entries']
        spec = entries.pop(1)
        return lambda: entries.insert(1, spec)
    if case.startswith('home-'):  # its own conversation.id, not exactly the key
        value = {'home-empty': '', 'home-trailing-space': '100:2 ', 'home-other-format': '100-2',
                 'home-other-type': 1002, 'home-absent': None, 'home-differs': '100:9'}[case]
        set_home(tmp_path, 'corecodex', value)
        return lambda: set_home(tmp_path, 'corecodex', '100:2')
    if case.startswith('arbiter-'):
        value = {'arbiter-true': True, 'arbiter-string': 'false', 'arbiter-zero': 0, 'arbiter-null': None}.get(case)
        body = {k: v for k, v in original.items() if k != 'arbiter'}
        if case != 'arbiter-unstated':
            body['arbiter'] = value
        put_conversation(tmp_path, body)
        return lambda: put_conversation(tmp_path, original)
    if case in ('flag-other-case', 'flag-padded'):
        with closing(sqlite3.connect(flag_path(tmp_path))) as con:
            con.execute("UPDATE owners SET engine=? WHERE conversation='100:2'",
                        ('NEW' if case == 'flag-other-case' else 'new ',))
            con.commit()
        return lambda: set_owner(flag_path(tmp_path), '100:2', 'new')
    if case == 'record-id-mismatch':  # stored under 100:2, but the document is 100:7
        with closing(sqlite3.connect(core_store(core_profile))) as con:
            con.execute("UPDATE docs SET body=? WHERE kind='conversation' AND id='100:2'",
                        (json.dumps(dict(original, id='100:7')),))
            con.commit()
        return lambda: put_conversation(tmp_path, original)
    if case == 'record-missing':
        drop_conversation_record(tmp_path)
        return lambda: put_conversation(tmp_path, original)
    if case == 'flag-old':
        set_owner(flag_path(tmp_path), '100:2', 'old')
        return lambda: set_owner(flag_path(tmp_path), '100:2', 'new')
    if case == 'flag-unreadable':
        saved = flag_path(tmp_path).read_bytes()
        flag_path(tmp_path).write_bytes(b'not a database' * 100)
        return lambda: flag_path(tmp_path).write_bytes(saved)
    raise AssertionError(case)


CONTRADICTIONS = ['unnamed', 'home-differs', 'home-empty', 'home-trailing-space', 'home-other-format',
                  'home-other-type', 'home-absent', 'record-missing', 'record-id-mismatch', 'arbiter-true',
                  'arbiter-unstated', 'arbiter-string', 'arbiter-zero', 'arbiter-null', 'flag-old',
                  'flag-other-case', 'flag-padded', 'flag-unreadable']


@pytest.mark.parametrize('case', CONTRADICTIONS)
def test_each_contradiction_holds_at_plan_ingress_collect_and_consolidate(core_profile, tmp_path, capsys, case):
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = one_question(core_profile)
    rid = asked['request_id']
    put_docs(core_store(core_profile), harvest_original(rid),
             *answering_turn(f'o-{rid[:12]}', ONE_PRACTICE.format(f'one row for {case}')))
    lift = contradiction(core_profile, tmp_path, case)
    fresh = dict(core_profile, state_dir=str(tmp_path / 'fresh'), mode='dry-run')
    assert 'CoreCodex' not in asked_titles(harvest.plan(fresh, now=NOW))  # no question
    capsys.readouterr()
    assert harvest.main(['ingress', '--profile', save_profile(core_profile, tmp_path), '--request-id', rid]) == 4
    assert json.loads(capsys.readouterr().out)['state'] == 'held'
    found = harvest.collect_answer(core_profile, rid)
    assert found['state'] == 'held' and pending_of(core_profile, asked) == rid and harvest_rows(db) == []
    lift()
    assert harvest.collect_answer(core_profile, rid)['state'] == 'answered'
    lift = contradiction(core_profile, tmp_path, case)
    effects = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e['action'] for e in effects] == ['hold'] and harvest_rows(db) == []
    lift()  # lifted: the same answer, exactly one row, once
    harvest.consolidate(core_profile, apply=True, runner=run)
    harvest.consolidate(core_profile, apply=True, runner=run)
    [(title, _, _, raw, meta)] = harvest_rows(db)
    assert title == f'one row for {case}' and raw == f'one row for {case}' and json.loads(meta)['source_event_id'] == f'{rid}#1'


def session_variant(tmp_path, variant):
    """Replace CoreCodex's sessions of 100:2 (and their turns) by one of the shapes a store can be in."""
    store = tmp_path / 'state' / 'daimon-corecodex' / 'core' / 'core.sqlite'
    session = lambda sid, conv, state: ('session', dict(id=sid, conversation=conv, harness='codex',
                                                        native_session=CODEX_NATIVE, revision=1,
                                                        state=dict(state=state)))
    with closing(sqlite3.connect(store)) as con:
        con.execute("DELETE FROM docs WHERE kind IN ('session', 'turn')")
        con.commit()
    docs = {'none': [], 'other-conversation': [session('100:7~1', '100:7', 'open')],
            'opening': [session('100:2~1', '100:2', 'opening')],
            'archived': [session('100:2~1', '100:2', 'archived')],
            'two-active': [session('100:2~1', '100:2', 'open'), session('100:2~2', '100:2', 'open')]}[variant]
    if docs:
        put_docs(store, *docs)


@pytest.mark.parametrize('held', [False, True])
def test_the_decision_does_not_change_with_the_sessions(core_profile, tmp_path, held):
    if held:
        contradiction(core_profile, tmp_path, 'arbiter-true')
    fixed = harvest.eligibility(core_profile)
    assert (fixed['corecodex'] is None) is (not held)
    for variant in ['none', 'other-conversation', 'opening', 'archived', 'two-active']:
        session_variant(tmp_path, variant)
        assert harvest.eligibility(core_profile) == fixed, variant
        assert harvest.ineligibility(core_profile, 'core:corecodex:100:2~1', '100:2') == fixed['corecodex']
        plan = harvest.plan(dict(core_profile, state_dir=str(tmp_path / variant), mode='dry-run'), now=NOW)
        assert 'CoreCodex' not in asked_titles(plan)  # no session answers in any of these shapes
    assert harvest.decide.__code__.co_varnames[:2] == ('spec', 'being')  # one pair, and no sessions


def test_a_profile_without_pairs_is_refused_with_how_to_write_it(core_profile, tmp_path):
    del core_profile['inventory'][0]['entries'][1]['conversation']
    with pytest.raises(ValueError, match=r'names no conversation key; name each harvested Topic as an entry \+ '
                                         r'conversation pair .*"conversation": "<chat>:<thread>"'):
        harvest.load_profile(save_profile(core_profile, tmp_path))
    core_profile['inventory'][0]['entries'][1]['conversation'] = '100:1'
    with pytest.raises(ValueError, match='named twice'):
        harvest.load_profile(save_profile(core_profile, tmp_path))


def test_ingress_holds_while_another_request_is_outstanding_for_the_conversation(core_profile):
    asked = one_question(core_profile)
    cursors = Path(core_profile['state_dir']) / 'cursors.json'
    state = json.loads(cursors.read_text())
    state['sessions']['core:retired:100:2~0'] = dict(pending_request=dict(
        request_id='older-0-request', destination='100:2', through_turn=1, through_at='2026-12-01T00:00:00+00:00'))
    cursors.write_text(json.dumps(state))
    with pytest.raises(harvest.IneligibleRequest, match='another pending request'):
        harvest.ingress_item(core_profile, asked['request_id'])


def test_collect_and_plan_decode_only_the_named_pair(core_profile, tmp_path, monkeypatch):
    """SabioAstra on 8c85ad9: another Topic's turn and delivery in the same store never reach the decoder."""
    core_profile['inventory'][0]['entries'] = [e for e in core_profile['inventory'][0]['entries']
                                               if e['conversation'] == '100:2']
    marker = 'UNNAMED-TOPIC-MARKER-7f3a'
    store = core_store(core_profile)
    put_docs(store, ('conversation', dict(id='100:7', arbiter=False, revision=1)),
             ('session', dict(id='100:7~1', conversation='100:7', harness='codex', state=dict(state='archived'))),
             *answering_turn('o-other', marker, session='100:7~1', conversation='100:7'))
    asked = codex_request(core_profile)
    put_docs(store, harvest_original(asked['request_id']),
             *answering_turn(f"o-{asked['request_id'][:12]}", ONE_PRACTICE.format('named only')))
    decoded = []
    real = harvest.json.loads
    monkeypatch.setattr(harvest.json, 'loads', lambda text, *a, **k: (decoded.append(text), real(text, *a, **k))[1])
    harvest.plan(dict(core_profile, state_dir=str(tmp_path / 'fresh'), mode='dry-run'), now=NOW)
    found = harvest.collect_answer(core_profile, asked['request_id'])
    monkeypatch.undo()
    assert found['state'] == 'answered'
    assert decoded and not any(marker in str(text) or '100:7~1' in str(text) for text in decoded)


# Owner's decision after SabioAstra's pairs r2 (sabioastra-dmk-140-pairs-r2.md): decide() is monotonic.
# Each pair needs positive evidence from its own flag store; one lost entry.json holds every pair.

def own_flag_stores(tmp_path):
    """Each entry gets its own engine flag store, all agreeing at first (100:1..3 new)."""
    stores = {}
    for entry in ('coreclaude', 'corecodex', 'coreagy'):
        stores[entry] = make_flag_store(tmp_path / 'flags' / f'{entry}.sqlite',
                                        [('100:1', 'new'), ('100:2', 'new'), ('100:3', 'new')])
        rewrite_entry(tmp_path / 'state' / f'daimon-{entry}' / 'entry.json', flag_store=str(stores[entry]))
    return stores


def entry_json(tmp_path, entry):
    return tmp_path / 'state' / f'daimon-{entry}' / 'entry.json'


@pytest.mark.parametrize('case', ['own-flag-path-removed', 'own-store-has-no-row', 'only-a-foreign-entry-says-new'])
def test_only_the_pairs_own_flag_store_authorizes(core_profile, tmp_path, case):
    stores = own_flag_stores(tmp_path)
    codex = entry_json(tmp_path, 'corecodex')
    if case == 'own-flag-path-removed':  # the siblings' stores still say new
        codex.write_text(json.dumps({k: v for k, v in json.loads(codex.read_text()).items() if k != 'flag_store'}))
    elif case == 'own-store-has-no-row':  # no row: the old engine by default, whatever the siblings say
        set_owner(stores['corecodex'], '100:2', None)
    else:  # SabioAstra: CoreCodex names no flag store; the only one saying new is another being's entry's
        codex.write_text(json.dumps({k: v for k, v in json.loads(codex.read_text()).items() if k != 'flag_store'}))
        foreign_store = make_flag_store(tmp_path / 'flags' / 'foreign.sqlite', [('100:2', 'new')])
        foreign = make_entry(tmp_path / 'state', 'foreign', 'core-codex.sql', ('200:1', 'Foreign'), 'codex',
                             being='another-being', flag_store=foreign_store)
        core_profile['inventory'][0]['entries'] = [e for e in core_profile['inventory'][0]['entries']
                                                   if e['conversation'] == '100:2']
        core_profile['inventory'][0]['entries'].append(dict(entry=str(foreign), conversation='200:1'))
    decision = harvest.eligibility(core_profile)['corecodex']
    assert decision is not None
    assert 'CoreCodex' not in asked_titles(harvest.plan(dict(core_profile, mode='dry-run'), now=NOW))


# SabioFable's rumbo on pairs (sabiofable-rumbo-dmk-140-pares.md): a pair is decided by its own declarations
# only, each with an exact value; nothing another entry declares can hold or release it.

def sibling_mutations(tmp_path, entry, pair_key='100:2'):
    """Everything that belongs to another entry, changed one way at a time."""
    path = entry_json(tmp_path, entry)
    def store():
        return Path(json.loads(path.read_text())['dir']) / 'core.sqlite'
    def own_flags():
        return Path(json.loads(path.read_text())['flag_store'])
    def home(value):
        return lambda: set_home(tmp_path, entry, value)
    def home_equal_with_record():
        set_home(tmp_path, entry, pair_key)
        put_conversation(tmp_path, dict(id=pair_key, arbiter=False, revision=0), entry)
    return {
        'absent': lambda: path.unlink(),
        'unparseable': lambda: path.write_text('{"dir": '),
        'not an object': lambda: path.write_text('[]'),
        'empty home': home(''),
        'blank home': home(' '),
        'home without key': home(None),
        "home equal to the pair's": home_equal_with_record,
        "home equal to the pair's, padded": home(pair_key + ' '),
        'flag old': lambda: set_owner(own_flags(), pair_key, 'old'),
        'flag store removed': lambda: own_flags().unlink(),
        'flag store corrupt': lambda: own_flags().write_bytes(b'not a database' * 100),
        'store removed': lambda: store().unlink(),
        'store corrupt': lambda: store().write_bytes(b'not a database' * 100),
        'another being': lambda: rewrite_entry(path, being='another-being'),
    }


@pytest.mark.parametrize('pair_held', [False, True])
def test_a_pairs_decision_is_independent_of_every_other_entry(core_profile, tmp_path, pair_held):
    import shutil
    own_flag_stores(tmp_path)
    if pair_held:
        contradiction(core_profile, tmp_path, 'arbiter-true')
    fixed = harvest.eligibility(core_profile)['corecodex']
    assert (fixed is None) is (not pair_held)
    snapshot = tmp_path / 'snapshot'
    for part in ('state', 'flags'):
        shutil.copytree(tmp_path / part, snapshot / part)
    checked = 0
    for entry in ('coreclaude', 'coreagy'):
        for what, mutate in sibling_mutations(tmp_path, entry).items():
            mutate()
            assert harvest.eligibility(core_profile)['corecodex'] == fixed, (entry, what)
            assert harvest.ineligibility(core_profile, 'core:corecodex:100:2~1', '100:2') == fixed, (entry, what)
            for part in ('state', 'flags'):
                shutil.rmtree(tmp_path / part)
                shutil.copytree(snapshot / part, tmp_path / part)
            checked += 1
    assert checked == 2 * 14


@pytest.mark.parametrize('sibling_home', ['100:2', '', ' ', '100:2 ', None])
def test_pairs_r3_repro_corecodex_is_decided_the_same_and_coreclaude_is_held(core_profile, tmp_path, capsys,
                                                                            sibling_home):
    """SabioAstra pairs-r3: CoreClaude's conversation.id varies; CoreCodex's decision never does."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    own_flag_stores(tmp_path)
    asked = one_question(core_profile)
    rid = asked['request_id']
    put_docs(core_store(core_profile), harvest_original(rid),
             *answering_turn(f'o-{rid[:12]}', ONE_PRACTICE.format('corecodex')))
    put_conversation(tmp_path, dict(conversation_body(tmp_path), revision=0), 'coreclaude')
    set_home(tmp_path, 'coreclaude', sibling_home)
    put_conversation(tmp_path, dict(id='100:2', arbiter=False, revision=0), 'coreclaude')
    decisions = harvest.eligibility(core_profile)
    assert decisions['corecodex'] is None
    assert 'conversation.id is not exactly 100:1' in decisions['coreclaude']
    capsys.readouterr()
    assert harvest.main(['ingress', '--profile', save_profile(core_profile, tmp_path), '--request-id', rid]) == 0
    assert harvest.collect_answer(core_profile, rid)['state'] == 'answered'
    harvest.consolidate(core_profile, apply=True, runner=run)
    harvest.consolidate(core_profile, apply=True, runner=run)
    assert len(harvest_rows(db)) == 1


def test_a_broken_entry_json_holds_only_its_own_pair(core_profile, tmp_path):
    entry_json(tmp_path, 'coreclaude').write_text('{"dir": ')
    plan = harvest.plan(core_profile, now=NOW)
    assert asked_titles(plan) == ['CoreCodex']  # the others still harvest
    assert held(plan, 'coreclaude').startswith('held: unreadable')



# SabioAstra on the pairs redesign (sabioastra-dmk-140-pairs-redesign.md): decide() never raises. A rejected
# path or any error in one pair's own data holds that pair only; the healthy pair still writes exactly once.

def healthy_pair_writes_once(core_profile, tmp_path, capsys):
    """CoreCodex's question, answer and write go through while CoreClaude stays broken."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    return db, run


@pytest.mark.parametrize('field, bad', [('dir', ''), ('dir', '~/test'), ('flag_store', 'relative/flags.db'),
                                        ('adapter --state-dir', '.')])
def test_a_rejected_path_holds_only_its_own_pair(core_profile, tmp_path, capsys, field, bad):
    db, run = healthy_pair_writes_once(core_profile, tmp_path, capsys)
    asked = one_question(core_profile)
    rid = asked['request_id']
    put_docs(core_store(core_profile), harvest_original(rid),
             *answering_turn(f'o-{rid[:12]}', ONE_PRACTICE.format('the healthy pair')))
    sibling = entry_json(tmp_path, 'coreclaude')
    value = json.loads(sibling.read_text())
    if field == 'adapter --state-dir':
        value['adapter']['args'] = ['--state-dir', bad]
    else:
        value[field] = bad
    sibling.write_text(json.dumps(value))
    path = save_profile(core_profile, tmp_path)
    plan = harvest.plan(dict(core_profile, state_dir=str(tmp_path / 'fresh'), mode='dry-run'), now=NOW)
    assert 'CoreClaude' not in asked_titles(plan)  # zero questions for the broken pair
    assert f'path_rejected:entry.json {field}' in held(plan, 'coreclaude')
    capsys.readouterr()
    assert harvest.main(['plan', '--profile', path]) == 0
    assert harvest.main(['ingress', '--profile', path, '--request-id', rid]) == 0
    assert harvest.collect_answer(core_profile, rid)['state'] == 'answered'
    harvest.consolidate(core_profile, apply=True, runner=run)
    harvest.consolidate(core_profile, apply=True, runner=run)
    [(_, _, _, raw, _)] = harvest_rows(db)
    assert raw == 'the healthy pair'


class Boom(Exception):
    """Anything at all raised while one pair's own data is read."""


def inject(monkeypatch, step, error):
    """Make one read step of decide() raise, for CoreClaude (100:1) only."""
    mine = lambda value: 'daimon-coreclaude' in str(value)
    def wrap(name, when):
        real = getattr(harvest, name)
        def broken(*args, **kwargs):
            if when(*args, **kwargs):
                raise error
            return real(*args, **kwargs)
        monkeypatch.setattr(harvest, name, broken)
    if step == 'entry path':
        wrap('entry_file', lambda spec: spec.get('conversation') == '100:1')
    elif step == 'entry.json decode':
        real_loads = harvest.json.loads
        monkeypatch.setattr(harvest.json, 'loads', lambda text, *a, **k: (_ for _ in ()).throw(error)
                            if mine(text) and '"dir"' in str(text) else real_loads(text, *a, **k))
    elif step == 'entry.json shape':
        wrap('require', lambda value, *a: mine(value))
    elif step == 'entry.json paths':
        wrap('checked_entry', lambda entry: mine(entry))
    elif step == 'core store open':
        wrap('open_core_readonly', lambda path: mine(path))
    elif step == 'record decode':
        real_loads = harvest.json.loads
        monkeypatch.setattr(harvest.json, 'loads', lambda text, *a, **k: (_ for _ in ()).throw(error)
                            if '"id":"100:1"' in str(text) and '"arbiter"' in str(text) else real_loads(text, *a, **k))
    elif step == 'engine flag':
        wrap('ownership', lambda stores, key, cache: key == '100:1')


READ_STEPS = ['entry path', 'entry.json decode', 'entry.json shape', 'entry.json paths', 'core store open',
              'record decode', 'engine flag']


@pytest.mark.parametrize('error', [Boom('injected'), RecursionError('injected'), MemoryError('injected')],
                         ids=['exception', 'recursion', 'memory'])
@pytest.mark.parametrize('step', READ_STEPS)
def test_an_error_at_any_read_step_holds_only_that_pair(core_profile, tmp_path, capsys, monkeypatch, step, error):
    db, run = healthy_pair_writes_once(core_profile, tmp_path, capsys)
    asked = one_question(core_profile)
    rid = asked['request_id']
    put_docs(core_store(core_profile), harvest_original(rid),
             *answering_turn(f'o-{rid[:12]}', ONE_PRACTICE.format('the healthy pair')))
    inject(monkeypatch, step, error)
    assert 'unreadable' in harvest.decide(core_profile['inventory'][0]['entries'][0], 'fixture-being')
    plan = harvest.plan(dict(core_profile, state_dir=str(tmp_path / 'fresh'), mode='dry-run'), now=NOW)
    assert asked_titles(plan) == ['CoreCodex'] and held(plan, 'coreclaude')
    capsys.readouterr()
    assert harvest.main(['ingress', '--profile', save_profile(core_profile, tmp_path), '--request-id', rid]) == 0
    assert harvest.collect_answer(core_profile, rid)['state'] == 'answered'
    harvest.consolidate(core_profile, apply=True, runner=run)
    harvest.consolidate(core_profile, apply=True, runner=run)
    assert len(harvest_rows(db)) == 1


def test_a_harvested_title_says_what_the_memory_is_about():
    """Titles are what navigation and search show: the item's own title, or its text's first
    sentence cut at a word near 90 characters; session and request stay in the metadata."""
    assert 'title' in harvest.QUESTIONNAIRE and 'in the language of the text' in harvest.QUESTIONNAIRE
    item = lambda **extra: dict(kind='lesson', destination='dmk', why_durable='always', **extra)  # noqa: E731
    block = lambda *items: '<harvest>' + json.dumps(dict(items=list(items))) + '</harvest>'  # noqa: E731
    long = ('Verificar el resultado real antes de declarar terminado un trabajo evita repetir el mismo '
            'error durante semanas. Lo demás es detalle.')
    given, derived, technical, spaced = harvest.parse_answer(block(
        item(text=long, title='  Verificar el\nresultado real  '), item(text=long),
        item(text='Ask before acting on shared state.', title='`git push` #147 /srv/x/y.py --force'),
        item(text='One line.\nAnother line.')))
    assert given['title'] == 'Verificar el resultado real'
    assert derived['title'] == 'Verificar el resultado real antes de declarar terminado un trabajo evita repetir el mismo…'
    assert len(derived['title']) <= 91 and not derived['title'].startswith('Lesson from session')
    assert technical['title'] == 'Ask before acting on shared state'  # a technical title never stands
    assert spaced['title'] == 'One line'


def test_identity_is_the_source_event_whatever_the_title_or_a_later_correction(core_profile, tmp_path):
    """SabioAstra on #153: retries after a lost checkpoint duplicated when the record's title was
    corrected, when its content was corrected (revision 2), and an emoji title was held for
    ever. The writer decides by source_event_id, against the record's first revision; titles may
    repeat; the effect reports the title really stored."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = codex_request(core_profile)
    items = [dict(kind='lesson', destination='dmk', why_durable='it holds', text=t, title=title)
             for t, title in (('Check the real result. Once.', 'Check the real result'),
                              ('Check the real result. Twice.', 'Check the real result'),
                              ('Plant early.', '🌱'))]
    harvest.ingest(core_profile, asked['request_id'], '<harvest>' + json.dumps(dict(items=items)) + '</harvest>', now=NOW)
    first = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e.get('performed') for e in first if e['action'] == 'add-text'] == [True] * 3
    rows = harvest_rows(db)
    assert [r[0] for r in rows] == ['Check the real result', 'Check the real result', '🌱']
    answer_file = Path(core_profile['state_dir']) / 'answers' / f"{asked['request_id']}.json"
    # Later corrections: the first record's title, the second record's content (revision 2).
    for argv in (['update', f'--record-uid={rows[0][2]}', '--title=Verify before declaring done'],
                 ['update', f'--record-uid={rows[1][2]}', '--raw=Check the real result, corrected.']):
        run([sys.executable, '-B', memoryctl, *argv], check=True, capture_output=True, text=True)
    lose_checkpoint(answer_file)
    again = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e.get('performed') for e in again if e['action'] == 'add-text'] == [True] * 3
    assert len(harvest_rows(db)) == 3  # acknowledged, none written twice
    assert [e['title'] for e in again if e['action'] == 'add-text'][0] == 'Verify before declaring done'
    assert harvest_rows(db)[1][3] == 'Check the real result, corrected.'  # the correction stands


def test_a_write_v3_19_0_made_under_its_title_form_is_acknowledged(core_profile, tmp_path):
    """An answer accepted by v3.19.0 (items without a title) consolidates with a derived title; a
    record v3.19.0 already wrote for it under its old title form, checkpoint lost, is that write."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = codex_request(core_profile)
    harvest.ingest(core_profile, asked['request_id'], ONE_PRACTICE.format('Fresh old item. More.'), now=NOW)
    answer_file = Path(core_profile['state_dir']) / 'answers' / f"{asked['request_id']}.json"
    answer = json.loads(answer_file.read_text())
    answer['items'][0].pop('title')  # as v3.19.0 accepted it
    answer_file.write_text(json.dumps(answer))
    [effect] = [e for e in harvest.consolidate(core_profile) if e['action'] == 'add-text']
    assert effect['title'] == 'Fresh old item'
    old = [a for a in effect['argv'] if not a.startswith('--title=') and a != '--once']  # v3.19.0's write
    old[old.index('add-text') + 1:old.index('add-text') + 1] = ['--create-only', '--title',
                                                                f"Lesson from session x (2026-12-22) · request {asked['request_id']} #1"]
    run(old, check=True, capture_output=True, text=True)
    effects = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [(e.get('performed'), e['title']) for e in effects if e['action'] == 'add-text'] == [
        (True, f"Lesson from session x (2026-12-22) · request {asked['request_id']} #1")]
    assert len(harvest_rows(db)) == 1


def test_one_failing_write_does_not_stop_the_others(core_profile, tmp_path):
    """A writer failure on one item holds that item, pending, and the others are written."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = codex_request(core_profile)
    items = [dict(kind='lesson', destination='dmk', why_durable='it holds', text=t) for t in ('First one.', 'Second one.')]
    harvest.ingest(core_profile, asked['request_id'], '<harvest>' + json.dumps(dict(items=items)) + '</harvest>', now=NOW)

    def failing(argv, **kw):
        if 'First one.' in ' '.join(argv):
            raise subprocess.CalledProcessError(2, argv, stderr='usage: memoryctl.py\nwriter refused\n')
        return run(argv, **kw)
    effects = [e for e in harvest.consolidate(core_profile, apply=True, runner=failing) if e['action'] != 'append-log']
    assert [(e['action'], e.get('performed')) for e in effects] == [('hold', None), ('add-text', True)]
    assert 'writer refused' in effects[0]['reason'] and 'stays pending' in effects[0]['reason']
    assert json.loads((Path(core_profile['state_dir']) / 'answers' / f"{asked['request_id']}.json").read_text())['consolidated'] == [1]
    later = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e.get('performed') for e in later if e['action'] == 'add-text'] == [True]
    assert sorted(r[0] for r in harvest_rows(db)) == ['First one', 'Second one']


def test_a_title_starting_with_a_dash_is_written(core_profile, tmp_path):
    """`-Escuchar` was read by the writer as an option and stopped the whole harvest."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = codex_request(core_profile)
    items = [dict(kind='lesson', destination='dmk', why_durable='it holds', text=t, title=title)
             for t, title in (('Listen first.', '-Escuchar'), ('Then answer.', 'Then answer'))]
    harvest.ingest(core_profile, asked['request_id'], '<harvest>' + json.dumps(dict(items=items)) + '</harvest>', now=NOW)
    effects = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e.get('performed') for e in effects if e['action'] == 'add-text'] == [True, True]
    assert [r[0] for r in harvest_rows(db)] == ['-Escuchar', 'Then answer']


def test_a_control_character_never_stops_the_batch(core_profile, tmp_path):
    """SabioAstra on #153 (5001c2b4): a NUL in a title raised ValueError building the writer's
    process and stopped every item. Control characters are removed when the answer is accepted;
    an answer accepted earlier with one holds only that item, and the others are written."""
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    asked = codex_request(core_profile)
    items = [dict(kind='lesson', destination='dmk', why_durable='it holds', text=t, title=title)
             for t, title in (('Listen\u0000 first.', 'Lis\u0000ten\u0007'), ('Then answer.', 'Then answer'),
                              ('Rest well.', 'Rest well'))]
    harvest.ingest(core_profile, asked['request_id'], '<harvest>' + json.dumps(dict(items=items)) + '</harvest>', now=NOW)
    answer_file = Path(core_profile['state_dir']) / 'answers' / f"{asked['request_id']}.json"
    answer = json.loads(answer_file.read_text())
    assert [i['title'] for i in answer['items']] == ['Listen', 'Then answer', 'Rest well']
    answer['items'][1]['title'] = 'Then\u0000answer'  # as an earlier reader accepted it
    answer_file.write_text(json.dumps(answer))
    effects = [e for e in harvest.consolidate(core_profile, apply=True, runner=run) if e['action'] != 'append-log']
    assert [(e['action'], e.get('performed')) for e in effects] == [('add-text', True), ('hold', None), ('add-text', True)]
    assert 'stays pending' in effects[1]['reason']
    assert [r[0] for r in harvest_rows(db)] == ['Listen', 'Rest well'] and harvest_rows(db)[0][3] == 'Listen first.'
