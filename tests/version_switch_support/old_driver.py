"""Leave one interrupted capture or organization job, using a DMK runtime's own code.

usage: old_driver.py SCRIPTS PROFILE capture|organization POINT

SCRIPTS is the runtime's scripts directory, for example the v3.18.1 release. The transport is
the fixture in sitecustomize.py; POINT names where the run stops.
"""
import json
import os
import sys

scripts, profile_path, path, point = sys.argv[1:5]
sys.path.insert(0, scripts)

import capturectl  # noqa: E402
import memory_runtime  # noqa: E402
from capture_inbox import Inbox  # noqa: E402
from memory_models import Models  # noqa: E402

value = memory_runtime.profile(profile_path)
memory = memory_runtime.load_memory(value)
inbox = Inbox(value['inbox'], json.loads(open(value['binding']).read()))
models = Models(value['generation'], value['review'], value['source_scope'])


class Stop(Exception):
    pass


def fault(at):
    if at == {'answered': 'before_stage', 'staged': 'after_stage',
              'committed_not_advanced': 'after_canon_commit'}.get(point):
        raise Stop(at)


def model(request, directory):
    if point == 'prepared' or (point == 'answered' and request.get('phase') == 'consolidation_review'):
        raise Stop('worker stopped before this request was sent')
    return models(request, directory)


if point == 'dispatch_unresolved':
    os.environ['DMK_TEST_UNRESOLVED'] = 'capture' if path == 'capture' else 'consolidation'
if path == 'organization' and point == 'staged':
    assess = capturectl.CaptureLedger.assess

    def before_commit(self, key, decision, **kwargs):
        def hook(at):
            if at == 'before_commit':
                raise ValueError('interrupted before commit')
        return assess(self, key, decision, **dict(kwargs, _fault_hook=hook))
    capturectl.CaptureLedger.assess = before_commit
try:
    if path == 'capture':
        import portable_producer
        result = portable_producer.process_once(memory, inbox, value['state_dir'], model, value['context'],
                                                _fault=fault)
    else:
        import account_reconciliation
        result = account_reconciliation.process_once(memory, inbox, value['state_dir'], model, value['context'],
            model_policy=models.policy, _fault=None if point == 'staged' else fault)
except (Stop, ConnectionError, ValueError) as stopped:
    result = dict(stopped=type(stopped).__name__)
print(json.dumps(result, default=str))
