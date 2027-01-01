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
        self.path, self.cfg = path, dict(watch=dict(state_dir=str(path / 'watch')))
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
        """How the day went, and the news of this reading."""
        before = tribe_reading.ledger(self.cfg)['last']
        said = tribe_reading.read(self.cfg, self.block, day)
        return said, [one for one in tribe_reading.ledger(self.cfg)['news'] if one['n'] > before]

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


def kinds(news):
    return [(one['who'], one['kind'], one.get('place') or one.get('count') or one['reasons']) for one in news]


def test_each_member_is_asked_once_a_day_with_the_key_apart_and_an_operation_of_its_own(tribe):
    tribe.block['members']['emma'] = EMMA
    tribe.says(source(('a', NEW), ('b', 'quarantined')))
    tribe.says(member=EMMA, state='not_read', reason='no_route')
    tribe_reading.check(tribe.block)
    said, news = tribe.read()
    assert said == dict(state='not_whole', members=dict(olive='read', emma='not_read'))
    assert kinds(news) == [('olive', 'came', 'a'), ('olive', 'refused', 1), ('emma', 'not_read', ['no_route'])]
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
    assert kinds(tribe.read('2026-01-01')[1]) == [('olive', 'unknown', ['no_answer'])]  # it may have been noticed there
    tribe.says(source(gone=None, reason='more_another_day'), state='in_part')
    assert kinds(tribe.read('2026-01-02')[1]) == [('olive', 'in_part', ['more_another_day'])]
    (tribe.path / 'later').rename(tribe.path / 'O')
    assert kinds(tribe.read('2026-01-03')[1]) == [('olive', 'withdrawn', 'a'), ('olive', 'not_offered', 'b')]
    assert tribe.read('2026-01-04')[1] == []
    tribe.says(source(gone=[('a', 'withdrawn', 9)]))  # offered again meanwhile, and withdrawn again
    assert kinds(tribe.read('2026-01-05')[1]) == [('olive', 'withdrawn', 'a')]


def test_what_a_source_gave_before_it_was_cut_is_news(tribe):
    tribe.says(source(('a', NEW), gone=None, reason='more_another_day'), state='in_part')
    assert kinds(tribe.read()[1]) == [('olive', 'came', 'a'), ('olive', 'in_part', ['more_another_day'])]


def test_nothing_that_another_wrote_is_kept_as_it_came(tribe):
    wrong = 'x\n\n## \x1b' + 'y' * 999
    tribe.says(source((wrong, NEW), reason=wrong), state='in_part', reason=wrong)
    came, how = tribe.read()[1]
    assert came['place'].startswith('x ## y') and len(came['place']) <= tribe_reading.PLACE + 1 and came['place'].isprintable()
    assert how['reasons'] == ['other_reason']
    tribe.says(source(*[], reason=None), *[source(name=str(n), reason=f'reason_{n}') for n in range(50)], state='in_part')
    assert len(tribe.read('2026-01-02')[1][0]['reasons']) == tribe_reading.REASONS


def test_of_oneself_it_says_what_is_not_offered_and_why(tribe):
    tribe.says(state='own', withheld=[dict(source_id='s', reason='holds_a_fork')] * 2)
    said, [one] = tribe.read()
    assert said['state'] == 'whole' and (one['kind'], one['count'], one['reasons']) == ('withheld', 2, ['holds_a_fork'])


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
    assert kinds(tribe_reading.ledger(tribe.cfg)['news']) == [('olive', 'unknown', ['cut'])]
    tribe.says(source(('a', NEW)))
    assert tribe.read()[0]['members'] == dict(olive='unknown') and tribe.calls() == []


def test_what_cannot_be_kept_before_is_not_asked(tribe, monkeypatch):
    def full(path, value):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(tribe_reading, 'write_json', full)
    with pytest.raises(OSError):
        tribe_reading.read(tribe.cfg, tribe.block, '2026-01-01')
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
    assert slept.count(2) <= tribe_reading.STARTS_IN / 2 and (comes_up or news[0]['reasons'] == ['daemon_unavailable'])
    if not comes_up:  # nothing was sent, so the next try of the day asks
        tribe.listens()
        assert tribe.read()[0]['members'] == dict(olive='read')


def test_with_no_time_left_nobody_else_is_asked(tribe, monkeypatch):
    monkeypatch.setattr(tribe_reading, 'READING_SECONDS', 0)
    assert kinds(tribe.read()[1]) == [('olive', 'not_read', ['no_time_left'])] and tribe.calls() == []


def test_a_key_that_is_not_a_file_is_not_waited_for(tribe):
    (tribe.path / 'key').unlink()
    os.mkfifo(tribe.path / 'key')
    assert kinds(tribe.read()[1]) == [('olive', 'not_read', ['key_not_a_file'])] and tribe.calls() == []


def test_a_refusal_is_told_by_its_code_and_holds_nobody(tribe):
    tribe.block['members']['emma'] = EMMA
    (tribe.path / 'O').write_text(json.dumps(dict(response=dict(error=dict(code='source_reading_unavailable')))))
    tribe.says(member=EMMA)
    said, [one] = tribe.read()
    assert one['reasons'] == ['source_reading_unavailable'] and said['members']['emma'] == 'read'


def test_a_ledger_that_cannot_be_read_is_not_an_empty_one(tribe):
    tribe.says(source(('a', NEW)))
    tribe.read()
    file = tribe_reading.ledger_file(tribe.cfg)
    file.write_text('{broken')
    with pytest.raises(ValueError):
        tribe_reading.read(tribe.cfg, tribe.block, '2026-01-02')
    assert file.read_text() == '{broken' and len(tribe.calls()) == 1


def test_the_ledger_has_an_end(tribe, monkeypatch):
    monkeypatch.setattr(tribe_reading, 'NEWS', 3)
    monkeypatch.setattr(tribe_reading, 'DAYS', 2)
    for n in range(1, 5):
        tribe.says(source(*[(f'{n}{letter}', NEW) for letter in 'ab']))
        tribe.read(f'2026-01-0{n}')
    book = tribe_reading.ledger(tribe.cfg)
    assert [one['place'] for one in book['news']] == ['3b', '4a', '4b'] and len(book['days']) == 2 and book['last'] > 8


@pytest.mark.parametrize('change', [dict(command=['daimon']), dict(command=['daimon', '--client-config', '/c']), dict(key_file='k'),
                                    dict(members={}), dict(members=dict(a='b')), dict(members={'A b': OLIVE}), dict(more=1)])
def test_a_block_that_is_not_whole_is_refused(tribe, change):
    with pytest.raises(ValueError):
        tribe_reading.check(dict(tribe.block, **change))
