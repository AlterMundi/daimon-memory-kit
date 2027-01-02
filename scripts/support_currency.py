"""Native source-version currency, including dependent accounts; not truth proof."""
import json
import re


def references(metadata, source_kind=None):
    refs = []
    for value in metadata.get('evidence', []):
        match = re.fullmatch(r'mem:([0-9a-f-]{36})@(\d+)', value)
        if match:
            refs.append((match[1], int(match[2])))
    if source_kind == 'auto' and metadata.get('source_version', '').isdigit():
        refs.append((metadata.get('source_event_id', ''), int(metadata['source_version'])))
    return list(dict.fromkeys(refs))


# Notes that a record keeps of how its date or its place is known, or of which record a search gives in its place.
NOTES = ('event-time:', 'event-date:', 'event-place:', 'same-as:')
TIME = ('event_ts', 'event_end_ts', 'date_precision')


def said_by(row):
    """What a version says, apart from its time and its place, and those two: who told it and what it rests on are in it."""
    metadata = json.loads(row.get('source_metadata_json') or '{}')
    time = {'event_ts': row.get('event_ts'), **{key: metadata.pop(key, None) for key in TIME[1:]}}
    metadata.pop('source_uri', None)  # how its source is named
    notes = metadata.pop('evidence', [])
    rest = sorted({one for one in notes if not one.startswith(NOTES)})
    place = json.loads(row.get('location_json') or 'null')
    return [metadata, rest, *(row.get(key) for key in ('title', 'raw', 'spr', 'engram_type', 'actor', 'source_kind'))], time, place


def tells_the_same(con, uid, revision):
    """Whether a record still says all that this revision of it said. A date or a place that was not known and was added since
    takes nothing from who cited it; anything else that is different does, and so does a known date that says another thing."""
    saved = con.execute('SELECT snapshot_json FROM chapter_revisions WHERE record_uid=? AND revision=?', (uid, revision)).fetchone()
    if saved is None:
        return False
    row = con.execute('SELECT c.*,b.source_kind FROM chapters c JOIN books b ON b.id=c.book_id WHERE c.record_uid=?', (uid,)).fetchone()
    (said, time, place), (says, times, placed) = said_by(json.loads(saved['snapshot_json'])), said_by(dict(row))
    unknown = time['event_ts'] is None and time['event_end_ts'] is None  # a precision alone is of no date
    return said == says and (unknown or time == times) and place in (None, placed)


def check(con, refs):
    """Evaluate the reachable revision graph once, without recursive depth limits.

    An unchanged account can still depend on a changed original. A later revision
    that says all that the cited one did is not a change. Cycles are unresolved,
    never corroboration. The caller owns the read/write transaction.
    """
    nodes, states = {}, {}
    for root in dict.fromkeys(refs):
        stack, active = [(root, False)], set()
        while stack:
            key, leaving = stack.pop()
            if leaving:
                active.discard(key)
                if key not in states:
                    states[key] = ('current' if all(states[child] == 'current'
                                   for child in nodes[key]) else 'needs_reconciliation')
                continue
            if key in states:
                continue
            if key in active:
                states[key] = 'cyclic'
                continue
            uid, revision = key
            row = con.execute('SELECT c.revision,c.source_metadata_json,b.source_kind '
                              'FROM chapters c JOIN books b ON b.id=c.book_id '
                              'WHERE c.record_uid=?', (uid,)).fetchone()
            if not row or (row['revision'] != revision and not (row['revision'] > revision and tells_the_same(con, uid, revision))):
                states[key] = 'missing' if not row else 'changed'
                continue
            children = references(json.loads(row['source_metadata_json'] or '{}'), row['source_kind'])
            nodes[key] = children
            active.add(key)
            stack.append((key, True))
            stack.extend((child, False) for child in reversed(children))
    result = []
    for uid, revision in dict.fromkeys(refs):
        root = (uid, revision)
        entry = dict(record_uid=uid, revision=revision, status=states[root])
        if entry['status'] == 'needs_reconciliation':
            seen, pending, failures = set(), list(nodes[root]), []
            while pending:
                key = pending.pop()
                if key in seen:
                    continue
                seen.add(key)
                if states[key] in {'changed','missing','cyclic'}:
                    failures.append(dict(record_uid=key[0], revision=key[1], status=states[key]))
                pending.extend(nodes.get(key, []))
            entry['dependencies'] = failures
        result.append(entry)
    return result
