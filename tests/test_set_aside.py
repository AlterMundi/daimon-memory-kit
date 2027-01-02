"""Of two records that tell the same with other words, one is set aside by who read both, and a search is as it was."""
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


def decide(mc, record, other, why='the same trip'):
    """As who has just read both."""
    return set_aside.decide(mc, record, revision(mc, record), other, revision(mc, other), why)


def undo(mc, record):
    return set_aside.decide(mc, record, revision(mc, record))


def row(mc, record):
    con = mc.connect()
    try:
        return con.execute('SELECT * FROM chapters WHERE record_uid=?', (record,)).fetchone()
    finally:
        con.close()


def revision(mc, record):
    return row(mc, record)['revision']


def mark(mc, record, *names, tells):
    """A mark as another body could have written it."""
    line = f"same-as:{','.join(names)}:{set_aside.told(row(mc, record))}:{tells and set_aside.told(row(mc, tells)) or '0' * 32}: the same"
    mc.update_chapter(None, record_uid=record, metadata=dict(evidence=[line]))


def titles(rows):
    return sorted(one['title'] for one in rows)


def found(mc, query='ferry', **how):
    return titles(mc.search(query, **how))


def reader(mc, **how):
    bound = Reader.live_pool(mc.DB_PATH, being_ref='being', body_ref='body', **how)
    return lambda action, record='', query='', offset=0: bound.call(dict(action=action, query=query, record_uid=record, offset=offset))


SET = 'set aside: the other one tells the same'
CHANGED = 'one of the two tells another thing now: they wait until somebody reads both again'
ABSENT = 'the other one is not here'
SEVERAL = 'more than one here is the other one'
THIRD = 'one of them is set aside for a third'


def test_reading_says_it_and_a_search_gives_both(mc, three):
    short, long, _ = three
    done = decide(mc, short, long, 'the long one says more')
    assert done == dict(record_uid=short, revision=2, set_aside=dict(same_as=[long], why='the long one says more', state=SET, stays=long))
    assert found(mc) == ['Long', 'Other', 'Short']
    assert mc.history_search('ferry') == []  # its version before tells the same, and takes no place
    assert mc._read_chapter(cid(mc, short))['raw'] == SHORT
    assert mc.expand(cid(mc, short))['set_aside']['stays'] == long
    assert mc.expand(cid(mc, long))['set_aside_for_it'] == [
        dict(id=cid(mc, short), record_uid=short, revision=2, title='Short')]
    assert len(mc.history(cid(mc, short))) == 1
    assert undo(mc, short)['set_aside'] is None
    assert found(mc) == ['Long', 'Other', 'Short']
    assert 'evidence' not in json.loads(mc._read_chapter(cid(mc, short))['source_metadata_json'])


@pytest.fixture
def near(mc, monkeypatch):
    """Embeddings whose distance to any query is given."""
    monkeypatch.setattr(mc, 'embeddings_runtime_config', lambda *a, **k: dict(provider='local', model='x', output_dimensionality=None))
    monkeypatch.setattr(mc, 'embed_texts', lambda provider, texts, **k: [[1.0, 0.0]] * len(texts))
    monkeypatch.setattr(mc, 'rerank_provider_default', lambda: 'none')

    def embed(record, *vector):
        con = mc.connect()
        kept = dict(con.execute('SELECT * FROM chapters WHERE record_uid=?', (record,)).fetchone())
        mc.upsert_embedding(con, kept['id'], 'local', 'x', mc.embed_input_text(kept), list(vector))
        con.commit()
        con.close()
    return embed


# A search is what it would be without the mark, whatever the limits are: the same rows, in the same order, at the same cost.

PACKS = ('pack', 'hybrid_pack', 'engram_pack')


def searches(mc, query='ferry'):
    """What each way gives: the titles in order and, of the packs, what each one costs, so that any budget gives the same."""
    packs = {name: [(one['title'], one['score'], mc._item_cost(one)) for one in getattr(mc, name)(query, threshold=.1)['items']]
             for name in PACKS}
    asked = reader(mc, retrieval='hybrid', backend=mc)('search', query=query)
    return dict(packs, search=[(one['title'], one['score']) for one in mc.search(query, limit=5)],
                semantic=[one['title'] for one in mc.semantic_search(query, limit=5)],
                reader=[one['title'] for one in asked['items']], before=[(one['title'], one['revision']) for one in asked['historical_matches']])


