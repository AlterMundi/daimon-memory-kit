"""The DMK boundary of the harvest (docs/session-harvest.md, "What goes to DMK").

DMK keeps what shapes the being's experience as a whole: people and relationships, lived
experiences and places, lessons that generalize, celebrated milestones, and ideas at their first
appearance with their context. Project decisions, state, commands, routes and traps go to the
Topic's own project record (`project`), never to DMK."""
import datetime as dt
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import session_harvest as harvest
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    NOW, core_profile, harvest_rows, profile, real_pool)


def answer(*items):
    return '<harvest>' + json.dumps(dict(items=list(items))) + '</harvest>'


def item(kind='lesson', text='Ask the person who lived it before rewriting their story.', destination='dmk', **more):
    return dict(kind=kind, text=text, destination=destination, **more)


DURABLE = dict(why_durable='it holds with any person, in any project')


def accepted(profile, raw, *, title='CoreCodex', plan=None):
    plan = plan or harvest.plan(profile, now=NOW)
    request = next(r for r in plan['requests'] if r['title'] == title)
    harvest.ingest(profile, request['request_id'], raw, now=NOW)
    return request


@pytest.fixture
def pool(core_profile, tmp_path):
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk'].update(memoryctl=memoryctl)
    return db, run


def test_the_questionnaire_scopes_dmk_and_sends_project_knowledge_to_the_project():
    text = harvest.QUESTIONNAIRE.format(being='B', since='then')
    assert "does this shape the being's experience as a whole, or is it a milestone or first idea" in text
    assert 'worth remembering across projects? If not, it is not DMK.' in text
    for kind in ('milestone', 'first_idea', 'people', 'lesson', 'experience'):
        assert f'- {kind}:' in text
    assert 'Project decisions, state, commands, routes, paths, traps, indexing, deployment, CI and status are never\nDMK' in text
    assert 'kind\n"project" and destination "project"' in text
    assert 'Operational knowledge and traps' not in text and 'operational' not in text
    assert '"why_durable"' in text and '"context"' in text and 'dmk|project|' in text


@pytest.mark.parametrize('kind', ['operational', 'project'])
def test_operational_and_project_knowledge_never_routes_to_dmk(kind):
    [parsed] = harvest.parse_answer(answer(item(kind=kind, text='Restart the relay after a deploy.', **DURABLE)))
    assert (parsed['kind'], parsed['destination']) == ('project', 'project')


def test_the_project_destination_lists_items_under_their_topic_and_writes_nothing_to_dmk(core_profile, pool):
    db, run = pool
    accepted(core_profile, answer(item(kind='project', text='The relay keeps its queue in the core store.',
                                       destination='project')))
    effects = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [(e['action'], e['topic'], e.get('performed')) for e in effects] == [('project-note', '100:2', True)]
    assert harvest_rows(db) == []
    notes = Path(core_profile['state_dir']) / 'project-notes' / '100_2.md'
    assert 'The relay keeps its queue in the core store.' in notes.read_text()
    harvest.consolidate(core_profile, apply=True, runner=run)  # replay: listed once
    assert notes.read_text().count('The relay keeps its queue') == 1
    report = harvest.night_report(harvest.plan(core_profile, now=NOW + dt.timedelta(days=1)), core_profile)
    assert '## Project notes, by Topic' in report and '### 100_2' in report and 'queue in the core store' in report


@pytest.mark.parametrize('why', [None, '', '   '])
def test_a_dmk_item_without_why_durable_is_held_as_project(core_profile, pool, why):
    db, run = pool
    extra = {} if why is None else dict(why_durable=why)
    accepted(core_profile, answer(item(**extra)))
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert effect['action'] == 'project-note' and 'why_durable' in effect['held_from_dmk']
    assert harvest_rows(db) == []


def test_a_first_idea_needs_its_context_and_keeps_it_in_memory(core_profile, pool):
    db, run = pool
    plan = harvest.plan(core_profile, now=NOW)
    accepted(core_profile, answer(item(kind='first_idea', text='A garden that remembers who planted each row.',
                                       **DURABLE)), plan=plan)
    [held] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert held['action'] == 'project-note' and 'context' in held['held_from_dmk']
    accepted(core_profile, answer(item(kind='first_idea', text='A garden that remembers who planted each row.',
                                       context='It came up on a walk with a neighbour; it connects to the seed bank.',
                                       **DURABLE)), plan=plan, title='CoreClaude')
    [written] = [e for e in harvest.consolidate(core_profile, apply=True, runner=run) if e['action'] == 'add-text']
    [(_, _, _, raw, meta)] = harvest_rows(db)
    assert raw.startswith('A garden that remembers') and 'Context: It came up on a walk' in raw
    assert 'why_durable:it holds with any person, in any project' in json.loads(meta)['evidence']


