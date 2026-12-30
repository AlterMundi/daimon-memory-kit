"""The bodies of one being keep up to date by themselves (scripts/we_exchange.py), through real sleeps: two real memories, the
one of this body and another's, served by same_being_sync as the other machine would. The core, the engine flag and
daimon-matrix's client are synthetic."""
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import harvest_sueno
import same_being_sync as sync
import session_harvest as harvest
import sueno_watch
import we_exchange
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    ONE_PRACTICE, answering_turn, core_profile, core_store, harvest_original, profile, put_docs)
from tests.test_sueno import DAY, SCRIPTS, human_turn, nights, watched  # noqa: F401 - fixtures

PEER = r'''#!{python}
"""daimon --capability-key-fd N ... sync peer-pull: pages of events, as the control file says."""
import json, os, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
value = lambda name: args[args.index(name) + 1]
assert os.read(int(value('--capability-key-fd')), 99) == b'a key' and value('--target-embodiment-id') == 'embodiment:cata'
with open(here / 'peer-calls', 'a') as calls:
    calls.write(value('--sync-request-id') + '\n')
pages = json.loads((here / 'peer-pages').read_text())
if not pages:
    print('a private text', file=sys.stderr)
    sys.exit(4)
(here / 'peer-pages').write_text(json.dumps(pages[1:] or [[0, False]]))
print(json.dumps(dict(schema='dm.cli.result/v1', response=dict(ok=True, result=dict(events=pages[0][0], more=pages[0][1])))))
'''


class Memory:
    """One body's memory, used through DMK's own command."""

    def __init__(self, db, name):
        self.db, self.name = Path(db), name
        self.db.parent.mkdir(exist_ok=True)
        self.binding = self.db.parent / f'{name}-we-binding.json'
        self.owner = dict(being_ref='being', body_ref=name, embodiment_id=f'embodiment:{name}',
                          incarnation_id=f'incarnation:{name}', pool_lineage=f'pool-{name}')
        self.binding.write_text(json.dumps(self.owner))
        self.serve = [sys.executable, '-B', str(SCRIPTS / 'same_being_sync.py'), 'serve', '--database', str(db),
                      '--binding', str(self.binding)]

    def run(self, code, *args):
        env = {'PATH': '/usr/bin:/bin', 'HMK_DB_PATH': str(self.db), 'HMK_AGENT_MEMORY_BASE': str(self.db.parent),
               'PYTHONPATH': str(SCRIPTS)}
        return json.loads(subprocess.run([sys.executable, '-B', '-c', 'import json, sys, memoryctl as m; a = json.loads('
                                          f'sys.argv[1]); print(json.dumps({code}))', json.dumps(args)], env=env, check=True,
                                         capture_output=True, text=True).stdout)

    def add(self, title, text):
        return self.run('m.add_text("episodes", a[0], a[1], event_ts=1700000000, metadata=dict(source_instance=a[2]))',
                        title, text, f'fixture.claude@{self.name}')

    def revise(self, chapter, text):
        self.run('m.update_chapter(a[0], content=a[1])', chapter, text)

    def link(self, one, other):
        self.run('m.add_link(a[0], a[1], "supports")', one, other)

    def rows(self, query='SELECT raw FROM chapters ORDER BY id'):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.db)) as con:
            return [row[0] if len(row) == 1 else row for row in con.execute(query)]


