"""Finite resumable capture processing through existing HMK selection writers.

The caller owns invocation and the stateless proposer. No timer, listener,
provider credential discovery, source scan or native memory is activated here.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import time

from capturectl import CaptureLedger, CanonicalTitleConflict, CanonicalEvidenceConflict, title_conflicts, digest, wire
from codex_coordinator import checkpoint, sync_directory
import codex_projection as artifacts
import portable_capture as selection
import selection_navigation
import source_windows
import source_pages
from provider_status import Alerts, ProviderProblem, classify, embedding_service_operation
import snapshot_store

SCHEMA = 'hmk.portable-producer/v1'
# The predecessor uses the same frozen inputs, source IDs, decision validation,
# dispatch protocol and commit path. Only window sizing and lookup preflight
# changed. Preserve its fingerprint in jobs and their eventual artifacts.
COMPATIBLE_WINDOW_PREDECESSOR = '56eb7b559a17f26943ad84074c4e28e984d96b72073e0d0212fb0e7e0c446922'
COMPATIBLE_ELASTIC_PREDECESSOR = '1c25d55ba67012a1bf3059561521e96d25dc335d7bfc47ee5856defc9933a5fd'
# This successor only changes indexing alerts, not preparation or admission.
COMPATIBLE_INDEX_ALERT_PREDECESSOR = '531dcdaa9ad0a216af8fd57910fc3eef3631012bd9665f6b43142a20e166b59f'
# Rereading a page from a verified revision now preserves its complete evidence.
COMPATIBLE_NAVIGATION_PREDECESSOR = '6daaf7c94e51e6a112ed0ea452b36a604e342602406d982a996abf3794969632'
COMPATIBLE_COMPLETE_READ_PREDECESSOR = 'ea7ce31de16e14d01da1053c0165bcbaf4b261687a2576886ec1ed72ca5d9e19'
COMPATIBLE_COMPACT_PACKET_PREDECESSOR = '6b10a5e8ccefe833c2805819c2ef0493ede3d46779f636849c0d534382c3664b'
# The successor only changes when the next selection prompt ends navigation.
COMPATIBLE_REPEATED_LOOKUP_PREDECESSOR = '48be301c0d9f3389f6324d9d1e33dd1634a717d2725679c4b11f9c505b44d6fe'
COMPATIBLE_SOURCE_LIMIT_PREDECESSOR = '608c197d046a078ee4367bacda2c92ca95225ccf3925a62eec007615a44fa486'
COMPATIBLE_TOOL_MEDIA_PREDECESSOR = '3ab7b0039331a8674af68a98b245a42006f540368533d6f0b998837bba87dce1'
COMPATIBLE_LOOKUP_LIMIT_PREDECESSOR = '8ffbc7d9484cb85066ac47c5e15ea530841eaaaeaacfe118781578e484f0bbc6'
COMPATIBLE_SOURCE_ENVELOPE_PREDECESSOR = 'ef9003d640f0e935791889fad6538991d6754387ae5b861b26571b107d9abe67'
COMPATIBLE_PROJECT_MILESTONES_PREDECESSOR = 'e77a81323f9b626f75552c50753cf7257be68bbd80fc9a21d88f5e5172fc98a2'
COMPATIBLE_MEMORY_PRIORITY_PREDECESSOR = 'de1e33d28f026874077663e9a6e6707990ee0f46229ba7cb671a3c158a8d03e3'
COMPATIBLE_PROGRESSIVE_CONTEXT_PREDECESSOR = 'd5fb7e45581ecc4e2aa9c0a53fe563024215050e544cb5ab11fb5739588bb498'
COMPATIBLE_CONTEXT_BOUND_PREDECESSOR = '460e04fbd1a48982ecb4edb6df96d8b6648c41c33392254435a1481258ad207d'
COMPATIBLE_PAGE_BUDGET_PREDECESSOR = 'b3b37f136837afd72ca7ded81a85c68a4db3d013ecd6014f250e80e27e3d9542'
# Producer fingerprint of v3.8.0 and the 2026-11-30 tags. v3.9.0 only counts
# navigation invocations and treats a legacy journal's retained steps as one, so
# batches pending under that fingerprint resume instead of being refused.
COMPATIBLE_NAVIGATION_INVOCATIONS_PREDECESSOR = 'a56c4cc30dce36d3d341778373fdae29ac769ab51d93b34316e8eb84ecbdcb81'


class CanonicalContextChanged(ValueError):
    """A concurrent canonical write invalidated the selection's read evidence."""


def _code_hash():
    return digest([Path(selection.__file__).read_text(),
                   Path(selection.source_decision.__code__.co_filename).read_text(),
                   Path(selection_navigation.__file__).read_text(),
                   Path(source_windows.__file__).read_text(),
                   Path(__file__).read_text(), Path(source_pages.__file__).read_text()])


def compatible_code_hash(fingerprint, *, current=None):
    return fingerprint in {current or _code_hash(), COMPATIBLE_WINDOW_PREDECESSOR,
                           COMPATIBLE_ELASTIC_PREDECESSOR, COMPATIBLE_INDEX_ALERT_PREDECESSOR,
                           COMPATIBLE_NAVIGATION_PREDECESSOR, COMPATIBLE_COMPLETE_READ_PREDECESSOR,
                           COMPATIBLE_PAGE_BUDGET_PREDECESSOR, COMPATIBLE_CONTEXT_BOUND_PREDECESSOR,
                           COMPATIBLE_PROGRESSIVE_CONTEXT_PREDECESSOR, COMPATIBLE_COMPACT_PACKET_PREDECESSOR,
                           COMPATIBLE_REPEATED_LOOKUP_PREDECESSOR, COMPATIBLE_SOURCE_LIMIT_PREDECESSOR,
                           COMPATIBLE_TOOL_MEDIA_PREDECESSOR, COMPATIBLE_LOOKUP_LIMIT_PREDECESSOR,
                           COMPATIBLE_SOURCE_ENVELOPE_PREDECESSOR, COMPATIBLE_MEMORY_PRIORITY_PREDECESSOR,
                           COMPATIBLE_PROJECT_MILESTONES_PREDECESSOR,
                           COMPATIBLE_NAVIGATION_INVOCATIONS_PREDECESSOR}