@pytest.mark.parametrize('text, held', [
    ('Run `systemctl --user restart relay` then check /var/lib/relay/queue.db for PR #142', True),
    ('Fixed in a1b2c3d4 and 9f8e7d6c5b via scripts/memoryctl.py --create-only', True),
    ('Ask the person who lived it before rewriting their story.', False),
    ('The first time we met in person, at the lab in /srv, felt like a beginning.', False),
    ('We celebrated release 3.14 together after PR #138 merged: months of shared work.', False),
])
def test_text_dominated_by_paths_commands_references_or_hashes_is_held(text, held):
    reason = harvest.dmk_scope_hold(dict(kind='lesson', text=text, **DURABLE))
    assert bool(reason) is held, (text, reason, harvest.technical_words(text))


def test_the_questionnaire_asks_the_topic_to_check_memory_and_declare_redundancy():
    text = harvest.QUESTIONNAIRE.format(being='B', since='then')
    assert 'Check memory with dmk_recall' in text and '"already_in"' in text and '"corrects"' in text
    assert 'a correction is always kept' in text


UID = '0f8e2c4a-6b1d-4e3f-9a7c-5d2b8e1f4a60'
MARA = 'Mara autorizó compartir las fotos del encuentro con el equipo.'
MARA_NOT = 'Mara no autorizó compartir las fotos del encuentro con el equipo.'


def test_the_two_mara_sentences_give_two_records_the_second_a_correction(core_profile, pool):
    db, run = pool
    plan = harvest.plan(core_profile, now=NOW)
    accepted(core_profile, answer(item(kind='people', text=MARA, **DURABLE)), plan=plan)
    harvest.consolidate(core_profile, apply=True, runner=run)
    [(_, _, uid, _, _)] = harvest_rows(db)
    accepted(core_profile, answer(item(kind='people', text=MARA_NOT, corrects=f'{MARA} ({uid})', **DURABLE)),
             plan=plan, title='CoreClaude')
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert effect['action'] == 'add-text' and effect['performed'] and 'possible_duplicate' not in effect
    first, second = harvest_rows(db)
    assert first[3] == MARA and second[3].startswith(MARA_NOT) and f'Corrects: {MARA} ({uid})' in second[3]
    with closing(sqlite3.connect(db)) as con:
        [(tags,)] = con.execute('SELECT tags_json FROM chapters WHERE record_uid = ?', (second[2],)).fetchall()
    assert 'correction' in json.loads(tags)


def test_no_item_is_dropped_for_being_similar_the_report_only_notes_it(core_profile, pool):
    db, run = pool
    plan = harvest.plan(core_profile, now=NOW)
    text = 'Ask the person who lived an experience before rewriting their story about it.'
    accepted(core_profile, answer(item(text=text, **DURABLE)), plan=plan)
    harvest.consolidate(core_profile, apply=True, runner=run)
    [(_, _, uid, _, _)] = harvest_rows(db)
    accepted(core_profile, answer(
        item(text='Before rewriting their story about it, ask the person who lived the experience.', **DURABLE),
        item(text=MARA_NOT, kind='people', **DURABLE)), plan=plan, title='CoreClaude')
    effects = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [(e['action'], e.get('performed')) for e in effects] == [('add-text', True)] * 2
    assert effects[0]['possible_duplicate'] == uid and effects[0]['note'] == f'possible duplicate of {uid}'
    assert 'possible_duplicate' not in effects[1]
    assert len(harvest_rows(db)) == 3
    assert harvest.consolidate(core_profile, apply=True, runner=run) == []


def test_already_in_is_kept_on_the_record_and_skips_the_note(core_profile, pool):
    db, run = pool
    accepted(core_profile, answer(item(already_in=UID, **DURABLE)))
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert effect['performed'] and 'possible_duplicate' not in effect
    [(_, _, _, raw, meta)] = harvest_rows(db)
    assert f'Already in: {UID}' in raw and f'already_in:{UID}' in json.loads(meta)['evidence']


