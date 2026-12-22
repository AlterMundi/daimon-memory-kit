"""Fixture transport for DMK worker commands run as printed in tests/test_version_switch.py.

Loaded through PYTHONPATH only by those subprocesses. It replaces the two provider transports
(text_memory_provider.dispatch, codex_memory_provider.dispatch) when DMK imports them, so no
network request is possible. DMK_TEST_UNRESOLVED names a request phase whose dispatch stays
unresolved: a started receipt is retained and the transport fails, as a lost connection would.
"""
import importlib.abc
import importlib.machinery
import json
import os
import sys
from pathlib import Path


def _answer(request):
    phase = request.get('phase', 'capture')
    packet = json.loads(request['messages'][1]['content']) if len(request['messages']) > 1 else {}
    if phase == 'narrative_review':
        text = packet['candidate']['claims'][0]['text']
        evidence = packet['evidence'][0]
        passage = next(p['passage'] for p in evidence['proof_passages'] if text in p['quote'])
        return dict(claims=[dict(index=0, verdict='supported', reason='Fixture source assessment.',
            assertions=[dict(span=text, verdict='supported', reason='Fixture comparison.', basis='memory',
                source_fact=evidence['text'], binding_fields=[],
                proof=[dict(id=evidence['id'], passage=passage)])])], missing=[])
    if phase == 'consolidation':
        source = packet['manifest']['supports'][0]
        return {'claims': [dict(text=source['raw'], support=[source['id']])]}
    source = packet['sources'][0]['id']
    return dict(outcome='applied', reason='Significant encounter', links=[], records=[
        dict(key='jo', operation='add', shelf='episodes', title='Jo', source_ids=[source])])


def _dispatch(request_path, root, *args, **kwargs):
    request_path, root = Path(request_path), Path(root)
    request = json.loads(request_path.read_text())
    receipts = root / 'dispatches'
    receipts.mkdir(exist_ok=True)
    receipt = dict(request_sha256=request_path.stem, state='started')
    if request.get('phase', 'capture') == os.environ.get('DMK_TEST_UNRESOLVED'):
        (receipts / request_path.name).write_text(json.dumps(receipt))
        raise ConnectionError('fixture: connection lost after the request was sent')
    receipt.update(state='completed', content=json.dumps(_answer(request)), finish_reason='stop',
                   tool_calls_observed=[])
    (receipts / request_path.name).write_text(json.dumps(receipt))


class _Patch(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name not in {'text_memory_provider', 'codex_memory_provider'}:
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None:
            return None
        execute = spec.loader.exec_module

        def exec_module(module):
            execute(module)
            module.dispatch = _dispatch
        spec.loader.exec_module = exec_module
        return spec


sys.meta_path.insert(0, _Patch())