@pytest.fixture
def two(nights, tmp_path):  # noqa: F811
    s = nights
    here, cata = Memory(s.db, 'itaca'), Memory(tmp_path / 'cata' / 'library.db', 'cata')
    cata.run('m.init_db()')
    peer = tmp_path / 'peer'
    peer.mkdir()
    (peer / 'daimon').write_text(PEER.format(python=sys.executable))
    (peer / 'daimon').chmod(0o755)
    (peer / 'key').write_text('a key')
    s.pages = lambda *pages: (peer / 'peer-pages').write_text(json.dumps(pages))
    s.pages([0, False])
    s.peer_calls = lambda: (peer / 'peer-calls').read_text().split()
    backup = tmp_path / 'backup.json'
    backup.write_text(json.dumps(dict(database=str(s.db), snapshots=dict(
        directory=str(tmp_path / 'checkpoints'), max_count=3, max_bytes=2 ** 27, min_free_bytes=1, keep_latest=2, pins=[],
        retention_scope='database'))))
    s.we = dict(state_dir=str(tmp_path / 'we'), decides='100:2', binding=str(here.binding), backup_config=str(backup),
                bodies=dict(cata=dict(memory=cata.serve, events=[dict(
                    command=[str(peer / 'daimon')], key_file=str(peer / 'key'), target='embodiment:cata')])))
    s.configure(we=s.we, consolidate_in_sleep=True)
    s.here, s.cata = here, cata
    s.state = lambda: we_exchange.load_state(s.we)

    def question():
        """(its id, its text) of the open question."""
        asked = s.state()['asked']
        [text] = [e['payload']['text'] for e in s.journal() if e['dedup'] == f"harvest:{asked['id']}"]
        return asked['id'], text

    def decide(value, **more):
        rid, _ = question()
        put_docs(core_store(s.profile), harvest_original(rid),
                 *answering_turn(f'o-{rid[:12]}', value if isinstance(value, str) else f'<we>{json.dumps(value)}</we>', **more))
    s.question, s.decide = question, decide

    def quiet():
        """A sleep in which the harvest's own question, if there is one, has been answered."""
        for rid in list(harvest.pending_requests(s.profile)):
            s.answer(rid, '<harvest>{"items":[]}</harvest>')
        s.night()
        return s.report().split('\n## Sleep ')[-1]
    s.quiet = quiet
    return s


def exchange(s, value, sleeps=6):
    """Sleeps until the question is asked, the answer, and the sleep that writes it."""
    for _ in range(sleeps):
        if (s.state()['asked'] or {}).get('admitted'):
            break
        s.quiet()
    s.decide(value)
    return s.quiet()


def test_what_another_body_lived_arrives_waits_is_decided_and_is_written(two):
    s = two
    first, second = s.cata.add('A walk', 'we walked by the river'), s.cata.add('A dinner', 'we cooked for six')
    s.cata.link(first, second)
    s.cata.add('A test', 'nothing of this lasts')
    s.pages([128, True], [7, False])
    report = s.quiet()
    assert '/we cata: 135 new events, 3 new records' in report and len(set(s.peer_calls())) == 2
    assert s.here.rows() == []  # it arrived, and nobody decided: nothing of it is in memory
    for _ in range(3):
        if s.state()['asked']:
            break
        s.quiet()
    rid, text = s.question()
    assert '1. A walk · 2023-11-14 · lived by fixture.claude@cata · episodes: we walked by the river' in text
    assert s.here.rows() == []
    s.decide(dict(take='all', leave=[dict(n=3, why='only a test')]))
    assert 'of 3 record(s), 2 taken and 1 left' in s.quiet()
    assert s.here.rows() == ['we walked by the river', 'we cooked for six']
    assert [json.loads(m)['source_instance'] for m in s.here.rows('SELECT source_metadata_json FROM chapters')] == [
        'fixture.claude@cata'] * 2
    assert s.here.rows('SELECT link_type FROM chapter_links') == ['supports']
    assert not list((s.tmp / 'we').glob('arrived/*/*')) and not list((s.tmp / 'we').glob('*.tmp'))
    assert [e['state'] for e in json.loads((s.tmp / 'checkpoints/control/operations.json').read_text())['entries'].values()] == [
        'complete']
    for _ in range(3):  # what was taken and what was left are not brought again
        assert '0 new records' in s.quiet() and s.state()['asked'] is None
    s.cata.revise(3, 'it lasted after all')  # one left out that its body changed is another one
    assert '1 new records' in s.quiet()


def test_both_bodies_change_the_same_one_and_the_two_versions_stay(two):
    s = two
    mine = s.here.add('A song', 'as it was written here')
    back = dict(s.we, state_dir=str(s.tmp / 'we-cata'), binding=str(s.cata.binding), bodies=dict(itaca=dict(memory=s.here.serve)))
    (s.tmp / 'backup-cata.json').write_text((s.tmp / 'backup.json').read_text().replace(str(s.db), str(s.cata.db)).replace(
        'checkpoints', 'checkpoints-cata'))
    back['backup_config'] = str(s.tmp / 'backup-cata.json')
    cfg = dict(sueno_watch.load(s.cfg), we=back)
    assert we_exchange.pull(cfg) == ['/we itaca: 1 new records']
    state = we_exchange.load_state(back)
    state['taken'] = [key for key, *_ in we_exchange.undecided(back, state)]
    we_exchange.write(back, state, lambda effect: None, [])
    assert s.cata.rows() == ['as it was written here']
    s.cata.revise(1, 'as it was sung there')
    s.here.revise(mine, 'as it is sung here now')
    exchange(s, dict(take='all'))
    assert s.here.rows() == ['as it is sung here now', 'as it was sung there']
    assert '1. A song · 2023-11-14 · lived by fixture.claude@itaca · episodes · CHANGED THERE' in json.dumps(s.journal(), ensure_ascii=False)
    s.quiet()
    assert '0 new records' in s.quiet()


