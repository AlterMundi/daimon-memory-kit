"""Of two records that tell the same with other words, a search gives one, because somebody who read both said so."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import memoryctl
import set_aside
from deep_recall import Reader

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
SHORT, LONG, OTHER = 'We sailed on the ferry.', 'On the ferry we sailed to the island with Mara.', 'The ferry was late for everybody.'


@pytest.fixture
def mc(tmp_path, monkeypatch):
    monkeypatch.setattr(memoryctl, 'BASE_DIR', tmp_path)
    monkeypatch.setattr(memoryctl, 'DB_PATH', tmp_path / 'library.db')
    memoryctl.init_db()
    return memoryctl


@pytest.fixture
def three(mc):
    return [uid(mc, mc.add_text('episodes', title, raw)) for title, raw in (('Short', SHORT), ('Long', LONG), ('Other', OTHER))]


def uid(mc, cid):
    con = mc.connect()
    try:
        return con.execute('SELECT record_uid FROM chapters WHERE id=?', (cid,)).fetchone()[0]
    finally:
        con.close()


def cid(mc, record):
    con = mc.connect()
    try:
        return con.execute('SELECT id FROM chapters WHERE record_uid=?', (record,)).fetchone()[0]
    finally:
        con.close()


def mark(mc, record, *names, why='the same trip'):
    """A mark as another body could have written it."""
    mc.update_chapter(None, record_uid=record, metadata=dict(evidence=[f"same-as:{','.join(names)}: {why}"]))


def titles(rows):
    return sorted(row['title'] for row in rows)


def test_a_search_gives_the_one_that_stays_and_reading_gives_both(mc, three):
    short, long, _ = three
    done = set_aside.decide(mc, short, 1, long, 'the same trip, and the long one says more')
    assert done == dict(record_uid=short, revision=2, set_aside=dict(
        same_as=[long], why='the same trip, and the long one says more', state='set aside', stays=long))
    assert titles(mc.search('ferry')) == ['Long', 'Other']
    assert mc.history_search('ferry') == []  # its version before says the same, and does not bring the pair back
    assert mc._read_chapter(cid(mc, short))['raw'] == SHORT
    assert mc.expand(cid(mc, short))['set_aside']['stays'] == long
    assert mc.expand(cid(mc, long))['set_aside_for_it'] == [
        dict(record_uid=short, revision=2, title='Short', why='the same trip, and the long one says more')]
    assert len(mc.history(cid(mc, short))) == 1
    assert set_aside.decide(mc, short, 2)['set_aside'] is None
    assert titles(mc.search('ferry')) == ['Long', 'Other', 'Short']
    assert 'evidence' not in json.loads(mc._read_chapter(cid(mc, short))['source_metadata_json'])


def test_it_is_taken_out_before_the_cut(mc, three):
    short, long, _ = three
    for n in range(8):
        set_aside.decide(mc, uid(mc, mc.add_text('episodes', f'Ferry {n}', 'ferry ferry ferry')), 1, long, 'the same')
    assert titles(mc.search('ferry', limit=2)) != [] and len(mc.search('ferry', limit=3)) == 3


@pytest.mark.parametrize('query,scope', (('ferry', dict(shelves='episodes')), ('sailed', {})))
def test_what_only_the_one_set_aside_answers_is_not_lost(mc, query, scope):
    here = uid(mc, mc.add_text('episodes', 'Here', SHORT))
    there = uid(mc, mc.add_text('library', 'There', 'The ferry crossed the river.'))
    set_aside.decide(mc, here, 1, there, 'the same trip')
    found = mc.search(query, **scope)
    assert titles(found) == ['Here'] and found[0]['set_aside']['stays'] == there
    assert titles(mc.search('ferry', record_uids=[here])) == ['Here']
    assert titles(mc.search('ferry')) == ['There']


@pytest.mark.parametrize('names,state', (
    (lambda a, b, c: {a: ['somebody']}, 'the named one is not here: both are given'),
    (lambda a, b, c: {a: [b], b: [a]}, 'the named one is set aside too: both are given'),
    (lambda a, b, c: {a: [b], b: ['somebody']}, 'the named one is set aside too: both are given'),
    (lambda a, b, c: {a: [b, c]}, 'the name fits more than one here: all are given'),
    (lambda a, b, c: {a: [a, b]}, 'the name fits more than one here: all are given'),
))
def test_when_it_cannot_be_told_which_one_stays_all_are_given_and_it_is_said(mc, three, names, state):
    for record, named in names(*three).items():
        mark(mc, record, *named)
    found = mc.search('ferry')
    assert titles(found) == ['Long', 'Other', 'Short']
    assert next(row for row in found if row['title'] == 'Short')['set_aside']['state'] == state
    assert mc.expand(cid(mc, three[1])).get('set_aside_for_it') is None


def test_one_that_stays_and_is_deleted_gives_the_other_back(mc, three):
    set_aside.decide(mc, three[0], 1, three[1], 'the same')
    mc.delete_chapter(cid(mc, three[1]))
    assert titles(mc.search('ferry')) == ['Other', 'Short']


def test_by_meaning_and_by_words_together_one_is_given_as_well_placed_as_either(mc, three, monkeypatch):
    short, long, _ = three
    for name, value in (('DMK_EMBED_PROVIDER', 'local'), ('DMK_EMBED_MODEL', 'x')):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mc, 'embeddings_runtime_config', lambda *a, **k: dict(provider='local', model='x', output_dimensionality=None))
    monkeypatch.setattr(mc, 'embed_texts', lambda provider, texts, **k: [[1.0, 0.0]] * len(texts))
    monkeypatch.setattr(mc, 'rerank_provider_default', lambda: 'none')

    def embed(record):
        con = mc.connect()
        row = dict(con.execute('SELECT * FROM chapters WHERE record_uid=?', (record,)).fetchone())
        mc.upsert_embedding(con, row['id'], 'local', 'x', mc.embed_input_text(row), [1.0, 0.0])
        con.commit()
        con.close()
    set_aside.decide(mc, short, 1, long, 'the same')
    embed(short)
    assert titles(mc.semantic_search('trip')) == ['Short']  # the other one cannot be found this way yet
    assert titles(mc.hybrid_candidates('ferry')['items']) == ['Long', 'Other']
    embed(long)
    assert titles(mc.semantic_search('trip')) == ['Long']
    only_short = mc.hybrid_candidates('We sailed')['items']
    assert titles(only_short) == ['Long'] and only_short[0]['score'] >= 0.9


def test_a_link_gives_the_one_that_stays_once(mc, three):
    short, long, other = three
    for one in (short, long):
        mc.add_link(cid(mc, other), cid(mc, one), 'about')
    mc.add_link(cid(mc, short), cid(mc, long), 'about')
    set_aside.decide(mc, short, 1, long, 'the same')
    assert titles(mc.recall_neighbors(cid(mc, other))) == ['Long']
    assert titles(mc.recall_neighbors(cid(mc, long))) == ['Other']  # it says apart which one is set aside for it
    assert titles(mc.recall_neighbors(cid(mc, short))) == ['Long', 'Other']
    assert titles(mc.recall_neighbors(cid(mc, other), record_uids=[short])) == ['Short']


def test_recall_says_it(mc, three):
    short, long, _ = three
    set_aside.decide(mc, short, 1, long, 'the same trip')
    reader = Reader.live_pool(mc.DB_PATH, being_ref='being', body_ref='body')

    def call(action, record='', query=''):
        return reader.call(dict(action=action, query=query, record_uid=record, offset=0))
    found = call('search', query='ferry')
    assert titles(found['items']) == ['Long', 'Other'] and found['historical_matches'] == []
    read = call('read', short)
    assert read['raw'] == SHORT and read['record']['set_aside']['stays'] == long
    assert [one['record_uid'] for one in call('read', long)['set_aside_for_it']] == [short]
    past = call('history', short)
    assert past['record']['raw'] == SHORT and past['current_reference']['set_aside']['why'] == 'the same trip'


@pytest.mark.parametrize('which,wrong,said', (
    (dict(revision=9), None, 'revision conflict'),
    (dict(why=' '), None, 'say why'),
    (dict(why='x' * 301), None, 'say why'),
    (dict(same_as='nobody'), None, 'no current record'),
    (dict(record=0, same_as=0), None, 'for itself'),
    (dict(), lambda mc, a, b, c: set_aside.decide(mc, b, 1, c, 'the same'), 'set aside too'),
    (dict(), lambda mc, a, b, c: set_aside.decide(mc, c, 1, a, 'the same'), 'decide them first'),
))
def test_what_cannot_be_decided_changes_nothing(mc, three, which, wrong, said):
    if wrong:
        wrong(mc, *three)
    con = mc.connect()
    before = [tuple(row) for row in con.execute('SELECT record_uid,revision,source_metadata_json FROM chapters')]
    same_as = which.get('same_as', 1)
    with pytest.raises(SystemExit, match=said):
        set_aside.decide(mc, three[0], which.get('revision', 1), three[same_as] if type(same_as) is int else same_as,
                         which.get('why', 'the same'))
    assert [tuple(row) for row in con.execute('SELECT record_uid,revision,source_metadata_json FROM chapters')] == before
    con.close()


def test_one_that_is_not_set_aside_cannot_be_given_again(mc, three):
    with pytest.raises(SystemExit, match='not set aside'):
        set_aside.decide(mc, three[0], 1)


def test_what_it_already_cites_stays(mc):
    other = uid(mc, mc.add_text('episodes', 'Long', LONG))
    one = uid(mc, mc.add_text('episodes', 'Short', SHORT, metadata=dict(actor='Mara', evidence=['a letter'])))
    set_aside.decide(mc, one, 1, other, 'first')
    set_aside.decide(mc, one, 2, other, 'second')
    metadata = json.loads(mc._read_chapter(cid(mc, one))['source_metadata_json'])
    assert metadata == dict(actor='Mara', evidence=['a letter', f'same-as:{other}: second'])
    set_aside.decide(mc, one, 3)
    assert json.loads(mc._read_chapter(cid(mc, one))['source_metadata_json']) == dict(actor='Mara', evidence=['a letter'])


def test_the_command(mc, three):
    def run(*args):
        return subprocess.run([sys.executable, '-B', str(SCRIPTS / 'memoryctl.py'), 'set-aside', *args], capture_output=True,
                              text=True, env={'PATH': '/usr/bin:/bin', 'HMK_DB_PATH': str(mc.DB_PATH),
                                              'HMK_AGENT_MEMORY_BASE': str(mc.BASE_DIR)})
    done = run('--record-uid', three[0], '--if-revision', '1', '--same-as', three[1], '--why', 'the same')
    assert json.loads(done.stdout)['set_aside']['stays'] == three[1]
    done = run('--record-uid', three[0], '--if-revision', '2', '--undo')
    assert json.loads(done.stdout) == dict(ok=True, record_uid=three[0], revision=3, set_aside=None)
    assert run('--record-uid', three[0], '--if-revision', '3').returncode == 2
