"""The one report of the day (scripts/daily_report.py): each row of the table of when it is sent, what it says, and that it is
sent once. The sleeps of the last tests are real ones; in the others their records and their nights are written here."""
import datetime as dt
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import daily_report
import day_close
import sleep_skills
import sueno_watch
from tests.test_session_harvest import NOW, core_profile, profile, save_profile  # noqa: F401 - fixtures
from tests.test_sleep_skills import Skills, differs
from tests.test_sueno import HOUR, build

WHERE = '100:77'
MIN = dt.timedelta(minutes=1)
START = daily_report.start_of(day_close.day_of(NOW)) + dt.timedelta(days=1)  # 06:00 UTC, a whole day before us
DAY = day_close.day_of(START)


class Being:
    def __init__(self, s, monkeypatch):
        self.s, self.env = s, monkeypatch
        self.watch, self.nights = s.tmp / 'watch', Path(s.profile['state_dir']) / 'nights'
        self.file = s.tmp / 'closed.json'
        config = json.loads(Path(s.cfg).read_text())
        config.update(day=dict(file=str(self.file), worker_profile='/nowhere'), not_harvested={WHERE: 'the report of the day'},
                      report=dict(conversation=WHERE))
        self.configure(config)
        self.at(0)
        assert self.check() == []  # turned on at the beginning of the day

    def configure(self, config):
        Path(self.s.cfg).write_text(json.dumps(config))
        self.cfg = sueno_watch.load(self.s.cfg)

    def at(self, hours):
        """The clock, in hours since the day began: 11 is 17:00 UTC, 21 is the cut."""
        self.now = START + hours * HOUR
        self.env.setenv('SUENO_NOW', self.now.isoformat())
        return self

    def check(self):
        """The texts that this check left in the conversation."""
        before = len(self.sent())
        sueno_watch.report_day(self.cfg, False)
        return [one['payload']['text'] for one in self.sent()[before:]]

    def sent(self):
        return [one for one in self.s.journal() if one['conversation'] == WHERE]

    def record(self):
        return json.loads((self.watch / 'daily-report.json').read_text())

    def tries(self, day=DAY, **asked):
        for when, how in asked.items():
            day_close.note(self.cfg, day, when, asked_at=self.now.isoformat(), **how)

    def closes(self, day=DAY, **more):
        sueno_watch.write_json(self.file, dict(dict(
            day=day, closed_at=self.now.isoformat(), we=dict(state='whole', missing=[]),
            backup=dict(bytes=1_860_000_000, created_at=self.now.isoformat())), **more))

    def sleeps(self, *lines, state='done', **more):
        """A sleep that ends now, with these lines in the report of its night."""
        name = self.now.strftime('w-%Y%m%dT%H%M%SZ')
        sueno_watch.write_json(self.watch / 'wakes' / f'{name}.json', dict(
            id=name, state=state, at=self.now.isoformat(),
            **({} if state == 'sleeping' else dict(ended_at=self.now.isoformat())), **more))
        if not lines:
            return
        night = self.nights / self.now.date().isoformat() / 'report.md'
        night.parent.mkdir(parents=True, exist_ok=True)
        with open(night, 'a') as report:
            report.write(f"\n## Sleep {name}\n\n" + ''.join(f'- {line}\n' for line in lines))


@pytest.fixture
def being(core_profile, tmp_path, monkeypatch):  # noqa: F811
    core_profile['timezone'] = 'America/Argentina/Cordoba'
    return Being(build(core_profile, tmp_path, monkeypatch, canary_once=False), monkeypatch)


def learned(topic, *titles):
    return '\n'.join([f'learned in {topic}, between 2026-01-01 00:00 UTC and 2026-01-01 01:00 UTC, by a body:']
                     + [f'  - "{title}": record 1-2 [r#{n}]' for n, title in enumerate(titles)])


# The table: what each day sends.

def test_two_sleeps_before_the_day_closes_are_in_one_report(being):
    being.at(1).sleeps(learned('Alpha', 'the first'))
    being.tries(sleep=dict(result='not_closed', reason='the backup did not run'))
    assert being.check() == []  # the second try is still to come
    being.at(5).sleeps(learned('Beta', 'the second'))
    being.at(11).closes()
    [text] = being.check()
    assert '"the first"' in text and '"the second"' in text
    assert text.count('One ended at') == 2 and 'New in the memory: 1.' in text


def test_a_sleep_after_the_close_is_told_the_next_day(being):
    being.at(1).sleeps(learned('Alpha', 'the first'))
    being.closes()
    [text] = being.check()
    assert 'the first' in text
    being.at(9).sleeps(learned('Beta', 'the second'))
    assert being.check() == []
    being.at(25).closes(day_close.day_of(being.now))
    [text] = being.check()
    assert 'the second' in text and 'the first' not in text
    assert f'One ended at 12:00 ({DAY}).' in text  # of the day before, so with its date


