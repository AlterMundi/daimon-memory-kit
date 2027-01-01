"""Records that are the same in all that is seen: given once. Any other is given apart, in every body."""
# ruff: noqa: F811
import json

import pytest

from tests.test_codex_projection import select, setup  # noqa: F401
from tests.test_same_being_sync import canonical_rows, load_memory, pools, pull  # noqa: F401

TEXT = 'Jo proposed a removable brace for the gate.'


def copy(title, n):
    """The title of another record of the same, as one that came from another body."""
    return f'Sync {n:016x} {title}' if n else title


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


@pytest.mark.parametrize('one, two', [
    (dict(event_ts=5), dict(event_ts=9)), (dict(event_ts=5), {}), (dict(actor='Jo'), dict(actor='Ada')), (dict(actor='Jo'), {}),
    (dict(summary='One account'), dict(summary='Another')), (dict(engram_type='episodic'), dict(engram_type='semantic')),
    (dict(importance=0.9), dict(importance=0.2)), (dict(location=dict(place='x')), dict(location=dict(place='y'))),
    (dict(tags=['a']), dict(tags=['b'])), (dict(metadata=dict(evidence=['a'])), {}), (dict(title='Gate'), {}),
    (dict(shelf_name='library'), {}), (dict(source_kind='auto'), {})])
def test_what_differs_in_anything_that_is_seen_is_given_apart(setup, one, two):
    mc, _ = setup
    ids = []
    for n, how in enumerate((one, two, one)):
        how = dict(dict(shelf_name='episodes', title='Brace', importance=0.5), **how)
        ids.append(mc.add_text(title=copy(how.pop('title'), n), raw=TEXT, **how))
    assert sorted(map(sorted, named(given(mc)))) == [[ids[0], ids[2]], [ids[1]]]


def test_damaged_metadata_does_not_stop_the_searches(setup):
    import same_text
    assert same_text.plain('{"b": 1, "a": 2}') == same_text.plain('{"a":2,"b":1}') and same_text.plain('{') == '{'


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
    ids = [mc.add_text('episodes', title, TEXT) for title in ('Brace', 'Sync 0123456789abcdef Brace')]
    vectors(mc, monkeypatch, ids[1])  # only the copy has a vector, and only it has the word
    for found in (mc.search('0123456789abcdef'), mc.semantic_search('brace'), mc.hybrid_candidates('brace')['items'],
                  mc.hybrid_pack('brace')['items']):
        assert named(found) == [set(ids)] and found[0]['id'] == ids[0]


@pytest.mark.parametrize('binary', [True, False])
def test_copies_do_not_fill_the_cut(setup, monkeypatch, binary):
    mc, _ = setup
    copies = [mc.add_text('episodes', copy('Copy', n), 'brace brace brace') for n in range(33)]
    other = mc.add_text('episodes', 'Another', 'there was also a brace somewhere among many other words of this text')
    vectors(mc, monkeypatch, *copies, other)
    wanted = [[other], sorted(copies)]
    for found in (mc.search('brace', limit=2), mc.semantic_search('brace', limit=2, use_binary=binary)):
        assert sorted(map(sorted, named(found)), key=len) == wanted
    assert mc.search('brace', limit=12)[0]['id'] == mc.search('brace', limit=2)[0]['id']


def test_what_is_signed_in_matrix_is_never_joined(setup):
    mc, _ = setup
    ids = [mc.add_text('episodes', copy('A', n), TEXT) for n in range(3)]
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
    ids = [mc.add_text('episodes', copy('A', n), TEXT, tags=[tag]) for n, tag in enumerate(('blue', 'blue', 'red'))]
    assert sorted(map(sorted, named(given(mc, tags='blue')))) == [ids[:2]] and named(given(mc, record_uids=[
        mc.expand(ids[1])['record_uid']])) == [{ids[1]}]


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


def test_who_gets_it_corrected_gives_the_same_as_the_others(pools, tmp_path, monkeypatch):
    """The third has never seen what the first wrote, and gets it from the second, that dated it."""
    here, there = pools
    fresh = load_memory(monkeypatch, tmp_path / 'fresh', 'same_text_fresh')
    for title in ('Red', 'Blue', copy('Blue', 1)):
        here.add_text('library', title, TEXT)
    assert pull(there, 'target', here, 'source') == 3
    for row in canonical_rows(there):
        there.update_chapter(row['id'], event_ts=123)
    pull(here, 'source', there, 'target')
    assert pull(fresh, 'third', there, 'target') == 3
    for mc in (there, fresh):
        assert sorted((one['title'].split()[-1], one['event_ts'], len(one.get('same_text', ()))) for one in given(mc)) == [
            ('Blue', 123, 1), ('Red', 123, 0)]
    assert {(one['title'].split()[-1], one['event_ts']) for one in given(here)} >= {('Blue', 123), ('Red', 123)}


@pytest.mark.parametrize('field, values', [
    ('summary', ('One account', 'Another account')), ('engram_type', ('episodic', 'semantic')), ('importance', (0.9, 0.2)),
    ('location', (dict(place='x'), dict(place='y')))])
def test_two_bodies_with_the_same_records_show_the_same_accounts(pools, field, values):
    """Each wrote its own, and both accounts are given in both."""
    for (mc, body), value in zip(((pools[0], 'source'), (pools[1], 'target')), values, strict=True):
        mc.add_text('library', 'Same', TEXT, event_ts=123, **{field: value})
    here, there = pools
    while pull(here, 'source', there, 'target') + pull(there, 'target', here, 'source'):
        pass
    shown = [sorted(json.dumps([one[key] for key in ('spr', 'engram_type', 'importance', 'location_json')]) for one in given(mc))
             for mc in pools]
    assert len(set(shown[0])) == 2 and shown[0] == shown[1]


def test_copies_do_not_lower_the_text_that_comes_after_them(setup):
    mc, _ = setup
    for n in range(5):
        mc.add_text('episodes', copy('Copy', n), 'brace brace brace')
    other = mc.add_text('episodes', 'Another', 'there was also a brace somewhere among many other words')
    [score] = [row['score'] for row in mc.search('brace') if row['id'] == other]
    mc.delete_chapter(1), mc.delete_chapter(2)
    assert score == pytest.approx([row['score'] for row in mc.search('brace') if row['id'] == other][0], abs=0.001)


def test_a_search_is_of_one_moment_whatever_is_written_meanwhile(setup, monkeypatch):
    import same_text
    mc, _ = setup
    first, second = (mc.add_text('episodes', copy('All', n), TEXT, tags=['blue']) for n in range(2))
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
    ids = [mc.add_text('episodes', copy('A', n), TEXT) for n in range(2)]
    reader = deep_recall.Reader(mc.DB_PATH, select(mc, p, ids))
    [one] = reader.call(dict(action='search', query='brace', record_uid='', offset=0))['items']
    [other] = one['same_text']
    assert reader.call(dict(action='read', query='', record_uid=other['record_uid'], offset=0))['raw'] == TEXT
