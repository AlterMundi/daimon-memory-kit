"""Every interruption point of the two automatic writers, for work begun on this version.

SabioAstra #147 round 2: a retry must not recompute from today's code what the retained record
already decided. Each row interrupts one point, then resumes until the writer advances, and
asserts: the same request identity (no request rebuilt differently), no second dispatch of an
answered request, no duplicate memory, and a final state that advances.

The model fixture stands in for the dispatch adapter (memory_models.Models): an "unresolved"
request raises the adapter's dispatch_unresolved problem once; sending the same request again is
the adapter's reconciliation of its retained receipt, not a new dispatch. Work begun on v3.18.1
is not resumed by this version: tests/test_version_switch.py covers its refusal and way out.
"""
import json

import pytest

import account_reconciliation
import portable_producer
from capturectl import digest
from provider_status import ProviderProblem
from tests.test_account_reconciliation import client, prepare
from tests.test_portable_producer import setup  # noqa: F401


class Adapter:
    """Retained-dispatch stand-in: answers each request key once; replays that answer."""

    def __init__(self, answer, unresolved_phase=None):
        self.answer, self.unresolved_phase = answer, unresolved_phase
        self.keys, self.dispatched, self.answered = [], [], {}

    def __call__(self, request, path):
        key = digest(request)
        self.keys.append(key)
        if key in self.answered:
            return self.answered[key]  # the retained receipt, no new dispatch
        if key not in self.dispatched:
            self.dispatched.append(key)
            if request.get('phase', 'capture') == self.unresolved_phase:
                raise ProviderProblem('fixture', key, {'code': 'dispatch_unresolved'})
        self.answered[key] = self.answer(request, path)
        return self.answered[key]


class Once:
    """Raise at one named point, once."""

    def __init__(self, point, error=RuntimeError):
        self.point, self.error, self.fired = point, error, False

    def __call__(self, at):
        if at == self.point and not self.fired:
            self.fired = True
            raise self.error('interrupted at ' + at)


def interrupt_checkpoint(monkeypatch, module, name):
    """Crash on the first checkpoint of the named file (the local cursor), once."""
    real = module.checkpoint
    fired = []

    def checkpoint(path, value):
        if path.name == name and not fired and value.get('after'):
            fired.append(path)
            raise RuntimeError('interrupted before the local cursor moved')
        return real(path, value)
    monkeypatch.setattr(module, 'checkpoint', checkpoint)
    return fired


ORGANIZATION_POINTS = ['prepared', 'generation_unresolved', 'answered', 'review_unresolved',
                       'staged', 'committed', 'cursor_not_advanced']