@pytest.mark.parametrize('revised,metadata', ((0, None), (7, None), (8, None), (0, dict(evidence=[])), (8, dict(evidence=['a letter']))))
def test_a_mark_changes_nothing_of_a_search(mc, near, monkeypatch, revised, metadata):
    """Old and new ones, some found by words and some by meaning, and a revision whose number gets longer."""
    clock = [1_800_000_000]
    monkeypatch.setattr(mc, 'now_ts', lambda: clock[0])
    kept = []
    for n in range(9):
        clock[0] = 1_800_000_000 - 90 * 86400 * (n in (3, 7))
        kept.append(uid(mc, mc.add_text('episodes', f'Title {n}', f'ferry with Mara {n}', importance=.7, metadata=metadata)))
        near(kept[-1], 1.0, n / 10)
    for n in range(revised):
        mc.update_chapter(None, record_uid=kept[7], importance=.6 if n % 2 == revised % 2 else .7)
    mc.add_link(cid(mc, kept[0]), cid(mc, kept[7]), 'about')
    clock[0] = 1_800_000_000
    before = searches(mc)
    decide(mc, kept[7], kept[0], '🛶' * 300)
    assert searches(mc) == before
    undo(mc, kept[7])
    assert searches(mc) == before


@pytest.mark.parametrize('pack', PACKS)
def test_the_only_one_that_fits_still_does(mc, near, pack):
    short = uid(mc, mc.add_text('episodes', 'Short', 'ferry with Mara'))
    long = uid(mc, mc.add_text('episodes', 'Long', 'ship to island with Mara'))
    for n in range(8):
        mc.update_chapter(None, record_uid=short, importance=.4 + n % 2 / 10)

    def given(room):
        return titles(getattr(mc, pack)('ferry', budget_tokens=room, threshold=.1)['items'])
    room = next(room for room in range(60, 200) if given(room))
    decide(mc, short, long, '🛶' * 300)
    assert (revision(mc, short), given(room), given(room - 1)) == (10, ['Short'], [])


def test_a_mark_is_not_in_the_searches_of_history_and_what_is_changed_later_is(mc):
    words = [('ferry', 3), ('island', 3), ('gates', 4)]
    for n, word in enumerate(word for word, times in words for _ in range(times)):
        record = uid(mc, mc.add_text('episodes', ('A' if n < 3 else 'B' * 80) + str(n), f'we saw the {word}'))
        mc.update_chapter(None, record_uid=record, content='today was different')
    short = uid(mc, mc.add_text('episodes', 'Short', 'we took the ferry'))
    long = uid(mc, mc.add_text('episodes', 'Long', 'we took the ferry with Mara'))

    def given():
        asked = reader(mc, max_bytes=2300)('search', query='ferry island')
        return asked['status'], titles(asked['items']), [one['record_uid'] for one in mc.history_search('ferry island', limit=4)]
    before = given()
    assert before[:2] == ('ok', ['Long', 'Short'])
    decide(mc, short, long)
    assert given() == before
    undo(mc, short)
    assert given() == before and len(mc.history(cid(mc, short))) == 2
    mc.update_chapter(None, record_uid=short, content='we stayed')
    assert [one['revision'] for one in mc.history_search('took')] == [3]
    mc.delete_chapter(cid(mc, short))  # its history leaves the index as it came into it
    assert mc.history_search('took') == []
    con = mc.connect()
    con.execute("INSERT INTO chapter_revisions_fts(chapter_revisions_fts) VALUES('integrity-check')")
    con.close()


def test_a_mark_makes_nothing_more_recent_and_what_says_more_does(mc, three, monkeypatch):
    monkeypatch.setattr(mc, 'now_ts', lambda: 2_000_000_000)
    short, long, _ = three
    old = row(mc, short)['updated_at']
    decide(mc, short, long)
    undo(mc, short)
    assert (row(mc, short)['updated_at'], revision(mc, short)) == (old, 3)
    mc.update_chapter(None, record_uid=short, metadata=dict(evidence=['a letter']))
    assert row(mc, short)['updated_at'] == 2_000_000_000


# When it cannot be told which one stays, it is said.

@pytest.mark.parametrize('marked,states', (
    (lambda a, b, c: [(a, ['somebody'], None)], dict(Short=ABSENT)),
    (lambda a, b, c: [(a, [b], b), (b, [a], a)], dict(Short=THIRD, Long=THIRD)),
    (lambda a, b, c: [(a, [b], b), (b, [c], c)], dict(Short=THIRD, Long=THIRD)),
    (lambda a, b, c: [(a, [b], c)], dict(Short=CHANGED)),
))
def test_when_it_cannot_be_told_which_one_stays_it_is_said(mc, three, marked, states):
    for record, names, tells in marked(*three):
        mark(mc, record, *names, tells=tells)
    rows = mc.search('ferry')
    assert titles(rows) == ['Long', 'Other', 'Short']
    read = {one['title']: mc._read_chapter(one['id']).get('set_aside') for one in rows}
    assert {title: one['state'] for title, one in read.items() if one} == states
    assert mc.expand(cid(mc, three[1])).get('set_aside_for_it') is None