def _refresh_changed_context(memory, job, job_path):
    """Only a proven uncommitted revision conflict may reopen a selection.

    CaptureLedger's failed state is authoritative, including a crash before the
    producer could checkpoint the failure. The source event stays immutable.
    """
    with memory.connect() as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='capture_events'").fetchone():
            return
        row = con.execute('SELECT state,reason,payload_json,decision_hash FROM capture_events WHERE stream_id=? AND sequence=?',
            ('portable:'+digest(job['owner']),job['sequence'])).fetchone()
    if row is None or row['state'] != 'failed' or row['reason'] not in {
            'CanonicalContextChanged', 'CanonicalTitleConflict', 'CanonicalEvidenceConflict'}:
        return
    if 'proposal' not in job:
        return  # Already reopened; do not discard the new attempt on each call.
    if not row['decision_hash'] or row['decision_hash'] != job.get('decision_hash'):
        return  # An earlier failed attempt cannot invalidate a newer proposal.
    event = json.loads(row['payload_json'])
    if event['content'] != wire(job['inputs']) or event['event_id'] != 'portable-batch:'+job['input_hash']:
        raise ValueError('failed source event does not match frozen producer input')
    if row['reason'] in {'CanonicalTitleConflict', 'CanonicalEvidenceConflict'}:
        if job.get('title_reconciliations', 0) >= 2:
            raise ValueError('title reconciliation remains pending after two attempts; inspect retained work')
        with memory.connect() as con:
            decision = selection.selected_decision(job['proposal']['selection'],
                selection_navigation.effective_sources(job), job.get('navigation',{}).get('canon',[]),
                reuse_source_envelopes=job['inputs'].get('reuse_source_envelopes', False))
            job['title_conflicts'] = title_conflicts(con, decision)
        job['title_reconciliations'] = job.get('title_reconciliations', 0)+1
    job.setdefault('prior_attempts',[]).append(dict(reason=row['reason'],
        proposal=job.pop('proposal'),navigation=job.pop('navigation',{})))
    job['context_attempt'] = job.get('context_attempt',0)+1
    job.pop('decision_hash',None)
    job.pop('decision',None)
    job['state'] = 'prepared'
    checkpoint(job_path,job)


def _event_key(job):
    return digest(['portable:'+digest(job['owner']), 'portable-batch:'+digest(job['inputs']),
                   digest(job['inputs']['revisions'])])


def _ledger_row(memory, key):
    with memory.connect() as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='capture_events'").fetchone():
            return None
        return con.execute('SELECT state,decision_hash FROM capture_events WHERE event_key=?', (key,)).fetchone()


def _committed(memory, job):
    """The ledger already committed this job's retained decision."""
    if not job.get('decision') or job.get('decision_for') != digest(job.get('proposal')):
        return False
    row = _ledger_row(memory, _event_key(job))
    return bool(row) and row['state'] in ('applied', 'omitted') and row['decision_hash'] == digest(job['decision'])


def bounded_window(groups, progress, target, ceiling):
    window = source_windows.select(groups, progress, target)
    required = window['minimum_required_bytes']
    if required is not None and required <= ceiling:
        return source_windows.select(groups, progress, required), required
    return window, target


def _count(value):
    return type(value) is int and value >= 0


def capture_cursor(index):
    """index.json as process_once consumes it; ValueError, naming no content, if malformed.

    The version check (version_switch) uses this same function, so the two cannot drift. A
    partial source window (after behind sequence, window_* fields) is valid.
    """
    paging = index.get('window_paging') if isinstance(index, dict) else None
    if not (isinstance(index, dict) and isinstance(index.get('owner'), dict)
            and _count(index.get('after')) and _count(index.get('sequence'))
            and isinstance(index.get('source_revisions'), dict)
            and all(_count(v) for v in index['source_revisions'].values())
            and isinstance(index.get('window_group', ''), str)
            and isinstance(index.get('window_progress', {}), dict)
            and all(_count(v) for v in index.get('window_progress', {}).values())
            and (paging is None or (isinstance(paging, dict) and paging.get('schema') == source_pages.SCHEMA
                                    and _count(paging.get('page_bytes'))))):
        raise ValueError('capture cursor is malformed')
    return index