def test_what_was_mine_comes_back_without_a_question_or_a_copy(two):
    s = two
    s.here.add('A song', 'mine')
    back = dict(state_dir=str(s.tmp / 'x'), binding=str(s.cata.binding), backup_config=str(s.tmp / 'b.json'),
                decides='100:2', bodies=dict(itaca=dict(memory=s.here.serve)))
    (s.tmp / 'b.json').write_text((s.tmp / 'backup.json').read_text().replace(str(s.db), str(s.cata.db)).replace(
        'checkpoints', 'other-checkpoints'))
    we_exchange.pull(dict(sueno_watch.load(s.cfg), we=back))
    state = we_exchange.load_state(back)
    state['taken'] = [key for key, *_ in we_exchange.undecided(back, state)]
    we_exchange.write(back, state, lambda effect: None, [])
    theirs = s.cata.add('An answer', 'to that song')
    s.cata.link(theirs, 1)
    s.quiet()
    exchange(s, dict(take='all'))
    s.quiet()
    s.quiet()
    assert s.here.rows() == ['mine', 'to that song']
    assert s.here.rows('SELECT count(*) FROM chapter_links') == [1]  # it hangs from the one that was here


@pytest.mark.parametrize('answer', ['all of them', '<we>all</we>', '<we>{"take":"all"}</we><we>{"take":[]}</we>',
                                    dict(take=[1, 9]), dict(take=[1], leave=[dict(n=1, why='x')]), dict(leave=[]),
                                    dict(take='all', leave=[dict(n=1)])])
def test_an_answer_that_cannot_be_read_takes_nothing_and_is_asked_again(two, answer):
    s = two
    s.cata.add('A walk', 'by the river')
    assert 'has no usable answer' in exchange(s, answer)
    assert s.here.rows() == [] and s.state()['taken'] == []
    exchange(s, dict(take=[1]))
    assert s.here.rows() == ['by the river']


def test_one_neither_taken_nor_left_is_asked_again(two):
    s = two
    s.cata.add('A walk', 'by the river')
    s.cata.add('A dinner', 'for six')
    exchange(s, dict(take=[2]))
    assert s.here.rows() == ['for six']
    exchange(s, dict(take='all'))
    assert s.here.rows() == ['for six', 'by the river']


def test_the_harvest_and_this_ask_the_same_conversation_by_turns(two):
    s = two
    s.cata.add('A walk', 'by the river')
    asked = []
    for n in range(8):
        s.cata.add(f'Day {n}', f'what was lived on day {n}')
        for rid in list(harvest.pending_requests(s.profile)):
            s.answer(rid, ONE_PRACTICE.format(f'a practice of day {n} that holds in every project'))
        if (s.state()['asked'] or {}).get('admitted'):
            s.decide(dict(take='all'))
        from tests.test_session_harvest import add_codex_turn
        add_codex_turn(s.tmp, 100 + n, int(s.at.timestamp() * 1000))
        s.night()
        we, own = bool(s.state()['asked']), bool([1 for _, record in s.pending().values() if record['destination'] == '100:2'])
        assert not (we and own)
        asked.append('we' if we else 'own' if own else '-')
    assert 'we' in asked and 'own' in asked and 'we we' not in ' '.join(asked), asked


def test_a_body_that_does_not_answer_is_said_in_the_report_and_what_the_others_have_goes_on(two):
    s = two
    s.pages()
    s.cata.add('A walk', 'by the river')
    report = s.quiet()
    assert 'events not brought whole (it ended with code 4' in report and '1 new records' in report
    assert 'last whole exchange: never' in report and 'private' not in report
    s.configure(we=dict(s.we, bodies=dict(gone=dict(memory=['/nowhere/ssh', 'gone']), **s.we['bodies'])))
    s.pages([3, False])
    report = s.quiet()
    assert '/we gone: records not brought whole (it could not be called (FileNotFoundError))' in report
    assert '/we cata: 3 new events, 0 new records\n' in report
    assert s.told() == {}


