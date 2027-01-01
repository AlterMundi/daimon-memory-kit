"""Records of one same text: given once, none hidden, and the same one in every body."""
# ruff: noqa: F811
import json

import pytest

from tests.test_codex_projection import select, setup  # noqa: F401
from tests.test_same_being_sync import canonical_rows, load_memory, pools, pull  # noqa: F401

TEXT = 'Jo proposed a removable brace for the gate.'


def given(mc, query='removable brace', **how):
    return mc.search(query, **how)


def test_one_text_is_given_once_and_names_the_others(setup):
    mc, _ = setup
    first, second = (mc.add_text('episodes', title, TEXT) for title in ('Brace', 'Sync 0123456789abcdef Brace'))
    other = mc.add_text('episodes', 'Another', 'The brace was painted.')
    found = given(mc)
    assert len(found) == 2 and other in [row['id'] for row in found]
    [one] = [row for row in found if row['raw'] == TEXT]
    assert {one['id'], *(row['id'] for row in one['same_text'])} == {first, second}
    assert other in [row['id'] for row in given(mc, 'brace', limit=2)]  # a copy takes the place of nothing
    assert all(mc.expand(chapter)['raw'] == TEXT and mc.expand(chapter)['revision'] == 1 for chapter in (first, second))


@pytest.mark.parametrize('one, two, times', [
    (dict(event_ts=5), dict(event_ts=9), 2), (dict(event_ts=5), {}, 1), (dict(event_ts=5), dict(event_ts=5), 1),
    (dict(actor='Jo'), dict(actor='Ada'), 2), (dict(actor='Jo'), {}, 1)])
def test_what_is_known_to_be_another_memory_is_given_apart(setup, one, two, times):
    mc, _ = setup
    mc.add_text('episodes', 'A', TEXT, **one)
    mc.add_text('episodes', 'B', TEXT, **two)
    found = given(mc)
    assert len(found) == times
    assert times == 2 or 'event_ts' not in one or found[0]['event_ts'] == 5


def test_one_with_no_date_between_two_dates_is_of_neither(setup):
    mc, _ = setup
    for title, how in (('A', dict(event_ts=5)), ('B', dict(event_ts=9)), ('C', {}), ('D', dict(event_ts=9))):
        mc.add_text('episodes', title, TEXT, **how)
    assert len(given(mc)) == 3


def vectors(mc, monkeypatch, *chapters):
    """An index of fixture where every record is as near to any question."""
    monkeypatch.setattr(mc, 'embeddings_runtime_config', lambda **kw: dict(provider='x', model='x', output_dimensionality=None))
    monkeypatch.setattr(mc, 'embed_texts', lambda *a, **kw: [[1.0, 0.0]])
    with mc.connect() as con:
        for chapter in chapters:
            row = dict(con.execute('SELECT c.*, b.title AS book_title FROM chapters c JOIN books b ON b.id=c.book_id WHERE c.id=?', (chapter,)).fetchone())
            con.execute('INSERT INTO chapter_embeddings(chapter_id,provider,model,dims,input_text_hash,embedding_json,embedding_bin,created_at,updated_at) '
                        "VALUES(?,'x','x',2,?,'[1.0, 0.0]',?,1,1)", (chapter, mc.text_hash(mc.embed_input_text(row)), mc.quantize_binary([1.0, 0.0])))


def named(rows):
    return [{row['id'], *(one['id'] for one in row.get('same_text', ()))} for row in rows]


def test_words_and_meaning_find_different_copies_and_none_is_lost(setup, monkeypatch):
    mc, _ = setup
    ids = [mc.add_text('episodes', title, TEXT, **how) for title, how in (('Signal A', dict(event_ts=5)), ('Signal B', {}), ('Other', {}))]
    vectors(mc, monkeypatch, ids[0], ids[2])
    for found in (mc.search('signal'), mc.semantic_search('signal'), mc.hybrid_candidates('signal')['items'], mc.hybrid_pack('signal')['items']):
        assert named(found) == [set(ids)] and found[0]['id'] == ids[0]