def test_a_name_of_two_that_tell_the_same_is_of_none(mc):
    """Two copies here of the one that stays: nobody said which."""
    a, b, c = (uid(mc, mc.add_text(shelf, title, raw, engram_type='episodic')) for shelf, title, raw in (
        ('episodes', 'Short', SHORT), ('episodes', 'Long', LONG), ('library', 'Long', LONG)))
    mark(mc, a, b, c, tells=b)
    assert mc._read_chapter(cid(mc, a))['set_aside']['state'] == SEVERAL


@pytest.mark.parametrize('which,change,state', (
    (0, dict(content='We sailed on the ferry, but nobody came.'), CHANGED), (1, dict(content='The ferry was cancelled.'), CHANGED),
    (1, dict(event_ts=5), CHANGED), (0, dict(actor='Bea'), CHANGED), (1, dict(importance=.9, tags=['x']), SET)))
def test_one_that_tells_another_thing_since_waits_to_be_read_again(mc, three, which, change, state):
    short, long, _ = three
    decide(mc, short, long)
    mc.update_chapter(None, record_uid=three[which], **change)
    assert mc._read_chapter(cid(mc, short))['set_aside']['state'] == state
    decide(mc, short, long)
    assert mc._read_chapter(cid(mc, short))['set_aside']['state'] == SET


def test_an_account_from_before_that_was_another_one_is_still_found(mc):
    short = uid(mc, mc.add_text('episodes', 'Short', 'ferry Sunday Kestrel'))
    long = uid(mc, mc.add_text('episodes', 'Long', 'ferry Monday'))
    mc.update_chapter(None, record_uid=short, content='ferry on Monday')
    decide(mc, short, long)
    assert [one['raw'] for one in mc.history_search('ferry Kestrel')] == ['ferry Sunday Kestrel']
    assert [one['revision'] for one in reader(mc)('search', query='ferry Kestrel')['historical_matches']] == [1]


def test_one_that_stays_and_is_deleted_is_said(mc, three):
    decide(mc, three[0], three[1])
    mc.delete_chapter(cid(mc, three[1]))
    assert mc._read_chapter(cid(mc, three[0]))['set_aside']['state'] == ABSENT


def test_a_mark_changes_nothing_of_where_a_record_leads(mc, three):
    short, long, other = three
    for end in (short, long):
        mc.add_link(cid(mc, other), cid(mc, end), 'about')
    decide(mc, short, long)
    assert titles(mc.recall_neighbors(cid(mc, other))) == ['Long', 'Short']


def test_recall_says_it(mc, three):
    short, long, _ = three
    decide(mc, short, long)
    call = reader(mc)
    search = call('search', query='ferry')
    assert titles(search['items']) == ['Long', 'Other', 'Short'] and search['historical_matches'] == []
    read = call('read', short)
    assert read['raw'] == SHORT and read['record']['set_aside'] == dict(state=SET, stays=long, why='the same trip', same_as=[long])
    assert json.dumps(read).count('the same trip') == 1
    how = call('read', long)['set_aside_for_it']
    assert how == dict(count=1, how=dict(action='search', record_uid=long))
    assert [one['record_uid'] for one in call(how['how']['action'], how['how']['record_uid'])['items']] == [short]
    assert call('search', short)['status'] == call('search', 'nobody')['status'] == 'no_matches'
    assert call('history', short)['record']['raw'] == SHORT


def test_what_reading_gives_in_little_room_goes_on_to_its_end(mc):
    long = uid(mc, mc.add_text('episodes', 'Long', 'ship to island with Mara'))
    for n in range(3):
        decide(mc, uid(mc, mc.add_text('episodes', f'Ferry {n} ' + 'é' * 120, f'ferry {n}')), long, '🛶' * 300)
    short = uid(mc, mc.add_text('episodes', 'Short', 'ferry ' * 400))
    call = reader(mc, max_bytes=2000)
    plain = call('read', short)
    decide(mc, short, long, '🛶' * 300)
    assert plain['status'] == 'ok' and plain['raw']
    for record in (long, short):
        text, offset = '', 0
        while offset is not None:
            page = call('read', record, offset=offset)
            assert page['status'] == 'ok' and page['raw'] and (page['next_offset'] is None or page['next_offset'] > offset)
            text, offset = text + page['raw'], page['next_offset']
        assert text == mc._read_chapter(cid(mc, record))['raw']


def test_many_that_a_search_gives_with_a_long_why_are_still_given(mc):
    long = uid(mc, mc.add_text('episodes', 'Long', 'ship to the island'))
    for n in range(8):
        decide(mc, uid(mc, mc.add_text('episodes', f'Ferry {n}', f'ferry {n}')), long, '🛶' * 300)
    assert len(reader(mc)('search', query='ferry')['items']) == 8