def test_an_item_s_own_earlier_write_is_not_its_possible_duplicate(core_profile, pool):
    """A retry after a lost checkpoint acknowledges its own write and names no duplicate."""
    db, run = pool
    request = accepted(core_profile, answer(item(**DURABLE)))
    harvest.consolidate(core_profile, apply=True, runner=run)
    path = Path(core_profile['state_dir']) / 'answers' / f"{request['request_id']}.json"
    saved = json.loads(path.read_text())
    saved['consolidated'] = []
    path.write_text(json.dumps(saved))
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert effect['action'] == 'add-text' and effect['performed'] and len(harvest_rows(db)) == 1
    assert 'possible_duplicate' not in effect


def test_a_duplicate_check_that_cannot_run_still_writes_the_item(core_profile, pool):
    db, run = pool
    accepted(core_profile, answer(item(**DURABLE)))

    def runner(argv, **kw):
        if 'search' in argv:
            raise OSError('the search is unavailable')
        return run(argv, **kw)
    [effect] = harvest.consolidate(core_profile, apply=True, runner=runner)
    assert effect['performed'] and 'could not run' in effect['possible_duplicate_check']
    assert len(harvest_rows(db)) == 1


@pytest.mark.parametrize('field', ['context', 'corrects', 'why_durable'])
def test_every_written_field_is_checked_for_technical_content(field):
    technical = 'see /srv/app/plan.md and scripts/run.sh --force for PR #142 at a1b2c3d4e5'
    fields = dict(why_durable='it holds in every project', context='It came up on a walk.')
    fields[field] = technical
    reason = harvest.dmk_scope_hold(dict(kind='first_idea', text='Guardar el plan', **fields))
    assert reason and reason.startswith(field)


def test_a_held_item_keeps_every_field_in_its_project_note(core_profile, pool):
    db, run = pool
    context = 'see /srv/app/plan.md and scripts/run.sh --force for PR #142 at a1b2c3d4e5'
    accepted(core_profile, answer(item(kind='first_idea', text='Guardar el plan', context=context,
                                       corrects='the plan lived only in chat', **DURABLE)))
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert effect['action'] == 'project-note' and effect['held_from_dmk'].startswith('context')
    assert harvest_rows(db) == []
    line = (Path(core_profile['state_dir']) / 'project-notes' / '100_2.md').read_text()
    assert f'context: {context}' in line and 'corrects: the plan lived only in chat' in line
    assert f"why_durable: {DURABLE['why_durable']}" in line


def test_a_project_note_is_create_only_by_request_and_item(core_profile, pool):
    db, run = pool
    request = accepted(core_profile, answer(item(kind='project', text='The relay keeps its queue in the core store.',
                                                 destination='project')))
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run)
    key = f"[harvest {request['request_id']}#1]"
    notes = Path(core_profile['state_dir']) / 'project-notes' / '100_2.md'
    assert effect['key'] == key and notes.read_text().rstrip('\n').endswith(key)
    path = Path(core_profile['state_dir']) / 'answers' / f"{request['request_id']}.json"
    saved = json.loads(path.read_text())
    saved['consolidated'] = []  # cut between the effect and its note
    path.write_text(json.dumps(saved))
    [again] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert again['performed'] and notes.read_text().count(key) == 1
    path.write_text(json.dumps(saved))
    notes.write_text(notes.read_text().replace('core store', 'other store'))
    [divergent] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert divergent['action'] == 'hold' and key in divergent['reason'] and notes.read_text().count(key) == 1


def test_the_questionnaire_asks_the_topic_to_update_its_own_project_record():
    text = harvest.QUESTIONNAIRE.format(being='B', since='then')
    assert 'bring your project\'s own record up to date' in text and '"project_updates"' in text
    assert '"nothing to update"' in text and 'never writes project files' in text
    assert '"project_updates":[{"where":"...","what":"...","items":[1]}]' in text


