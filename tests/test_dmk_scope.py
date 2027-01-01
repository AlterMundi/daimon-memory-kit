"""The DMK boundary of the harvest (docs/session-harvest.md, "What goes to DMK").

DMK keeps what shapes the being's experience as a whole: people and relationships, lived
experiences and places, lessons that generalize, celebrated milestones, and ideas at their first
appearance with their context. Project decisions, state, commands, routes and traps go to the
Topic's own project record (`project`), never to DMK."""
import datetime as dt
import json
import sqlite3
import subprocess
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


@pytest.mark.parametrize('place', ['skill_change', 'new_skill', 'context', 'experiment'])
def test_a_kind_that_repeats_its_destination_does_not_lose_the_answer(place):
    first, second = harvest.parse_answer(answer(item(**DURABLE), item(kind=place, destination=place, target='a skill')))
    assert (first['kind'], first['destination']) == ('lesson', 'dmk')
    assert (second['kind'], second['destination']) == ('project', place)
    with pytest.raises(ValueError, match='kind or destination'):
        harvest.parse_answer(answer(item(kind=place, destination='dmk')))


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


LIVED = 'Ask the person who lived an experience before rewriting their story about it.'
AGAIN = 'Before rewriting their story about it, ask the person who lived the experience.'


def twice(core_profile, run, *, first):
    """LIVED is in memory; CoreClaude's answer tells it again (AGAIN) beside something new. The answer is
    the one to its session's first question, or a later one. Returns (LIVED's record, the request)."""
    plan = harvest.plan(core_profile, now=NOW)
    accepted(core_profile, answer(item(text=LIVED, **DURABLE)), plan=plan)
    [written] = harvest.consolidate(core_profile, apply=True, runner=run)
    request = accepted(core_profile, answer(item(text=AGAIN, **DURABLE), item(text=MARA_NOT, kind='people', **DURABLE)),
                       plan=plan, title='CoreClaude')['request_id']
    path = Path(core_profile['state_dir']) / 'answers' / f'{request}.json'
    saved = json.loads(path.read_text())
    assert saved['first'] is True
    if not first:
        del saved['first']
        path.write_text(json.dumps(saved))
    return written, request


def test_no_item_is_dropped_for_being_similar_the_report_only_notes_it(core_profile, pool):
    db, run = pool
    twice(core_profile, run, first=False)
    [(_, _, uid, _, _)] = harvest_rows(db)
    effects = harvest.consolidate(core_profile, apply=True, runner=run)
    assert [(e['action'], e.get('performed')) for e in effects] == [('add-text', True)] * 2
    assert effects[0]['possible_duplicate'] == uid and effects[0]['note'] == f'possible duplicate of {uid}'
    assert 'possible_duplicate' not in effects[1]
    assert len(harvest_rows(db)) == 3
    assert harvest.consolidate(core_profile, apply=True, runner=run) == []


@pytest.mark.parametrize('decision, rows', [('write', 3), ('drop', 2)])
def test_a_possible_duplicate_in_a_first_answer_waits_for_who_applies(core_profile, pool, decision, rows):
    db, run = pool
    _, request = twice(core_profile, run, first=True)
    [(_, _, uid, _, _)] = harvest_rows(db)
    for _ in range(2):  # it stays held, and never stops the rest of the answer
        effects = harvest.consolidate(core_profile, apply=True, runner=run, now=NOW)
        assert effects[0]['action'] == 'hold' and uid in effects[0]['reason'] and 'performed' not in effects[0]
        assert len(harvest_rows(db)) == 2
    assert [n['count'] for n in harvest.open_notices(core_profile) if n['state'] == 'unapplied'] == [1]
    [line] = harvest.held_duplicates(core_profile, now=NOW)
    assert f'{request}#1 of {uid}' in line and 'held' in line and AGAIN not in line
    with pytest.raises(harvest.UnknownDuplicate, match='#2'):  # not a held one: nothing is done
        harvest.consolidate(core_profile, apply=True, runner=run, decisions={f'{request}#1': decision, f'{request}#2': 'drop'})
    assert len(harvest_rows(db)) == 2
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run, decisions={f'{request}#1': decision})
    assert effect['action'] == ('add-text' if decision == 'write' else 'drop')
    assert len(harvest_rows(db)) == rows
    assert harvest.consolidate(core_profile, apply=True, runner=run) == []
    assert harvest.held_duplicates(core_profile, now=NOW) == [] == harvest.open_notices(core_profile)