def test_the_list_of_those_set_aside_for_one_is_whole_by_the_tool_itself(mc):
    import hmk_mcp
    long = uid(mc, mc.add_text('episodes', 'Long', LONG))
    aside = [uid(mc, mc.add_text('episodes', f'Ferry {n} ' + 'é' * 200, f'the ferry, number {n}')) for n in range(30)]
    for record in aside:
        decide(mc, record, long, 'ñ' * 300)
    binding = dict(being_ref='being', body_ref='body', pools=[dict(name='store', database=str(mc.DB_PATH))])

    def call(**how):
        return hmk_mcp.recall(binding, **how)['pools'][0]['result']
    read = call(action='read', record_uid=long)
    assert read['raw'] == LONG and read['complete'] and read['set_aside_for_it']['count'] == 30
    how, named, offset = read['set_aside_for_it']['how'], [], 0
    while offset is not None:
        page = call(**how, offset=offset)
        assert page['status'] == 'ok'
        if not named:
            undo(mc, aside[0])  # one that was given already: none of the rest is skipped for it
        named += [one['record_uid'] for one in page['items']]
        offset = page['next_offset']
    assert named == aside


# The command.

@pytest.mark.parametrize('which,wrong,said', (
    (dict(revision=9), None, 'not the one that was read'),
    (dict(same_as_revision=9), None, 'not the one that was read'),
    (dict(why=' '), None, 'say why'),
    (dict(why='x' * 301), None, 'say why'),
    (dict(same_as='nobody'), None, 'no current record'),
    (dict(same_as=0), None, 'for itself'),
    (dict(), lambda mc, a, b, c: decide(mc, b, c), 'for a third'),
    (dict(), lambda mc, a, b, c: decide(mc, c, a), 'for a third'),
))
def test_what_cannot_be_decided_changes_nothing(mc, three, which, wrong, said):
    if wrong:
        wrong(mc, *three)
    con = mc.connect()
    before = [tuple(row) for row in con.execute('SELECT record_uid,revision,source_metadata_json FROM chapters')]
    same_as = which.get('same_as', 1)
    same_as = three[same_as] if type(same_as) is int else same_as
    read = which.get('same_as_revision', 1 if same_as == 'nobody' else revision(mc, same_as))
    with pytest.raises(SystemExit, match=said):
        set_aside.decide(mc, three[0], which.get('revision', 1), same_as, read, which.get('why', 'the same'))
    assert [tuple(row) for row in con.execute('SELECT record_uid,revision,source_metadata_json FROM chapters')] == before
    con.close()


def test_one_that_is_not_set_aside_cannot_be_given_again(mc, three):
    with pytest.raises(SystemExit, match='not set aside'):
        undo(mc, three[0])


def test_what_it_already_cites_stays(mc):
    other = uid(mc, mc.add_text('episodes', 'Long', LONG))
    record = uid(mc, mc.add_text('episodes', 'Short', SHORT, metadata=dict(actor='Mara', evidence=['a letter'])))
    decide(mc, record, other, 'first')
    decide(mc, record, other, 'second')
    metadata = json.loads(mc._read_chapter(cid(mc, record))['source_metadata_json'])
    assert metadata['actor'] == 'Mara' and metadata['evidence'][0] == 'a letter' and len(metadata['evidence']) == 2
    assert metadata['evidence'][1].endswith(': second')
    undo(mc, record)
    assert json.loads(mc._read_chapter(cid(mc, record))['source_metadata_json']) == dict(actor='Mara', evidence=['a letter'])


def test_the_command(mc, three):
    def run(*args):
        return subprocess.run([sys.executable, '-B', str(SCRIPTS / 'memoryctl.py'), 'set-aside', '--record-uid', three[0], *args],
                              capture_output=True, text=True, env={'PATH': '/usr/bin:/bin', 'HMK_DB_PATH': str(mc.DB_PATH),
                                                                   'HMK_AGENT_MEMORY_BASE': str(mc.BASE_DIR)})
    done = run('--if-revision', '1', '--same-as', three[1], '--same-as-revision', '1', '--why', 'the same')
    assert json.loads(done.stdout)['set_aside']['stays'] == three[1]
    done = run('--if-revision', '2', '--undo')
    assert json.loads(done.stdout) == dict(ok=True, record_uid=three[0], revision=3, set_aside=None)
    for wrong in ((), ('--same-as', three[1]), ('--same-as', three[1], '--why', 'x'), ('--undo', '--why', 'x')):
        assert run('--if-revision', '3', *wrong).returncode == 2
