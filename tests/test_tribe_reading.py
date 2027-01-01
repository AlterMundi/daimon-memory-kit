"""What the others of the tribe published (scripts/tribe_reading.py): what is asked, and what of the answer is kept and told."""
import json
import sys

import pytest

import tribe_reading

OLIVE, EMMA = ('dm:being:v1:' + letter * 43 for letter in 'OE')
NOTICED = 1_767_355_200_000  # 2026-01-02T12:00Z


@pytest.fixture
def tribe(tmp_path):
    """One whose `daimon` answers with what the test left for that member, and keeps how it was called."""
    script = tmp_path / 'daimon.py'
    script.write_text('''import json, os, sys
from pathlib import Path
here, argv = Path(sys.argv[0]).parent, sys.argv[1:]
given = dict(zip(argv, argv[1:]))
key = os.read(int(given['--capability-key-fd']), 99).decode()
with open(here / 'calls', 'a') as calls:
    calls.write(json.dumps(dict(given, key=key)) + chr(10))
if (here / 'starting').exists():
    if (here / 'starting').read_text() == 'once':
        (here / 'starting').unlink()
    sys.exit(4)
print((here / given['--member'][-1]).read_text())
''')
    (tmp_path / 'key').write_text('the key')
    return dict(command=[sys.executable, str(script), '--client-config', '/c'], key_file=str(tmp_path / 'key'),
                members=dict(olive=OLIVE, emma=EMMA))


def answers(tmp_path, member, **result):
    (tmp_path / member[-1]).write_text(json.dumps(dict(response=dict(result=dict(
        dict(member=member, state='read', reason=None, sources=[]), **result)))))


def source(publications=(), not_offered=(), state='read', reason=None):
    return dict(state=state, reason=reason, publications=[
        dict(publication_id=uri, source_uri=uri, outcome=outcome, reason_codes=[]) for uri, outcome in publications],
        not_offered=[dict(publication_id=uri, source_uri=uri, change=change, last_offered_at_ms=None, noticed_at_ms=at)
                     for uri, change, at in not_offered])


def test_each_member_is_asked_once_with_the_key_apart_and_an_operation_of_its_own(tribe, tmp_path):
    answers(tmp_path, OLIVE, sources=[source([('a', 'admitted-to-quarantine'), ('b', 'quarantined')])])
    answers(tmp_path, EMMA, state='not_read', reason='no_route')
    tribe_reading.check(tribe)
    found = tribe_reading.read(tribe, {})
    olive, emma = found['members']['olive'], found['members']['emma']
    assert (found['state'], olive['came'], olive['refused'], emma['state'], emma['reasons']) == (
        'not_whole', ['a'], 1, 'not_read', ['no_route'])
    calls = [json.loads(line) for line in (tmp_path / 'calls').read_text().splitlines()]
    assert [call['--member'] for call in calls] == [OLIVE, EMMA] and {call['key'] for call in calls} == {'the key'}
    assert len({call['--operation-id'] for call in calls}) == 2


def test_what_is_no_longer_offered_is_told_once_also_after_a_reading_that_gave_no_answer(tribe, tmp_path, monkeypatch):
    tribe['members'].pop('emma')
    answers(tmp_path, OLIVE, sources=[source(not_offered=[('a', 'withdrawn', NOTICED), ('b', 'not_offered', NOTICED)])])
    days = {}

    def read(day, at):
        monkeypatch.setenv('SUENO_NOW', at)
        days[day] = dict(sleep=dict(tribe=tribe_reading.read(tribe, days)))
        return [one['place'] for one in days[day]['sleep']['tribe']['members']['olive'].get('gone', [])]
    good = (tmp_path / 'O').read_text()
    (tmp_path / 'O').write_text('{}')
    assert read('1', '2026-01-02T11:59:00+00:00') == []  # daimon-matrix may have kept it then, and nobody was told
    assert days['1']['sleep']['tribe']['members']['olive']['state'] == 'unknown'
    (tmp_path / 'O').write_text(good)
    assert read('2', '2026-01-03T12:00:00+00:00') == ['a', 'b']
    assert read('3', '2026-01-04T12:00:00+00:00') == []


def test_what_a_source_gave_before_it_was_cut_is_told(tribe, tmp_path):
    tribe['members'].pop('emma')
    answers(tmp_path, OLIVE, state='in_part', sources=[
        dict(source([('a', 'admitted-to-quarantine')], state='not_read', reason='more_another_day'), not_offered=None)])
    one = tribe_reading.read(tribe, {})['members']['olive']
    assert (one['state'], one['came'], one['reasons']) == ('in_part', ['a'], ['more_another_day'])


def test_what_an_author_wrote_is_one_short_line_and_the_rest_is_counted(tribe, tmp_path):
    tribe['members'].pop('emma')
    many = [('x\n\n## ' + 'y' * 999, 'admitted-to-quarantine')] * (tribe_reading.KEPT + 5)
    answers(tmp_path, OLIVE, sources=[source(many)])
    one = tribe_reading.read(tribe, {})['members']['olive']
    assert len(one['came']) == tribe_reading.KEPT and one['came_all'] == tribe_reading.KEPT + 5
    assert one['came'][0].startswith('x ## y') and len(one['came'][0]) <= tribe_reading.PLACE + 1


def test_of_oneself_it_says_what_is_not_offered_and_why(tribe, tmp_path):
    tribe['members'].pop('emma')
    answers(tmp_path, OLIVE, state='own', withheld=[dict(source_id='s', reason='holds_a_fork')] * 2)
    found = tribe_reading.read(tribe, {})
    assert found['state'] == 'whole' and found['members']['olive']['withheld'] == dict(holds_a_fork=2)


def test_with_no_time_left_nobody_else_is_asked(tribe, tmp_path, monkeypatch):
    monkeypatch.setattr(tribe_reading, 'READING_SECONDS', 0)
    found = tribe_reading.read(tribe, {})
    assert {one['reasons'][0] for one in found['members'].values()} == {'no_time_left'} and not (tmp_path / 'calls').exists()


def test_a_refusal_is_told_by_its_code_and_holds_nobody(tribe, tmp_path):
    (tmp_path / 'O').write_text(json.dumps(dict(response=dict(error=dict(code='source_member_reading_unavailable')))))
    answers(tmp_path, EMMA)
    found = tribe_reading.read(tribe, {})['members']
    assert found['olive']['reasons'] == ['source_member_reading_unavailable'] and found['emma']['state'] == 'read'


@pytest.mark.parametrize('starting, state', [('once', 'read'), ('for long', 'unknown')])
def test_a_body_that_is_starting_is_asked_twice_at_most(tribe, tmp_path, monkeypatch, starting, state):
    tribe['members'].pop('emma')
    monkeypatch.setattr(tribe_reading.time, 'sleep', lambda seconds: None)
    (tmp_path / 'starting').write_text(starting)
    answers(tmp_path, OLIVE)
    one = tribe_reading.read(tribe, {})['members']['olive']
    assert one['state'] == state and one['reasons'] == ([] if state == 'read' else ['daemon_unavailable'])
    assert len((tmp_path / 'calls').read_text().splitlines()) == 2


@pytest.mark.parametrize('change', [dict(command=['daimon']), dict(key_file='k'), dict(members={}), dict(members=dict(a='b')),
                                    dict(members={'A b': OLIVE}), dict(more=1)])
def test_a_block_that_is_not_whole_is_refused(tribe, change):
    with pytest.raises(ValueError):
        tribe_reading.check(dict(tribe, **change))