def test_a_held_duplicate_nobody_decides_on_ends_and_is_told_once(core_profile, pool):
    db, run = pool
    _, request = twice(core_profile, run, first=True)
    harvest.consolidate(core_profile, apply=True, runner=run, now=NOW)
    later = NOW + dt.timedelta(days=harvest.POSSIBLE_DUPLICATE_HOLD_DAYS)
    harvest.consolidate(core_profile, apply=True, runner=run, now=later - dt.timedelta(hours=1))  # starts no new wait
    assert 'held' in harvest.held_duplicates(core_profile, now=later - dt.timedelta(hours=1), runner=run)[0]
    [line] = harvest.held_duplicates(core_profile, now=later, runner=run)
    assert f'{request}#1' in line and 'nobody decided in 7 days, so it is not written' in line
    # The sleep was cut before its report: the next one tells it. Once a report has it, no other does.
    harvest.duplicates_told(core_profile, 'a report that does not name it', now=later)
    assert harvest.held_duplicates(core_profile, now=later, runner=run) == [line]
    harvest.duplicates_told(core_profile, f'- {line}\n', now=later)
    assert harvest.held_duplicates(core_profile, now=later, runner=run) == [] == harvest.open_notices(core_profile)
    assert harvest.consolidate(core_profile, apply=True, runner=run) == [] and len(harvest_rows(db)) == 2
    saved = json.loads((Path(core_profile['state_dir']) / 'answers' / f'{request}.json').read_text())
    assert saved['items'][0]['text'] == AGAIN and saved['duplicates']['0']['ended'] == 'expired'


def gone(db, uid):
    with closing(sqlite3.connect(db)) as con:
        [(rowid, title, spr, raw, tags)] = con.execute(
            'SELECT id, title, spr, raw, tags_json FROM chapters WHERE record_uid = ?', (uid,)).fetchall()
        con.execute("INSERT INTO chapters_fts(chapters_fts, rowid, title, spr, raw, tags) VALUES('delete', ?, ?, ?, ?, ?)",
                    (rowid, title, spr, raw, tags))
        con.execute('DELETE FROM chapters WHERE id = ?', (rowid,))
        con.commit()


def test_one_whose_record_vanished_before_its_time_is_over_never_ends(core_profile, pool):
    """R vanishes on day 6 and the first thing on day 7 is the sleep: X is the only copy now."""
    db, run = pool
    _, request = twice(core_profile, run, first=True)
    [(_, _, uid, _, _)] = harvest_rows(db)
    harvest.consolidate(core_profile, apply=True, runner=run, now=NOW)
    gone(db, uid)
    later = NOW + dt.timedelta(days=harvest.POSSIBLE_DUPLICATE_HOLD_DAYS)
    for day in range(3):
        [line] = harvest.held_duplicates(core_profile, now=later + dt.timedelta(days=day), runner=run)
        assert f'{request}#1' in line and 'may be the only copy' in line and AGAIN not in line
    assert [n['count'] for n in harvest.open_notices(core_profile) if n['state'] == 'unapplied'] == [1]
    [effect] = harvest.consolidate(core_profile, apply=True, runner=run, now=later)
    assert effect['performed'] and [raw for _, _, _, raw, _ in harvest_rows(db)].count(AGAIN) == 1
    assert harvest.held_duplicates(core_profile, now=later, runner=run) == []