@pytest.mark.parametrize('block, expected', [
    ({'items': []}, None),
    ({'items': [], 'project_updates': 'nothing to update'}, []),
    ({'items': [], 'project_updates': []}, []),
    ({'items': [], 'project_updates': [{'where': 'docs/plan.md', 'what': 'state after the deploy', 'items': [1]}]},
     [{'where': 'docs/plan.md', 'what': 'state after the deploy', 'items': [1]}]),
    ({'items': [], 'project_updates': [{'where': 'goal record', 'what': 'token ghp_' + 'a' * 30}]},
     [{'where': 'goal record', 'what': 'token [withheld secret]'}]),
])
def test_project_updates_are_parsed_verbatim(block, expected):
    assert harvest.parse_project_updates('<harvest>' + json.dumps(block) + '</harvest>') == expected


@pytest.mark.parametrize('updates', ['later', [{'where': 'docs'}], [{'where': 'a', 'what': 'b', 'items': ['1']}]])
def test_malformed_project_updates_are_refused(updates):
    with pytest.raises(ValueError):
        harvest.parse_project_updates('<harvest>' + json.dumps(dict(items=[], project_updates=updates)) + '</harvest>')


def test_project_updates_are_recorded_and_unfiled_project_items_are_flagged(core_profile, pool):
    db, run = pool
    plan = harvest.plan(core_profile, now=NOW)
    filed = item(kind='project', text='The relay keeps its queue in the core store.', destination='project')
    unfiled = item(kind='project', text='Deploys need the relay drained first.', destination='project')
    raw = ('<harvest>' + json.dumps(dict(items=[filed, unfiled, item(**DURABLE)], project_updates=[
        dict(where='docs/relay.md', what='queue location', items=[1])])) + '</harvest>')
    request = accepted(core_profile, raw, plan=plan)
    accepted(core_profile, answer(item(**DURABLE)), plan=plan, title='CoreClaude')  # no project items, no updates
    saved = json.loads((Path(core_profile['state_dir']) / 'answers' / f"{request['request_id']}.json").read_text())
    assert saved['project_updates'] == [dict(where='docs/relay.md', what='queue location', items=[1])]
    assert harvest.unfiled_project_items(saved) == [2]
    report = harvest.night_report(harvest.plan(core_profile, now=NOW + dt.timedelta(days=1)), core_profile)
    section = report.split('## Project updates, by Topic')[1].split('## Questionnaire')[0]
    assert '- docs/relay.md: queue location (items 1)' in section
    assert '- project item not filed: #2 Deploys need the relay drained first.' in section
    assert 'not filed: #1' not in section and section.count('### ') == 1


def test_project_items_without_any_update_are_all_flagged(core_profile, pool):
    accepted(core_profile, answer(item(kind='project', text='The relay keeps its queue in the core store.',
                                       destination='project')))
    report = harvest.night_report(harvest.plan(core_profile, now=NOW + dt.timedelta(days=1)), core_profile)
    assert '- project item not filed: #1 The relay keeps its queue in the core store.' in report


@pytest.mark.parametrize('updates', ['later', [{'where': 'docs'}], [{'where': 'a', 'what': 'b', 'items': ['1']}]])
def test_malformed_project_updates_are_treated_as_absent_and_flagged(core_profile, pool, updates):
    db, run = pool
    project = item(kind='project', text='Deploys need the relay drained first.', destination='project')
    raw = '<harvest>' + json.dumps(dict(items=[item(**DURABLE), project], project_updates=updates)) + '</harvest>'
    request = accepted(core_profile, raw)
    saved = json.loads((Path(core_profile['state_dir']) / 'answers' / f"{request['request_id']}.json").read_text())
    assert 'project_updates' not in saved and saved['project_updates_malformed']
    effects = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [e['action'] for e in effects] == ['add-text', 'project-note'] and len(harvest_rows(db)) == 1
    report = harvest.night_report(harvest.plan(core_profile, now=NOW + dt.timedelta(days=1)), core_profile)
    assert f"- project_updates malformed: {saved['project_updates_malformed']}" in report
    assert '- project item not filed: #2 Deploys need the relay drained first.' in report


TECHNICAL = 'see /srv/app/plan.md and scripts/run.sh --force for PR #142 at a1b2c3d4e5'