def test_one_with_no_date_is_of_neither_also_if_a_search_did_not_find_the_others(setup, monkeypatch):
    mc, _ = setup
    ids = [mc.add_text('episodes', title, TEXT, **how) for title, how in (('Signal A', dict(event_ts=5)), ('Signal B', {}), ('Other', dict(event_ts=9)))]
    vectors(mc, monkeypatch, ids[1], ids[2])
    assert named(mc.search('other')) == [{ids[2]}]  # the date that it did not find counts
    assert sorted(map(sorted, named(mc.hybrid_candidates('signal')['items']))) == [[one] for one in ids]


@pytest.mark.parametrize('binary', [True, False])
def test_copies_do_not_fill_the_cut(setup, monkeypatch, binary):
    mc, _ = setup
    copies = [mc.add_text('episodes', f'Copy {n}', 'brace brace brace') for n in range(33)]
    other = mc.add_text('episodes', 'Another', 'there was also a brace somewhere among many other words of this text')
    vectors(mc, monkeypatch, *copies, other)
    wanted = [[other], sorted(copies)]
    for found in (mc.search('brace', limit=2), mc.semantic_search('brace', limit=2, use_binary=binary)):
        assert sorted(map(sorted, named(found)), key=len) == wanted
    assert mc.search('brace', limit=12)[0]['id'] == mc.search('brace', limit=2)[0]['id']


def test_what_is_signed_in_matrix_is_never_joined(setup):
    mc, _ = setup
    ids = [mc.add_text('episodes', title, TEXT) for title in 'ABC']
    with mc.connect() as con:
        con.execute('PRAGMA foreign_keys=OFF')
        columns = {row[1]: row[2] for row in con.execute('PRAGMA table_info(daimon_projections)')}
        for chapter in ids[:2]:
            values = {name: chapter if name == 'chapter_id' else 1 if kind == 'INTEGER' else f'{name}{chapter}' for name, kind in columns.items()}
            con.execute('PRAGMA ignore_check_constraints=ON')
            con.execute(f"INSERT INTO daimon_projections({','.join(values)}) VALUES({','.join('?' * len(values))})", tuple(values.values()))
    assert sorted(map(sorted, named(given(mc)))) == [[one] for one in ids]
    assert sorted(map(sorted, named(mc.pack('removable brace', threshold=0)['items']))) == [[one] for one in ids]


def test_a_filter_joins_only_what_it_lets_through(setup):
    mc, _ = setup
    ids = [mc.add_text(shelf, 'A', TEXT) for shelf in ('episodes', 'library')]
    assert named(given(mc, shelves='library')) == [{ids[1]}] and named(given(mc)) == [set(ids)]


def test_the_first_links_are_between_the_files_that_were_loaded(tmp_path, monkeypatch):
    mc = load_memory(monkeypatch, tmp_path / 'pool', 'same_text_bootstrap')
    mc.DB_PATH.unlink()
    docs = []
    for title in ('hermes-soul', 'hermes-memory-stable'):
        (tmp_path / title).write_text('A little shared starting text.')
        docs.append(dict(path=str(tmp_path / title), shelf='library', title=title))
    (tmp_path / 'docs.json').write_text(json.dumps(docs))
    monkeypatch.setattr(mc, 'BOOTSTRAP_DOCS_ENV', str(tmp_path / 'docs.json'))
    (_, soul), (_, stable) = mc.bootstrap()
    with mc.connect() as con:
        assert [tuple(row) for row in con.execute('SELECT src_chapter_id, dst_chapter_id FROM chapter_links')] == [(soul, stable)]


def test_every_body_gives_the_same_one_also_who_gets_it_corrected(pools, tmp_path, monkeypatch):
    """The third has never seen what the first wrote, and gets it from the second, that dated it."""
    here, there = pools
    fresh = load_memory(monkeypatch, tmp_path / 'fresh', 'same_text_fresh')
    for title in ('Red', 'Blue'):
        here.add_text('library', title, TEXT)
    assert pull(there, 'target', here, 'source') == 2
    for row in canonical_rows(there):
        there.update_chapter(row['id'], event_ts=123)
    pull(here, 'source', there, 'target')
    assert pull(fresh, 'third', there, 'target') == 2
    for mc in (here, there, fresh):
        [one] = given(mc)
        assert one['title'].split()[-1] == 'Blue' and one['event_ts'] == 123


