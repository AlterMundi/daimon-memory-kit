"""What the others of the tribe published (scripts/tribe_reading.py): what is asked, once a day, and what of the answer is kept."""
import json
import os
import socket
import sys

import pytest

import tribe_reading

OLIVE, EMMA = ('dm:being:v1:' + letter * 43 for letter in 'OE')
NEW = 'admitted-to-quarantine'


class Tribe:
    """One whose `daimon` answers with what the test left for that member, and keeps how it was called."""

    def __init__(self, path):
        self.path, self.state = path, path / 'watch'
        script = path / 'daimon.py'
        script.write_text('''import json, os, sys
from pathlib import Path
here, argv = Path(sys.argv[0]).parent, sys.argv[1:]
given = dict(zip(argv, argv[1:]))
key = os.read(int(given['--capability-key-fd']), 99).decode()
with open(here / 'calls', 'a') as calls:
    calls.write(json.dumps(dict(given, key=key)) + chr(10))
if not (here / given['--member'][-1]).exists():
    sys.exit(4)
print((here / given['--member'][-1]).read_text())
''')
        (path / 'key').write_text('the key')
        self.listens()
        self.block = dict(command=[sys.executable, str(script), '--socket', str(path / 's'), '--client-config', '/c'],
                          key_file=str(path / 'key'), members=dict(olive=OLIVE))

    def listens(self):
        self.body = socket.socket(socket.AF_UNIX)
        self.body.bind(str(self.path / 's'))
        self.body.listen(16)

    def says(self, *sources, member=OLIVE, **more):
        (self.path / member[-1]).write_text(json.dumps(dict(response=dict(result=dict(
            dict(member=member, state='read', reason=None, sources=sources), **more)))))

    def read(self, day='2026-01-01'):
        """How the day went, and the rows that this reading wrote."""
        before = {row['id'] for row in tribe_reading.ledger(self.state)['rows']}
        said = tribe_reading.read(self.state, self.block, day)
        return said, [row for row in tribe_reading.ledger(self.state)['rows'] if row['id'] not in before]

    def told(self):
        """As the report does when it has told all."""
        (self.state / 'daily-report.json').write_text(json.dumps(dict(
            tribe=[row['id'] for row in tribe_reading.ledger(self.state)['rows']])))

    def calls(self):
        path = self.path / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def tribe(tmp_path, monkeypatch):
    monkeypatch.setattr(tribe_reading.time, 'sleep', lambda seconds: None)
    return Tribe(tmp_path)


def source(*came, name='s', gone=(), reason=None):
    return dict(source_id=name, reason=reason, publications=[
        dict(publication_id=uri, source_uri=uri, outcome=outcome) for uri, outcome in came], not_offered=None if gone is None else [
        dict(publication_id=uri, source_uri=uri, change=change, last_offered_at_ms=None, noticed_at_ms=at) for uri, change, at in gone])


def kinds(rows):
    return [(row['name'], row['counts'], {state: one['reasons'] for state, one in row['troubles'].items()}) for row in rows]


def test_each_member_is_asked_once_a_day_with_the_key_apart_and_an_operation_of_its_own(tribe):
    tribe.block['members']['emma'] = EMMA
    tribe.says(source(('a', NEW), ('b', 'quarantined')))
    tribe.says(member=EMMA, state='not_read', reason='no_route')
    tribe_reading.check(tribe.block)
    said, news = tribe.read()
    assert said == dict(state='not_whole', members=dict(olive='read', emma='not_read'))
    assert kinds(news) == [('olive', dict(came=1, refused=1), {}), ('emma', {}, dict(not_read=['no_route']))]
    assert tribe.read() == (said, [])
    calls = tribe.calls()
    assert [call['--member'] for call in calls] == [OLIVE, EMMA] and {call['key'] for call in calls} == {'the key'}
    assert len({call['--operation-id'] for call in calls}) == 2
    tribe.read('2026-01-02')
    assert len(tribe.calls()) == 4