def test_already_in_must_be_a_record_uid_or_the_item_stays_out_of_dmk(core_profile, pool):
    db, run = pool
    accepted(core_profile, answer(item(already_in=TECHNICAL, **DURABLE)))
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert effect['action'] == 'project-note' and 'already_in' in effect['held_from_dmk']
    assert harvest_rows(db) == []
    notes = (Path(core_profile['state_dir']) / 'project-notes' / '100_2.md').read_text()
    assert f'already_in: {TECHNICAL}' in notes  # the material is kept, outside DMK


def test_a_multiline_project_note_replays_as_its_own_write(core_profile, pool):
    db, run = pool
    request = accepted(core_profile, answer(item(kind='project', text='one\ntwo', destination='project',
                                                 context='first line\nsecond line')))
    harvest.consolidate(core_profile, apply=True, runner=run)
    path = Path(core_profile['state_dir']) / 'answers' / f"{request['request_id']}.json"
    saved = json.loads(path.read_text())
    saved['consolidated'] = []  # the checkpoint is lost after the write
    path.write_text(json.dumps(saved))
    [again] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert again['action'] == 'project-note' and again['performed']
    notes = (Path(core_profile['state_dir']) / 'project-notes' / '100_2.md').read_text()
    key = f"[harvest {request['request_id']}#1]"
    [line] = [line for line in notes.splitlines() if key in line]
    assert 'one\\ntwo' in line and 'first line\\nsecond line' in line and notes.count(key) == 1


def test_items_routed_to_project_by_the_boundary_are_reported_unfiled_too():
    answer_record = dict(items=[
        dict(kind='project', destination='project', text='a project item'),
        dict(kind='lesson', destination='dmk', text='a durable lesson', **DURABLE),
        dict(kind='first_idea', destination='dmk', text='Guardar el plan', context=TECHNICAL, **DURABLE)])
    assert harvest.unfiled_project_items(answer_record) == [1, 3]


def test_stop_placed_during_the_duplicate_search_holds_the_write(core_profile, pool, tmp_path):
    db, run = pool
    accepted(core_profile, answer(item(**DURABLE)))
    stop = tmp_path / 'STOP'

    def runner(argv, **kw):
        done = run(argv, **kw)
        if 'search' in argv:
            stop.touch()  # STOP arrives as the search returns
        return done

    def guard(effect):
        return 'STOP is present' if stop.exists() else None
    [held] = harvest.consolidate(core_profile, apply=True, runner=runner, before_effect=guard)
    assert held['halted'] and harvest_rows(db) == []
    stop.unlink()
    harvest.consolidate(core_profile, apply=True, runner=run, before_effect=guard)
    harvest.consolidate(core_profile, apply=True, runner=run, before_effect=guard)
    assert len(harvest_rows(db)) == 1


LINE_BREAKS = ['\n', '\r', '\r\n', '\v', '\f', '\x1c', '\x1d', '\x1e', '\x85', ' ', ' ']


@pytest.mark.parametrize('brk', LINE_BREAKS)
def test_one_line_escapes_every_line_boundary_python_splits_on(brk):
    encoded = harvest.one_line(f'one{brk}two\\three')
    assert len(f'- {encoded} [key]\n'.splitlines()) == 1 and encoded.startswith('one\\') and '\\\\three' in encoded


@pytest.mark.parametrize('brk', [' ', ' ', '\x85'])
def test_a_project_note_with_a_unicode_line_separator_replays_as_its_own_write(core_profile, pool, brk):
    db, run = pool
    request = accepted(core_profile, answer(item(kind='project', text=f'one{brk}two', destination='project')))
    harvest.consolidate(core_profile, apply=True, runner=run)
    path = Path(core_profile['state_dir']) / 'answers' / f"{request['request_id']}.json"
    saved = json.loads(path.read_text())
    saved['consolidated'] = []  # the checkpoint is lost after the write
    path.write_text(json.dumps(saved))
    [again] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert again['action'] == 'project-note' and again['performed']
    notes = (Path(core_profile['state_dir']) / 'project-notes' / '100_2.md').read_text(encoding='utf-8')
    assert notes.count(f"[harvest {request['request_id']}#1]") == 1 and brk not in notes


def test_already_in_refuses_the_nil_uuid(core_profile, pool):
    db, run = pool
    accepted(core_profile, answer(item(already_in='00000000-0000-0000-0000-000000000000', **DURABLE)))
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run)
    assert effect['action'] == 'project-note' and 'already_in' in effect['held_from_dmk']
    assert harvest_rows(db) == []