@pytest.mark.parametrize('point', ORGANIZATION_POINTS)
def test_organization_resumes_every_interruption_point(setup, monkeypatch, point):  # noqa: F811
    import capturectl
    memory, inbox, state, context, original, target = prepare(setup)
    calls = []
    adapter = Adapter(client(calls), unresolved_phase={'generation_unresolved': 'consolidation',
                                                       'review_unresolved': 'consolidation_review'}.get(point))
    options = dict(model_policy='fixture')
    run = lambda **kw: account_reconciliation.process_once(memory, inbox, state, adapter, context, **options, **kw)  # noqa: E731
    if point == 'prepared':
        assert run(source_budget_bytes=1)['reason_code'] == 'source_context_budget_exceeded'
    elif point in {'generation_unresolved', 'review_unresolved'}:
        with pytest.raises(ProviderProblem):
            run()
    elif point == 'answered':
        def crash_review(request, path):
            if request['phase'] == 'consolidation_review':
                raise RuntimeError('worker stopped before the review was sent')
            return adapter(request, path)
        with pytest.raises(RuntimeError):
            account_reconciliation.process_once(memory, inbox, state, crash_review, context, **options)
    elif point == 'staged':
        assess = capturectl.CaptureLedger.assess

        def before_commit(self, key, decision, **kwargs):
            return assess(self, key, decision, **dict(kwargs, _fault_hook=Once('before_commit', ValueError)))
        monkeypatch.setattr(capturectl.CaptureLedger, 'assess', before_commit)
        assert run()['reason_code'] == 'account_application_failed'
        monkeypatch.setattr(capturectl.CaptureLedger, 'assess', assess)
    elif point == 'committed':
        with pytest.raises(RuntimeError):
            run(_fault=Once('after_canon_commit'))
    elif point == 'cursor_not_advanced':
        fired = interrupt_checkpoint(monkeypatch, account_reconciliation, 'organization-index.json')
        with pytest.raises(RuntimeError):
            run()
        assert fired
        monkeypatch.undo()
    if point != 'committed' and point != 'cursor_not_advanced':
        assert memory._read_chapter(target)['revision'] == 1
    results = [run() for _ in range(3)]
    assert results[0]['state'] == 'complete' and results[0]['organized_through'] == 1
    assert results[-1]['state'] == 'idle'
    # Same request identity: one generation and one review request across every run, each
    # dispatched once; a retry sent exactly the retained request.
    assert len(set(adapter.keys)) == 2 and len(adapter.dispatched) == 2
    assert calls == ['consolidation', 'consolidation_review']
    job = json.loads((state / 'organization-1.json').read_text())
    assert {digest(r) for r in job['requests'].values()} == set(adapter.keys)
    # No duplicate memory: one new revision of the account, one committed event.
    assert memory._read_chapter(target)['revision'] == 2
    with memory.connect() as con:
        events = con.execute("SELECT state FROM capture_events WHERE stream_id LIKE 'organization:%'").fetchall()
    assert [e['state'] for e in events] == ['applied']


CAPTURE_POINTS = ['prepared', 'dispatch_unresolved', 'answered', 'staged', 'committed', 'cursor_not_advanced']


@pytest.mark.parametrize('point', CAPTURE_POINTS)
def test_capture_resumes_every_interruption_point(setup, monkeypatch, point):  # noqa: F811
    memory, inbox, state, propose, binding, calls, _ = setup
    adapter = Adapter(propose, unresolved_phase='capture' if point == 'dispatch_unresolved' else None)
    run = lambda **kw: portable_producer.process_once(memory, inbox, state, adapter, binding, **kw)  # noqa: E731
    if point == 'prepared':
        def stopped(request, path):
            raise ConnectionError('worker stopped before the request was sent')
        with pytest.raises(ConnectionError):
            portable_producer.process_once(memory, inbox, state, stopped, binding)
    elif point == 'dispatch_unresolved':
        assert run()['provider_problem']['code'] == 'dispatch_unresolved'
    elif point == 'answered':
        with pytest.raises(RuntimeError):
            run(_fault=Once('before_stage'))
    elif point == 'staged':
        with pytest.raises(RuntimeError):
            run(_fault=Once('after_stage'))
    elif point == 'committed':
        with pytest.raises(RuntimeError):
            run(_fault=Once('after_canon_commit'))
    elif point == 'cursor_not_advanced':
        fired = interrupt_checkpoint(monkeypatch, portable_producer, 'index.json')
        with pytest.raises(RuntimeError):
            run()
        assert fired
        monkeypatch.undo()
    assert (state / 'batch-1.json').exists()
    job = json.loads((state / 'batch-1.json').read_text())
    first = run()
    assert first['state'] == 'complete' and first['processed_through'] == 1
    assert run()['state'] == 'idle'
    # Same request identity and no second dispatch: one proposer request, dispatched once.
    assert len(set(adapter.keys)) == 1 and len(adapter.dispatched) == 1 and len(calls) == 1
    retained = json.loads((state / 'batch-1.json').read_text())
    assert retained['request'] == job['request'] and retained['state'] == 'complete'
    with memory.connect() as con:
        assert con.execute('SELECT count(*) FROM chapters').fetchone()[0] == 1
        assert con.execute('SELECT count(*) FROM native_learning_artifacts').fetchone()[0] == 1
        events = con.execute("SELECT state,decision_hash FROM capture_events WHERE stream_id LIKE 'portable:%'").fetchall()
    assert [e['state'] for e in events] == ['applied'] and events[0]['decision_hash'] == retained['decision_hash']