def test_a_day_that_failed_first_and_closed_later_has_one_with_both(being):
    being.at(11)
    being.tries(sleep=dict(result='not_closed', reason='the backup did not run'), latest={})
    being.closes(trigger='latest')
    [text] = being.check()
    assert 'The try after the sleep did not close it: the backup did not run. The day closed at' in text


@pytest.mark.parametrize('how, says', [
    (dict(result='not_closed', reason='the backup did not run'), 'of the latest hour did not close it: the backup did not run'),
    (dict(result='not_started'), 'of the latest hour did not close it: it could not be started')])
def test_a_day_in_which_no_try_closes_says_so_and_why(being, how, says):
    being.at(11).tries(sleep=dict(result='not_closed', reason='the first reason'), latest=how)
    [text] = being.check()
    assert 'The day did not close. The try after the sleep did not close it: the first reason.' in text and says in text
    assert '**Backup.** None was verified for this day.' in text


def test_a_try_that_goes_on_is_waited_for_until_the_cut(being):
    being.at(20).tries(latest=dict(began_at=being.now.isoformat()))
    with sueno_watch.turn(being.cfg, sueno_watch.CLOSE):
        assert being.check() == []
        being.at(20.9)
        assert being.check() == []
        [text] = being.at(21).check()
        assert 'The day did not close. The try of the latest hour did not close it: it goes on' in text
    being.at(22).closes(trigger='latest', we=dict(state='not_whole', missing=['laptop']))
    being.tries(latest=dict(result='closed', **{k: v for k, v in json.loads(being.file.read_text()).items()
                                                if k in ('closed_at', 'we', 'backup')}))
    assert being.check() == []  # what ends after the cut is not a second sending
    # The next day says it once, with its date, also when its own close wrote the file over.
    for hours, times in ((25, 1), (49, 0)):
        being.at(hours).closes(day_close.day_of(being.now))
        [text] = being.check()
        assert text.count(f'Of {DAY}, whose report was sent before this ended: The day closed at 01:00 (') == times
        assert text.count('Missing: laptop.') == times and 'The day closed at' in text


def test_a_try_that_was_cut_after_the_report_is_told_the_next_day(being):
    being.at(20).tries(latest=dict(began_at=being.now.isoformat()))
    with sueno_watch.turn(being.cfg, sueno_watch.CLOSE):
        [text] = being.at(21).check()
    assert '**The other bodies (/we).** It has not ended' in text and '**Backup.** It has not ended' in text
    being.at(25).closes(day_close.day_of(being.now))
    [text] = being.check()
    assert f'Of {DAY}, whose report was sent before this ended: The try of the latest hour did not close it: it was cut.' in text
    assert 'It is not known whether one was made.' in text


def test_an_exchange_that_was_whole_is_told_when_the_backup_after_it_failed(being, monkeypatch):
    monkeypatch.setattr(day_close, 'exchange', lambda day: dict(state='not_whole', missing=['laptop']))
    monkeypatch.setattr(day_close, 'backup', lambda day: (_ for _ in ()).throw(ValueError('the backup did not run')))
    being.at(11).tries(latest={})
    with pytest.raises(ValueError):
        day_close.run(being.cfg)
    [text] = being.check()
    assert 'did not close it: the backup did not run' in text and 'It was not whole. Missing: laptop.' in text
    assert 'None was verified for this day.' in text


def test_a_file_that_is_written_before_its_try_says_so_is_a_day_that_closed(being):
    being.at(11).tries(latest=dict(began_at=being.now.isoformat()))
    with sueno_watch.turn(being.cfg, sueno_watch.CLOSE):
        being.closes(trigger='latest')
        [text] = being.check()
    assert 'The day closed at' in text and 'did not close it' not in text


def test_a_day_with_no_sleep_is_told_with_the_rest(being):
    being.at(11).closes(we=dict(state='not_whole', missing=['laptop']))
    [text] = being.check()
    for said in ('**Sleep.**\nThere was none.', 'It was not whole. Missing: laptop.',
                 '**The tribe.** What others share is not read: it is not turned on',
                 '**Backup.** Verified', '(1.86 GB)'):
        assert said in text, text


OLIVE, EMMA = ('dm:being:v1:' + letter * 43 for letter in 'OE')