def test_what_is_no_longer_offered_is_news_once_whenever_it_was_noticed(tribe):
    gone = [('a', 'withdrawn', 5), ('b', 'not_offered', 5)]
    tribe.says(source(gone=gone))
    (tribe.path / 'O').rename(tribe.path / 'later')
    assert kinds(tribe.read('2026-01-01')[1]) == [('olive', {}, dict(unknown=['no_answer']))]  # it may have been noticed there
    tribe.says(source(gone=None, reason='more_another_day'), state='in_part')
    assert kinds(tribe.read('2026-01-02')[1]) == [('olive', {}, dict(in_part=['more_another_day']))]
    (tribe.path / 'later').rename(tribe.path / 'O')
    assert kinds(tribe.read('2026-01-03')[1]) == [('olive', dict(withdrawn=1, not_offered=1), {})]
    assert kinds(tribe.read('2026-01-04')[1]) == [('olive', {}, {})]
    tribe.says(source(gone=[('a', 'withdrawn', 9)]))  # offered again meanwhile, and withdrawn again
    assert kinds(tribe.read('2026-01-05')[1]) == [('olive', dict(withdrawn=1), {})]
    tribe.says(source(gone=[('a', 'withdrawn', 9), ('c', 'withdrawn', 8)]))  # by a clock that went back
    assert kinds(tribe.read('2026-01-06')[1]) == [('olive', dict(not_offered=1), {})]
    assert kinds(tribe.read('2026-01-07')[1]) == [('olive', {}, {})]
    assert tribe_reading.ledger(tribe.state)['gone'] == {OLIVE: dict(s=dict(count=2, until=9))}


def test_what_a_source_gave_before_it_was_cut_is_news(tribe):
    tribe.says(source(('a', NEW), gone=None, reason='more_another_day'), state='in_part')
    assert kinds(tribe.read()[1]) == [('olive', dict(came=1), dict(in_part=['more_another_day']))]


def test_nothing_that_another_wrote_is_kept_as_it_came(tribe):
    wrong = 'x\n\n## \x1b' + 'y' * 999
    tribe.says(source((wrong, NEW), reason=wrong), state='in_part', reason=wrong)
    [row] = tribe.read()[1]
    assert 'yyy' not in tribe_reading.ledger_file(tribe.state).read_text() and row['counts'] == dict(came=1)
    assert row['troubles']['in_part']['reasons'] == ['other_reason']
    tribe.says(source(*[], reason=None), *[source(name=str(n), reason=f'reason_{n}') for n in range(50)], state='in_part')
    assert len(tribe.read('2026-01-02')[1][0]['troubles']['in_part']['reasons']) == tribe_reading.REASONS


def test_of_oneself_it_says_what_is_not_offered_and_why(tribe):
    tribe.says(state='own', withheld=[dict(source_id='s', reason='holds_a_fork')] * 2)
    said, [one] = tribe.read()
    assert said['state'] == 'whole' and (one['withheld'], one['troubles']) == (
        2, dict(withheld=dict(times=1, reasons=['holds_a_fork'])))


def test_an_answer_that_was_lost_is_not_asked_for_again_that_day(tribe):
    for _ in range(2):  # its client says 4 also when it had sent the request
        said, news = tribe.read()
        assert said['members'] == dict(olive='unknown')
    assert news == [] and len(tribe.calls()) == 1


def test_a_reading_that_was_killed_is_not_asked_for_again_that_day(tribe, monkeypatch):
    def killed(*_):
        raise KeyboardInterrupt
    with monkeypatch.context() as power:
        power.setattr(tribe_reading, 'ask', killed)
        with pytest.raises(KeyboardInterrupt):
            tribe.read()
    assert kinds(tribe_reading.ledger(tribe.state)['rows']) == [('olive', {}, dict(unknown=['cut']))]
    tribe.says(source(('a', NEW)))
    assert tribe.read()[0]['members'] == dict(olive='unknown') and tribe.calls() == []


