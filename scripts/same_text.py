"""Records that say exactly the same are given once, by whatever searches.

Nothing is kept of it: which records have one same text is worked out from what a search found. The one that is given names the
others, and each of them can be read by its id as always. The same text with another date of the fact, or told by another, is
another memory, and is given apart. A projection signed in Matrix is never joined with what is not it.
"""
import json
from collections import defaultdict

RECEIVED = 'dmk:same-being:'  # the source of a record that came from another body of this being
SCORES = ('score', 'lexical_score', 'semantic_score')


def identity(con, row):
    """What a record is called in every body: its own id where it was written, which its origin keeps in the others."""
    if not str(row.get('source_path') or '').startswith(RECEIVED):
        return row['record_uid']
    docs = [json.loads(one[0]) for one in con.execute(
        'SELECT o.document FROM dmk_sync_bindings b JOIN dmk_sync_origins o ON o.origin_hash=b.origin_hash '
        'WHERE b.target_uid=?', (row['record_uid'],))]
    return min((doc['record'].get('record_uid') or '' for doc in docs if not doc['prior_origins']), default=row['record_uid'])


def alike(rows):
    """Groups of these records, of one text, which nothing tells apart. What is not known in one joins it to another only if
    there is one answer: between two dates it is neither's."""
    texts = defaultdict(list)
    for row in rows:
        texts[row['raw'] if not row.get('daimon_projection_id') else row['id']].append(row)
    for same in texts.values():
        if all(len({row[field] for row in same} - {None, ''}) <= 1 for field in ('event_ts', 'actor')):
            yield same
            continue
        apart = defaultdict(list)
        for row in same:
            apart[row['event_ts'], row['actor'] or None].append(row)
        yield from apart.values()


def one_of_each(connect, rows):
    """These records in their order, one for each text. It takes the best place and scores of its group, and which one it is
    does not depend on the body: one with the date of the fact before one without it, and then by identity."""
    chosen = {}
    for same in alike(rows):
        if len(same) == 1:
            continue
        con = connect()
        try:
            same = sorted(same, key=lambda row: (row['event_ts'] is None, identity(con, row) or '', row['id']))
        finally:
            con.close()
        given, others = dict(same[0]), {}
        for row in same:
            for one in (*row.get('same_text', ()), {key: row[key] for key in ('id', 'record_uid', 'title', 'shelf', 'event_ts')}):
                others[one['id']] = one
        others.pop(given['id'], None)
        given.update({key: max(row.get(key, 0.0) for row in same) for key in SCORES if any(key in row for row in same)},
                     same_text=list(others.values()))
        chosen.update({row['id']: given for row in same})
    out, seen = [], set()
    for row in rows:
        row = chosen.get(row['id'], row)
        if row['id'] not in seen:
            seen.add(row['id'])
            out.append(row)
    return out