class Tribe:
    """What others share, as daimon-matrix would say it when each is asked."""

    def __init__(self, being):
        import tribe_reading
        self.being, self.says = being, {}
        key = being.s.tmp / 'key'
        key.write_text('k')
        config = json.loads(Path(being.s.cfg).read_text())
        config['day']['tribe'] = dict(command=['daimon', '--socket', '/s', '--client-config', '/c'], key_file=str(key),
                                      members=dict(olive=OLIVE, emma=EMMA))
        being.configure(config)
        being.env.setattr(tribe_reading, 'up', lambda command: True)
        being.env.setattr(tribe_reading, 'ask', lambda tribe, member, key: self.says[member])

    def reads(self, olive=(), gone=(), emma=('read', None), hours=None):
        import tribe_reading
        self.says = {OLIVE: dict(member=OLIVE, state='read', reason=None, sources=[dict(
            source_id='s', reason=None, publications=[dict(publication_id=uri, source_uri=uri, outcome=how) for uri, how in olive],
            not_offered=[dict(publication_id=uri, source_uri=uri, change=change, noticed_at_ms=1, last_offered_at_ms=seen)
                         for uri, change, seen in gone])]),
            EMMA: dict(member=EMMA, state=emma[0], reason=emma[1], sources=[])}
        day = day_close.day_of(self.being.now)
        return tribe_reading.read(self.being.cfg['watch']['state_dir'], self.being.cfg['day']['tribe'], day)


NEW = 'admitted-to-quarantine'


def test_what_the_tribe_shared_is_told_once_with_who_and_what(being):
    tribe = Tribe(being)
    being.at(1)
    gone = [('https://o.example/old', 'withdrawn', 1767355200000), ('https://o.example/lost', 'not_offered', None)]
    tribe.reads([('https://o.example/new', NEW), ('https://o.example/bad', 'rejected')], gone, emma=('not_read', 'no_route'))
    being.closes()
    [text] = being.check()
    assert """**The tribe.** Not all that others share could be read.
- olive: 1 new, in the quarantine of Matrix until they are judged.
- olive withdrew 1.
- olive no longer offers 1.
- olive: 1 could not be taken.
- emma: not read (no_route).

**Backup.**""" in text
    assert being.sent()[-1]['payload']['wake'] is False
    being.at(25)
    tribe.reads(gone=gone)  # it says each time what it no longer offers
    being.closes(day_close.day_of(being.now))
    assert '**The tribe.** What others share was read. Nothing new.' in being.check()[0]


def test_all_that_came_is_told_before_the_first_report_and_across_the_cut(being):
    tribe = Tribe(being)
    being.at(20).tries(latest=dict(began_at=being.now.isoformat()))
    tribe.reads([(f'https://o.example/{n}', NEW) for n in range(700)])
    with sueno_watch.turn(being.cfg, sueno_watch.CLOSE):
        [text] = being.at(21).check()
    assert 'olive: 700 new' in text
    being.at(25)
    tribe.reads([(f'https://o.example/more{n}', NEW) for n in range(20)])
    being.closes(day_close.day_of(being.now))
    [text] = being.check()
    assert 'olive: 20 new' in text


def test_days_that_were_not_told_are_one_line_that_says_how_many_they_are(being):
    tribe = Tribe(being)
    for hours in (1, 25):
        being.at(hours)
        tribe.reads([('https://o.example/a', NEW)], emma=('not_read', 'no_route'))
    being.closes(day_close.day_of(being.now))
    text = '\n'.join(being.check())
    assert text.count('olive (2 days): 2 new') == 1 and text.count('emma: not read (no_route). (2 of 2 days)') == 1


def test_a_block_that_is_wrong_is_said_and_takes_nothing_from_the_report(being):
    Tribe(being)
    config = json.loads(Path(being.s.cfg).read_text())
    config['day']['tribe']['members'] = dict(a=OLIVE, b=OLIVE)
    being.configure(config)
    being.at(1).closes()
    [text] = being.check()
    assert 'its configuration is wrong (day.tribe.members has one being under two names).' in text and 'Verified' in text


def breaks_the_first(book):
    return dict(book, rows=[dict(book['rows'][0], counts=None), *book['rows'][1:]])


@pytest.mark.parametrize('breaks', [breaks_the_first, lambda book: dict(book, rows=[None, *book['rows'][1:]])])
@pytest.mark.parametrize('told', [False, True])
def test_a_row_that_is_not_one_is_said_and_told_when_it_is_repaired(being, breaks, told):
    import tribe_reading
    tribe, file = Tribe(being), tribe_reading.ledger_file(being.watch)
    being.at(1)
    tribe.reads([('https://o.example/new', NEW)], emma=('not_read', 'no_route'))
    if told:
        being.closes()
        assert 'olive: 1 new' in being.check()[0]
        being.at(25)
    whole = file.read_text()
    file.write_text(json.dumps(breaks(json.loads(whole))))
    being.closes(day_close.day_of(being.now))
    [text] = being.check()
    assert '1 rows of the ledger cannot be read' in text and 'Verified' in text and 'olive: 1 new' not in text
    assert ('emma: not read (no_route).' in text) != told
    file.write_text(whole)
    being.at(49)
    tribe.reads()
    being.closes(day_close.day_of(being.now))
    [text] = being.check()
    assert ('1 new' in text) != told and 'no_route' not in text


