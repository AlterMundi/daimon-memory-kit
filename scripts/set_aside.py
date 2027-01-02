"""One of two records that tell the same with other words, set aside by who read both.

It is never worked out from the texts. The mark is one line in the evidence of the record that is set aside, so it has
its author and its history, travels with the record to the other bodies, and is undone as it was written. It names the
record that stays as every body knows it, and says with a digest what each of the two told when they were read: if one
tells another thing now, they wait to be judged again and both are given. Nothing is merged.

`choose` is the one place that leaves one out, and only from what is given: where the other one is given too.
"""
from __future__ import annotations

import hashlib
import json
import math
import re

from support_currency import said_by

MARK = re.compile(r'same-as:([^\s,:]+(?:,[^\s,:]+)*):([0-9a-f]{32}):([0-9a-f]{32}): (.+)', re.S)
WHY_LIMIT = 300
SHOWN = 3  # of those set aside for one, how many its own reading names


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
    """{id of each record set aside: what is said of it}. `stays_id` is there only when the other one can be given for it."""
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
            said.update(state='set aside: where the other one is given too, this one is not', stays=stays, stays_id=stays_id)
        result[cid] = dict(said, same_as=sorted(names))
    return result


def label(con, rows):
    """Put on each row what is said of it, and give {id: the id of the one that stays}."""
    said = marks(con)
    for row in rows:
        row.pop('set_aside', None)
        if row['id'] in said:
            row['set_aside'] = {key: value for key, value in said[row['id']].items() if key != 'stays_id'}
    return {cid: one['stays_id'] for cid, one in said.items() if 'stays_id' in one}


def choose(rows, stays, limit=math.inf, room=math.inf, fit=lambda row, room: (row, 0), there=()):
    """What is given of these rows, which come in order, and what it costs: no more than `limit`, nor than `room`. `fit` says
    how a row goes in the room that is left and what it costs, or None.

    One set aside keeps its place until the other one has its own. So what was found is never lost for one that was found
    worse, or that did not fit: at least one of the two is given.
    """
    chosen = {}
    for row in rows:
        if len(chosen) >= limit:
            break
        cid = row['id']
        if cid in chosen or stays.get(cid) in chosen or stays.get(cid) in there:
            continue
        fits = fit(row, room)
        if fits is None:
            continue
        chosen[cid], room = fits, room - fits[1]
        for other in [one for one in chosen if stays.get(one) == cid]:
            room += chosen.pop(other)[1]
    return [item for item, _ in chosen.values()], sum(cost for _, cost in chosen.values())


def for_it(con, chapter_id, record_uids=None, offset=0, limit=SHOWN):
    """The ones set aside because this one stays: how many, some of them, and where the next ones begin."""
    ids = [cid for cid, one in marks(con).items() if one.get('stays_id') == chapter_id]
    rows = [row for row in con.execute('SELECT id,record_uid,revision,title,source_metadata_json FROM chapters WHERE id IN '
            '(SELECT value FROM json_each(?)) ORDER BY id', (json.dumps(ids),))
            if record_uids is None or row['record_uid'] in record_uids]
    return dict(count=len(rows), records=[dict(record_uid=row['record_uid'], revision=row['revision'], title=(row['title'] or '')[:120],
                                               why=written(row['source_metadata_json'])[3]) for row in rows[offset:offset + limit]],
                next_offset=offset + limit if offset + limit < len(rows) else None)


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
        evidence = [one for one in metadata.get('evidence', []) if not MARK.fullmatch(one)]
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
        said = marks(con).get(row['id'])
        if same_as is not None and said.get('stays') != same_as:
            raise SystemExit(f"{said['state']}; decide that first; nothing changed")
        con.commit()
    finally:
        con.close()
    return dict(record_uid=record_uid, revision=result['revision'],
                set_aside=said and {key: value for key, value in said.items() if key != 'stays_id'})