@pytest.mark.parametrize('field, values', [
    ('summary', ('One account', 'Another account')), ('engram_type', ('episodic', 'semantic')), ('importance', (0.9, 0.2)),
    ('location', (dict(place='x'), dict(place='y')))])
def test_two_bodies_with_the_same_records_show_the_same_account(pools, field, values):
    """Each wrote its own, with ids that would choose another in each body."""
    for (mc, body), value in zip(((pools[0], 'source'), (pools[1], 'target')), values, strict=True):
        mc.add_text('library', 'Same', TEXT, event_ts=123, **{field: value})
    here, there = pools
    while pull(here, 'source', there, 'target') + pull(there, 'target', here, 'source'):
        pass
    for n, mc in enumerate(pools):
        with mc.connect() as con:  # the smaller one is its own in each
            for m, (chapter,) in enumerate(con.execute('SELECT id FROM chapters ORDER BY id').fetchall()):
                uid, = con.execute('SELECT record_uid FROM chapters WHERE id=?', (chapter,)).fetchone()
                con.execute('UPDATE dmk_sync_bindings SET target_uid=? WHERE target_uid=?', (f'{m}{uid}', uid))
                con.execute('UPDATE chapters SET record_uid=? WHERE id=?', (f'{m}{uid}', chapter))
    shown = [{key: one[key] for key in ('spr', 'engram_type', 'importance', 'location_json')} for mc in pools for one in given(mc)]
    assert len(shown) == 2 and shown[0] == shown[1]


def test_the_words_of_a_copy_count_for_the_one_that_is_given(setup, monkeypatch):
    mc, _ = setup
    ids = [mc.add_text('episodes', title, TEXT, importance=0.3) for title in ('All', 'Signal')]
    vectors(mc, monkeypatch)
    [item] = mc.hybrid_pack('signal')['items']
    assert named([item]) == [set(ids)] and item['lexical_relevance'] == 1


def test_copies_do_not_lower_the_text_that_comes_after_them(setup):
    mc, _ = setup
    for n in range(5):
        mc.add_text('episodes', f'Copy {n}', 'brace brace brace')
    other = mc.add_text('episodes', 'Another', 'there was also a brace somewhere among many other words')
    [score] = [row['score'] for row in mc.search('brace') if row['id'] == other]
    mc.delete_chapter(1), mc.delete_chapter(2)
    assert score == pytest.approx([row['score'] for row in mc.search('brace') if row['id'] == other][0], abs=0.001)


def test_a_search_is_of_one_moment_whatever_is_written_meanwhile(setup, monkeypatch):
    import same_text
    mc, _ = setup
    first, second = (mc.add_text('episodes', title, TEXT, tags=['blue']) for title in ('All', 'Signal'))
    vectors(mc, monkeypatch, first, second)
    import contextvars
    writer = contextvars.Context()  # outside of the view of the reader
    cut = same_text.Groups.cut

    def meanwhile(groups, rows, limit):
        out = cut(groups, rows, limit)
        writer.run(mc.update_chapter, first, content='Something else', tags=['red'])
        return out
    with monkeypatch.context() as patched:
        patched.setattr(same_text.Groups, 'cut', meanwhile)
        [one] = mc.search('brace', tags='blue')
    assert one['raw'] == TEXT and named([one]) == [{first, second}]
    writer.run(mc.update_chapter, first, content=TEXT, tags=['blue'])
    with mc.connect() as con:
        con.execute('DELETE FROM chapter_embeddings')
    vectors(mc, monkeypatch, first, second)

    def dated(*args, **how):
        writer.run(mc.update_chapter, second, event_ts=123)
        return [[1.0, 0.0]]
    monkeypatch.setattr(mc, 'embed_texts', dated)
    [item] = mc.hybrid_pack('brace', threshold=0)['items']
    assert named([item]) == [{first, second}]


def test_a_recall_says_which_others_there_are(setup):
    import deep_recall
    mc, p = setup
    ids = [mc.add_text('episodes', title, TEXT) for title in 'AB']
    reader = deep_recall.Reader(mc.DB_PATH, select(mc, p, ids))
    [one] = reader.call(dict(action='search', query='brace', record_uid='', offset=0))['items']
    [other] = one['same_text']
    assert reader.call(dict(action='read', query='', record_uid=other['record_uid'], offset=0))['raw'] == TEXT