@pytest.mark.parametrize('cut_first', [True, False])
def test_what_gets_old_while_a_report_is_made_is_told_once(being, cut_first):
    """A report at the cut, with sixteen days that nobody was told, one of them of a reading that was cut."""
    import tribe_reading
    tribe, real = Tribe(being), tribe_reading.ledger
    being.at(20).tries(latest=dict(began_at=being.now.isoformat()))
    rows = [dict(tribe_reading.row_of(OLIVE, 'olive', f'2026-11-{n:02}'), id=f'r{n}', state='read') for n in range(1, 17)]
    cut, came = rows[:2] if cut_first else rows[1::-1]
    cut.update(state='unknown', troubles=dict(unknown=dict(times=1, reasons=['cut'])))
    came['counts'] = dict(came=7)
    file = tribe_reading.ledger_file(being.watch)
    sueno_watch.write_json(file, dict(rows=rows, gone={}))

    def ledger(state_dir):  # what the report saw gets old before it keeps what it told
        book = real(state_dir)
        aged = json.loads(json.dumps(book))
        tribe_reading.age(aged, set())
        sueno_watch.write_json(file, aged)
        return book
    with sueno_watch.turn(being.cfg, sueno_watch.CLOSE), being.env.context() as crossed:
        crossed.setattr(tribe_reading, 'ledger', ledger)
        texts = being.at(21).check()
    for hours in (25, 49):
        being.at(hours)
        tribe.reads()
        being.closes(day_close.day_of(being.now))
        texts += being.check()
    text = '\n'.join(texts)
    assert len(texts) == 3 and text.count(': 7 new') == 1 and text.count('is not known (cut)') == 1


def test_a_report_sent_before_there_was_a_ledger_loses_nothing_of_it(being):
    import tribe_reading
    tribe, texts = Tribe(being), []
    being.at(20.99).tries(latest=dict(began_at=being.now.isoformat()))

    def up(command):  # the report is due while the first one that is asked is waited for
        if not texts:
            texts.extend(being.at(21).check())
        return True
    being.env.setattr(tribe_reading, 'up', up)
    with sueno_watch.turn(being.cfg, sueno_watch.CLOSE):
        tribe.reads([('https://o.example/new', NEW)], emma=('not_read', 'no_route'))
    [text] = texts
    assert 'what comes now is told tomorrow' in text and 'olive' not in text
    being.at(25)
    tribe.reads()
    being.closes(day_close.day_of(being.now))
    [text] = being.check()
    assert 'olive (2 days): 1 new' in text and 'emma: not read (no_route). (1 of 2 days)' in text


def test_what_came_before_the_cut_is_not_told_again_when_the_close_ends_late(being):
    tribe = Tribe(being)
    being.at(20).tries(latest=dict(began_at=being.now.isoformat()))
    with sueno_watch.turn(being.cfg, sueno_watch.CLOSE):
        tribe.reads([('https://o.example/new', NEW)])
        [text] = being.at(21).check()
        assert text.count('olive: 1 new') == 1 and 'The close has not ended' in text
    being.at(22).tries(latest=dict(result='not_closed', reason='the backup did not run'))
    being.at(25)
    tribe.reads()
    being.closes(day_close.day_of(being.now))
    [text] = being.check()
    assert 'olive: 1 new' not in text and 'Nothing new.' in text


def test_a_reading_in_progress_is_told_when_it_ends_and_one_that_was_cut_as_not_known(being):
    import tribe_reading
    tribe = Tribe(being)
    being.at(20).tries(latest=dict(began_at=being.now.isoformat()))

    def killed(*_):
        raise KeyboardInterrupt
    with sueno_watch.turn(being.cfg, sueno_watch.CLOSE), being.env.context() as power:
        power.setattr(tribe_reading, 'ask', killed)
        with pytest.raises(KeyboardInterrupt):
            tribe.reads()
        [text] = being.at(21).check()
        assert 'not known (cut)' not in text
    being.at(25)
    tribe.reads()
    being.closes(day_close.day_of(being.now))
    [text] = being.check()
    assert text.count('olive: what came of the reading is not known (cut).') == 1


def test_a_ledger_that_cannot_be_read_is_said_and_loses_nothing(being):
    import tribe_reading
    tribe = Tribe(being)
    being.at(1)
    tribe.reads([('https://o.example/new', NEW)])
    file = tribe_reading.ledger_file(being.watch)
    whole = file.read_text()
    file.write_text('{broken')
    being.closes()
    assert 'What others share could not be read. (JSONDecodeError)' in being.check()[0]
    file.write_text(whole)
    being.at(25)
    tribe.reads()
    being.closes(day_close.day_of(being.now))
    assert '1 new' in being.check()[0]