def test_a_cut_pull_goes_on_in_the_next_sleep(two, monkeypatch):
    s = two
    monkeypatch.setattr(sync, 'MAX_RECORDS', 2)
    small = s.tmp / 'small.py'
    small.write_text(f'import sys\nsys.path.insert(0, {str(SCRIPTS)!r})\nimport same_being_sync as sync\nsync.MAX_RECORDS = 2\n'
                     'sys.exit(sync.main())\n')
    s.we['bodies']['cata']['memory'] = [sys.executable, '-B', str(small), *s.cata.serve[3:]]
    s.configure(we=s.we)
    for n in range(5):
        s.cata.add(f'Day {n}', f'what was lived on day {n}')
    real, calls = we_exchange.run_json, []

    def cut(command, **how):
        calls.append(command)
        if 'serve' in command and sum('serve' in one for one in calls) == 2:
            raise ValueError('it did not answer in time')
        return real(command, **how)
    monkeypatch.setattr(we_exchange, 'run_json', cut)
    assert 'records not brought whole (it did not answer in time)' in s.quiet()
    assert len(we_exchange.undecided(s.we, s.state())) == 2
    assert '3 new records' in s.quiet()
    exchange(s, dict(take='all'))
    exchange(s, dict(take='all'))  # the first one was asked with what had arrived by then
    assert sorted(s.here.rows()) == [f'what was lived on day {n}' for n in range(5)]


def test_a_record_that_is_refused_does_not_keep_the_others_out_and_is_told_by_its_age(two, monkeypatch):
    s = two
    for n in range(4):
        s.cata.add(f'Day {n}', f'what was lived on day {n}')
    real = we_exchange.call

    def refuse(we, script, *args):
        if 'apply' in args and 'day 2' in Path(args[args.index('--packet') + 1]).read_text():
            raise ValueError('it ended with code 1')
        return real(we, script, *args)
    monkeypatch.setattr(we_exchange, 'call', refuse)
    report = exchange(s, dict(take='all'))
    assert '3 record(s) of the other bodies written; 1 not written' in report
    assert len(s.here.rows()) == 3 and len(s.state()['taken']) == 1
    monkeypatch.setattr(we_exchange, 'call', real)
    s.quiet()
    assert len(s.here.rows()) == 4 and s.state()['taken'] == []


@pytest.mark.parametrize('point', ['decided', 'written'])
def test_a_sleep_cut_while_it_writes_goes_on_and_writes_each_one_once(two, monkeypatch, point):
    s = two
    s.cata.add('A walk', 'by the river')
    for _ in range(4):
        if s.state()['asked']:
            break
        s.quiet()
    s.decide(dict(take='all'))
    real = we_exchange.call

    class Cut(BaseException):
        pass

    def cut(we, script, *args):
        if point == 'written':
            real(we, script, *args)
        raise Cut
    monkeypatch.setattr(we_exchange, 'call', cut)
    with pytest.raises(Cut):
        s.quiet()
    monkeypatch.setattr(we_exchange, 'call', real)
    s.sh('night')
    assert s.here.rows() == ['by the river']
    entries = json.loads((s.tmp / 'checkpoints/control/operations.json').read_text())['entries']
    assert [e['state'] for e in entries.values()] == ['complete'] and s.state()['checkpoint'] is None


@pytest.mark.parametrize('arrives', ['stop', 'human'])
def test_stop_or_a_human_holds_the_writing(two, monkeypatch, arrives):
    s = two
    s.cata.add('A walk', 'by the river')
    for _ in range(4):
        if s.state()['asked']:
            break
        s.quiet()
    s.decide(dict(take='all'))
    real = harvest_sueno.guard

    def guard(cfg, effect):
        if effect == 'writing':
            if arrives == 'stop':
                s.outbox.mkdir(exist_ok=True)
                s.stop.touch()
            else:
                human_turn(s.gateway, s.at + 4 * dt.timedelta(hours=1))
        return real(cfg, effect)
    monkeypatch.setattr(harvest_sueno, 'guard', guard)
    s.quiet()
    assert s.here.rows() == [] and len(s.state()['taken']) == 1
    monkeypatch.setattr(harvest_sueno, 'guard', real)


def test_stop_brings_nothing(two):
    s = two
    s.outbox.mkdir(exist_ok=True)
    s.stop.touch()
    [line] = we_exchange.pull(sueno_watch.load(s.cfg))
    assert line.count('STOP is present') == 2 and not (s.tmp / 'peer/peer-calls').exists()


# The one notice, by age.

