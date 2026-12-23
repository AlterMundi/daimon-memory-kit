"""Unknown is not absent, by construction: worker and set-aside state files are read only through
portable_producer.read_state. A scan of each module's source fails on any other read of them."""
import ast
import re
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
MODULES = ('state_files', 'portable_producer', 'memory_worker', 'memory_runtime', 'snapshot_store', 'embedding_space',
           'session_harvest')
STATE = re.compile(r"(?<![-\w])index\.json|capture-head\.json|\bHEAD\b|batch-\{[^}]*\}\.json|batch-\d+\.json"
                   r"|source-group-after-|set-aside\.json|embedding(-organization)?-index\.json|worker-status\.json")
ACCESS = {'read_text', 'read_bytes', 'exists', 'is_file', 'stat', 'open', 'load'}  # file access, not parsing


def state_reads(source):
    tree = ast.parse(source)
    found = []
    for scope in ast.walk(tree):
        if not isinstance(scope, (ast.FunctionDef, ast.Module)) or getattr(scope, 'name', '') == 'read_state':
            continue
        nodes = list(ast.walk(scope)) if isinstance(scope, ast.FunctionDef) else \
            [n for stmt in scope.body if not isinstance(stmt, (ast.FunctionDef, ast.ClassDef)) for n in ast.walk(stmt)]
        names = set()
        for _ in range(3):  # names bound to a state path, directly or through another such name
            for n in nodes:
                value, targets = (n.value, n.targets) if isinstance(n, ast.Assign) else \
                    (n.iter, [n.target]) if isinstance(n, (ast.For, ast.comprehension)) else (None, [])
                if value is None:
                    continue
                if STATE.search(ast.get_source_segment(source, value) or '') or \
                        {x.id for x in ast.walk(value) if isinstance(x, ast.Name)} & names:
                    names |= {x.id for t in targets for x in ast.walk(t) if isinstance(x, ast.Name)}
        for n in nodes:
            if not isinstance(n, ast.Call):
                continue
            func = n.func
            attr = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if attr not in ACCESS:
                continue
            operands = ([func.value] if isinstance(func, ast.Attribute) else []) + list(n.args)
            text = ' '.join(ast.get_source_segment(source, o) or '' for o in operands)
            used = {x.id for o in operands for x in ast.walk(o) if isinstance(x, ast.Name)}
            if STATE.search(text) or used & names:
                found.append((n.lineno, ast.get_source_segment(source, n)))
    return sorted(set(found))


@pytest.mark.parametrize('module', MODULES)
def test_no_state_file_is_read_outside_read_state(module):
    assert state_reads((SCRIPTS / f'{module}.py').read_text()) == []


def test_the_scan_catches_a_direct_read():
    source = "def f(state):\n    path = state/'set-aside.json'\n    return path.read_text()\n"
    assert state_reads(source) == [(3, 'path.read_text()')]