def test_what_cannot_be_kept_before_is_not_asked(tribe, monkeypatch):
    def full(path, value):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(tribe_reading, 'write_json', full)
    with pytest.raises(OSError):
        tribe_reading.read(tribe.state, tribe.block, '2026-01-01')
    assert tribe.calls() == []


@pytest.mark.parametrize('comes_up', [True, False])
def test_a_body_that_is_starting_is_waited_for_before_anything_is_sent(tribe, monkeypatch, comes_up):
    tribe.says()
    tribe.body.close()
    (tribe.path / 's').unlink()
    clock, slept = [0.0], []

    def sleep(seconds):
        clock[0] += seconds
        slept.append(seconds)
        if comes_up and len(slept) == 3:
            tribe.listens()
    monkeypatch.setattr(tribe_reading.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(tribe_reading.time, 'sleep', sleep)
    said, news = tribe.read()
    assert said['members'] == dict(olive='read' if comes_up else 'not_read') and len(tribe.calls()) == comes_up
    assert sum(one for one in slept if one > .1) <= tribe_reading.STARTS_IN
    assert comes_up or kinds(news) == [('olive', {}, dict(not_read=['daemon_unavailable']))]
    if not comes_up:  # nothing was sent, so the next try of the day asks
        tribe.listens()
        assert tribe.read()[0]['members'] == dict(olive='read')
        assert kinds(tribe_reading.ledger(tribe.state)['rows']) == [('olive', {}, {})]


def test_with_no_time_left_nobody_else_is_asked(tribe, monkeypatch):
    monkeypatch.setattr(tribe_reading, 'READING_SECONDS', 0)
    assert kinds(tribe.read()[1]) == [('olive', {}, dict(not_read=['no_time_left']))] and tribe.calls() == []


def test_a_key_that_is_not_a_file_is_not_waited_for(tribe):
    (tribe.path / 'key').unlink()
    os.mkfifo(tribe.path / 'key')
    assert kinds(tribe.read()[1]) == [('olive', {}, dict(not_read=['key_not_read']))] and tribe.calls() == []


def test_a_key_that_was_missing_is_used_when_it_is_there(tribe):
    tribe.says()
    key = tribe.path / 'runtime' / 'key'  # its path says nothing of why
    tribe.block['key_file'] = str(key)
    assert kinds(tribe.read()[1]) == [('olive', {}, dict(not_read=['key_not_read']))]
    key.parent.mkdir()
    key.write_text('the key')
    assert tribe.read()[0]['members'] == dict(olive='read') and len(tribe.calls()) == 1


def test_a_refusal_is_told_by_its_code_and_holds_nobody(tribe):
    tribe.block['members']['emma'] = EMMA
    (tribe.path / 'O').write_text(json.dumps(dict(response=dict(error=dict(code='source_reading_unavailable')))))
    tribe.says(member=EMMA)
    said, [one, _] = tribe.read()
    assert one['troubles']['unknown']['reasons'] == ['source_reading_unavailable'] and said['members']['emma'] == 'read'


@pytest.mark.parametrize('broken', ['{broken', '{"last": 1, "rows": [null], "gone": {}}', None])
def test_a_ledger_that_cannot_be_read_is_not_an_empty_one(tribe, broken):
    tribe.says(source(('a', NEW)))
    tribe.read()
    file = tribe_reading.ledger_file(tribe.state)
    file.unlink()
    os.mkfifo(file) if broken is None else file.write_text(broken)
    with pytest.raises(ValueError):
        tribe_reading.read(tribe.state, tribe.block, '2026-01-02')
    assert (broken is None or file.read_text() == broken) and len(tribe.calls()) == 1


def test_all_that_came_is_counted(tribe):
    many = [(f'{n}', NEW) for n in range(700)]
    tribe.says(source(*many), source(*many, name='other', gone=[(f'{n}', 'withdrawn', 5) for n in range(90)]))
    [row] = tribe.read()[1]
    assert row['counts'] == dict(came=1400, withdrawn=90)


def test_what_was_told_goes_when_it_gets_old_and_what_was_not_stays_as_it_is(tribe, monkeypatch):
    monkeypatch.setattr(tribe_reading, 'DAYS', 2)
    tribe.says(source(('told', NEW)))
    tribe.read('2026-01-01')
    tribe.told()
    for n in range(2, 6):
        tribe.read(f'2026-01-0{n}')
    rows = tribe_reading.ledger(tribe.state)['rows']
    assert [row['day'][-1] for row in rows] == ['2', '3', '4', '5']
    assert tribe_reading.added(rows)['counts'] == dict(came=4)
    (tribe.state / 'daily-report.json').write_text('{broken')  # what was told is not known: all stays
    tribe.read('2026-01-06')
    assert tribe_reading.ledger(tribe.state)['rows'][:4] == rows


@pytest.mark.parametrize('reasons', [[], ['no_route'], ['daemon_unavailable', 'cut']])
def test_a_row_that_says_that_nothing_was_sent_and_not_why_is_not_one(tribe, reasons):
    row = dict(tribe_reading.row_of(OLIVE, 'olive', '2026-01-01', asked=False), id='x', state='not_read')
    assert tribe_reading.good(dict(row, troubles=dict(not_read=dict(times=1, reasons=['daemon_unavailable']))))
    row['troubles'] = dict(not_read=dict(times=1, reasons=reasons))
    tribe.state.mkdir()
    tribe_reading.ledger_file(tribe.state).write_text(json.dumps(dict(rows=[row], gone={})))
    with pytest.raises(ValueError):
        tribe_reading.read(tribe.state, tribe.block, '2026-01-01')
    assert tribe.calls() == []


@pytest.mark.parametrize('intent', ['missing', None, '', False, 0])
def test_a_row_that_does_not_say_whether_it_was_asked_lets_nobody_be_asked_again(tribe, intent):
    tribe.read()  # its answer was lost
    file = tribe_reading.ledger_file(tribe.state)
    book = json.loads(file.read_text())
    if intent == 'missing':
        del book['rows'][0]['asked']
    else:
        book['rows'][0]['asked'] = intent
    file.write_text(json.dumps(book))
    with pytest.raises(ValueError):
        tribe_reading.read(tribe.state, tribe.block, '2026-01-01')
    assert len(tribe.calls()) == 1


@pytest.mark.parametrize('said', [dict(state='not_read', reason='no_route'), dict(state='not_read', reason='daemon_unavailable')])
def test_one_that_was_asked_and_not_read_is_not_asked_again_that_day(tribe, said):
    tribe.says(**said)
    for _ in range(2):
        assert tribe.read()[0]['members'] == dict(olive='not_read')
    assert len(tribe.calls()) == 1


def test_a_being_is_its_reference_and_not_its_name(tribe):
    tribe.says(source(('a', NEW), gone=[('b', 'withdrawn', 5)]))
    tribe.read()
    tribe.block['members'] = dict(oliva=OLIVE)
    assert tribe.read() == (dict(state='whole', members=dict(oliva='read')), []) and len(tribe.calls()) == 1
    tribe.says(source(gone=[('b', 'withdrawn', 5)]))
    assert kinds(tribe.read('2026-01-02')[1]) == [('oliva', {}, {})]
    tribe.says(member=EMMA)
    tribe.block['members'] = dict(oliva=EMMA)  # another one under a name that was asked already
    assert tribe.read('2026-01-02')[0]['members'] == dict(oliva='read') and tribe.calls()[-1]['--member'] == EMMA


@pytest.mark.parametrize('change', [dict(command=['daimon']), dict(command=['daimon', '--client-config', '/c']), dict(key_file='k'),
                                    dict(members={}), dict(members=dict(a='b')),
                                    dict(members=dict(a=OLIVE, b=OLIVE)), dict(members={'A b': OLIVE}), dict(more=1)])
def test_a_block_that_is_not_whole_is_refused(tribe, change):
    with pytest.raises(ValueError):
        tribe_reading.check(dict(tribe.block, **change))
