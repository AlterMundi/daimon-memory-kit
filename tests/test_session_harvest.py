"""Sleep-window session harvest: planning, idempotent deltas, ingestion and routing."""
import datetime as dt
import json
import sqlite3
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
    assert set(asked) == {'General', 'Refactor'}
    assert asked['General']['new_turns'] == 2  # the failed turn is not learning evidence
    assert asked['Refactor']['busy_now'] is True  # still planned; the Gateway hold waits for idle
    assert asked['General']['since'] == '2026-11-28T07:00:00+00:00'  # first harvest: last 7 days only
    reasons = {s['title']: s['reason'] for s in plan['skipped']}
    assert 'excluded' in reasons['SabioGPT'] and 'excluded' in reasons['Sueño']
    assert 'only 1 new turn' in reasons['Lonely']
    assert 'Quiet' not in reasons  # no activity, nothing to say
    report = (Path(profile['state_dir']) / 'nights' / '2026-12-05' / 'report.md').read_text()
    assert 'General' in report and 'held until idle' in report and 'tribal knowledge' in report


def test_same_delta_is_asked_once_and_new_activity_gets_a_new_request(profile):
    first = harvest.plan(profile, now=NOW)
    general = next(r for r in first['requests'] if r['title'] == 'General')
    again = harvest.plan(profile, now=NOW)
    assert 'General' not in {r['title'] for r in again['requests']}
    assert any(s['title'] == 'General' and 'already asked' in s['reason'] for s in again['skipped'])
    assert general['request_id'] == harvest.request_id('fixture-being', 1, 11)

    harvest.ingest(profile, general['request_id'], (FIXTURES / 'answer-general.md').read_text(), now=NOW)
    with sqlite3.connect(profile['inventory']['database']) as con:
        con.executemany('INSERT INTO turns VALUES (?,?,?,?,?)', [
            (13, 1, 'completed', None, '2026-12-05T05:00:00+00:00'),
            (14, 1, 'completed', None, '2026-12-05T06:00:00+00:00')])
    later = harvest.plan(profile, now=NOW + dt.timedelta(days=1))
    follow_up = next(r for r in later['requests'] if r['title'] == 'General')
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
    assert {r['title']: r['new_turns'] for r in plan['requests']}['General'] == 2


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
    general = next(r for r in plan['requests'] if r['title'] == 'General')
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
    general = next(r for r in plan['requests'] if r['title'] == 'General')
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
    general = next(r for r in plan['requests'] if r['title'] == 'General')
    for raw in ('I learned a lot.',
                '<harvest>{"items":[{"kind":"gossip","text":"x","destination":"dmk"}]}</harvest>',
                '<harvest>{"items":[{"kind":"practice","text":"x","destination":"skill_change"}]}</harvest>'):
        with pytest.raises(ValueError):
            harvest.ingest(profile, general['request_id'], raw, now=NOW)
    cursor = harvest.load_cursors(Path(profile['state_dir']) / 'cursors.json')['sessions']['1']
    assert cursor['pending_request']['request_id'] == general['request_id']
    assert 'through_turn' not in cursor