def test_a_day_in_which_nothing_could_start_says_so_at_the_cut(being):
    assert being.at(20.9).check() == []
    [text] = being.at(21).check()
    assert 'The day did not close. No try to close it could begin.' in text


def test_a_host_that_was_off_at_the_cut_tells_the_day_when_it_is_back(being):
    [text] = being.at(26).check()
    assert DAY in text and being.check() == []


# Once, and what is not known.

def test_a_day_is_sent_once(being):
    being.at(1).closes()
    assert len(being.check()) == 1 and being.check() == [] and being.at(21).check() == []
    [one] = being.sent()
    assert one['dedup'] == f"daily_report:{being.s.profile['being']}:{DAY}"
    assert one['payload']['module'] == 'daily_report' and one['payload']['dedup'] == one['dedup']
    assert being.record()['days'][DAY]['result'] == 'sent'


@pytest.mark.parametrize('how', ['dies', 'out of time', 'refused'])
def test_what_is_not_known_to_have_arrived_is_not_sent_again_and_is_said(being, how):
    being.at(1).sleeps(learned('Alpha', 'the first'))
    being.closes()
    real = subprocess.run

    def breaks(command, **kw):
        if 'admit' not in command:
            return real(command, **kw)
        assert being.record()['days'][DAY]['result'] == 'unknown'  # kept before
        if how == 'dies':
            raise KeyboardInterrupt
        if how == 'out of time':
            raise subprocess.TimeoutExpired(command, 5)
        return subprocess.CompletedProcess(command, 1, '', 'no')
    with being.env.context() as broken:
        broken.setattr(subprocess, 'run', breaks)
        if how == 'dies':
            with pytest.raises(KeyboardInterrupt):
                being.check()
        else:
            assert being.check() == []
    assert being.check() == [] and being.at(21).check() == []
    being.at(25).closes(day_close.day_of(being.now))
    [text] = being.check()
    assert f'The report of {DAY} was not received for certain' in text
    assert 'the first' in (being.watch / 'daily-reports' / f'{DAY}.md').read_text()
    being.at(49).closes(day_close.day_of(being.now))
    assert 'not received' not in being.check()[0]  # said once


def test_what_was_not_received_is_said_until_a_report_that_says_it_is_received(being):
    real = daily_report.admit
    with being.env.context() as broken:
        broken.setattr(daily_report, 'admit', lambda *_: dict(result='refused'))
        for hours in (1, 25):
            being.at(hours).closes(day_close.day_of(being.now))
            assert being.check() == []
    assert daily_report.admit is real
    being.at(49).closes(day_close.day_of(being.now))
    [text] = being.check()
    assert text.count('was not received for certain') == 2
    being.at(73).closes(day_close.day_of(being.now))
    assert 'not received' not in being.check()[0]


def test_a_conversation_that_the_new_core_does_not_have_gets_nothing_yet(being, capsys):
    being.at(1).closes()
    being.s.control(engine='old')
    assert being.check() == [] and 'is not of the new core' in capsys.readouterr().out
    being.s.control()
    assert len(being.check()) == 1


@pytest.mark.parametrize('wrong, says', [
    (dict(not_harvested={}), 'not in not_harvested'), (dict(not_harvested={WHERE: ' '}), 'not in not_harvested'),
    (dict(report=dict(conversation='100:1'), not_harvested={'100:1': 'why'}), 'one that the harvest asks'),
    (dict(report=dict(conversation=WHERE, language='xx')), 'must be one of en, es'), (dict(day=None), 'needs the day block'),
    (dict(report=dict(conversation='#Dream')), 'CHAT:THREAD'), (dict(report={}), 'takes conversation')])
def test_it_goes_only_to_a_conversation_that_the_harvest_does_not_ask(being, capsys, monkeypatch, wrong, says):
    import session_harvest
    monkeypatch.setattr(session_harvest, 'named_entries', lambda profile: [(None, dict(conversation='100:1'), 'One')])
    being.at(1).closes()
    being.configure(dict(json.loads(Path(being.s.cfg).read_text()), **wrong))
    assert being.check() == [] and says in capsys.readouterr().out


def test_the_first_day_tells_only_its_own_sleeps_and_nothing_of_the_one_before(being):
    (being.watch / 'daily-report.json').unlink()
    being.at(-2).sleeps(learned('Alpha', 'from before'))
    being.at(1).closes()
    [text] = being.check()
    assert 'from before' not in text and 'There was none.' in text


def test_a_sleep_of_the_first_second_of_the_first_day_is_told(being):
    being.at(0).sleeps(learned('Alpha', 'at six'))
    being.at(1).closes()
    assert '"at six"' in being.check()[0]