def process_once(memory, inbox, state_dir, proposer, context, *, limit=32,
                 navigation_steps=4, retrieval='hybrid', source_budget_bytes=64000,
                 source_max_bytes=None, source_page_bytes=None, notice_sender=None, _fault=None, snapshot_policy=None):
    """Process at most one frozen batch. Reinvocation resumes uncertain commits.

    proposer(request, directory) returns an auditable JSON object containing
    `selection` and dispatch evidence. It must replay an existing successful
    response and expose unresolved transport attempts rather than silently retry.
    """
    if type(limit) is not int or not 1 <= limit <= 128:
        raise ValueError('finite batch limit required')
    if type(navigation_steps) is not int or not 1 <= navigation_steps <= 32:
        raise ValueError('finite navigation step budget required')
    if retrieval not in {'lexical','hybrid'}:
        raise ValueError('unsupported retrieval mode')
    if type(source_budget_bytes) is not int or source_budget_bytes < 1:
        raise ValueError('positive source window byte budget required')
    source_max_bytes = source_budget_bytes if source_max_bytes is None else source_max_bytes
    if type(source_max_bytes) is not int or source_max_bytes < source_budget_bytes:
        raise ValueError('source ceiling must cover the ordinary window')
    if source_page_bytes is not None and (type(source_page_bytes) is not int
            or not 4096 <= source_page_bytes <= min(32768, source_budget_bytes)):
        raise ValueError('source pages must be between 4096 and 32768 bytes and fit the ordinary window')
    binding = json.loads(inbox.binding)
    if any(context.get(k) != binding[k] for k in ('subject','source_instance')):
        raise ValueError('producer context conflicts with capture binding')
    state_dir = Path(state_dir).absolute()
    if any(p.is_symlink() for p in [state_dir, *state_dir.parents]):
        raise ValueError('producer state directory cannot contain symlinks')
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    owner = dict(schema=SCHEMA, database=str(Path(memory.DB_PATH).resolve()),
                 state_dir=str(state_dir), capture_binding=digest(binding), context=context)
    # One coordinator location per inbox prevents separate launchers from creating
    # independent processing cursors. Capture uses another lock and can continue.
    with open(str(inbox.path)+'.producer.lock', 'a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with inbox.connect() as con:
            con.execute('CREATE TABLE IF NOT EXISTS producer_owner(value TEXT NOT NULL)')
            con.execute('BEGIN IMMEDIATE')
            stored = con.execute('SELECT value FROM producer_owner').fetchone()
            if stored and stored[0] != wire(owner):
                raise ValueError('inbox is bound to a different producer destination')
            if stored is None:
                con.execute('INSERT INTO producer_owner VALUES(?)', (wire(owner),))
        index_path = state_dir/'index.json'
        index = capture_cursor(json.loads(index_path.read_text()) if index_path.exists() else {
            'owner':owner,'after':0,'sequence':0,'source_revisions':{}})
        if index['owner'] != owner:
            raise ValueError('producer index binding differs')
        sequence = index['sequence']+1
        job_path = state_dir/f'batch-{sequence}.json'
        code_hash = _code_hash()
        if job_path.exists():
            job = json.loads(job_path.read_text())
            if job['owner'] != owner:
                raise ValueError('pending producer binding changed; preserve and reconcile explicitly')
            if 'set_aside' not in job and not compatible_code_hash(job['code_hash'], current=code_hash):
                # Never resumed by this version: finished by the one that began it, or set aside
                # (which reads nothing of the old selection).
                raise ValueError(f'batch {sequence} was begun by another version; finish it with that '
                                 'version or set it aside with memory_runtime.py set-aside')
            if digest(job['inputs']) != job['input_hash']:
                raise ValueError('producer inputs changed')
        elif (pending_reselection(state_dir) and not index.get('window_group')
                and not (state_dir/f"source-group-after-{index['after']}.json").exists()):
            # A requested selection again takes the next free head slot, before later input. Its
            # batch is built here, from the original verified again; reselect itself builds nothing.
            entry = pending_reselection(state_dir)
            try:
                original = archived_original(memory, inbox, state_dir, entry)
            except OriginalUnavailable as error:
                return {'state':'pending','reason':str(error),'reason_code':'reselection_original_unavailable',
                        'processed_through':index['after'],'proposer_invoked':False}
            job = _reselection_job(original, entry, entry['requests'][-1], sequence)
            if job['owner'] != owner:
                raise ValueError('pending producer binding changed; preserve and reconcile explicitly')
            checkpoint(job_path, job)
        else:
            group_path = state_dir/f"source-group-after-{index['after']}.json"
            if group_path.exists():
                saved = json.loads(group_path.read_text())
                group = saved['group']
                if (saved['hash'] != digest(group) or group['owner'] != owner
                        or group['after'] != index['after']
                        or group['base_revisions'] != index['source_revisions']
                        or index.get('window_group',saved['hash']) != saved['hash']):
                    raise ValueError('frozen source group differs from committed progress')
                observations, latest = group['observations'], group['latest']
            else:
                if index.get('window_group') or index.get('window_progress'):
                    raise ValueError('missing frozen source group; preserve pending progress')
                observations = inbox.observations(index['after'], limit)
                if not observations:
                    return {'state':'idle','processed_through':index['after'],'proposer_invoked':False}
                latest = {}
                # Resolve early boundary prompts against one captured snapshot.
                # Once a window is prepared these revisions remain pinned until
                # the entire group finishes; later capture cannot move the target.
                with inbox.connect() as con:
                    con.execute('BEGIN')
                    for row in observations:
                        source = row['source']
                        if source not in latest:
                            latest[source] = dict(con.execute(
                                'SELECT * FROM observations WHERE source=? ORDER BY id DESC LIMIT 1',
                                (source,)).fetchone())
                group = dict(owner=owner,after=index['after'],observations=observations,
                             latest=latest,base_revisions=index['source_revisions'],compact_tool_media=True)
            if any(row['error'] or row['revision'] is None for row in latest.values()):
                return {'state':'deferred','reason':'incomplete source capture',
                        'processed_through':index['after'],'proposer_invoked':False}
            sources, revisions, groups = [], {}, {}
            for source, row in latest.items():
                snapshot = inbox.restore(row['revision'])
                previous = index['source_revisions'].get(source)
                prior = inbox.restore(previous) if previous else None
                dependencies = [r['revision'] for r in observations
                                if r['source'] == source and r['revision'] is not None]
                # A late older capture or in-place rewrite cannot erase an
                # intermediate acknowledged source or reset the novelty baseline.
                # Stock rollouts in this profile are append-only. Preserve any
                # divergent branch as pending until explicitly reconciled.
                if (prior is not None and not snapshot.startswith(prior)) or any(
                        not snapshot.startswith(inbox.restore(revision))
                        for revision in dependencies):
                    return {'state':'deferred','reason':'source revision branch requires reconciliation',
                            'source':source,'processed_through':index['after'],
                            'proposer_invoked':False}
                normalized = selection.codex_sources(snapshot, source=source, previous=prior)
                if normalized['unsupported']:
                    return {'state':'deferred','reason':'unsupported source items',
                            'source':source,'details':normalized['unsupported'],
                            'processed_through':index['after'],'proposer_invoked':False}
                groups[source] = selection.block_sources(normalized, binding['source_instance'],
                    compact_tool_media=group.get('compact_tool_media', False))
                sources.extend(groups[source])
                revisions[source] = {'revision':row['revision'],'sha256':normalized['sha256']}
            # Do not consume an early hook prompt that has not yet reached its
            # transcript. A later Stop/Interrupt capture can complete that input.
            for row in observations:
                payload = json.loads(row['payload'])
                prompt = payload.get('prompt')
                if prompt and not any(prompt == s['content'] for s in sources):
                    return {'state':'deferred','reason':'prompt not yet in captured transcript',
                            'processed_through':index['after'],'proposer_invoked':False}
            if not group_path.exists():
                checkpoint(group_path,dict(group=group,hash=digest(group)))
            progress = index.get('window_progress', {})
            paging = index.get('window_paging')
            if paging is not None:
                if paging.get('schema') != source_pages.SCHEMA:
                    raise ValueError('unknown retained paging schema')
                groups, _ = source_pages.expand(groups, revisions, paging['page_bytes'])
            window, budget_used = bounded_window(groups, progress, source_budget_bytes, source_max_bytes)
            oversized_context = (paging is None and source_page_bytes is not None
                                 and any(len(wire(block).encode()) > source_max_bytes
                                         for blocks in groups.values() for block in blocks))
            if (paging is None and source_page_bytes is not None
                    and (window['minimum_required_bytes'] is not None or oversized_context)):
                groups, boundaries = source_pages.expand(groups, revisions, source_page_bytes)
                progress = {source: boundaries[source][position] for source, position in progress.items()}
                paging = dict(schema=source_pages.SCHEMA, page_bytes=source_page_bytes)
                window, budget_used = bounded_window(groups, progress, source_budget_bytes, source_max_bytes)
            if window['minimum_required_bytes'] is not None:
                return {'state':'pending','reason':'source dependency closure exceeds invocation budget',
                        'minimum_required_bytes':window['minimum_required_bytes'],
                        'source_budget_bytes':source_budget_bytes,'source_max_bytes':source_max_bytes,
                        'processed_through':index['after'],'proposer_invoked':False}
            sources = window['sources']
            memory.init_db()
            inputs = dict(observations=observations, sources=sources, revisions=revisions,
                          context=context, supporting_observations=list(latest.values()),
                          reuse_source_envelopes=True,
                          source_window=dict(group_hash=digest(group),progress=window['progress'],
                              complete=window['complete'],budget_bytes=budget_used,
                              used_bytes=window['used_bytes']))
            if group.get('compact_tool_media'):
                inputs['source_window']['compact_tool_media'] = True
            if paging is not None:
                inputs['source_window']['paging'] = paging
            request = dict(messages=selection.block_messages(sources,[],context),
                           response_schema=selection_navigation.response_schema())
            job = dict(owner=owner, sequence=sequence, inputs=inputs,
                       input_hash=digest(inputs), code_hash=code_hash, request=request,
                       retrieval=retrieval, created_ns=time.time_ns(), state='prepared')
            checkpoint(job_path,job)
        inputs = job['inputs']
        aside = 'set_aside' in job
        if aside and job.get('proposal', {}).get('set_aside') != 'requested':
            # Set aside on request (memory_runtime.py set-aside) from whatever state the batch was
            # retained in: its answer is replaced by an omitted one; nothing of it is read.
            job['proposal'] = dict(selection=dict(outcome='omitted', records=[], links=[],
                                   reason=f'Set aside on request (batch {sequence})'),
                                   set_aside='requested', dispatch=dict(model_calls=0))
            for key in ('decision', 'decision_for', 'decision_hash'):
                job.pop(key, None)
            job['state'] = 'proposed'
            checkpoint(job_path, job)
        # A decision the ledger already committed is finished without its sources: the write
        # was verified when it happened, so a source that cannot be restored now cannot hold it.
        committed = _committed(memory, job)
        settled = aside or committed
        if not settled and job['retrieval'] != retrieval:
            raise ValueError('pending retrieval configuration changed; reconcile explicitly')
        if not settled:
            _refresh_changed_context(memory,job,job_path)
        # Each resume verifies the original dependency chain; metadata IDs alone
        # never prove that the source bytes needed by this job survived.
        originals, source_groups = {}, {}
        paging = inputs.get('source_window', {}).get('paging')
        for source, revision in ({} if settled else inputs['revisions']).items():
            data = inbox.restore(revision['revision'])
            if artifacts.sha(data) != revision['sha256']:
                raise ValueError('prepared source differs from retained bytes')
            if paging is None:
                originals['sources/'+digest(source)+'.jsonl'] = data
            source_groups[source] = selection.block_sources(
                selection.codex_sources(data, source=source), binding['source_instance'],
                compact_tool_media=inputs.get('source_window', {}).get('compact_tool_media', False))
        if paging is not None and not settled:
            if paging.get('schema') != source_pages.SCHEMA:
                raise ValueError('unknown retained paging schema')
            source_groups, _ = source_pages.expand(source_groups, inputs['revisions'], paging['page_bytes'])
        proposer_invoked = False
        if snapshot_policy is not None:
            snapshot_store.Store(memory,state_dir,snapshot_policy,owner).preflight(f'batch-{sequence}-before.sqlite')
        if paging is not None and not settled:
            selection_navigation.resume_deferred_source(job, job_path, source_max_bytes)
        if 'proposal' not in job:
            if any(s['status']=='new' for s in inputs['sources']):
                work = state_dir/f"batch-{sequence}-dispatch-{job['created_ns']}"
                if job.get('context_attempt'):
                    work = work/f"context-{job['context_attempt']}"
                work.mkdir(parents=True,exist_ok=True,mode=0o700)
                try:
                    proposal, dispatches = selection_navigation.advance(job,job_path,work,proposer,
                        database=memory.DB_PATH,steps=navigation_steps,retrieval=retrieval,
                        backend=memory,
                        source_reader=source_windows.ContextReader(source_groups,source_max_bytes))
                except ProviderProblem as failure:
                    alerts=Alerts(inbox)
                    alert_id=alerts.report(job['input_hash'],'selection',failure)
                    status=alerts.deliver(notice_sender) if notice_sender is not None else alerts.status()
                    delivery=next(r['delivery'] for r in status['alerts'] if r['id']==alert_id)
                    return {'state':'pending','reason':str(failure),'provider_problem':failure.problem,
                        'alert_id':alert_id,'notification_pending':delivery!='delivered','notification_delivery':delivery,
                        'processed_through':index['after'],
                        'proposer_invoked':True}
                proposer_invoked = bool(dispatches)
                if proposal is None:
                    pending = job['navigation'].get('source_budget_pending',{})
                    halted = job['navigation'].get('halted_reason')
                    return {'state':'pending','reason':pending.get('reason') or halted or 'navigation invocation budget reached',
                        **({'reason_code':'corrections_exhausted'} if halted and not pending else {}),
                        'processed_through':index['after'],'proposer_invoked':proposer_invoked,
                        'minimum_required_bytes':pending.get('minimum_required_bytes'),
                        'source_max_bytes':source_max_bytes,
                        'navigation_steps':len(job['navigation']['steps'])}
            else:
                proposal = {'selection':dict(outcome='omitted',reason='No new source items; lifecycle metadata only.',records=[],links=[]),
                            'dispatch':{'model_calls':0}}
            # Preserve the untouched proposal before structural validation/writes.
            job['proposal'] = proposal
            job['state'] = 'proposed'
            checkpoint(job_path,job)
        canon = job.get('navigation',{}).get('canon',[])
        # The retained record is the authority: the decision persisted before its first commit
        # attempt (bound to the proposal it was made from) is applied as it is, never rebuilt
        # from today's code, so the ledger finds the same decision identity after any
        # interruption. A repaired or reopened proposal gets a new decision.
        retained = job.get('decision') if job.get('decision_for') == digest(job['proposal']) else None
        decision = retained or selection.selected_decision(job['proposal']['selection'],
            selection_navigation.effective_sources(job), canon,
            reuse_source_envelopes=job['inputs'].get('reuse_source_envelopes', False))
        if decision['outcome'] == 'deferred':
            result = {'state':'deferred','reason':decision['reason'],
                      'processed_through':index['after'],'proposer_invoked':proposer_invoked}
            needed = selection_navigation.deferred_source_limit(job)
            if needed is not None:
                result.update(minimum_required_bytes=needed, source_max_bytes=source_max_bytes)
            return result
        if committed:  # the artifact went in with the committed write
            bundle_id = job.get('bundle_id') or next((e.split(':')[-1] for r in decision['records']
                for e in r.get('metadata', {}).get('evidence', []) if e.startswith('artifact:sha256:')), None)
        else:
            if paging is not None:
                source_blocks = selection_navigation.effective_sources(job)
                source_pages.validate_citations(job['proposal']['selection'], source_blocks)
                originals['source-evidence.json'] = wire(dict(
                    schema=source_pages.SCHEMA, revisions=inputs['revisions'],
                    excerpts=source_blocks,
                )).encode()
            originals.update({'request.json':wire(job['request']).encode(),
                              'navigation.json':wire(job.get('navigation',{})).encode(),
                              'prior-attempts.json':wire(job.get('prior_attempts',[])).encode(),
                              'proposal.json':wire(job['proposal']).encode(),
                              'capture.json':wire(inputs['observations']).encode(),
                              'producer.json':wire({'schema':SCHEMA,'owner':owner,
                                'code_hash':job['code_hash'],'input_hash':job['input_hash']}).encode()})
            bundle = artifacts.learning_bundle(originals,source_instance=binding['source_instance'],
                subject=binding['subject'],source_event_id='portable-batch:'+job['input_hash'])
            for record in decision['records']:
                record['metadata']['evidence'] = ['artifact:sha256:'+bundle['artifact_id']]
            bundle_id = bundle['artifact_id']
        snapshot_store.ensure(memory,state_dir,f'batch-{sequence}-before.sqlite',snapshot_policy,owner)
        ledger = CaptureLedger(memory)
        event = dict(stream_id='portable:'+digest(owner),sequence=sequence,
            event_id='portable-batch:'+job['input_hash'],source_version=digest(inputs['revisions']),
            content=wire(inputs),metadata=dict(mode='reported',source_instance=binding['source_instance'],
                subject=binding['subject']))
        job.update(decision=decision,decision_for=digest(job['proposal']),decision_hash=digest(decision),
                   bundle_id=bundle_id)
        checkpoint(job_path,job)
        if _fault:
            _fault('before_stage')
        staged = ledger.stage(event)
        if _fault:
            _fault('after_stage')
        def preserve(con):
            if decision['outcome'] != 'applied':
                return
            # The reads and model calls occur outside the writer transaction.
            # Check their observed versions inside the same transaction as the
            # write; another session's correction must not be overwritten.
            for record in canon:
                current = con.execute('SELECT record_uid,revision FROM chapters WHERE id=?',
                                      (record['id'],)).fetchone()
                if current is None or tuple(current) != (record['record_uid'],record['revision']):
                    raise CanonicalContextChanged('navigated canonical evidence changed; reconcile pending work')
            con.execute('CREATE TABLE IF NOT EXISTS native_learning_artifacts(artifact_id TEXT PRIMARY KEY,envelope_json TEXT NOT NULL)')
            con.execute('INSERT OR IGNORE INTO native_learning_artifacts VALUES(?,?)',(bundle['artifact_id'],wire(bundle)))
            if con.execute('SELECT envelope_json FROM native_learning_artifacts WHERE artifact_id=?',(bundle['artifact_id'],)).fetchone()[0] != wire(bundle):
                raise ValueError('retained producer artifact differs')
        try:
            receipt = ledger.assess(staged['event_key'],decision,_validator=preserve,_source_excerpts=True)
        except (CanonicalContextChanged, CanonicalTitleConflict) as error:
            return {'state':'pending','reason':('identical evidence; revise the current record' if isinstance(error, CanonicalEvidenceConflict)
                else 'canonical title conflict; reconcile current original' if isinstance(error, CanonicalTitleConflict)
                else 'canonical context changed; next invocation refreshes evidence'),
                'processed_through':index['after'],'proposer_invoked':proposer_invoked,
                'event_key':staged['event_key']}
        if decision['outcome'] == 'applied' and not committed and artifacts.load_learning(memory,bundle_id) != originals:
            raise ValueError('selected artifact did not survive intake')
        if _fault:
            _fault('after_canon_commit')
        artifact_id = bundle_id if decision['outcome'] == 'applied' else None
        job.update(state='complete',decision=decision,receipt=receipt,artifact_id=artifact_id)
        checkpoint(job_path,job)
        if aside or inputs.get('reselection'):
            record_set_aside(state_dir, job)
        window = inputs.get('source_window')
        if inputs.get('reselection'):
            pass  # a batch selected again leaves the source cursor where it is
        elif window is None or window['complete']:
            index['after'] = max(r['id'] for r in inputs['observations'])
            index['source_revisions'].update({s:r['revision'] for s,r in inputs['revisions'].items()})
            index.pop('window_group',None)
            index.pop('window_progress',None)
            index.pop('window_paging',None)
        else:
            index['window_group'] = window['group_hash']
            index['window_progress'] = window['progress']
            if paging is not None:
                index['window_paging'] = paging
        index['sequence'] = sequence
        Alerts(inbox).resolve(job['input_hash'])
        checkpoint(index_path,index)
        return {'state':'complete','processed_through':index['after'],'receipt':receipt,
                'proposer_invoked':proposer_invoked,'artifact_id':artifact_id,
                # Records outside DMK's scope: reported in the receipt (`held`), never written.
                'held_from_dmk':len([h for h in receipt.get('held',[]) if not h.get('reported_before')]),
                **({'set_aside':'requested'} if aside else {}),
                'source_group_complete':window is None or window['complete'],
                'source_progress':window['progress'] if window else None}


REGISTRY = 'dmk.capture-set-aside/v1'
HEAD = 'capture-head.json'


def set_aside_entries(state_dir):
    """The batches set aside on request (`set-aside.json`), oldest first. Each names its archived
    job and source event, never a copy: `state` is `set_aside` (could not be learned; visible
    until `reselect`), `reselecting` (a fresh selection of it is the head batch) or `reselected`
    (that selection was decided)."""
    path = Path(state_dir)/'set-aside.json'
    return list(json.loads(path.read_text())['batches'].values()) if path.exists() else []


def _registry_update(state_dir, origin, change):
    path = Path(state_dir)/'set-aside.json'
    batches = json.loads(path.read_text())['batches'] if path.exists() else {}
    entry = change(batches.get(str(origin)))
    if entry is not None:
        batches[str(origin)] = entry
        checkpoint(path, dict(schema=REGISTRY, batches=batches))
    return entry


def record_set_aside(state_dir, job):
    """Record a completed batch set aside on request, or a selection-again of one. Idempotent."""
    again = job['inputs'].get('reselection')
    origin = again['of'] if again else job['sequence']
    def change(entry):
        entry = entry or dict(sequence=origin, job=f'batch-{origin}.json', event_key=job['receipt']['event_key'],
                              input_hash=job['input_hash'], selections=[], requests=[])
        if job['sequence'] in entry['selections']:
            return None
        entry['selections'].append(job['sequence'])
        if 'set_aside' in job:
            entry.update(state='set_aside', reason='requested', at=time.time_ns())
        else:  # selected again and decided: admitted, or omitted by the selector
            entry.update(state='reselected', outcome=job['receipt']['state'])
            if job['receipt']['state'] == 'applied':
                entry['admitted_by'] = job['sequence']
        return entry
    return _registry_update(state_dir, origin, change)


def _lock(inbox):
    return open(str(inbox.path)+'.producer.lock', 'a+b')


def _head(state_dir):
    index_path = Path(state_dir)/'index.json'
    return capture_cursor(json.loads(index_path.read_text())) if index_path.exists() else None


class NotRecorded(ValueError):
    """A request's write failed and reading it back shows it was not recorded: nothing will happen."""
    def __init__(self, what):
        super().__init__(f'{what} was not recorded; nothing will happen')


def _recorded(write, read_back, what):
    """Write one request. When the write reports an error (as an fsync after the rename can),
    read it back and tell the truth: not recorded (NotRecorded), or recorded with its
    durability not confirmed (returns False). True when the write succeeded."""
    try:
        write()
        return True
    except OSError:
        try:
            applied = read_back()
        except (OSError, ValueError, KeyError, TypeError):
            applied = False
        if not applied:
            raise NotRecorded(what) from None
        return False


def _withdraw(state_dir, entry, reason):
    """Give up a requested selection again without reading its original: the batch is set aside again."""
    at = time.time_ns()
    def change(e):
        e['requests'][-1]['withdrawn'] = dict(note=reason.strip()[:500], at=at)
        e['state'] = 'set_aside'
        return e
    def read_back():
        e = next(x for x in set_aside_entries(state_dir) if x['sequence'] == entry['sequence'])
        return e['state'] == 'set_aside' and e['requests'][-1].get('withdrawn', {}).get('at') == at
    durable = _recorded(lambda: _registry_update(state_dir, entry['sequence'], change), read_back,
                        'the withdrawal')
    return dict(state='reselection_withdrawn', sequence=entry['sequence'], **({} if durable else {'durable': False}))


def set_aside(memory, inbox, state_dir, sequence, reason):
    """Set the head batch aside on request, from any state it is retained in, including work begun
    by another version: the next cycle decides it as omitted without reading its original or any
    of its answers, keeps the original and lists it as could not be learned. No model call.

    Named by the batch that was set aside, a requested selection again is withdrawn instead, from
    any state: the request alone (its original need not be readable) or its batch already built
    at the head (that batch is set aside as above)."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('a reason is required to set a batch aside')
    state_dir = Path(state_dir).absolute()
    with _lock(inbox) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        index = _head(state_dir)
        head = (index['sequence'] if index else 0) + 1
        path = state_dir/f'batch-{head}.json'
        entry = next((e for e in set_aside_entries(state_dir)
                      if e['sequence'] == sequence and e['state'] == 'reselecting'), None)
        if entry:
            try:
                built = json.loads(path.read_text())['inputs']['reselection']['of'] == sequence
            except (OSError, ValueError, KeyError, TypeError):
                built = False
            if not built:
                return _withdraw(state_dir, entry, reason)
            sequence = head
        if sequence != head:
            raise ValueError(f'batch {sequence} is not the head batch ({head})')
        if not path.exists():
            raise ValueError(f'batch {sequence} is not prepared; nothing is retained to set aside')
        job = json.loads(path.read_text())
        if job.get('state') == 'complete' or _committed(memory, job):
            raise ValueError(f'batch {sequence} is already decided; the next cycle moves on')
        job['set_aside'] = dict(note=reason.strip()[:500], at=time.time_ns())
        durable = _recorded(lambda: checkpoint(path, job),
                            lambda: json.loads(path.read_text()).get('set_aside') == job['set_aside'],
                            'setting it aside')
        return dict(state='set_aside_requested', sequence=sequence, **({} if durable else {'durable': False}))


class OriginalUnavailable(ValueError):
    """The archived original of a set-aside batch cannot be used now: `missing`, `unreadable` or
    `changed`. Nothing is touched; the same operation can be run again."""
    def __init__(self, reason):
        super().__init__(f'the archived original is {reason}; nothing was changed')
        self.reason = reason


def archived_original(memory, inbox, state_dir, entry):
    """The one reader of a set-aside batch's original: its archived job, read, parsed and checked
    against the ledger's event, and the fingerprint of each source revision it names, restored from
    the inbox. Returns that job, or raises OriginalUnavailable."""
    try:
        job = json.loads((Path(state_dir)/entry['job']).read_text())
    except FileNotFoundError:
        raise OriginalUnavailable('missing') from None
    except (OSError, ValueError):
        raise OriginalUnavailable('unreadable') from None
    inputs = job.get('inputs') if isinstance(job, dict) else None
    if not (isinstance(job, dict) and isinstance(job.get('owner'), dict) and isinstance(inputs, dict)
            and isinstance(inputs.get('sources'), list) and isinstance(inputs.get('context'), dict)
            and isinstance(inputs.get('observations'), list) and isinstance(inputs.get('revisions'), dict)
            and all(isinstance(r, dict) and isinstance(r.get('sha256'), str) for r in inputs['revisions'].values())):
        raise OriginalUnavailable('unreadable')
    if digest(inputs) != entry['input_hash'] or _event_key(job) != entry['event_key'] or \
            not _ledger_row(memory, entry['event_key']):
        raise OriginalUnavailable('changed')
    for revision in inputs['revisions'].values():
        try:
            data = inbox.restore(revision['revision'])
        except Exception:
            raise OriginalUnavailable('missing') from None
        if artifacts.sha(data) != revision['sha256']:
            raise OriginalUnavailable('changed')
    return job


def _reselection_job(original, entry, request, head):
    """The head job of a selection again, derived only from the verified original and the request."""
    inputs = dict(original['inputs'], reselection=dict(of=entry['sequence'], selection=request['selection']))
    return dict(owner=original['owner'], sequence=head, inputs=inputs, input_hash=digest(inputs),
                code_hash=_code_hash(), request=dict(messages=selection.block_messages(inputs['sources'], [], inputs['context']),
                response_schema=selection_navigation.response_schema()),
                retrieval=original.get('retrieval', 'hybrid'), created_ns=request['at'], state='prepared')


def pending_reselection(state_dir):
    """The oldest requested selection again. The worker builds its batch in the next free head slot;
    once built, the batch is the head until it is decided."""
    return next((e for e in set_aside_entries(state_dir) if e['state'] == 'reselecting'), None)


def reselected_since(state_dir, head, since_ns):
    """A being requested a selection again after `since_ns` and the head slot is still free for it."""
    entry = pending_reselection(state_dir)
    return bool(entry) and entry['requests'][-1]['at'] > since_ns and not (Path(state_dir)/f'batch-{head}.json').exists()


def reselect(memory, inbox, state_dir, sequence, reason):
    """Request a fresh selection of a set-aside batch. It verifies the original (the archived job
    against the ledger and each source fingerprint) and writes only the request; it never builds
    the batch. The worker builds it in the next free head slot, verifying the original again.
    When the original cannot be verified it says so and changes nothing. `set-aside` with the same
    batch withdraws the request, from any state."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('a reason is required to select a batch again')
    state_dir = Path(state_dir).absolute()
    with _lock(inbox) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        entry = next((e for e in set_aside_entries(state_dir) if e['sequence'] == sequence), None)
        if entry and entry['state'] == 'reselecting':
            raise ValueError(f'batch {sequence} is already requested to be selected again; '
                             f'set-aside --sequence {sequence} withdraws the request')
        if not entry or entry['state'] != 'set_aside':
            raise ValueError(f'no batch {sequence} is set aside')
        archived_original(memory, inbox, state_dir, entry)
        request = dict(reason=reason.strip()[:500], at=time.time_ns(), selection=len(entry['selections'])+1)
        def change(e):
            e['requests'].append(request)
            e['state'] = 'reselecting'
            return e
        def read_back():
            e = next(x for x in set_aside_entries(state_dir) if x['sequence'] == sequence)
            return e['state'] == 'reselecting' and e['requests'][-1]['at'] == request['at']
        durable = _recorded(lambda: _registry_update(state_dir, sequence, change), read_back, 'the request')
        return dict(state='requested', sequence=sequence, **({} if durable else {'durable': False}))


def set_aside_view(state_dir):
    """What could not be learned because a being set it aside: batch and state, no answer text."""
    return [dict(sequence=e['sequence'], state=e['state'], reason='requested')
            for e in set_aside_entries(state_dir) if e['state'] != 'reselected']


def head_operation(memory, state_dir, sequence, command):
    """The state the head batch stands in and the operation that gets it out: `set-aside` for a
    prepared batch not yet decided, and for a requested selection again not yet built (it withdraws
    the request; the original need not be readable); none for a decided one (the next cycle
    finishes it without its sources) or one not prepared yet (fix the cause and the next cycle
    retries)."""
    command = command or 'memory_runtime.py set-aside --profile <profile>'
    path = Path(state_dir)/f'batch-{sequence}.json'
    if not path.exists():
        entry = pending_reselection(state_dir)
        if entry:
            return 'reselection_requested', f"{command} --sequence {entry['sequence']} --reason '<why>'"
        return 'not_prepared', None
    try:
        job = json.loads(path.read_text())
        decided = job.get('state') == 'complete' or _committed(memory, job)
    except (OSError, ValueError, KeyError, TypeError):
        decided = False
    if decided:
        return 'decided', None
    return 'prepared', f"{command} --sequence {sequence} --reason '<why>'"


def maintain_index_once(memory, inbox, state_dir, *, limit=32, batch_size=8, notice_sender=None, _fault=None, kind='capture', snapshot_policy=None):
    """Explicit bounded index work from committed capture receipts, independently resumable.

    This cannot acknowledge capture or invoke selection. The receiving launcher
    schedules both operations; no native learning, timer or background job starts.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError('positive index work budget required')
    if kind not in {'capture','organization'}:
        raise ValueError('index only owner-bound capture or organization receipts')
    state_dir = Path(state_dir).absolute()
    if any(p.is_symlink() for p in [state_dir,*state_dir.parents]):
        raise ValueError('producer state directory cannot contain symlinks')
    with open(str(inbox.path)+'.producer.lock','a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        with inbox.connect() as con:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name='producer_owner'").fetchone():
                raise ValueError('index work requires an established producer binding')
            row = con.execute('SELECT value FROM producer_owner').fetchone()
        owner = json.loads(row[0]) if row else {}
        if (owner.get('database') != str(Path(memory.DB_PATH).resolve())
                or owner.get('state_dir') != str(state_dir)
                or owner.get('capture_binding') != digest(json.loads(inbox.binding))):
            raise ValueError('index work binding differs')
        cfg = memory.embeddings_runtime_config()
        path = state_dir/('embedding-index.json' if kind=='capture' else 'embedding-organization-index.json')
        state = json.loads(path.read_text()) if path.exists() else dict(owner=owner,space=cfg,after=0)
        if state['owner'] != owner or state['space'] != cfg:
            raise ValueError('index space or binding changed; explicit migration required')
        # The canonical ledger is authoritative, even after a crash before the
        # capture index checkpoint. Never scan other streams or private pools.
        with memory.connect() as con:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name='capture_events'").fetchone():
                return dict(state='idle',indexed_through=state['after'],space=cfg)
            row = con.execute("SELECT sequence,state,receipt_json FROM capture_events WHERE stream_id=? AND sequence>? ORDER BY sequence LIMIT 1",
                (('portable:' if kind=='capture' else 'organization:')+digest(owner),state['after'])).fetchone()
        if row is None:
            return dict(state='idle',indexed_through=state['after'],space=cfg)
        if row['state'] not in {'applied','omitted'}:
            return dict(state='pending',reason='capture event is not committed',indexed_through=state['after'])
        receipt = json.loads(row['receipt_json'])
        uids = sorted({r['record_uid'] for r in receipt['records'].values()})
        with memory.connect() as con:
            found = {r[0] for r in con.execute('SELECT record_uid FROM chapters WHERE record_uid IN (SELECT value FROM json_each(?))',(wire(uids),))}
        if found != set(uids):
            return dict(state='pending',reason='committed records missing',indexed_through=state['after'])
        operation = 'embedding:'+digest([owner,row['sequence'],cfg] if kind=='capture'
                                        else [owner,kind,row['sequence'],cfg])
        service_operation = embedding_service_operation(cfg['provider'], cfg['model'])
        if not path.exists():
            checkpoint(path,state)  # Pin the space before any paid work, including failures.
        pending = memory.embedding_candidates(provider=cfg['provider'],model=cfg['model'],record_uids=uids,limit=limit)
        processed = 0
        if pending:
            prefix='embedding' if kind=='capture' else 'embedding-organization'
            snapshot_store.ensure(memory,state_dir,f"{prefix}-{row['sequence']}-before.sqlite",snapshot_policy,owner)
            try:
                result = memory.backfill_embeddings(provider=cfg['provider'],model=cfg['model'],
                    record_uids=uids,limit=limit,batch_size=batch_size)
                processed = result['processed']
            except memory.EmbeddingBackendError as error:
                problem = classify(error.__cause__ if error.__cause__ is not None else error)
                alerts = Alerts(inbox)
                gone = problem['http_status'] == 410
                alert_operation = service_operation if gone else operation
                alert_id = alerts.report(alert_operation,'embedding',
                    ProviderProblem(cfg['provider'],alert_operation,problem),reopen=gone)
                status = alerts.deliver(notice_sender) if notice_sender is not None else alerts.status()
                return dict(state='pending',reason='embedding backend unavailable',provider_problem=problem,
                    alert_id=alert_id,notification_pending=bool(status['undelivered']),indexed_through=state['after'])
        if _fault:
            _fault('after_embedding_commit')
        pending = memory.embedding_candidates(provider=cfg['provider'],model=cfg['model'],record_uids=uids,limit=1)
        if pending:
            return dict(state='pending',reason='index work remains',processed=processed,indexed_through=state['after'])
        alerts = Alerts(inbox)
        alerts.resolve(operation)
        if processed:
            alerts.resolve(service_operation)
        state['after'] = row['sequence']
        checkpoint(path,state)
        return dict(state='complete',processed=processed,indexed_through=state['after'],space=cfg)


def reconcile_failed_title(memory, inbox, state_dir):
    """Explicitly reopen a proven failed title collision, retaining its event.

    No inference, source advancement or canonical writes. In particular a pending
    or committed event cannot be reclassified as an uncommitted failed selection.
    This also qualifies the older ledger's generic ValueError on an actual clash.
    """
    state_dir = Path(state_dir).absolute()
    with open(str(inbox.path)+'.worker.lock', 'a+b') as worker_lock, open(str(inbox.path)+'.producer.lock', 'a+b') as lock:
        fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        index_path = state_dir/'index.json'
        with inbox.connect() as con:
            owner_row = con.execute('SELECT value FROM producer_owner').fetchone()
        if owner_row is None:
            raise ValueError('established producer owner required')
        owner = json.loads(owner_row[0])
        index = json.loads(index_path.read_text()) if index_path.exists() else dict(owner=owner, sequence=0)
        path = state_dir/f"batch-{index['sequence']+1}.json"
        job = json.loads(path.read_text())
        if (job['owner'] != owner or job['owner'] != index['owner'] or job['owner']['database'] != str(Path(memory.DB_PATH).resolve())
                or job['owner']['state_dir'] != str(state_dir)
                or job['owner']['capture_binding'] != digest(json.loads(inbox.binding))
                or digest(job['inputs']) != job['input_hash']):
            raise ValueError('failed job owner or input differs')
        for revision in job['inputs']['revisions'].values():
            if artifacts.sha(inbox.restore(revision['revision'])) != revision['sha256']:
                raise ValueError('failed job source bytes differ')
        with memory.connect() as con:
            row = con.execute('SELECT * FROM capture_events WHERE stream_id=? AND sequence=?',
                ('portable:'+digest(job['owner']), job['sequence'])).fetchone()
            if (row is None or row['state'] != 'failed' or row['reason'] not in {'ValueError','CanonicalTitleConflict'}
                    or not job.get('decision_hash') or row['decision_hash'] != job['decision_hash']):
                raise ValueError('only the exact failed title decision can be reopened')
            event = json.loads(row['payload_json'])
            if event['content'] != wire(job['inputs']) or event['event_id'] != 'portable-batch:'+job['input_hash']:
                raise ValueError('failed source event differs')
            decision = selection.selected_decision(job['proposal']['selection'],
                selection_navigation.effective_sources(job), job.get('navigation',{}).get('canon',[]))
            conflicts = title_conflicts(con, decision)
        if not conflicts:
            raise ValueError('no title collision demonstrated; preserve failed work')
        archive = state_dir/f"batch-{job['sequence']}-title-conflict-{digest(job)}.json"
        checkpoint(archive, job)
        job.setdefault('prior_attempts',[]).append(dict(reason='verified_title_conflict',
            proposal=job.pop('proposal'), navigation=job.pop('navigation',{})))
        job.pop('decision_hash', None)
        job.pop('decision', None)
        job.update(state='prepared', code_hash=_code_hash(), title_conflicts=conflicts,
            context_attempt=job.get('context_attempt',0)+1)
        checkpoint(path, job)
        return dict(state='reconciliation_prepared', preserved_job=str(archive),
            event_key=row['event_key'], cursor_advanced=False, model_calls=0)


def reprepare_pending(memory, inbox, state_dir, reason, *, preserve_navigation=False,
                      refused_navigation_request=None):
    """Explicitly supersede a pre-stage proposal without dropping its sources.

    This is for changed representation or an invalid pre-stage decision, not for
    replacing committed memory. Dispatched attempts and exact jobs remain. A
    staged event must resume through its original writer or an attributed repair.
    """
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('explicit reconciliation reason required')
    state_dir = Path(state_dir).absolute()
    with open(str(inbox.path)+'.producer.lock','a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        index_path=state_dir/'index.json'
        sequence=json.loads(index_path.read_text())['sequence']+1 if index_path.exists() else 1
        path=state_dir/f'batch-{sequence}.json'
        job=json.loads(path.read_text())
        owner=job['owner']
        if (owner['database'] != str(Path(memory.DB_PATH).resolve()) or
                owner['state_dir'] != str(state_dir) or
                owner['capture_binding'] != digest(json.loads(inbox.binding))):
            raise ValueError('pending job binding differs')
        with memory.connect() as con:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='capture_events'").fetchone():
                if con.execute('SELECT 1 FROM capture_events WHERE stream_id=? AND sequence=?',
                    ('portable:'+digest(owner),sequence)).fetchone():
                    raise ValueError('staged work cannot be replaced; resume its original decision')
        if refused_navigation_request is not None:
            if not preserve_navigation or job.get('proposal') or digest(job['inputs']) != job['input_hash']:
                raise ValueError('refused navigation repair requires an unchanged, uncommitted job')
            steps = job['navigation']['steps']
            step = steps[-1]
            if set(step) != {'request'} or any('proposal' not in item for item in steps[:-1]):
                raise ValueError('only the last refused navigation request may be replaced')
            work = state_dir/f"batch-{sequence}-dispatch-{job['created_ns']}"
            if job.get('context_attempt'):
                work /= f"context-{job['context_attempt']}"
            work /= f"navigation-{len(steps)}"
            request_path = Path(refused_navigation_request)
            if request_path.parent != work/'requests':
                raise ValueError('request does not belong to the last navigation step')
            request = json.loads(request_path.read_text())
            key = digest(request)
            if (request_path.name != key+'.json' or (work/'retries'/request_path.name).exists()
                    or (work/'responses'/request_path.name).exists()
                    or any(request.get(k) != v for k, v in step['request'].items())):
                raise ValueError('retained navigation request differs or has a retry')
            receipt_path = work/'dispatches'/request_path.name
            if receipt_path.exists():
                receipt = json.loads(receipt_path.read_text())
                failure = receipt.get('native_failure', {})
                if (receipt.get('request_sha256') != key or receipt.get('state') != 'failed'
                        or receipt.get('provider_reservation') or receipt.get('provider_usage')
                        or receipt.get('usage') or receipt.get('content') or receipt.get('native_response_content')
                        or failure != {'code': 'admission_refused', 'stage': 'bounded_turn_start', 'rpc_code': -32602}):
                    raise ValueError('native rejection before any provider reservation is required')
            else:
                roles = [message.get('role') for message in request['messages']]
                # The native renderer rejects consecutive user turns before
                # creating any dispatch receipt or starting a provider process.
                if (request.get('format') not in {'hmk-selected-bounded-memory-operation/v1',
                                                  'hmk-fictional-bounded-memory-operation/v1'}
                        or request['response_schema'] != selection.block_schema()
                        or roles not in (['system', 'user', 'user'], ['system', 'user', 'user', 'user'])):
                    raise ValueError('an absent receipt alone does not establish native rejection')
            replacement = selection_navigation.request_for(job, final_only=True)
            if replacement == step['request']:
                raise ValueError('bounded replacement must change the rejected request')
        archive=state_dir/f"batch-{sequence}-superseded-{digest(job)}.json"
        checkpoint(archive.with_suffix('.reason.json'),dict(reason=reason,job_hash=digest(job)))
        if preserve_navigation:
            if 'navigation' not in job or digest(job['inputs']) != job['input_hash']:
                raise ValueError('verified frozen navigation is required')
            checkpoint(archive,job)
            if refused_navigation_request is not None:
                step['request'] = replacement
            job.pop('proposal',None)
            job['code_hash'] = _code_hash()
            job['state'] = 'prepared'
            # Retain every response, including invalid ones. The new validator
            # can process the saved final response before another dispatch.
            # A code upgrade never resets the persisted correction budget.
            checkpoint(path,job)
            return {'state':'navigation_preserved','preserved_job':str(archive),'cursor_advanced':False}
        os.replace(path,archive)
        sync_directory(state_dir)
        return {'state':'reprepare_required','preserved_job':str(archive),'cursor_advanced':False}