def test_a_memory_that_cannot_be_checked_ends_no_hold(core_profile, pool):
    db, run = pool
    twice(core_profile, run, first=True)
    harvest.consolidate(core_profile, apply=True, runner=run, now=NOW)
    later = NOW + dt.timedelta(days=harvest.POSSIBLE_DUPLICATE_HOLD_DAYS)

    def broken(argv, **kw):
        raise OSError('the search is unavailable')
    [line] = harvest.held_duplicates(core_profile, now=later, runner=broken)
    assert 'could not be checked' in line
    [line] = harvest.held_duplicates(core_profile, now=later, runner=run)  # it can, and R is there
    assert 'nobody decided' in line and len(harvest_rows(db)) == 2


@pytest.mark.parametrize('then', ['nothing', 'drop', 'expiry'])
def test_a_write_cut_before_it_was_noted_is_acknowledged_with_its_duplicate_still_there(core_profile, pool, then):
    db, run = pool
    _, request = twice(core_profile, run, first=True)
    harvest.consolidate(core_profile, apply=True, runner=run, now=NOW)
    path = Path(core_profile['state_dir']) / 'answers' / f'{request}.json'
    before = path.read_text()
    harvest.consolidate(core_profile, apply=True, runner=run, now=NOW, decisions={f'{request}#1': 'write'})
    path.write_text(before)  # cut between the write and its checkpoint
    if then == 'expiry':
        [line] = harvest.held_duplicates(core_profile, now=NOW + dt.timedelta(days=9), runner=run)
        assert 'it was written' in line
    else:
        [effect] = harvest.consolidate(core_profile, apply=True, runner=run, now=NOW,
                                       decisions={f'{request}#1': 'drop'} if then == 'drop' else None)
        assert effect.get('performed') if then == 'nothing' else 'already written' in effect['reason']
    assert len(harvest_rows(db)) == 3
    saved = json.loads(path.read_text())
    assert saved['duplicates']['0']['ended'] == 'write' and sorted(saved['consolidated']) == [0, 1]
    assert harvest.consolidate(core_profile, apply=True, runner=run) == [] == harvest.held_duplicates(core_profile, runner=run)


def held_first(core_profile, run, db):
    """An item held as a possible duplicate: its name, its --once arguments, its answer file and the record it resembles."""
    _, request = twice(core_profile, run, first=True)
    [(_, _, uid, _, _)] = harvest_rows(db)
    argv = next(e['argv'] for e in harvest.consolidate(core_profile) if e.get('item') == 0)
    harvest.consolidate(core_profile, apply=True, runner=run, now=NOW)
    return f'{request}#1', argv, Path(core_profile['state_dir']) / 'answers' / f'{request}.json', uid


def written(run, argv):
    return json.loads(run(argv, check=True, capture_output=True, text=True).stdout)


@pytest.mark.parametrize('differs', ['text', 'metadata', 'two records', 'corrected into it'])
@pytest.mark.parametrize('resembled', ['there', 'gone'])
@pytest.mark.parametrize('then', ['nothing', 'expiry', 'drop', 'write'])
def test_a_record_with_its_source_event_and_other_content_is_not_its_write(core_profile, pool, differs, resembled, then):
    """The identifier alone never says an item is written: the first revision must be this item."""
    db, run = pool
    name, argv, path, uid = held_first(core_profile, run, db)
    raw = next(a for a in argv if a.startswith('--raw='))
    meta = next(a for a in argv if a.startswith('--metadata-json='))
    other = dict(json.loads(meta.partition('=')[2]), source_uri='session-harvest:another')
    once = [a for a in argv if a != '--once']
    if differs == 'metadata':
        once[once.index(meta)] = '--metadata-json=' + json.dumps(other)
    elif differs != 'two records':
        once[once.index(raw)] = '--raw=Something else was written under this event.'
    if differs == 'two records':
        written(run, once + ['--create-only'])
        once = [a if not a.startswith('--title=') else '--title=Another title' for a in once]
    written(run, once + ['--create-only'])
    if differs == 'corrected into it':  # its text now is the item's: its first revision was not
        added = [row[2] for row in harvest_rows(db) if 'Something else' in row[3]]
        run([*argv[:argv.index('add-text')], 'update', f'--record-uid={added[0]}', raw], check=True, capture_output=True, text=True)
    if resembled == 'gone':
        gone(db, uid)
    rows, before = harvest_rows(db), path.read_text()
    if then == 'expiry':
        for day in (9, 30):
            [said] = harvest.held_duplicates(core_profile, now=NOW + dt.timedelta(days=day), runner=run)
            assert name in said and 'held, not written' in said and AGAIN not in said
    else:
        [effect] = harvest.consolidate(core_profile, apply=True, runner=run, now=NOW,
                                       decisions={name: then} if then != 'nothing' else None)
        said = effect['reason']
        assert effect['action'] == 'hold' and 'performed' not in effect and 'possible_duplicate' not in effect
    assert "a different record carries this item's source event" in said
    assert path.read_text() == before and harvest_rows(db) == rows  # pending, and nothing written


