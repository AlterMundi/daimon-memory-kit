"""Records that are the same in everything that they say and show are given once, by whatever searches.

Nothing is kept of it: which ones are the same is asked to the memory in each search, among all those that the search could give,
and not only among those that it found. The one that is given names the others, and each of them can be read by its id as
always. The same text with another summary, date, teller or anything else that is seen is another record, and is given apart:
which of two such accounts stands is for who has read both. A projection signed in Matrix is never joined with anything.
"""
import json
import re
from collections import defaultdict

RECEIVED = re.compile('^(Sync [0-9a-f]{16} )+')  # before the title of a record that came from another body


def plain(text):
    """What a JSON text says, however it was written; one that is damaged is only the same as itself."""
    try:
        return json.dumps(json.loads(text or 'null'), sort_keys=True)
    except ValueError:
        return text


def shown(row):
    """All that a record says and shows. Not its ids, its book, nor by which way and when it came to this body."""
    return (row['raw'], row['event_ts'], RECEIVED.sub('', row['title'] or ''), row['shelf'], row['actor'] or '', row['spr'],
            row['engram_type'], row['importance'], plain(row['location_json']), plain(row['tags_json']),
            plain(row['source_metadata_json']), row['source_kind'])


class Groups:
    """The records that are the same among those that a search could give: `clauses` are its own filters."""

    def __init__(self, con, clauses, params):
        scope = ''.join(' AND ' + clause for clause in clauses)
        alike = defaultdict(list)
        for row in con.execute(
                'WITH could AS (SELECT c.id, c.raw FROM chapters c JOIN books b ON b.id=c.book_id JOIN shelves s ON s.id=b.shelf_id '
                f'LEFT JOIN daimon_projections p ON p.chapter_id=c.id WHERE p.chapter_id IS NULL{scope}) '
                'SELECT c.id, c.record_uid, c.title, c.raw, c.event_ts, c.actor, c.tags_json, c.source_metadata_json, '
                'c.spr, c.engram_type, c.location_json, c.importance, s.name AS shelf, b.source_kind '
                'FROM could JOIN chapters c ON c.id=could.id JOIN books b ON b.id=c.book_id JOIN shelves s ON s.id=b.shelf_id '
                'WHERE could.raw IN (SELECT raw FROM could GROUP BY raw HAVING count(*)>1) ORDER BY c.id', params):
            alike[shown(row)].append(dict(row))
        self.members = {row['id']: same for same in alike.values() if len(same) > 1 for row in same}

    def given(self, chapter_id):
        """The id of the record that is given for this one."""
        return self.members[chapter_id][0]['id'] if chapter_id in self.members else chapter_id

    def cut(self, rows, limit):
        """These rows, in their order, until there are `limit` that differ: a copy takes the place of nothing."""
        seen, out = set(), []
        for row in rows:
            one = self.given(row['id'])
            if one not in seen and len(seen) == limit:
                continue
            seen.add(one)
            out.append(row)
        return out

    def once(self, rows, read, scores):
        """One of these rows, best first, for each group: the one that is given, with the scores of the best that was found."""
        out, seen = [], set()
        for row in rows:
            one = self.given(row['id'])
            if one in seen:
                continue
            seen.add(one)
            if row['id'] in self.members:
                best = row
                row = dict(next((found for found in rows if found['id'] == one), None) or read(one))
                row.update({key: best[key] for key in scores if key in best}, same_text=[
                    {key: other[key] for key in ('id', 'record_uid', 'title', 'shelf', 'event_ts')}
                    for other in self.members[one] if other['id'] != one])
            out.append(row)
        return out
