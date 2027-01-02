"""The bodies of one being keep up to date by themselves (scripts/we_exchange.py): real memories, each served by
same_being_sync as the other machine would, and the command that the daily timer runs. daimon-matrix's client is synthetic."""
import datetime as dt
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

import same_being_sync as sync
import we_exchange

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
NOW = dt.datetime(2026, 12, 5, 9, tzinfo=dt.timezone.utc)
DAY = dt.timedelta(days=1)

PEER = r'''#!{python}
"""daimon --capability-key-fd N ... sync peer-pull: pages of events, as the control file says."""
import json, os, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
value = lambda name: args[args.index(name) + 1]
assert os.read(int(value('--capability-key-fd')), 99) == b'a key' and value('--target-embodiment-id') in ('embodiment:cata', 'embodiment:codex')
assert args[args.index('sync'):][:2] == ['sync', 'peer-pull']
with open(here / 'calls', 'a') as calls:
    calls.write(value('--sync-request-id') + '\n')
pages = json.loads((here / 'pages').read_text())
if not pages:
    print('a private text', file=sys.stderr)
    sys.exit(4)
if isinstance(pages[0], str):
    (here / 'pages').write_text(json.dumps(pages[1:]))
    if pages[0] == 'down':
        sys.exit(4)
    print(json.dumps(dict(schema='dm.cli.result/v1', response=dict(ok=False, error=dict(code=pages[0], retryable=False)))))
    sys.exit(3)
(here / 'pages').write_text(json.dumps(pages[1:] or [[0, False]]))
print(json.dumps(dict(schema='dm.cli.result/v1', response=dict(ok=True, result=dict(events=pages[0][0], more=pages[0][1])))))
'''