@pytest.mark.parametrize('then', ['nothing', 'expiry', 'drop'])
def test_its_own_write_corrected_later_is_still_its_write(core_profile, pool, then):
    db, run = pool
    name, argv, path, _ = held_first(core_profile, run, db)
    uid = written(run, argv)['record_uid']
    run([*argv[:argv.index('add-text')], 'update', f'--record-uid={uid}', '--raw=The person corrected this later.',
         '--title=Corrected'], check=True, capture_output=True, text=True)
    rows = harvest_rows(db)
    if then == 'expiry':
        [line] = harvest.held_duplicates(core_profile, now=NOW + dt.timedelta(days=9), runner=run)
        assert 'it was written' in line
    else:
        [effect] = harvest.consolidate(core_profile, apply=True, runner=run, now=NOW,
                                       decisions={name: 'drop'} if then == 'drop' else None)
        assert effect.get('performed') if then == 'nothing' else 'already written' in effect['reason']
    assert json.loads(path.read_text())['duplicates']['0']['ended'] == 'write'
    assert harvest_rows(db) == rows  # the correction stands


def test_the_check_of_the_writer_writes_nothing(core_profile, pool):
    db, run = pool
    _, argv, _, _ = held_first(core_profile, run, db)
    rows = harvest_rows(db)
    assert written(run, argv + ['--check'])['written'] is False and harvest_rows(db) == rows
    uid = written(run, argv)['record_uid']
    said = written(run, argv + ['--check'])
    assert said['written'] is True and said['record_uid'] == uid and len(harvest_rows(db)) == len(rows) + 1
    with pytest.raises(subprocess.CalledProcessError):
        written(run, [a for a in argv if a != '--once'] + ['--check'])
    assert len(harvest_rows(db)) == len(rows) + 1


def test_a_held_duplicate_whose_record_is_gone_is_written(core_profile, pool):
    db, run = pool
    twice(core_profile, run, first=True)
    harvest.consolidate(core_profile, apply=True, runner=run)

    def runner(argv, **kw):
        return run(argv, **kw) if 'search' not in argv else type('Done', (), dict(stdout='[]'))
    [effect] = harvest.consolidate(core_profile, apply=True, runner=runner)
    assert effect['performed'] and len(harvest_rows(db)) == 3
    assert harvest.held_duplicates(core_profile) == []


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


@pytest.mark.parametrize('first', [False, True])
def test_a_duplicate_check_that_cannot_run_holds_only_a_first_answer(core_profile, pool, first):
    db, run = pool
    twice(core_profile, run, first=first)

    def runner(argv, **kw):
        if 'search' in argv:
            raise OSError('the search is unavailable')
        return run(argv, **kw)
    effects = harvest.consolidate(core_profile, apply=True, runner=runner)
    assert all('could not run' in e['possible_duplicate_check'] for e in effects)
    assert [bool(e.get('performed')) for e in effects] == [not first] * 2
    assert len(harvest_rows(db)) == (1 if first else 3)
    # It stays pending: the next run that can check goes on.
    assert len(harvest.consolidate(core_profile, apply=True, runner=run)) == (2 if first else 0)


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