def test_the_record_and_the_texts_do_not_grow(being):
    for n in range(20):
        being.at(24 * n + 1).closes(day_close.day_of(being.now))
        assert len(being.check()) == 1
    assert len(being.record()['days']) == len(list((being.watch / 'daily-reports').iterdir())) == daily_report.DAYS


# What it says of a sleep.

def test_what_a_sleep_did_is_told_in_short(being):
    being.at(1).sleeps(
        'request 12345678: collected, 3 item(s)', 'written: 5 item(s)', 'planned: 1, 2', 'longest wait, asked now: 7.8 days, Alpha', 'notices: 3 open',
        'skills: nothing to decide', 'recovery: asked Alpha, part 1 of 2, 12345678', 'recovery: 21 part(s) not read yet',
        learned('Alpha, the Topic', 'one', 'a "quoted": title', 'three', 'four'),
        'learned in Beta, between a and b, by a body:\n  - "a proposal": a skill proposal, for review [r#1]',
        'not asked: Gamma, 3 turn(s) never asked about, waiting since 2026-01-01: no time',
        'not asked: Delta, 3 turn(s). They begin to leave its reach on 2026-01-02 00:00 UTC',
        'not applied: "x" [r#1], from Beta: held', 'second answer: 2 item(s) of r, from Beta, wait',
        'something that went wrong ' + 'x' * 400)
    being.closes()
    [text] = being.check()
    assert '- Alpha, the Topic: "one", "a "quoted": title", "three", and 1 more\n' in text
    for said in ('New in the memory: 4.', 'proposals): 1.', 'not asked yet: 1.', 'Not written yet: 3.', 'to be read: 21.',
                 '- not asked: Delta', '- something that went wrong'):
        assert said in text, text
    assert not any(quiet in text for quiet in ('12345678', 'recovery', 'planned', 'longest wait', 'notices', 'nothing to decide', 'x' * 300))


def test_a_record_set_aside_whose_pair_changed_is_told_until_it_is_read_again(being, monkeypatch):
    import memoryctl
    import set_aside
    from session_harvest import pool_owner
    monkeypatch.setattr(memoryctl, 'DB_PATH', Path(pool_owner(daily_report.harvest_of(being.cfg)[1])['database']))
    monkeypatch.setattr(memoryctl, 'BASE_DIR', memoryctl.DB_PATH.parent)
    of = {}
    with daily_report.closing(memoryctl.connect()) as con:
        for title in ('Short', 'Long'):
            of[title] = memoryctl.add_text('library', title, f'{title}: the ferry')
        uids = {title: con.execute('SELECT record_uid FROM chapters WHERE id=?', (cid,)).fetchone()[0] for title, cid in of.items()}
    set_aside.decide(memoryctl, uids['Short'], 1, uids['Long'], 1, 'the same trip')
    being.at(1).closes()
    [text] = being.check()
    assert 'Set aside' not in text
    memoryctl.update_chapter(None, record_uid=uids['Long'], content='The ferry was cancelled.')
    being.at(25).closes(daily_report.back(DAY, -1))
    [text] = being.check()
    assert 'until one of the two changed: 1.' in text and 'read both again: "Short".' in text


def test_marks_that_cannot_be_read_are_said_and_hide_nothing_else(being, monkeypatch):
    monkeypatch.setattr('set_aside.waiting', lambda con: 1 / 0)
    being.at(1).closes()
    [text] = being.check()
    assert 'wait to be read again (ZeroDivisionError)' in text and '**Backup.**' in text


@pytest.mark.parametrize('state, says', [('interrupted', 'because you came back'), ('stopped', 'One was stopped')])
def test_a_sleep_that_did_not_end_well_is_told_as_it_was(being, state, says):
    being.at(1).sleeps('something', state=state)
    [text] = being.at(21).check()
    assert says in text


def test_a_sleep_in_progress_is_left_for_the_next_report(being):
    being.at(20).sleeps(learned('Alpha', 'half of it'), state='sleeping')
    [text] = being.at(21).check()
    assert 'still in progress' in text and 'half of it' not in text


def test_a_sleep_whose_run_still_writes_is_left_for_the_next_report(being):
    # The watcher took it off as active; its run has not written what it did.
    being.at(20).sleeps(state='done', report='pending')
    with sueno_watch.turn(being.cfg, sueno_watch.SLEEP):
        [text] = being.at(21).check()
    assert 'still in progress' in text and 'Nothing new' not in text
    [wake] = (being.watch / 'wakes').iterdir()
    being.at(20).sleeps(learned('Alpha', 'written later'), report='written')
    being.at(25).closes(day_close.day_of(being.now))
    [text] = being.check()
    assert '"written later"' in text and being.record()['told'] == wake.stem


