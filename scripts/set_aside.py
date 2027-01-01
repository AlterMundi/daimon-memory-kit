"""One of two records that tell the same with other words, set aside by who read both.

It is never worked out from the texts. The mark is one line in the evidence of the record that is set aside, so it has
its author and its history, travels with the record to the other bodies, and is undone as it was written. Nothing is
merged, and nothing is taken out of a reading by id or by history: only a search that finds both gives one.
Both are given, and it is said, when the named record is not here, is set aside too, or cannot be told from another.
"""
from __future__ import annotations

import json
import re

MARK = re.compile(r'same-as:([^\s,:]+(?:,[^\s,:]+)*): (.+)', re.S)
HAS_MARK = "c.source_metadata_json LIKE '%same-as:%'"
WHY_LIMIT = 300


def written(metadata):
    """The names and the reason that a record's own metadata gives, or None. Its names are all of one record, as each body
    knows it."""
    try:
        evidence = json.loads(metadata or '{}').get('evidence') or []
    except (AttributeError, ValueError):
        return None
    found = [MARK.fullmatch(one) for one in evidence if isinstance(one, str)] if isinstance(evidence, list) else []
    found = [one for one in found if one]
    return (sorted({name for one in found for name in one[1].split(',')}), found[-1][2]) if found else None


def _known(con, names):
    """{name: the native records here that it names}: by their own UID, or by the one they had where they come from."""
    names, known = json.dumps(sorted(names)), {}
    asked = ['SELECT record_uid AS name,record_uid FROM chapters WHERE record_uid IN (SELECT value FROM json_each(?))']
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='dmk_sync_bindings'").fetchone():
        asked.append("SELECT json_extract(o.document,'$.record.record_uid') AS name,b.target_uid FROM dmk_sync_bindings b "
                     'JOIN dmk_sync_origins o ON o.origin_hash=b.origin_hash WHERE name IN (SELECT value FROM json_each(?))')
    for query in asked:
        for name, uid in con.execute(query, (names,)):
            known.setdefault(name, set()).add(uid)
    native = {row['record_uid']: row for row in con.execute(
        'SELECT c.id,c.record_uid,c.title,c.source_metadata_json FROM chapters c WHERE c.record_uid IN '
        '(SELECT value FROM json_each(?)) AND NOT EXISTS (SELECT 1 FROM daimon_projections p WHERE p.chapter_id=c.id)',
        (json.dumps(sorted(set().union(*known.values()))) if known else '[]',))}
    return {name: {uid: native[uid] for uid in uids if uid in native} for name, uids in known.items()}


def marks(con, ids=None):
    """{id of each record set aside: what is said of it}, of these or of all. `stays` is there only when one can be given
    for the other."""
    scope, params = ('', ()) if ids is None else (' AND c.id IN (SELECT value FROM json_each(?))', (json.dumps(list(ids)),))
    asked = {}
    for row in con.execute(f'SELECT c.id,c.record_uid,c.source_metadata_json FROM chapters c WHERE {HAS_MARK}{scope}', params):
        mark = written(row['source_metadata_json'])
        if mark:
            asked[row['id']] = (row['record_uid'], *mark)
    if not asked:
        return {}
    known, result = _known(con, {name for _, names, _ in asked.values() for name in names}), {}
    for cid, (uid, names, why) in asked.items():
        here = {}
        for name in names:
            here.update(known.get(name, {}))
        said = dict(same_as=names, why=why)
        if not here:
            said['state'] = 'the named one is not here: both are given'
        elif len(here) > 1 or uid in here:
            said['state'] = 'the name fits more than one here: all are given'
        else:
            (stays, row), = here.items()
            if written(row['source_metadata_json']):
                said['state'] = 'the named one is set aside too: both are given'
            else:
                said.update(state='set aside', stays=stays, stays_id=row['id'])
        result[cid] = said
    return result


def label(rows, said):
    """Put on each row what is said of it."""
    for row in rows:
        if row['id'] in said:
            row['set_aside'] = {key: value for key, value in said[row['id']].items() if key != 'stays_id'}


def given(rows, also=()):
    """Without the ones whose other one is there too, in these rows or in `also` (UIDs). Rows that carry their label."""
    there = {row['record_uid'] for row in rows} | set(also)
    return [row for row in rows if (row.get('set_aside') or {}).get('stays') not in there]


def for_it(con, record_uid, record_uids=None):
    """The ones set aside because this one stays."""
    said = {cid: one for cid, one in marks(con).items() if one.get('stays') == record_uid}
    rows = con.execute('SELECT id,record_uid,revision,title FROM chapters WHERE id IN (SELECT value FROM json_each(?)) '
                       'ORDER BY id', (json.dumps(list(said)),))
    return [dict(record_uid=row['record_uid'], revision=row['revision'], title=row['title'], why=said[row['id']]['why'])
            for row in rows if record_uids is None or row['record_uid'] in record_uids]


def _native(con, record_uid):
    row = con.execute('SELECT c.*,(SELECT 1 FROM daimon_projections p WHERE p.chapter_id=c.id) AS projected '
                      'FROM chapters c WHERE c.record_uid=?', (record_uid,)).fetchone()
    if row is None:
        raise SystemExit(f'no current record with UID {record_uid}; nothing changed')
    if row['projected']:
        raise SystemExit(f'{record_uid} belongs to the Matrix adapter; nothing changed')
    return row


def decide(memory, record_uid, revision, same_as=None, why=None):
    """Set one record aside for another (`same_as`, with why), or give it again (neither)."""
    memory.init_db()
    con = memory.connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        row = _native(con, record_uid)
        metadata = json.loads(row['source_metadata_json'] or '{}')
        evidence = [one for one in metadata.get('evidence', []) if not MARK.fullmatch(one)]
        if same_as is None:
            if not written(row['source_metadata_json']):
                raise SystemExit('it is not set aside; nothing changed')
        else:
            why = ' '.join((why or '').split())
            if not why or len(why) > WHY_LIMIT:
                raise SystemExit(f'say why they are the same, in at most {WHY_LIMIT} characters; nothing changed')
            other = _native(con, same_as)
            if other['id'] == row['id']:
                raise SystemExit('a record cannot be set aside for itself; nothing changed')
            if written(other['source_metadata_json']):
                raise SystemExit('the one that would stay is set aside too; nothing changed')
            if for_it(con, record_uid):
                raise SystemExit('others are set aside for this one; decide them first; nothing changed')
            names = [same_as]
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='dmk_sync_bindings'").fetchone():
                names += [one[0] for one in con.execute(
                    "SELECT json_extract(o.document,'$.record.record_uid') FROM dmk_sync_bindings b JOIN dmk_sync_origins o "
                    'ON o.origin_hash=b.origin_hash WHERE b.target_uid=?', (same_as,))]
            mark = f"same-as:{','.join(sorted(set(names)))}: {why}"
            if not MARK.fullmatch(mark):
                raise SystemExit('a UID of the one that stays cannot be written in a mark; nothing changed')
            evidence.append(mark)
        if evidence:
            metadata['evidence'] = evidence
        else:
            metadata.pop('evidence', None)
        result = memory.update_chapter(None, record_uid=record_uid, expected_revision=revision, metadata=metadata, _con=con)
        said = marks(con, [row['id']]).get(row['id'])
        if same_as is not None and said.get('stays') != same_as:
            raise SystemExit(f"{said['state']}; nothing changed")
        con.commit()
    finally:
        con.close()
    return dict(record_uid=record_uid, revision=result['revision'],
                set_aside=said and {key: value for key, value in said.items() if key != 'stays_id'})