class Body:
    """One body with its memory, used through DMK's own commands."""

    def __init__(self, root, name):
        self.root, self.name, self.db = root / name, name, root / name / 'library.db'
        self.root.mkdir()
        self.owner = dict(being_ref='being', body_ref=name, embodiment_id=f'embodiment:{name}',
                          incarnation_id=f'incarnation:{name}', pool_lineage=f'pool-{name}')
        self.write('binding.json', self.owner)
        self.write('backup.json', dict(database=str(self.db), snapshots=dict(
            directory=str(self.root / 'checkpoints'), max_count=3, max_bytes=2 ** 27, min_free_bytes=1, keep_latest=2, pins=[],
            retention_scope='database')))
        self.serve = [sys.executable, '-B', str(SCRIPTS / 'same_being_sync.py'), 'serve', '--database', str(self.db),
                      '--binding', str(self.root / 'binding.json')]
        self.run('m.init_db()')

    def write(self, name, value):
        (self.root / name).write_text(value if isinstance(value, str) else json.dumps(value))
        return str(self.root / name)

    def run(self, code, *args):
        env = {'PATH': '/usr/bin:/bin', 'HMK_DB_PATH': str(self.db), 'HMK_AGENT_MEMORY_BASE': str(self.root),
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
        with closing(sqlite3.connect(self.db)) as con:
            return [row[0] for row in con.execute(query)]

    def configure(self, bodies, **more):
        self.config = self.write('we.json', dict(dict(
            state_dir=str(self.root / 'we'), binding=str(self.root / 'binding.json'),
            backup_config=str(self.root / 'backup.json'), bodies=bodies), **more))

    def exchange(self, *args):
        """What a run says."""
        done = subprocess.run([sys.executable, '-B', '-I', str(SCRIPTS / 'we_exchange.py'), 'run', '--config', self.config, *args],
                              env={'PATH': '/usr/bin:/bin', 'SUENO_NOW': os.environ['SUENO_NOW']}, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def checkpoints(self):
        path = self.root / 'checkpoints/control/operations.json'
        return [e['state'] for e in json.loads(path.read_text())['entries'].values()] if path.exists() else []


@pytest.fixture
def two(tmp_path, monkeypatch):
    """`itaca` and `cata`, each configured to bring from the other."""
    here, cata = Body(tmp_path, 'itaca'), Body(tmp_path, 'cata')
    here.configure(dict(cata=dict(memory=cata.serve)))
    cata.configure(dict(itaca=dict(memory=here.serve)))

    def at(moment):
        monkeypatch.setenv('SUENO_NOW', moment.isoformat())
    at(NOW)
    return SimpleNamespace(here=here, cata=cata, tmp=tmp_path, at=at)


@pytest.fixture
def peer(two):
    """daimon-matrix's client, as one lane of events from cata."""
    root = two.tmp / 'peer'
    root.mkdir()
    (root / 'daimon').write_text(PEER.format(python=sys.executable))
    (root / 'daimon').chmod(0o755)
    (root / 'key').write_text('a key')

    def enrol(body, at='client.json'):
        (root / at).write_text(json.dumps(dict(expected_server=dict(embodiment_id=body))))
        return dict(command=[str(root / 'daimon'), '--client-config', str(root / at)], key_file=str(root / 'key'), target='embodiment:cata')
    return SimpleNamespace(lane=enrol('embodiment:here'), enrol=enrol, another=lambda body: enrol(body, 'other.json'),
                           pages=lambda *pages: (root / 'pages').write_text(json.dumps(pages)),
                           calls=lambda: (root / 'calls').read_text().split())


# What closes it (SabioFable, 2026-12-30).

def test_an_empty_memory_receives_everything_in_one_run_and_the_second_one_brings_nothing(two):
    first, second = two.here.add('A walk', 'we walked by the river'), two.here.add('A dinner', 'we cooked for six')
    two.here.link(second, first)
    two.here.revise(first, 'we walked by the river, in the rain')
    assert two.cata.exchange() == '/we itaca: 2 new records\n'
    assert two.cata.rows() == ['we walked by the river, in the rain', 'we cooked for six']
    assert [json.loads(m)['source_instance'] for m in two.cata.rows('SELECT source_metadata_json FROM chapters')] == [
        'fixture.claude@itaca'] * 2
    assert two.cata.rows('SELECT event_ts FROM chapters') == [1700000000] * 2
    assert two.cata.rows('SELECT link_type FROM chapter_links') == ['supports']
    before = two.cata.db.read_bytes()
    assert two.cata.exchange() == '/we itaca: 0 new records\n' and two.cata.db.read_bytes() == before
    assert two.cata.checkpoints() == ['complete'] and not list((two.cata.root / 'we').glob('*.tmp'))
    # The other one gets back what is its own: neither a copy nor a change.
    assert two.here.exchange() == '/we cata: 0 new records\n' and two.here.exchange() == '/we cata: 0 new records\n'
    assert two.here.rows() == ['we walked by the river, in the rain', 'we cooked for six']


def test_a_body_that_nobody_writes_to_has_what_its_sibling_learned_yesterday(two):
    """The command of the unit that the timer starts, and nothing else of the kit: no sleep, no person, no conversation."""
    for day in range(8):
        two.here.add(f'Day {day}', f'what was learned on day {day}')
        two.at(NOW + day * DAY)
        [line] = re.findall('^ExecStart=(.*)$', (ROOT / 'templates/systemd/dmk-we-exchange.service').read_text(), re.M)
        argv = shlex.split(line.replace('%h/.local/share/daimon-memory-kit/runtime/current/scripts', str(SCRIPTS)).replace(
            '%h/.config/daimon-memory-kit/we.json', two.cata.config))
        assert '%h' not in ' '.join(argv) and argv[:3] == ['/usr/bin/python3', '-B', '-I']
        subprocess.run([sys.executable, *argv[1:]], check=True, capture_output=True)
        assert two.cata.rows()[-1] == f'what was learned on day {day}'
    timer = (ROOT / 'templates/systemd/dmk-we-exchange.timer').read_text()
    assert 'OnCalendar=*-*-* ' in timer and 'Persistent=true' in timer


DECIDE = '__import__("set_aside").decide(m, *a)'


def ferries(two, **texts):
    """The same records in both bodies, and of each body: how to decide, and what is set aside for which, by title."""
    for title, text in texts.items():
        two.cata.add(title, text)
    two.here.exchange()

    def act(body, title, other=None):
        kept = {name.split()[-1]: (uid, number) for name, uid, number in body.run(
            '[list(r) for r in m.connect().execute("SELECT title,record_uid,revision FROM chapters")]')}
        return body.run(DECIDE, *kept[title], *(kept[other] if other else (None, None)), 'the same trip')

    def aside(body):
        """{of each record with a mark, what it says: the title of the one that stays, or None when the mark does not hold}"""
        names = {uid: title.split()[-1] for title, uid in body.run('[list(r) for r in m.connect().execute("SELECT title,record_uid FROM chapters")]')}
        said = body.run('[[r["title"], r["set_aside"].get("stays")] for r in (m._read_chapter(r[0]) for r in '
                        'm.connect().execute("SELECT id FROM chapters")) if r.get("set_aside")]')
        return {title.split()[-1]: names.get(stays) for title, stays in said}

    def meet():
        two.at(dt.datetime.fromisoformat(os.environ['SUENO_NOW']) + DAY)
        for body in (two.here, two.cata, two.here, two.cata):
            body.exchange()
    return act, aside, meet


def test_one_set_aside_is_so_in_every_body_until_it_is_undone_and_is_no_newer(two):
    act, aside, meet = ferries(two, Short='We sailed on the ferry.', Long='The ferry took us to the island.')
    when = 'sorted(r[0] for r in m.connect().execute("SELECT updated_at FROM chapters"))'
    was = two.here.run(when), two.cata.run(when)
    act(two.here, 'Short', 'Long')
    meet()
    assert aside(two.here) == aside(two.cata) == dict(Short='Long')
    act(two.cata, 'Short')
    meet()
    assert aside(two.here) == aside(two.cata) == {}
    assert (two.here.run(when), two.cata.run(when)) == was  # some seconds later


def test_two_decisions_that_meet_in_a_chain_hold_none(two):
    act, aside, meet = ferries(two, A='ferry one', B='ferry two', C='ferry three')
    act(two.here, 'A', 'B')
    act(two.cata, 'B', 'C')
    meet()
    assert aside(two.here) == aside(two.cata) == dict(A=None, B=None)
    act(two.cata, 'B')
    meet()
    assert aside(two.here) == aside(two.cata) == dict(A='B')


def test_one_that_each_body_changed_is_not_taken_for_the_one_that_was_read(two):
    act, aside, meet = ferries(two, Short='ferry short', Long='ferry long')
    change = 'm.update_chapter(m.connect().execute("SELECT id FROM chapters WHERE title LIKE \'%Long\'").fetchone()[0], content=a[0])'
    two.here.run(change, 'ferry local')
    two.cata.run(change, 'ferry distant')
    act(two.here, 'Short', 'Long')
    assert aside(two.here) == dict(Short='Long')
    meet()
    for body in (two.here, two.cata):
        body.run('m.delete_chapter(m.connect().execute("SELECT id FROM chapters WHERE raw=?", (a[0],)).fetchone()[0])', 'ferry local')
    assert aside(two.here) == aside(two.cata) == dict(Short=None)


def test_one_that_both_changed_keeps_its_two_versions_and_holds_nothing_else(two):
    song = two.here.add('A song', 'as it was written')
    two.cata.exchange()
    two.cata.revise(1, 'as it was sung there')
    two.here.revise(song, 'as it is sung here')
    two.cata.add('A walk', 'by the river')
    two.here.add('A dinner', 'for six')
    assert two.here.exchange() == '/we cata: 2 new records\n'
    two.cata.exchange()
    for body in (two.here, two.cata):
        assert sorted(body.rows()) == ['as it is sung here', 'as it was sung there', 'by the river', 'for six']
    for _ in range(2):  # and it ends there: neither goes on giving the other a new one
        assert (two.here.exchange(), two.cata.exchange()) == ('/we cata: 0 new records\n', '/we itaca: 0 new records\n')
    two.here.revise(song, 'as it is sung now')  # one that only its own body changes goes on as the same one
    two.cata.exchange()
    assert sorted(two.cata.rows()) == ['as it is sung now', 'as it was sung there', 'by the river', 'for six']


def test_a_skill_or_a_setting_that_arrives_is_not_applied(two, peer, monkeypatch, capsys):
    """An event stays where daimon-matrix keeps what was received, and a memory that speaks of a skill is only a memory:
    these are all the commands there are, and no file outside the exchange's own is touched."""
    peer.pages([3, False])
    two.cata.add('SKILL.md', '---\nname: a-skill\n---\nDo this from now on.')
    two.here.configure(dict(cata=dict(memory=two.cata.serve, events=[peer.lane])))
    real, called = subprocess.run, []
    monkeypatch.setattr(subprocess, 'run', lambda command, **how: (called.append(command), real(command, **how))[1])
    files = {path for path in two.tmp.rglob('*') if path.is_file()}
    assert we_exchange.main(['run', '--config', two.here.config]) == 0
    assert capsys.readouterr().out == '/we cata: 3 new events, 1 new records\n'
    verbs = [next(word for word in command if word in ('peer-pull', 'serve', 'begin', 'apply', 'complete')) for command in called]
    assert verbs == ['peer-pull', 'serve', 'begin', 'apply', 'complete']
    new = {path.relative_to(two.tmp).parts[:2] for path in two.tmp.rglob('*') if path.is_file() and path not in files}
    assert new <= {('itaca', 'we'), ('itaca', 'checkpoints'), ('itaca', 'library.db-wal'), ('itaca', 'library.db-shm'),
                   ('cata', 'library.db-wal'), ('cata', 'library.db-shm'), ('peer', 'calls')}, new


# A memory that was restored, or that went two ways (SabioAstra, 2026-12-30).

def restored(two, change):
    """Itaca wrote a song, `change` corrected it, cata has it, and itaca came back from a copy of before."""
    song = two.here.add('A song', 'as it was written')
    copy = lambda one, other: [sqlite3.connect(one).backup(sqlite3.connect(other))]
    copy(two.here.db, two.tmp / 'copy.db')
    change(song)
    two.cata.exchange()
    copy(two.tmp / 'copy.db', two.here.db)
    assert two.here.rows() == ['as it was written']
    return song


def quiet(two):
    for _ in range(2):
        assert (two.here.exchange(), two.cata.exchange()) == ('/we cata: 0 new records\n', '/we itaca: 0 new records\n')


@pytest.mark.parametrize('changes', [1, 3])
def test_a_restored_memory_gets_back_what_it_had_given(two, changes):
    song = restored(two, lambda song: [two.here.revise(song, f'corrected {n}') for n in range(changes)])
    assert two.here.exchange() == '/we cata: 1 new records\n'
    last = f'corrected {changes - 1}'
    assert two.here.rows() == [last] == two.cata.rows()  # the same record, with what it was in its history
    assert two.here.rows('SELECT title FROM chapters') == ['A song']
    assert two.here.rows('SELECT json_extract(snapshot_json, \'$.raw\') FROM chapter_revisions') == ['as it was written']
    lived = two.here.run('[v["raw"] for v in m.history(a[0])]', song)
    assert {'as it was written', *(f'corrected {n}' for n in range(changes - 1))} <= set(lived)
    quiet(two)
    two.here.revise(song, 'and it goes on')
    two.cata.exchange()
    assert two.cata.rows() == ['and it goes on'] == two.here.rows()
    quiet(two)


def test_a_restored_memory_that_was_changed_again_keeps_both(two):
    song = restored(two, lambda song: two.here.revise(song, 'as it was corrected'))
    two.here.revise(song, 'as it was corrected after the copy')
    assert two.cata.exchange() == '/we itaca: 1 new records\n' and two.here.exchange() == '/we cata: 1 new records\n'
    both = ['as it was corrected', 'as it was corrected after the copy']
    assert sorted(two.here.rows()) == both == sorted(two.cata.rows())
    assert two.here.rows(f'SELECT raw FROM chapters WHERE id={song}') == ['as it was corrected after the copy']
    quiet(two)


def test_an_old_version_of_mine_that_comes_back_is_not_written_again(two):
    song = two.here.add('A song', 'one')
    two.cata.exchange()
    for text in ('two', 'one', 'three'):
        two.here.revise(song, text)
    assert two.here.exchange() == '/we cata: 0 new records\n' and two.here.rows() == ['three']


def test_one_that_is_too_large_to_be_sent_keeps_nothing_else_out(two, capsys):
    for text in ('before', 'x' * 20_000, 'after', 'and after'):
        two.cata.add(f'Day {text[:9]}', text)
    script = two.tmp / 'small.py'
    script.write_text(f'import sys\nsys.path.insert(0, {str(SCRIPTS)!r})\nimport same_being_sync as sync\nsync.MAX_BYTES = 12_000\n'
                      'sys.exit(sync.main())\n')
    two.here.configure(dict(cata=dict(memory=[sys.executable, '-B', str(script), *two.cata.serve[3:]])))
    assert in_process(two, capsys) == '/we cata: 3 new records, 1 too large to be sent. Last whole exchange: never\n'
    assert two.here.rows() == ['before', 'after', 'and after']
    assert in_process(two, capsys).startswith('/we cata: 0 new records, 1 too large')  # it is not forgotten
    two.here.configure(dict(cata=dict(memory=two.cata.serve)))
    assert in_process(two, capsys) == '/we cata: 1 new records\n'


def test_one_that_the_other_body_cannot_give_keeps_nothing_else_out(two, capsys):
    """A record of the exchange of before whose provenance is not there, in the first, a middle and the last place of a page."""
    ids = [two.cata.add(f'Day {n}', f'what was lived on day {n}') for n in range(5)]
    lost = [ids[0], ids[2], ids[4]]
    two.cata.link(ids[1], ids[3])
    two.cata.link(ids[1], ids[2])
    two.cata.link(ids[4], ids[3])
    kept = [two.cata.rows(f'SELECT book_id FROM chapters WHERE id={one}')[0] for one in lost]

    def managed(path):
        with closing(sqlite3.connect(two.cata.db)) as con, con:
            con.executemany('UPDATE books SET source_path=? WHERE id=?', [(path and f'{path}{n}', book) for n, book in enumerate(kept)])
    managed('hmk-native-sync:v1:')
    small_pages(two)
    said = ', 3 that it could not give (legacy native provenance needs the existing selected sidecar adapter). Last whole exchange: never\n'
    assert in_process(two, capsys) == '/we cata: 2 new records' + said
    assert two.here.rows() == ['what was lived on day 1', 'what was lived on day 3']
    assert two.here.rows('SELECT count(*) FROM chapter_links') == [1]
    assert two.here.rows('SELECT state FROM dmk_sync_edges') == ['applied']  # no link to nothing is kept
    assert in_process(two, capsys) == '/we cata: 0 new records' + said  # it is not forgotten
    managed(None)
    assert in_process(two, capsys) == '/we cata: 3 new records\n'
    assert two.here.rows('SELECT count(*) FROM chapter_links') == [3]
    assert in_process(two, capsys) == '/we cata: 0 new records\n'


@pytest.mark.parametrize('pages', ['one', 'small'])
def test_a_value_that_json_cannot_carry_keeps_nothing_else_out(two, capsys, pages):
    """In a record, which is also the end of a link of another page, and in a link of its own. The one that receives has one too."""
    ids = [two.cata.add(f'Day {n}', f'what was lived on day {n}') for n in range(3)]
    mine = two.here.add('Mine', 'of here')
    two.cata.link(ids[0], ids[1])
    two.cata.link(ids[1], ids[2])
    two.cata.link(ids[0], ids[2])
    for body, one in ((two.cata, ids[2]), (two.here, mine)):
        with closing(sqlite3.connect(body.db)) as con, con:
            con.execute('UPDATE chapters SET importance=? WHERE id=?', (float('inf'), one))
    if pages == 'small':
        small_pages(two)
    said = in_process(two, capsys)
    assert said.startswith('/we cata: 2 new records, 1 that it could not give (it has a value that JSON cannot carry)') and 'inf' not in said
    assert two.here.rows('SELECT count(*) FROM chapter_links') == [1]
    with closing(sqlite3.connect(two.cata.db)) as con, con:
        con.execute('UPDATE chapters SET importance=0.5')
        con.execute('UPDATE chapter_links SET weight=? WHERE src_chapter_id=? AND dst_chapter_id=?', (float('inf'), ids[1], ids[2]))
    assert '1 new records, 1 that it could not give (a link of it: it has' in in_process(two, capsys)
    assert two.here.rows('SELECT count(*) FROM chapter_links') == [2]
    with pytest.raises(ValueError, match='^it has a value that JSON cannot carry$'):
        sync.export(two.cata.db, two.cata.owner)


def test_why_a_record_cannot_be_given_quotes_nothing_of_it(two, monkeypatch):
    two.cata.add('A walk', 'by the river')
    monkeypatch.setattr(sync, 'logical_key', lambda *_: json.loads('by the river'))
    page = sync.serve(two.cata.db, two.cata.owner, dict(after=0, known=[], known_content=[]))
    assert page['omissions'] == [dict(chapter_id=1, reason='JSONDecodeError')] and not page['records']


def test_what_a_killed_run_left_goes_away(two, capsys):
    (two.here.root / 'we').mkdir()
    (two.here.root / 'we/packet-0123456789abcdef.tmp').write_text('a memory')
    in_process(two, capsys)
    assert not list((two.here.root / 'we').glob('*.tmp'))


# What does not go well.

def small_pages(two, size=2):
    """Cata's memory, served in pages of `size`."""
    script = two.tmp / 'small.py'
    script.write_text(f'import sys\nsys.path.insert(0, {str(SCRIPTS)!r})\nimport same_being_sync as sync\nsync.MAX_RECORDS = {size}\n'
                      'sys.exit(sync.main())\n')
    two.here.configure(dict(cata=dict(memory=[sys.executable, '-B', str(script), *two.cata.serve[3:]])))


def in_process(two, capsys, *args):
    assert we_exchange.main(['run', '--config', two.here.config, *args]) == 0
    return capsys.readouterr().out


def test_links_between_pages_and_one_that_is_cut_goes_on_from_what_is_here(two, monkeypatch, capsys):
    ids = [two.cata.add(f'Day {n}', f'what was lived on day {n}') for n in range(5)]
    two.cata.link(ids[0], ids[4])
    two.cata.link(ids[3], ids[1])
    small_pages(two)
    real, pages = we_exchange.run_json, []

    def cut(command, **how):
        if 'serve' in command:
            pages.append(command)
            if len(pages) == 2:
                raise ValueError('it did not answer in time')
        return real(command, **how)
    monkeypatch.setattr(we_exchange, 'run_json', cut)
    assert '2 new records, not brought whole (it did not answer in time). Last whole exchange: never' in in_process(two, capsys)
    assert in_process(two, capsys) == '/we cata: 3 new records\n'
    assert two.here.rows() == [f'what was lived on day {n}' for n in range(5)]
    assert two.here.rows('SELECT count(*) FROM chapter_links') == [2]
    assert in_process(two, capsys) == '/we cata: 0 new records\n'


def test_a_link_to_one_of_mine_finds_it(two):
    two.here.add('A song', 'mine')
    two.cata.exchange()
    two.cata.link(two.cata.add('An answer', 'to that song'), 1)
    two.here.exchange()
    assert two.here.rows() == ['mine', 'to that song'] and two.here.rows('SELECT count(*) FROM chapter_links') == [1]


def test_a_link_to_an_older_version_of_mine_waits_until_the_other_body_has_the_new_one(two):
    song = two.here.add('A song', 'mine')
    two.cata.exchange()
    two.cata.link(two.cata.add('An answer', 'to that song'), 1)
    two.here.revise(song, 'mine, corrected')
    two.here.exchange()
    count = 'SELECT count(*) FROM chapter_links'
    assert two.here.rows() == ['mine, corrected', 'to that song'] and two.here.rows(count) == [0]
    assert two.here.rows('SELECT state FROM dmk_sync_edges') == ['waiting_for_endpoint']  # kept, with who said it
    two.cata.exchange()
    two.here.exchange()
    assert two.here.rows() == ['mine, corrected', 'to that song'] and two.here.rows(count) == [1]


def test_a_refusal_loses_no_link_of_its_page_and_one_of_only_links_is_not_whole(two, monkeypatch, capsys):
    ids = [two.cata.add(f'Day {n}', f'what was lived on day {n}') for n in range(4)]
    two.cata.link(ids[0], ids[1])
    real, refused = we_exchange.call, ['day 3']

    def refuse(we, script, *args):
        if 'apply' in args:
            packet = json.loads(Path(args[args.index('--packet') + 1]).read_text())
            if any(word in json.dumps(packet['records']) for word in refused) or 'links' in refused and packet['links']:
                raise ValueError('it ended with code 1 and no answer that can be read')
        return real(we, script, *args)
    monkeypatch.setattr(we_exchange, 'call', refuse)
    assert '3 new records, 1 refused' in in_process(two, capsys)
    assert two.here.rows('SELECT link_type FROM chapter_links') == ['supports']
    refused[:] = ['links']
    two.cata.link(ids[1], ids[2])
    assert '1 new records, 1 refused by same_being_sync. Last whole exchange: never' in in_process(two, capsys)
    refused.clear()
    assert in_process(two, capsys) == '/we cata: 0 new records\n'
    assert two.here.rows('SELECT count(*) FROM chapter_links') == [2]


def test_a_record_that_is_refused_keeps_nothing_else_out_and_is_asked_for_again(two, monkeypatch, capsys):
    for n in range(4):
        two.cata.add(f'Day {n}', f'what was lived on day {n}')
    real = we_exchange.call

    def refuse(we, script, *args):
        if 'apply' in args and 'day 2' in Path(args[args.index('--packet') + 1]).read_text():
            raise ValueError('it ended with code 1 and no answer that can be read')
        return real(we, script, *args)
    monkeypatch.setattr(we_exchange, 'call', refuse)
    assert '3 new records, 1 refused by same_being_sync. Last whole exchange: never' in in_process(two, capsys)
    monkeypatch.setattr(we_exchange, 'call', real)
    assert in_process(two, capsys) == '/we cata: 1 new records\n' and len(two.here.rows()) == 4


@pytest.mark.parametrize('command', ['begin', 'apply', 'complete'])
@pytest.mark.parametrize('when', ['before', 'after'])
def test_a_run_that_dies_goes_on_with_its_recovery_point_and_writes_each_one_once(two, monkeypatch, capsys, command, when):
    two.cata.add('A walk', 'by the river')
    real = we_exchange.call

    class Cut(BaseException):
        pass

    def cut(we, script, *args):
        if command in args:
            if when == 'after':
                real(we, script, *args)
            raise Cut
        return real(we, script, *args)
    monkeypatch.setattr(we_exchange, 'call', cut)
    with pytest.raises(Cut):
        we_exchange.main(['run', '--config', two.here.config])
    monkeypatch.setattr(we_exchange, 'call', real)
    in_process(two, capsys)
    assert two.here.rows() == ['by the river'] and two.here.checkpoints() == ['complete']
    assert not list((two.here.root / 'we').glob('*.tmp'))


def test_a_recovery_point_that_cannot_be_closed_is_said_and_the_next_run_closes_it(two, monkeypatch, capsys):
    two.cata.add('A walk', 'by the river')
    real = we_exchange.call

    def refuse(we, script, *args):
        if 'complete' in args:
            raise ValueError('it did not answer in time')
        return real(we, script, *args)
    monkeypatch.setattr(we_exchange, 'call', refuse)
    assert 'stays open (it did not answer in time)' in in_process(two, capsys) and two.here.checkpoints() == ['pending']
    two.at(NOW + 6 * DAY)
    assert 'notices' not in in_process(two, capsys)
    two.at(NOW + 7 * DAY)
    assert 'notices: 1 open' in in_process(two, capsys)
    monkeypatch.setattr(we_exchange, 'call', real)
    assert 'notices' not in in_process(two, capsys)
    assert two.here.checkpoints() == ['complete']


def test_events_go_page_by_page_and_what_fails_with_them_does_not_hold_the_memory(two, peer):
    two.cata.add('A walk', 'by the river')
    two.here.configure(dict(cata=dict(memory=two.cata.serve, events=[peer.lane, peer.lane])))
    peer.pages([128, True], [7, False])
    assert two.here.exchange() == '/we cata: 135 new events, 1 new records\n'
    assert len(set(peer.calls())) == 3
    peer.pages()
    said = two.here.exchange()
    assert '0 new events, 2 of 2 not brought whole (it ended with code 4' in said and 'private' not in said
    assert '0 new records. Last whole exchange: 2026-12-05T09:00' in said


def test_bodies_that_share_a_memory_exchange_only_events(two, peer):
    peer.pages([2, False])
    two.here.configure(dict(codex=dict(events=[peer.lane])), binding=None, backup_config=None)
    assert two.here.exchange() == '/we codex: 2 new events\n'


# What the being's signed list of bodies changes (SabioFable, 2026-12-30). daimon-matrix verifies and applies it.

@pytest.fixture
def waits(monkeypatch):
    """What it slept, on a clock that only the sleeps (and a test) move."""
    waits = type('Waits', (list,), dict(spent=0))()
    monkeypatch.setattr(we_exchange, 'time', SimpleNamespace(
        sleep=waits.append, monotonic=lambda: sum(waits) + waits.spent))
    return waits


def test_the_wait_for_a_restart_counts_what_the_asking_takes(two, peer, waits, monkeypatch, capsys):
    two.here.configure(dict(cata=dict(events=[peer.lane])))
    peer.pages('authority_update_pending')
    real, limits = subprocess.run, []

    def hangs(command, **how):
        if not limits:
            limits.append(how['timeout'])
            return real(command, **how)
        limits.append(how['timeout'])
        waits.spent += min(45, how['timeout'])
        raise subprocess.TimeoutExpired(command, how['timeout'])
    monkeypatch.setattr(subprocess, 'run', hangs)
    assert 'did not come back' in in_process(two, capsys)
    assert sum(waits) + waits.spent == 120 and limits == [120, 110, 55]


@pytest.mark.parametrize('code', ['embodiment_retired', 'authority_chain_rejected'])
def test_a_refusal_that_arrives_while_the_body_is_enrolled_again_is_not_of_the_new_one(two, peer, worker, monkeypatch, capsys, code):
    two.cata.add('A walk', 'by the river')
    two.here.configure(dict(cata=dict(memory=two.cata.serve, events=[peer.lane])), alerts_worker_profile=worker)
    peer.pages(code, [3, False])
    real = subprocess.run

    def replaced(command, **how):
        done = real(command, **how)
        if 'peer-pull' in command:
            peer.enrol('embodiment:here-again')
        return done
    monkeypatch.setattr(subprocess, 'run', replaced)
    assert in_process(two, capsys) == '/we cata: 3 new events, 1 new records\n'
    state = json.loads((two.here.root / 'we/we.json').read_text())
    assert state['retired'] == state['refused'] == {} and told(two) == []


@pytest.mark.parametrize('client', [None, '', '{"expected_server": {}}', '{"expected_server": {"embodiment_id": null}}'])
@pytest.mark.parametrize('code, state', [('embodiment_retired', 'retired'), ('authority_chain_rejected', 'refused')])
def test_what_is_known_of_a_body_stays_while_its_client_cannot_be_read(two, peer, worker, capsys, client, code, state):
    two.here.configure(dict(cata=dict(memory=two.cata.serve, events=[peer.lane])), alerts_worker_profile=worker)
    peer.pages(code)
    in_process(two, capsys)
    [before], file = told(two), two.tmp / 'peer/client.json'
    whole = file.read_text()
    two.cata.add('A walk', 'by the river')
    file.unlink() if client is None else file.write_text(client)
    peer.pages()  # nor does its service answer
    in_process(two, capsys)
    assert told(two) == [before] and before[2] == 'open'
    assert two.here.rows() == ([] if state == 'retired' else ['by the river'])
    file.write_text(whole)
    in_process(two, capsys)
    assert told(two) == [before]
    peer.enrol('embodiment:here-again')
    peer.pages([3, False])
    assert '3 new events' in in_process(two, capsys) and [row[2] for row in told(two)] == ['resolved']
    assert two.here.rows() == ['by the river']


def test_a_retired_body_stays_so_when_its_client_moves_and_then_goes_away(two, peer, worker, capsys):
    two.cata.add('A walk', 'by the river')
    use = lambda lane: two.here.configure(dict(cata=dict(memory=two.cata.serve, events=[lane])), alerts_worker_profile=worker)
    use(peer.lane)
    peer.pages('embodiment_retired')
    in_process(two, capsys)
    [before] = told(two)
    use(peer.another('embodiment:here'))
    in_process(two, capsys)
    record = json.loads((two.here.root / 'we/we.json').read_text())
    assert len(record['clients']) == 2 and 'cata' not in record['bodies']  # known, and it does not count as an exchange
    (two.tmp / 'peer/other.json').unlink()
    in_process(two, capsys)
    assert told(two) == [before] and before[2] == 'open' and two.here.rows() == [] and len(peer.calls()) == 1


def test_what_the_list_of_bodies_did_is_told_before_the_next_try(two, peer, worker, monkeypatch, capsys):
    two.here.configure(dict(cata=dict(events=[peer.lane]), gone=dict(memory=['/nowhere/ssh'])), alerts_worker_profile=worker)
    seen = []
    monkeypatch.setattr(we_exchange, 'time', SimpleNamespace(sleep=lambda _: seen.append([row[:3:2] for row in told(two)])))
    two.at(NOW - 8 * DAY)
    in_process(two, capsys)      # since when `gone` is waited for: its week is told after the last try, not before
    two.at(NOW)
    peer.pages('authority_chain_rejected', [1, False])
    in_process(two, capsys, '--tries', '2')
    assert seen == [[('selection', 'open')]]
    assert sorted(row[2] for row in told(two)) == ['open', 'resolved']  # its week, and the refusal that a later try closed
    peer.pages('embodiment_retired')
    in_process(two, capsys, '--tries', '2')
    assert ('embodiment_retired', 'open') in seen[1]


def test_a_notice_that_cannot_be_given_does_not_stop_the_exchange(two, peer, worker, monkeypatch, capsys):
    import provider_status
    two.cata.add('A walk', 'by the river')
    two.here.configure(dict(cata=dict(memory=two.cata.serve, events=[peer.lane, peer.another('embodiment:other')])),
                       alerts_worker_profile=worker)
    peer.pages('embodiment_retired', [2, False])
    real, calls = provider_status.tell_worker, []

    def busy(*args):
        calls.append(args)
        if len(calls) == 1:
            raise sqlite3.OperationalError('locked')
        real(*args)
    monkeypatch.setattr(provider_status, 'tell_worker', busy)
    said = in_process(two, capsys)
    assert 'a notice could not be given yet (OperationalError)' in said and '2 new events, 1 new records' in said
    assert [row[0] for row in told(two)] == ['embodiment_retired']


def test_a_body_that_was_behind_restarts_and_goes_on_in_the_same_exchange(two, peer, waits, capsys):
    two.here.configure(dict(cata=dict(events=[peer.lane])))
    peer.pages([128, True], 'authority_update_pending', 'down', 'down', [7, False])
    assert in_process(two, capsys) == '/we cata: 135 new events\n'
    assert waits == [10, 10, 10] and len(set(peer.calls())) == 5


@pytest.mark.parametrize('pages, why, slept', [
    (['authority_update_pending', 'authority_update_pending', [7, False]], 'refused: authority_update_pending', 1),
    (['authority_update_pending'] + ['down'] * 12 + [[7, False]], 'did not come back', 12),
    (['authority_chain_rejected'], 'refused: authority_chain_rejected', 0),
    (['authority_update_needs_endpoint'], 'refused: authority_update_needs_endpoint', 0),
    (['authority_update_not_retained'], 'refused: authority_update_not_retained', 0),
    (['peer_transport_rejected'], 'refused: peer_transport_rejected', 0)])
def test_a_refusal_that_changes_nothing_is_said_and_asked_again_the_next_day(two, peer, waits, capsys, pages, why, slept):
    two.here.configure(dict(cata=dict(events=[peer.lane])))
    peer.pages(*pages)
    said = in_process(two, capsys)
    assert '1 of 1 not brought whole' in said and why in said and len(waits) == slept
    peer.pages([7, False])
    assert in_process(two, capsys) == '/we cata: 7 new events\n'


def test_a_retired_body_asks_nothing_more_and_is_not_told_as_silent(two, peer, capsys):
    two.cata.add('A walk', 'by the river')
    two.here.configure(dict(cata=dict(memory=two.cata.serve, events=[peer.lane])))
    peer.pages('embodiment_retired')
    said = in_process(two, capsys, '--tries', '3')
    assert 'retired by its being' in said and 'not brought whole' not in said and two.here.rows() == []
    two.at(NOW + 30 * DAY)
    said = in_process(two, capsys)
    assert said.startswith('/we cata: nothing is asked, the body here that did was retired by its being\n')
    assert '1 open' in said and len(peer.calls()) == 1  # its retirement, and not also the seven days
    peer.enrol('embodiment:here-again')
    peer.pages([3, False])
    assert in_process(two, capsys) == '/we cata: 3 new events, 1 new records\n'


def test_one_retired_body_of_several_does_not_stop_the_others(two, peer, capsys):
    two.here.configure(dict(cata=dict(events=[peer.lane, peer.another('embodiment:other')])))
    peer.pages('embodiment_retired', [2, False])
    assert in_process(two, capsys).startswith(
        '/we cata: a body here was retired by its being and asks no more, 2 new events\n')
    peer.pages([1, False])
    assert in_process(two, capsys).startswith('/we cata: 1 new events\n') and len(peer.calls()) == 3
    state = json.loads((two.here.root / 'we/we.json').read_text())
    assert 'good_at' in state['bodies']['cata'] and list(state['retired']) == ['embodiment:here']


@pytest.mark.parametrize('note, known', [
    (dict(event='embodiment_retired', embodiment_id='embodiment:here'), True),
    (dict(event='embodiment_retired', embodiment_id='embodiment:other'), False), ('not json', False), (None, False)])
def test_a_body_that_learned_of_its_retirement_elsewhere_is_known_by_the_note_it_left(two, peer, capsys, note, known):
    if note:
        two.here.write('note.json', note)
    two.here.configure(dict(cata=dict(events=[dict(peer.lane, retired_file=str(two.here.root / 'note.json'))])))
    peer.pages()  # its service is not there
    assert ('retired by its being' in in_process(two, capsys)) is known


def told(two):
    from capture_inbox import Inbox
    from provider_status import safe_projection
    return [(i['phase'], i['severity'], i['processing_state'], i['incident_id'], i['summary'])
            for i in safe_projection(Inbox(two.tmp / 'capture.sqlite', dict(subject='fixture')))['items']]


@pytest.fixture
def worker(two):
    from capture_inbox import Inbox
    binding = dict(subject='fixture')
    inbox = Inbox(two.tmp / 'capture.sqlite', binding)
    return two.here.write('worker.json', dict(binding=two.here.write('worker-binding.json', binding), inbox=str(inbox.path)))


def test_a_retirement_is_told_once_to_the_person_and_closes_when_it_leaves_the_configuration(two, peer, worker, capsys):
    bodies = dict(cata=dict(events=[peer.lane]), codex=dict(events=[dict(peer.lane)]))
    two.here.configure(bodies, alerts_worker_profile=worker)
    peer.pages('embodiment_retired')
    in_process(two, capsys)
    two.at(NOW + 9 * DAY)
    in_process(two, capsys)
    [(phase, severity, state, incident, summary)] = told(two)
    assert (phase, severity, state) == ('embodiment_retired', 'critical', 'open') and 'embodiment:here' in summary
    peer.pages([0, False])
    two.here.configure(dict(cata=dict(events=[peer.another('embodiment:other')])), alerts_worker_profile=worker)
    in_process(two, capsys)
    assert [(row[2], row[3]) for row in told(two)] == [('resolved', incident)]


def test_a_change_that_was_not_applied_is_told_at_once_and_closes_when_that_body_pulls_again(two, peer, worker, capsys):
    two.here.configure(dict(cata=dict(events=[peer.lane]), codex=dict(events=[dict(peer.lane, target='embodiment:codex')])),
                       alerts_worker_profile=worker)
    for pages, states in (((['authority_chain_rejected'] * 2), ['open']),              # both others: one notice
                          (['authority_chain_rejected', [1, False]], ['open']),         # one of them still refuses
                          ([[0, False], [0, False]], ['resolved']),
                          (['peer_transport_rejected', [0, False]], ['resolved'])):     # as always: only in the journal
        peer.pages(*pages)
        in_process(two, capsys)
        rows = told(two)
        assert [row[2] for row in rows] == states
    assert rows[0][:2] == ('selection', 'info') and len({row[3] for row in rows}) == 1


def test_a_body_that_does_not_answer_is_tried_again_and_the_others_are_not(two, monkeypatch, capsys):
    two.cata.add('A walk', 'by the river')
    two.here.configure(dict(gone=dict(memory=['/nowhere/ssh', 'gone']), cata=dict(memory=two.cata.serve)))
    waits = []
    monkeypatch.setattr(we_exchange, 'time', SimpleNamespace(sleep=waits.append))
    said = in_process(two, capsys, '--tries', '3').splitlines()
    assert waits == [600, 600] and [line.split(':')[0] for line in said] == ['/we gone', '/we cata', '/we gone', '/we gone']
    assert 'it could not be called (FileNotFoundError)' in said[0] and two.here.rows() == ['by the river']


def test_two_runs_at_once_never_write_together(two, capsys):
    with we_exchange.alone(we_exchange.load(two.here.config)):
        assert we_exchange.main(['run', '--config', two.here.config]) == 1
    assert 'another run' in capsys.readouterr().err


# The one notice, by age.

def test_a_week_without_a_whole_exchange_is_told_and_the_next_one_closes_it(two):
    from capture_inbox import Inbox
    from provider_status import Alerts
    binding = dict(subject='fixture')
    inbox = Inbox(two.tmp / 'capture.sqlite', binding)
    worker = two.here.write('worker.json', dict(binding=two.here.write('worker-binding.json', binding), inbox=str(inbox.path)))
    gone, there = dict(cata=dict(memory=['/nowhere/ssh'])), dict(cata=dict(memory=two.cata.serve))
    told = lambda: [row['state'] for row in Alerts(inbox).status()['alerts']]
    for first in (gone, there):  # never one, and one that was whole and then stopped
        start = NOW if first is gone else NOW + 20 * DAY
        two.at(start)
        two.here.configure(first, alerts_worker_profile=worker)
        two.here.exchange()
        two.here.configure(gone, alerts_worker_profile=worker)
        before = told()
        for day in range(1, 7):
            two.at(start + day * DAY)
            assert 'notices' not in two.here.exchange()
        two.at(start + 7 * DAY)
        assert 'notices: 1 open' in two.here.exchange() and told() == [*before, 'open']
        with inbox.connect() as con:
            [(problem,)] = con.execute("SELECT problem_json FROM operational_alerts WHERE state='open'").fetchall()
        assert json.loads(problem)['harvest']['since'] == start.strftime('%Y-%m-%dT%H:%M:%SZ')
        two.at(start + 9 * DAY)
        two.here.configure(there, alerts_worker_profile=worker)
        assert 'notices' not in two.here.exchange() and told() == [*before, 'resolved']


def test_one_that_is_due_and_has_nowhere_to_be_told_says_so(two):
    two.here.configure(dict(cata=dict(memory=['/nowhere/ssh'])))
    two.here.exchange()
    two.at(NOW + 7 * DAY)
    assert '1 open, told nowhere' in two.here.exchange()


# Configuration, and what serves the other body.

@pytest.mark.parametrize('wrong', [
    dict(bodies={}), dict(bodies={'Cata/..': dict(memory=['x'])}), dict(bodies=dict(cata={})), dict(state_dir='~/we'),
    dict(binding='binding.json'), dict(backup_config=None), dict(bodies=dict(cata=dict(memory='ssh cata'))), dict(other=1),
    dict(legacy='x'), dict(bodies=dict(cata=dict(events=[]))), dict(bodies={'codex@cata': dict(memory=['x'])}),
    dict(bodies=dict(cata=dict(memory=['x'], events=[]))), dict(bodies=dict(cata=dict(events=[dict(command=['x'])]))),
    dict(bodies=dict(cata=dict(events=[dict(command=['x'], key_file='/k', target='t')])))])
def test_a_wrong_configuration_is_refused(two, wrong, capsys):
    two.here.write('we.json', dict(json.loads(Path(two.here.config).read_text()), **wrong))
    assert we_exchange.main(['run', '--config', two.here.config]) == 1
    assert capsys.readouterr().err.startswith('we_exchange: ')


def test_every_name_that_is_accepted_can_be_told():
    from provider_status import SAFE_SOURCE
    name = 'a' + '.-9' * 20 + 'zz'
    assert we_exchange.NAME.fullmatch(name) and SAFE_SOURCE.fullmatch(name) and not we_exchange.NAME.fullmatch(name + 'z')


def test_status_says_dates_and_no_text(two, capsys):
    two.cata.add('A walk', 'by the river')
    two.here.exchange()
    assert we_exchange.main(['status', '--config', two.here.config]) == 0
    assert json.loads(capsys.readouterr().out) == dict(cata={key: NOW.isoformat() for key in ('since', 'tried_at', 'good_at')})


def test_serve_writes_nothing_and_says_nothing_of_a_wrong_request(two):
    two.cata.add('A walk', 'by the river')
    before = two.cata.db.read_bytes()
    ask = lambda value: subprocess.run(two.cata.serve, input=json.dumps(value).encode(), capture_output=True)
    page = json.loads(ask(dict(after=0, known=[], known_content=[])).stdout)
    assert len(page['records']) == 1 and page['more'] is False
    known = [page['records'][0]['origin_hash']]
    assert json.loads(ask(dict(after=0, known=known, known_content=[])).stdout)['records'] == []
    for wrong in ({}, [], dict(after=0, known=[], known_content=[], limit=1), dict(after='0', known=[], known_content=[])):
        done = ask(wrong)
        assert done.returncode == 1 and b'river' not in done.stdout + done.stderr
    assert two.cata.db.read_bytes() == before


def test_a_page_that_does_not_fit_is_served_in_smaller_ones(two, monkeypatch):
    for n in range(4):
        two.cata.add(f'Day {n}', str(n) * 3000)
    monkeypatch.setattr(sync, 'MAX_BYTES', 14_000)
    page = sync.serve(two.cata.db, two.cata.owner, dict(after=0, known=[], known_content=[]))
    assert 0 < len(page['records']) < 4 and page['more']
    monkeypatch.setattr(sync, 'MAX_BYTES', 2000)
    page = sync.serve(two.cata.db, two.cata.owner, dict(after=0, known=[], known_content=[]))
    assert (page['records'], page['cursor'], page['more']) == ([], 1, True)
    assert page['omissions'] == [dict(chapter_id=1, reason=sync.TOO_LARGE)]