@pytest.mark.parametrize('lines', [(), ('request 12345678: collected, 3 item(s)',)])
def test_a_sleep_whose_run_was_cut_while_it_wrote_is_not_told_as_one_with_nothing_new(being, lines):
    being.at(1).sleeps(*lines, report='pending')
    being.closes()
    [text] = being.check()
    assert 'something may be missing' in text and 'Nothing new' not in text


def test_the_run_of_a_sleep_says_when_its_report_is_written(being, monkeypatch):
    import harvest_sueno
    monkeypatch.setenv('SUENO_NOW', NOW.isoformat())
    assert being.s.wake() == 'woke (silence)'
    [path] = (being.watch / 'wakes').iterdir()
    real, seen = harvest_sueno.tell_and_report, []

    def writes(*args):
        seen.append(json.loads(path.read_text())['report'])
        real(*args)
    monkeypatch.setattr(harvest_sueno, 'tell_and_report', writes)
    being.s.sh('night')
    assert seen == ['pending'] and json.loads(path.read_text())['report'] == 'written'


def test_stop_is_said(being):
    being.s.outbox.mkdir()
    being.s.stop.touch()
    [text] = being.at(21).check()
    assert 'STOP' in text


def test_it_speaks_the_language_of_its_person_and_every_word_is_in_each(being):
    def shape(words):
        return {k: shape(v) if isinstance(v, dict) else sorted(daily_report.re.findall(r'\{\w+\}', v)) for k, v in words.items()}
    assert shape(daily_report.WORDS['en']) == shape(daily_report.WORDS['es'])
    being.configure(dict(json.loads(Path(being.s.cfg).read_text()), report=dict(conversation=WHERE, language='es')))
    being.at(1).closes()
    [text] = being.check()
    assert text.startswith('**Informe del día, ') and 'El día cerró' in text


# Whether it wakes a turn, with real sleeps and real comparisons.

def test_it_wakes_only_when_there_is_something_to_judge_and_the_orders_come_with_it(being, monkeypatch):
    box = Skills(being.s, monkeypatch)
    being.configure(json.loads(Path(being.s.cfg).read_text()))
    box.cfg = being.cfg
    monkeypatch.setenv('SUENO_NOW', NOW.isoformat())
    differs(box)
    # A day of its own: the one of the real sleep.
    day = day_close.day_of(NOW)
    (being.watch / 'daily-report.json').unlink()
    assert sueno_watch.report_day(being.cfg, False) is None
    assert being.s.wake() == 'woke (silence)'
    box.sleep()
    being.now = NOW
    being.closes(day)
    [text] = being.check()
    [one] = being.sent()
    assert one['payload']['wake'] is True and 'To decide: beta, delta, alpha.' in text and 'One ended at' in text
    # By the text alone it brings one and keeps one, an hour later. With the rest decided too, the next report wakes nobody.
    monkeypatch.setenv('SUENO_NOW', (NOW + HOUR).isoformat())
    for what, name in (('bring', 'alpha'), ('keep', 'beta'), ('not-for-me', 'delta')):
        done = box.does(text, what, name, reason=f'why-{name}')
        assert done.returncode == 0, done.stderr
    being.now = NOW + 24 * HOUR
    box.next_sleep(monkeypatch)
    being.closes(day_close.day_of(being.now))
    [text] = being.check()
    assert being.sent()[-1]['payload']['wake'] is False and 'Nothing to decide.' in text and '---' not in text
    assert all(text.count(f'why-{name}') == 1 for name in ('alpha', 'beta', 'delta'))
    being.now = NOW + 48 * HOUR
    box.next_sleep(monkeypatch, days=2)
    being.closes(day_close.day_of(being.now))
    assert 'why-' not in being.check()[0]  # said once


@pytest.mark.parametrize('fraction', [0, 1, 500_000, 999_999])
@pytest.mark.parametrize('seconds', [-1, 0, 1])
def test_a_decision_at_the_edge_of_what_is_kept_as_told_is_told_once(being, monkeypatch, fraction, seconds):
    box = Skills(being.s, monkeypatch)
    being.configure(json.loads(Path(being.s.cfg).read_text()))
    box.cfg = being.cfg
    (being.watch / 'daily-report.json').unlink()
    being.at(1).closes()
    assert len(being.check()) == 1
    decided = being.now + HOUR
    monkeypatch.setenv('SUENO_NOW', decided.isoformat())
    box.publish('alpha', 'two')
    sleep_skills.subprocess.run(['git', '-C', str(box.checkout), 'fetch', '-q', 'origin', 'main'], check=True)
    commit = sleep_skills.subprocess.run(['git', '-C', str(box.checkout), 'rev-parse', 'FETCH_HEAD'], check=True,
                                         capture_output=True, text=True).stdout.strip()
    until = sleep_skills.time.monotonic() + 60
    seen = sleep_skills.installer(box.cfg, box.block, until, 'compare', '--repository', str(box.checkout), '--commit', commit,
                                  codes=(0, 3, 4))[1]
    [item] = seen['newer']
    sleep_skills.installer(box.cfg, box.block, until, 'bring', '--repository', str(box.checkout), '--commit', commit, '--skill',
                           'alpha', '--reason', 'why-alpha', '--here', item['here'], '--there', item['there'])
    counts = []
    for days in (1, 2, 3):  # a day after the decision, to the fraction: the edge of the margin
        being.now = decided + days * 24 * HOUR + dt.timedelta(seconds=seconds, microseconds=fraction)
        being.env.setenv('SUENO_NOW', being.now.isoformat())
        being.closes(day_close.day_of(being.now))
        [text] = being.check()
        counts.append(text.count('why-alpha'))
    assert counts == [1, 0, 0]


