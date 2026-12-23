#!/usr/bin/env python3
"""Finite, explicitly invoked HMK delta capture; no listeners or model calls."""
from __future__ import annotations

import argparse
import hashlib
import json
import time

import memoryctl as mc
import native_records
from capture_schema import RECORD_FIELDS, decision_schema
import dmk_scope
from sqlite_snapshot import verified_snapshot


def wire(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(wire(value).encode()).hexdigest()


class CanonicalTitleConflict(ValueError):
    """An add collided with an existing title; reconcile, never rename blindly."""


def title_conflicts(con, decision):
    conflicts = []
    for record in decision.get('records', []):
        if record.get('operation') != 'add':
            continue
        for row in con.execute('''SELECT c.id, c.record_uid, c.revision, c.title
                FROM chapters c JOIN books b ON b.id=c.book_id
                JOIN shelves s ON s.id=b.shelf_id WHERE s.name=? AND b.title=?''',
                (record['shelf'], record['title'])):
            conflicts.append(dict(row))
    return conflicts


class CanonicalEvidenceConflict(CanonicalTitleConflict):
    """A record would carry exactly the evidence of another current record."""


def identical_evidence(con, record):
    """The one identity rule of capture: the current record whose evidence (its `raw`, in the
    final form the writer stores) is exactly this record's, other than the record an update
    revises; or None. Title, key and how a source was named are not identity."""
    if not isinstance(record.get('raw'), str):
        return None
    own = record.get('chapter_id') if record.get('operation') == 'update' else None
    row = con.execute('SELECT id, record_uid FROM chapters WHERE raw=? AND id IS NOT ? LIMIT 1',
                      (record['raw'], own)).fetchone()
    return dict(id=row[0], record_uid=row[1]) if row else None


class CaptureLedger:
    """Journal pending source deltas separately from selected autobiography.

    The caller selects the authorized stream and supplies source-qualified
    selection decisions. This ledger validates persistence, not factual meaning
    or permission. An event outcome, native writes and cursor commit atomically.
    """

    def __init__(self, memory=mc):
        self.mc = memory
        memory.init_db()
        con = memory.connect()
        try:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='capture_events'").fetchone():
                return
            if con.execute('SELECT 1 FROM chapters LIMIT 1').fetchone():
                verified_snapshot(memory.DB_PATH, f'{memory.DB_PATH}.bak.precapture.{time.time_ns()}')
            con.executescript("""BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS capture_streams (
                  stream_id TEXT PRIMARY KEY, cursor INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS capture_events (
                  event_key TEXT PRIMARY KEY, stream_id TEXT NOT NULL REFERENCES capture_streams(stream_id),
                  sequence INTEGER NOT NULL, event_id TEXT NOT NULL, source_version TEXT NOT NULL,
                  payload_hash TEXT NOT NULL, payload_json TEXT, state TEXT NOT NULL DEFAULT 'pending'
                    CHECK(state IN ('pending','deferred','failed','applied','omitted')),
                  reason TEXT, decision_hash TEXT, receipt_json TEXT,
                  staged_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                  UNIQUE(stream_id,sequence), UNIQUE(stream_id,event_id,source_version));
                COMMIT;""")
        finally:
            con.close()

    def stage(self, event):
        required = {'stream_id', 'sequence', 'event_id', 'source_version', 'content', 'metadata'}
        if not isinstance(event, dict) or set(event) != required:
            raise ValueError('event requires stream_id, sequence, event_id, source_version, content and metadata')
        if any(not isinstance(event[key], str) or not event[key].strip()
               for key in required - {'sequence', 'metadata'}):
            raise ValueError('event identifiers and content must be nonempty strings')
        if type(event['sequence']) is not int or event['sequence'] <= 0:
            raise ValueError('stream sequence must be a positive integer; gaps remain pending')
        source = native_records.metadata(event['metadata'])
        if 'mode' not in source:
            raise ValueError('source mode must be explicit')
        for key, value in [('source_event_id', event['event_id']), ('source_version', event['source_version'])]:
            if key in source and source[key] != value:
                raise ValueError('source identity/version conflicts with event envelope')
            source[key] = value
        event = dict(event, metadata=source)
        key = digest([event['stream_id'], event['event_id'], event['source_version']])
        con = self.mc.connect()
        try:
            con.execute('BEGIN IMMEDIATE')
            old = con.execute('SELECT * FROM capture_events WHERE event_key=?', (key,)).fetchone()
            if old:
                if old['payload_hash'] != digest(event):
                    raise ValueError('source version reused with different content; existing event preserved')
                return self._receipt(con, old)
            con.execute('INSERT OR IGNORE INTO capture_streams(stream_id) VALUES(?)', (event['stream_id'],))
            cursor = con.execute('SELECT cursor FROM capture_streams WHERE stream_id=?', (event['stream_id'],)).fetchone()[0]
            if event['sequence'] <= cursor:
                raise ValueError('sequence precedes processed cursor')
            now = self.mc.now_ts()
            con.execute('INSERT INTO capture_events(event_key,stream_id,sequence,event_id,source_version,payload_hash,payload_json,staged_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                        (key, event['stream_id'], event['sequence'], event['event_id'], event['source_version'], digest(event), wire(event), now, now))
            con.commit()
            return self._receipt(con, con.execute('SELECT * FROM capture_events WHERE event_key=?', (key,)).fetchone())
        finally:
            con.close()

    def _receipt(self, con, row):
        receipt = json.loads(row['receipt_json']) if row['receipt_json'] else {}
        cursor = con.execute('SELECT cursor FROM capture_streams WHERE stream_id=?', (row['stream_id'],)).fetchone()[0]
        return {**receipt, 'event_key': row['event_key'], 'state': row['state'],
                'processed_through': cursor, 'reason': row['reason']}

    def pending(self, stream_id):
        con = self.mc.connect()
        try:
            rows = con.execute("SELECT * FROM capture_events WHERE stream_id=? AND state NOT IN ('applied','omitted') ORDER BY sequence", (stream_id,)).fetchall()
            return [{**self._receipt(con, row), 'event': json.loads(row['payload_json'])} for row in rows]
        finally:
            con.close()

    def assess(self, key, decision, *, _validator=None, _fault_hook=None, _on_admitted=None,
               _source_excerpts=False):
        """Apply a staged decision. `_validator(con)` must be pure (it may only raise);
        `_on_admitted(con, records)` makes a caller's own changes for the admitted records only,
        inside the same transaction, after DMK's scope filtered the selection.
        `_source_excerpts` is passed only by the writer that itself built each `raw` as a verbatim
        quotation of source blocks (portable capture, source_selection.source_decision); any other
        writer's record that claims `raw_origin` is refused."""
        if not isinstance(decision, dict) or set(decision) - {'outcome','reason','records','links','selection_version'}:
            raise ValueError('unsupported selection fields')
        outcome = decision.get('outcome')
        if outcome not in {'applied','omitted','deferred'} or not isinstance(decision.get('reason'), str) or not decision['reason'].strip():
            raise ValueError('selection requires an outcome and explicit reason')
        records, links = decision.get('records', []), decision.get('links', [])
        if not isinstance(records, list) or not isinstance(links, list):
            raise ValueError('records and links must be lists')
        if (outcome != 'applied' and (records or links)) or (outcome == 'applied' and not (records or links)):
            raise ValueError('applied requires selected work; other outcomes cannot write memories')
        selection = decision.get('selection_version')
        if not isinstance(selection, str) or not selection.strip():
            raise ValueError('selection_version must identify the policy/model decision')
        con = self.mc.connect()
        try:
            con.execute('BEGIN IMMEDIATE')
            row = con.execute('SELECT * FROM capture_events WHERE event_key=?', (key,)).fetchone()
            if not row:
                raise ValueError('event not staged')
            if row['state'] in {'applied','omitted'}:
                if row['decision_hash'] != digest(decision):
                    raise ValueError('terminal decision replay differs; stage an attributed correction')
                return self._receipt(con, row)
            event = json.loads(row['payload_json'])
            # Keys are checked over the original selection, before anything is filtered: an
            # ambiguous batch fails explicitly and stays retryable, never a silent omission.
            keys = [r.get('key') if isinstance(r, dict) else None for r in records]
            if any(not isinstance(k, str) or not k for k in keys) or len(set(keys)) != len(keys):
                raise ValueError('invalid or duplicate selected record key; the batch stays pending')
            if not _source_excerpts and any(isinstance(r, dict) and 'raw_origin' in r for r in records):
                raise ValueError('raw_origin is established only by the writer that quotes source blocks')
            if _validator:
                _validator(con)
            # DMK's scope (dmk_scope.py), the one admission check of every writer: a record outside
            # it is reported in the receipt (`held`), never written; links to it are not made.
            held = []
            for record in records:
                current = None
                if record.get('operation') == 'update' and type(record.get('chapter_id')) is int:
                    target = con.execute('SELECT title FROM chapters WHERE id=?', (record['chapter_id'],)).fetchone()
                    current = dict(title=target[0]) if target else None
                reason = dmk_scope.admit_record(record, current)
                if reason:
                    scope = record.get('scope') if isinstance(record.get('scope'), dict) else {}
                    held.append(dict(key=record.get('key'), operation=record.get('operation'),
                                     title=record.get('title'), chapter_id=record.get('chapter_id'),
                                     kind=scope.get('kind'), reason=reason))
            if held:
                # Each held decision is recorded against the exact input it judged: the target's
                # revision (or the new title) and DMK's scope text. A later identical judgment is
                # still held, but reported once: it carries `reported_before`.
                con.execute('CREATE TABLE IF NOT EXISTS dmk_scope_holds(hold_key TEXT PRIMARY KEY, '
                            'event_key TEXT NOT NULL, reason TEXT NOT NULL, created_at INTEGER NOT NULL)')
                scope_text = digest(dmk_scope.SCOPE)
                for h in held:
                    target = (con.execute('SELECT record_uid,revision FROM chapters WHERE id=?', (h['chapter_id'],)).fetchone()
                              if h['operation'] == 'update' and type(h['chapter_id']) is int else None)
                    hold_key = digest(['update', *target, scope_text] if target
                                      else [h['operation'], h['title'], scope_text])
                    first = con.execute('SELECT event_key FROM dmk_scope_holds WHERE hold_key=?', (hold_key,)).fetchone()
                    if first and first[0] != key:
                        h['reported_before'] = first[0]
                    elif not first:
                        con.execute('INSERT INTO dmk_scope_holds VALUES(?,?,?,?)', (hold_key, key, h['reason'], self.mc.now_ts()))
            held_keys = {h['key'] for h in held}
            held_ids = {h['chapter_id'] for h in held if h['operation'] == 'update'}
            records = [r for r in records if r.get('key') not in held_keys]
            def touches_held(link):  # by key and by chapter ID, at either end
                return isinstance(link, dict) and any(
                    (isinstance(end, str) and end in held_keys) or (type(end) is int and end in held_ids)
                    for end in (link.get('source'), link.get('target')))
            links = [l for l in links if not touches_held(l)]
            if outcome == 'applied' and not (records or links):
                outcome = 'omitted'  # everything selected was outside the scope: reported, nothing written
            if _on_admitted:
                _on_admitted(con, records)
            selected = {}
            for record in records:
                cid = self._write_record(con, event, record, selection, selected)
                chapter = dict(con.execute('SELECT * FROM chapters WHERE id=?', (cid,)).fetchone())
                try:
                    cfg = self.mc.embeddings_runtime_config()
                    embedded = con.execute('SELECT 1 FROM chapter_embeddings WHERE chapter_id=? AND provider=? AND model=? AND input_text_hash=?',
                                           (cid, cfg['provider'], cfg['model'], self.mc.text_hash(self.mc.embed_input_text(chapter)))).fetchone()
                    readiness = 'ready' if embedded else 'pending'
                except (ValueError, TypeError):
                    readiness = 'configuration_unavailable'
                selected[record['key']] = {'chapter_id': cid, 'record_uid': chapter['record_uid'],
                                           'revision': chapter['revision'], 'lexical_ready': True,
                                           'embedding_status': 'disabled' if chapter['embed_disabled'] else readiness}
                selected[record['key']]['scope'] = record['scope']  # the admitted declaration
            for link in links:
                if not isinstance(link, dict) or set(link) - {'source','target','link_type','weight','note'} or not {'source','target','link_type'}.issubset(link):
                    raise ValueError('invalid selected link')
                def resolve(value):
                    if type(value) is int:
                        if not con.execute('SELECT 1 FROM chapters WHERE id=?', (value,)).fetchone():
                            raise ValueError('link references an unknown chapter ID')
                        return value
                    if isinstance(value, str) and value in selected:
                        return selected[value]['chapter_id']
                    raise ValueError('link reference must be a selected record key or an existing integer chapter ID')
                self.mc.add_link(resolve(link['source']), resolve(link['target']), link['link_type'],
                                 weight=link.get('weight', 1.0), note=link.get('note'), _con=con)
            receipt_value = {'records': selected, 'selection_version': selection}
            if held:
                receipt_value['held'] = held
            con.execute('UPDATE capture_events SET state=?,reason=?,decision_hash=?,receipt_json=?,payload_json=?,updated_at=? WHERE event_key=?',
                        (outcome, decision['reason'], digest(decision), wire(receipt_value),
                         None if outcome in {'applied','omitted'} else row['payload_json'], self.mc.now_ts(), key))
            self._advance(con, row['stream_id'])
            if _fault_hook:
                _fault_hook('before_commit')
            con.commit()
            receipt = self._receipt(con, con.execute('SELECT * FROM capture_events WHERE event_key=?', (key,)).fetchone())
        except (Exception, SystemExit) as exc:
            con.rollback()
            # Preserve a retryable source payload. Don't echo arbitrary tool
            # exceptions, which can contain private source/endpoint material.
            if 'row' in locals() and row and row['state'] not in {'applied','omitted'}:
                code = 'native_revision_conflict' if isinstance(exc, SystemExit) and 'revision conflict' in str(exc) else type(exc).__name__
                con.execute("UPDATE capture_events SET state='failed',reason=?,decision_hash=?,updated_at=? WHERE event_key=?",
                            (code, digest(decision), self.mc.now_ts(), key))
                con.commit()
            raise
        finally:
            con.close()
        if _fault_hook:
            _fault_hook('after_commit')
        return receipt

    def _write_record(self, con, event, record, selection, selected):
        if not isinstance(record, dict) or set(record) - RECORD_FIELDS:
            raise ValueError('unsupported selected record fields; use capturectl decision-schema')
        if not isinstance(record.get('key'), str) or not record['key'] or record['key'] in selected:
            raise ValueError('invalid or duplicate selected record key')
        source = {**event['metadata'], **native_records.metadata(record.get('metadata')), 'selection_version': selection}
        for field in ('source_instance', 'source_uri'):
            if field in event['metadata'] and source.get(field) != event['metadata'][field]:
                raise ValueError('selection cannot silently change the originating source')
        source['source_event_id'], source['source_version'] = event['event_id'], event['source_version']
        if source.get('mode') == 'observed' and event['metadata']['mode'] != 'observed':
            raise ValueError('reported/inferred/generated source cannot become an independent observation')
        options = {key: record[key] for key in ('summary','tags','importance','engram_type','event_ts','actor','location') if key in record}
        options['metadata'] = source
        same = identical_evidence(con, record) if record.get('raw_origin') == dmk_scope.SOURCE_EXCERPT else None
        if same:  # the writer alone decides capture's identity; the way out is revising that record
            raise CanonicalEvidenceConflict(f"evidence identical to current record {same['id']} "
                                            f"({same['record_uid']}); revise it instead")
        if record.get('operation') == 'add':
            if not all(isinstance(record.get(key), str) and record[key].strip() for key in ('shelf','title','raw')):
                raise ValueError('new selected records require shelf, title and self-contained raw text')
            if con.execute('SELECT 1 FROM books b JOIN shelves s ON s.id=b.shelf_id WHERE s.name=? AND b.title=?', (record['shelf'],record['title'])).fetchone():
                raise CanonicalTitleConflict('selected title already exists; reconcile by explicit expected-revision update')
            return self.mc.add_text(record['shelf'], record['title'], record['raw'], source_kind='capture', _con=con, **options)
        if record.get('operation') == 'update' and type(record.get('chapter_id')) is int and type(record.get('expected_revision')) is int:
            return self.mc.update_chapter(record['chapter_id'], content=record.get('raw'), title=record.get('title'),
                                          expected_revision=record['expected_revision'], _con=con, **options)['chapter_id']
        raise ValueError('update requires chapter_id and observed expected_revision')

    def _advance(self, con, stream):
        cursor = con.execute('SELECT cursor FROM capture_streams WHERE stream_id=?', (stream,)).fetchone()[0]
        while True:
            row = con.execute('SELECT state FROM capture_events WHERE stream_id=? AND sequence=?', (stream, cursor+1)).fetchone()
            if not row or row[0] not in {'applied','omitted'}:
                break
            cursor += 1
        con.execute('UPDATE capture_streams SET cursor=? WHERE stream_id=?', (cursor, stream))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('decision-schema', help='Print the structural proposal schema without opening a pool')
    stage = sub.add_parser('stage'); stage.add_argument('--file', required=True)
    pending = sub.add_parser('pending'); pending.add_argument('--stream', required=True)
    assess = sub.add_parser('assess'); assess.add_argument('--event-key', required=True); assess.add_argument('--file', required=True)
    args = parser.parse_args()
    if args.action == 'decision-schema':
        print(json.dumps(decision_schema(), indent=2, ensure_ascii=False))
        return
    ledger = CaptureLedger()
    if args.action == 'pending':
        result = ledger.pending(args.stream)
    else:
        with open(args.file, encoding='utf-8') as handle:
            value = json.load(handle)
        result = ledger.stage(value) if args.action == 'stage' else ledger.assess(args.event_key, value)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
