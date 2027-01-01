"""Records that say exactly the same are given once, by whatever searches.

Nothing is kept of it: which records have one same text is asked to the memory in each search, among all those that the search
could give, and not only among those that it found. The one that is given names the others, and each of them can be read by its
id as always. The same text with another date of the fact, or told by another, is another memory, and is given apart. A
projection signed in Matrix is never joined with anything.
"""
import re
from collections import defaultdict

RECEIVED = re.compile('^(Sync [0-9a-f]{16} )+')  # before the title of a record that came from another body


def alike(rows):
    """Groups of these records, all of one text, which nothing tells apart. What is not known in one joins it to another only
    if there is one answer: between two dates it is neither's."""
    if all(len({row[field] for row in rows} - {None, ''}) <= 1 for field in ('event_ts', 'actor')):
        return [rows]
    apart = defaultdict(list)
    for row in rows:
        apart[row['event_ts'], row['actor'] or None].append(row)
    return list(apart.values())


def order(row):
    """Which one of a group is given: one with the date of the fact, and then by all that it says and shows, so that two bodies
    with the same records give the same one. The ids do not tell: each body has its own. They decide only between records
    that are the same in everything."""
    return (row['event_ts'] is None, RECEIVED.sub('', row['title'] or ''), row['shelf'], row['actor'] or '', row['spr'],
            row['engram_type'], row['location_json'] or '', -row['importance'], row['tags_json'], row['source_metadata_json'],
            row['record_uid'] or '', row['id'])


class Groups:
    """The records of one same text among those that a search could give: `clauses` are its own filters."""

    def __init__(self, con, clauses, params):
        scope = ''.join(' AND ' + clause for clause in clauses)
        texts = defaultdict(list)
        for row in con.execute(
                'WITH could AS (SELECT c.id, c.raw FROM chapters c JOIN books b ON b.id=c.book_id JOIN shelves s ON s.id=b.shelf_id '
                f'LEFT JOIN daimon_projections p ON p.chapter_id=c.id WHERE p.chapter_id IS NULL{scope}) '
                'SELECT c.id, c.record_uid, c.title, c.raw, c.event_ts, c.actor, c.tags_json, c.source_metadata_json, '
                'c.spr, c.engram_type, c.location_json, c.importance, s.name AS shelf '
                'FROM could JOIN chapters c ON c.id=could.id JOIN books b ON b.id=c.book_id JOIN shelves s ON s.id=b.shelf_id '
                'WHERE could.raw IN (SELECT raw FROM could GROUP BY raw HAVING count(*)>1)', params):
            texts[row['raw']].append(dict(row))
        self.members = {}
        for rows in texts.values():
            for same in alike(rows):
                same = sorted(same, key=order)
                self.members.update({row['id']: same for row in same} if len(same) > 1 else {})

    def given(self, chapter_id):
        """The id of the record that is given for this one."""
        return self.members[chapter_id][0]['id'] if chapter_id in self.members else chapter_id

    def cut(self, rows, limit):
        """These rows, in their order, until there are `limit` texts: a copy takes the place of nothing."""
        seen, out = set(), []
        for row in rows:
            one = self.given(row['id'])
            if one not in seen and len(seen) == limit:
                continue
            seen.add(one)
            out.append(row)
        return out

    def once(self, rows, read, scores, most=None):
        """One of these rows, best first, for each text: the one that is given, with the scores of the best that was found.
        `most`: what each has apart from its place, of which the greatest in the group counts."""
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
                if most:
                    row[most] = max(found[most] for found in rows if self.given(found['id']) == one)
            out.append(row)
        return out