@pytest.mark.parametrize('broken', ['log', 'undecided'])
def test_what_of_the_skills_cannot_be_read_wakes_nobody_by_itself(being, monkeypatch, broken):
    box = Skills(being.s, monkeypatch)
    being.configure(json.loads(Path(being.s.cfg).read_text()))
    box.cfg = being.cfg
    monkeypatch.setenv('SUENO_NOW', NOW.isoformat())
    differs(box)
    (being.watch / 'daily-report.json').unlink()
    assert being.s.wake() == 'woke (silence)'
    box.sleep()
    orders = box.report()
    for what, name in (('bring', 'alpha'), ('keep', 'beta'), ('not-for-me', 'delta')):
        assert box.does(orders, what, name, reason=f'why-{name}').returncode == 0
    being.now = NOW
    being.closes(day_close.day_of(NOW))
    with monkeypatch.context() as breaks:
        breaks.setattr(sleep_skills, broken, lambda *_: (_ for _ in ()).throw(sleep_skills.Refused('out_of_time')))
        [text] = being.check()
        assert '`--skill' not in box.report()
    assert being.sent()[-1]['payload']['wake'] is False and '---' not in text and 'out_of_time' in text
    if broken == 'log':
        assert 'Nothing to decide.' in text and being.record()['skills']['told'] == []
        being.now = NOW + 24 * HOUR
        box.next_sleep(monkeypatch)
        being.closes(day_close.day_of(being.now))
        assert being.check()[0].count('why-') == 3  # what was not read is not lost
    else:
        assert 'could not be checked whether these are decided: beta, delta, alpha.' in text and text.count('why-') == 3


def test_skills_that_cannot_be_read_hide_nothing_else(being, monkeypatch):
    being.cfg['skills'] = dict(repository='/nowhere')
    monkeypatch.setattr(sleep_skills, 'facts', lambda *_: 1 / 0)
    being.at(1).closes()
    sueno_watch.report_day(being.cfg, False)
    text = being.sent()[0]['payload']['text']
    assert 'It could not be read. (ZeroDivisionError)' in text and '**Backup.** Verified' in text


def test_the_watcher_sends_it_at_the_end_of_its_check_and_a_dry_one_does_not(being, monkeypatch):
    monkeypatch.setattr(day_close, 'ask', lambda *_: None)
    being.at(1).closes()
    before = {str(p): p.read_bytes() for p in being.watch.rglob('*') if p.is_file()}
    sueno_watch.run(being.cfg, SimpleNamespace(action='check', dry_run=True))
    assert being.sent() == [] and {str(p): p.read_bytes() for p in being.watch.rglob('*') if p.is_file()} == before
    monkeypatch.setattr(sueno_watch, 'check', lambda *a, **k: (_ for _ in ()).throw(OSError('a sleep that goes wrong')))
    with pytest.raises(OSError):
        sueno_watch.run(being.cfg, SimpleNamespace(action='check', dry_run=False))
    assert len(being.sent()) == 1


def test_without_the_block_nothing_of_it_runs(being):
    being.at(1).closes()
    del being.cfg['report']
    assert being.check() == []


@pytest.mark.parametrize('zone, closed, copy', [
    ('America/Argentina/Cordoba', '00:17 (2027-01-01)', 'of 00:16 (2027-01-01)'), ('UTC', '03:17 (2027-01-01)', 'of 03:16 (2027-01-01)')])
def test_the_close_says_its_date_when_it_is_not_of_the_day_that_is_told(zone, closed, copy):
    say = dict(daily_report.WORDS['en'], zone=zone)
    tries = dict(sleep=dict(how='closed', closed_at='2027-01-01T03:17:00+00:00', we=dict(state='going'),
                            backup=dict(created_at='2027-01-01T03:16:00+00:00', bytes=10**9)))
    (line,), _, (backup,) = daily_report.closing_lines(tries, say, '2026-12-31')
    assert closed in line and copy in backup
    (line,), _, (backup,) = daily_report.closing_lines(tries, say, '2027-01-01')
    assert '2027' not in line + backup
