"""One of two records that tell the same with other words, set aside by who read both.

It is never worked out from the texts. The mark is one line in the evidence of the record that is set aside, so it has
its author and its history, travels with the record to the other bodies, and is undone as it was written. It names the
record that stays as every body knows it, and says with a digest what each of the two told when they were read: if one
tells another thing now, they wait to be judged again and both are given. Nothing is merged.

`leave_out` is the one place that leaves one out, as the last step of a search, and only where the other one is given too, both in
the revisions that the mark was compared with. What a mark costs is never counted, so it takes nothing else from a search.
"""
from __future__ import annotations

import hashlib
import json
import re

from support_currency import said_by

MARK = re.compile(r'same-as:([^\s,:]+(?:,[^\s,:]+)*):([0-9a-f]{32}):([0-9a-f]{32}): (.+)', re.S)
WHY_LIMIT = 300


def told(row):
    """What a record tells, in one digest that is the same in every body: also its date and its place, and who told it."""
    from same_being_sync import RECEIVED
    row = dict(row, source_kind=None, title=RECEIVED.sub('', row['title'] or ''))
    return hashlib.sha256(json.dumps(said_by(row), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


def written(metadata):
    """(names, what the two told, why) of a record's own metadata, or None. The names are all of one record."""
    try:
        evidence = json.loads(metadata or '{}').get('evidence') or []
    except (AttributeError, ValueError):
        return None
    found = [MARK.fullmatch(one) for one in evidence if isinstance(one, str)] if isinstance(evidence, list) else []
    found = [one for one in found if one]
    return (frozenset(found[-1][1].split(',')), found[-1][2], found[-1][3], found[-1][4]) if found else None


def without(metadata):
    """The metadata of a record as it would be if it had never been set aside."""
    evidence = metadata.get('evidence') if isinstance(metadata, dict) else None
    if not isinstance(evidence, list):
        return metadata
    rest = [one for one in evidence if not (isinstance(one, str) and MARK.fullmatch(one))]
    if len(rest) == len(evidence):
        return metadata
    return {key: value for key, value in dict(metadata, evidence=rest).items() if key != 'evidence' or rest}


def _names(con, where, params):
    """(the UID that a record had where it comes from, the one it has here)"""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='dmk_sync_bindings'").fetchone():
        return []
    return [tuple(row) for row in con.execute(
        "SELECT json_extract(o.document,'$.record.record_uid') AS name,b.target_uid FROM dmk_sync_bindings b "
        f'JOIN dmk_sync_origins o ON o.origin_hash=b.origin_hash WHERE name IS NOT NULL AND {where}', params)]


def _all(con):
    """{id of each record with a mark: its row, its mark, and the ids here that its mark names and that tell what was read}"""
    marked = {row['id']: (row, mark) for row in con.execute(
        "SELECT c.* FROM chapters c WHERE c.source_metadata_json LIKE '%same-as:%'") if (mark := written(row['source_metadata_json']))}
    if not marked:
        return {}
    names = json.dumps(sorted(set().union(*(mark[0] for _, mark in marked.values()))))
    known = {}
    for name, uid in [*((row[0], row[0]) for row in con.execute(
            'SELECT record_uid FROM chapters WHERE record_uid IN (SELECT value FROM json_each(?))', (names,))),
            *_names(con, 'name IN (SELECT value FROM json_each(?))', (names,))]:
        known.setdefault(name, set()).add(uid)
    native = {row['record_uid']: (row, told(row)) for row in con.execute(
        'SELECT c.* FROM chapters c WHERE c.record_uid IN (SELECT value FROM json_each(?)) '
        'AND NOT EXISTS (SELECT 1 FROM daimon_projections p WHERE p.chapter_id=c.id)',
        (json.dumps(sorted(set().union(*known.values()))) if known else '[]',))}
    result = {}
    for cid, (row, mark) in marked.items():
        here = {uid: native[uid] for name in mark[0] for uid in known.get(name, ()) if uid in native}
        result[cid] = (row, mark, bool(here), {one['id']: uid for uid, (one, tells) in here.items() if tells == mark[2]})
    return result


def marks(con):
    """{id of each record with a mark: what is said of it}. `pair` is there only when the other one can be given for it: the id
    and the revision of each of the two that were compared with the mark."""
    marked, result = _all(con), {}
    named = {cid for *_, fits in marked.values() for cid in fits}
    for cid, (row, (names, own, _, why), here, fits) in marked.items():
        said = dict(why=why)
        if told(row) != own or here and not fits:
            said['state'] = 'one of the two tells another thing now: both are given until somebody reads them again'
        elif not here:
            said['state'] = 'the other one is not here: this one is given'
        elif len(fits) > 1 or cid in fits:
            said['state'] = 'more than one here is the other one: all are given'
        elif cid in named or set(fits) & marked.keys():
            said['state'] = 'one of them is set aside for a third: all are given'
        else:
            (stays_id, stays), = fits.items()
            revision = con.execute('SELECT revision FROM chapters WHERE id=?', (stays_id,)).fetchone()[0]
            said.update(state='set aside: where the other one is given too, this one is not', stays=stays,
                        pair=(row['revision'], stays_id, revision))
        result[cid] = dict(said, title=row['title'], same_as=sorted(names))
    return result


def said_of(con, chapter_id):
    """What its own reading says of a record with a mark, or None."""
    said = marks(con).get(chapter_id)
    return said and {key: value for key, value in said.items() if key not in ('pair', 'title')}


def waiting(con):
    """The titles of those whose mark no longer holds: nothing is left out for it until somebody reads the two again."""
    return sorted(one['title'] or '' for one in marks(con).values() if 'pair' not in one)


def leave_out(con, rows):
    """These rows, without each one that is set aside for another of them: only where both are here in the revisions that the
    mark was compared with. A search takes its time: a mark that was put or a text that was changed meanwhile says nothing
    of what it had read."""
    revisions, out = {row['id']: row['revision'] for row in rows}, set()
    for cid, one in marks(con).items():
        if 'pair' in one:
            own, stays_id, revision = one['pair']
            if revisions.get(cid) == own and revisions.get(stays_id) == revision:
                out.add(cid)
    return [row for row in rows if row['id'] not in out]


def for_it(con, chapter_id, record_uids=None, after=0, limit=None):
    """(how many are set aside because this one stays, those of an id after that one, and the id from which to go on or None)"""
    ids = [cid for cid, one in marks(con).items() if 'pair' in one and one['pair'][1] == chapter_id]
    rows = [dict(row, title=(row['title'] or '')[:120]) for row in con.execute(
        'SELECT id,record_uid,revision,title FROM chapters WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id', (json.dumps(ids),))
            if record_uids is None or row['record_uid'] in record_uids]
    rest = [row for row in rows if row['id'] > after]
    page = rest[:limit]
    return len(rows), page, page[-1]['id'] if len(page) < len(rest) else None


def _read(con, record_uid, revision):
    row = con.execute('SELECT c.*,(SELECT 1 FROM daimon_projections p WHERE p.chapter_id=c.id) AS projected '
                      'FROM chapters c WHERE c.record_uid=?', (record_uid,)).fetchone()
    if row is None:
        raise SystemExit(f'no current record with UID {record_uid}; nothing changed')
    if row['projected']:
        raise SystemExit(f'{record_uid} belongs to the Matrix adapter; nothing changed')
    if row['revision'] != revision:
        raise SystemExit(f"{record_uid} is at revision {row['revision']}, not the one that was read; nothing changed")
    return row


def decide(memory, record_uid, revision, same_as=None, same_as_revision=None, why=None):
    """Set one record aside for another (`same_as`, with why), or give it again (neither). Of both, the revision that was read."""
    memory.init_db()
    con = memory.connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        row = _read(con, record_uid, revision)
        metadata = json.loads(row['source_metadata_json'] or '{}')
        metadata = without(metadata)
        evidence = list(metadata.get('evidence', []))
        if same_as is None:
            if not written(row['source_metadata_json']):
                raise SystemExit('it is not set aside; nothing changed')
        else:
            why = ' '.join((why or '').split())
            if not why or len(why) > WHY_LIMIT:
                raise SystemExit(f'say why they are the same, in at most {WHY_LIMIT} characters; nothing changed')
            other = _read(con, same_as, same_as_revision)
            if other['id'] == row['id']:
                raise SystemExit('a record cannot be set aside for itself; nothing changed')
            names = {same_as} | {name for name, _ in _names(con, 'b.target_uid=?', (same_as,))}
            mark = f"same-as:{','.join(sorted(names))}:{told(row)}:{told(other)}: {why}"
            if not MARK.fullmatch(mark):
                raise SystemExit('a UID of the one that stays cannot be written in a mark; nothing changed')
            evidence.append(mark)
        if evidence:
            metadata['evidence'] = evidence
        else:
            metadata.pop('evidence', None)
        result = memory.update_chapter(None, record_uid=record_uid, expected_revision=revision, metadata=metadata, _con=con)
        said = said_of(con, row['id'])
        if same_as is not None and said.get('stays') != same_as:
            raise SystemExit(f"{said['state']}; decide that first; nothing changed")
        con.commit()
    finally:
        con.close()
    return dict(record_uid=record_uid, revision=result['revision'], set_aside=said)