def test_a_week_without_a_whole_exchange_is_told_once_and_the_next_one_closes_it(two, watched):  # noqa: F811
    s = two
    s.quiet()
    good = s.at
    s.configure(alerts_worker_profile=str(s.worker))
    while s.at - good < 7 * DAY - dt.timedelta(hours=3):
        s.check(120)
        assert 'no_exchange' not in s.told()
    s.check(200)
    [(summary, action)] = s.told()['no_exchange']
    assert 'cata' in summary and good.strftime('%Y-%m-%dT%H:%M:%SZ') in summary and 'we_exchange.py status' in action
    we_exchange.pull(sueno_watch.load(s.cfg))
    s.check()
    assert 'no_exchange' not in s.told()


def test_what_nobody_decides_for_a_week_is_told_although_every_exchange_is_whole(two, watched):  # noqa: F811
    s = two
    s.cata.add('A walk', 'by the river')
    first = s.at
    while s.at - first < 8 * DAY:
        we_exchange.pull(sueno_watch.load(s.cfg))
        s.check(12 * 60)
        assert ('no_exchange' in s.told()) == (s.at - first > 7 * DAY - dt.timedelta(hours=1)), s.at - first


def test_one_that_never_was_and_one_that_cannot_be_worked_out_are_told_too(two, watched):  # noqa: F811
    s = two
    s.check()
    s.check(7 * 24 * 60)
    assert len(s.told()['no_exchange']) == 1
    s.configure(we=dict(s.we, state_dir='relative'))
    s.check()
    assert len(s.told()['no_exchange']) == 1
    s.check(7 * 24 * 60)
    assert len(s.told()['no_exchange']) == 2
    s.configure(we=None)
    s.check()
    assert 'no_exchange' not in s.told()


# Configuration and the commands.

@pytest.mark.parametrize('wrong', [
    dict(bodies={}), dict(bodies={'Cata/..': dict(memory=['x'])}), dict(bodies=dict(cata={})), dict(decides=None),
    dict(state_dir='~/we'), dict(binding='we.json'), dict(bodies=dict(cata=dict(memory='ssh cata'))), dict(other=1)])
def test_a_wrong_configuration_is_said_and_the_harvest_goes_on(two, wrong):
    s = two
    s.configure(we=dict(s.we, **wrong))
    s.night()
    assert '/we: a step of the exchange' in s.report() and s.pending() and s.current_wake()['state'] == 'done'


def test_bodies_that_share_a_memory_exchange_only_events(two):
    s = two
    lane = s.we['bodies']['cata']['events']
    s.configure(we=dict(state_dir=s.we['state_dir'], bodies=dict(codex=dict(events=lane))))
    s.pages([2, False])
    assert '/we codex: 2 new events\n' in s.quiet() and s.state()['asked'] is None


def test_the_commands_say_states_and_numbers_and_show_gives_the_one_that_is_asked(two, capsys):
    s = two
    s.cata.add('A walk', 'by the river')
    for _ in range(4):
        if s.state()['asked']:
            break
        s.quiet()
    capsys.readouterr()
    assert we_exchange.main(['status', '--config', s.cfg]) == 0
    said = capsys.readouterr().out
    assert json.loads(said)['bodies']['cata']['waiting'] == 1 and 'river' not in said and 'walk' not in said
    assert we_exchange.main(['show', '--config', s.cfg, '--n', '1']) == 0
    assert json.loads(capsys.readouterr().out)['raw'] == 'by the river'
    assert we_exchange.main(['show', '--config', s.cfg, '--n', '2']) == 1


def test_a_page_that_does_not_fit_is_served_in_smaller_ones(two, monkeypatch):
    s = two
    for n in range(4):
        s.cata.add(f'Day {n}', str(n) * 3000)
    monkeypatch.setattr(sync, 'MAX_BYTES', 14_000)
    page = sync.serve(s.cata.db, s.cata.owner, dict(after=0, known=[], known_content=[]))
    assert 0 < len(page['records']) < 4 and page['more']
    monkeypatch.setattr(sync, 'MAX_BYTES', 2000)
    with pytest.raises(ValueError):
        sync.serve(s.cata.db, s.cata.owner, dict(after=0, known=[], known_content=[]))


def test_without_we_nothing_of_it_is_loaded(nights):  # noqa: F811
    done = subprocess.run([sys.executable, '-B', '-c', 'import sys; sys.argv = ["x", "status", "--config", sys.argv[1]]\n'
                           'import harvest_sueno\nharvest_sueno.main()\nassert "we_exchange" not in sys.modules', nights.cfg],
                          env=dict(os.environ, PYTHONPATH=str(SCRIPTS)), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
