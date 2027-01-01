"""Records of one same text: given once, none hidden, and the same one in every body."""
# ruff: noqa: F811
import pytest

import same_text
from tests.test_codex_projection import select, setup  # noqa: F401
from tests.test_same_being_sync import canonical_rows, pools, pull  # noqa: F401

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


def test_words_and_meaning_agree_on_the_one_that_is_given(setup, monkeypatch):
    """Each of the two searches found another of the copies."""
    mc, _ = setup
    first, second = (mc.add_text('episodes', title, TEXT) for title in 'AB')
    rows = {row: mc._read_chapter(row) for row in (first, second)}
    monkeypatch.setattr(mc, 'embeddings_runtime_config', lambda **kw: dict(provider='x', model='x'))
    monkeypatch.setattr(mc, 'search', lambda *a, **kw: [dict(rows[first], score=0.9)])
    monkeypatch.setattr(mc, 'semantic_search', lambda *a, **kw: [dict(rows[second], semantic_score=0.8)])
    [one] = mc.hybrid_candidates('removable brace')['items']
    assert (one['lexical_score'], one['semantic_score'], len(one['same_text'])) == (0.9, 0.8, 1)


def test_every_body_gives_the_same_one(pools):
    here, there = pools
    for title in ('A', 'B'):
        here.add_text('library', title, TEXT)
    assert pull(there, 'target', here, 'source') == 2
    [one], [other] = (given(mc) for mc in pools)
    assert other['title'].endswith(' ' + one['title'])


def test_a_recall_says_which_others_there_are(setup):
    import deep_recall
    mc, p = setup
    ids = [mc.add_text('episodes', title, TEXT) for title in 'AB']
    reader = deep_recall.Reader(mc.DB_PATH, select(mc, p, ids))
    [one] = reader.call(dict(action='search', query='brace', record_uid='', offset=0))['items']
    [other] = one['same_text']
    assert reader.call(dict(action='read', query='', record_uid=other['record_uid'], offset=0))['raw'] == TEXT
