"""Versions change only at rest: `dmk_release.py select` checks every configured worker.

The v3.18.1 release code (git a8533d6, the installed version before this one) leaves work
through its own process_once (version_switch_support/old_driver.py). select then refuses the
switch in both directions and touches nothing. It names the version that finishes the work and
that version's ordinary run. That command, run as printed, finishes a finishable item.

Worker subprocesses get a fixture provider transport (version_switch_support/sitecustomize.py),
so no network request is possible. HOME is a temporary directory. The worker profile is found
from a user unit file, not passed in.
"""
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

import account_reconciliation
import dmk_release
import portable_producer
from codex_coordinator import checkpoint
from tests.test_account_reconciliation import client, prepare
from tests.test_memory_runtime import configuration
from tests.test_portable_producer import setup  # noqa: F401

REPO = Path(__file__).resolve().parents[1]
SUPPORT = Path(__file__).with_name('version_switch_support')
V3_18_1 = 'a8533d6936fa41c9793a7670149f7f6b616a3aa8'
NEW = 'v9.9.9'


@pytest.fixture(scope='session')
def runtime(tmp_path_factory):
    root = tmp_path_factory.mktemp('dmk-root') / 'runtime'
    (root / 'v3.18.1').mkdir(parents=True)
    archive = subprocess.run(['git', 'archive', '--format=tar', V3_18_1, 'scripts'], cwd=REPO,
                             check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(root / 'v3.18.1', filter='data')
    shutil.copytree(REPO / 'scripts', root / NEW / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
    return root


def point(runtime, current):
    for name in ('current', 'previous'):
        if (runtime / name).is_symlink():
            (runtime / name).unlink()
    os.symlink(current, runtime / 'current')


def environment(home):
    return dict(PATH=os.environ.get('PATH', '/usr/bin:/bin'), HOME=str(home), PYTHONPATH=str(SUPPORT),
                HMK_TEST_DEEPSEEK_KEY='fixture-key', PYTHONDONTWRITEBYTECODE='1')


def command(argv, home):
    return subprocess.run(argv, env=environment(home), capture_output=True, text=True, timeout=300)


@pytest.fixture
def body(setup, tmp_path, monkeypatch, runtime):  # noqa: F811
    """A worker whose profile a user unit names, as on a real install."""
    memory, inbox, state, propose, context, _, _ = setup
    profile = tmp_path / 'worker.json'
    home = tmp_path / 'home'
    units = home / '.config' / 'systemd' / 'user'
    units.mkdir(parents=True)
    (units / 'hmk-memory-worker.service').write_text(
        '[Service]\nExecStart="%s" "%s" "run" "--profile" "%s"\n'
        % (sys.executable, runtime / 'current' / 'scripts' / 'memory_runtime.py', profile))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(home / '.config'))
    monkeypatch.setattr(dmk_release, 'verify_tree', lambda dest, tag: {'tag': tag})
    b = dict(setup=setup, memory=memory, inbox=inbox, state=state, context=context, propose=propose,
             profile=profile, home=home, runtime=runtime, target=None)

    def write_profile():
        checkpoint(profile, configuration(tmp_path, b['memory'], b['inbox'], b['state'], b['context']))
    write_profile()
    b['write_profile'] = write_profile
    return b


def select(b, tag, **kwargs):
    return dmk_release.select(tag, b['runtime'].parent, **kwargs)


def snapshot(b):
    files = [p for p in sorted(Path(b['state']).rglob('*')) if p.is_file()]
    files += [Path(b['memory'].DB_PATH), Path(b['inbox'].path)]
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def chapters(memory):
    with memory.connect() as con:
        return sorted(r[0] for r in con.execute('SELECT title FROM chapters'))


def leave(b, path, point_):
    if path == 'organization' and b['target'] is None:
        b['memory'], b['inbox'], b['state'], b['context'], _, b['target'] = prepare(b['setup'])
    result = command([sys.executable, str(SUPPORT / 'old_driver.py'), str(b['runtime'] / 'v3.18.1' / 'scripts'),
                      str(b['profile']), path, point_], b['home'])
    assert result.returncode == 0, result.stderr


def refused(b, tag):
    with pytest.raises(dmk_release.ReleaseError) as error:
        select(b, tag)
    return str(error.value)


@pytest.mark.parametrize('path,point_,finishable', [('capture', 'answered', True),
                                                     ('organization', 'answered', True),
                                                     ('organization', 'staged', False)])
def test_pending_v3_18_1_work_refuses_the_switch_both_ways(body, path, point_, finishable):
    b = body
    leave(b, path, point_)
    before = snapshot(b)
    point(b['runtime'], 'v3.18.1')
    forward = refused(b, NEW)
    point(b['runtime'], NEW)
    back = refused(b, 'v3.18.1')
    assert snapshot(b) == before and os.readlink(b['runtime'] / 'current') == NEW  # nothing touched
    finish = shlex.join([sys.executable, str(b['runtime'] / 'v3.18.1' / 'scripts' / 'memory_runtime.py'),
                         'run', '--profile', str(b['profile'])])
    for message in (forward, back):
        assert f'1 {path} item(s)' in message and 'begun by v3.18.0/v3.18.1' in message and finish in message
        assert 'keeps working and stays selected' in message and 'Jo' not in message  # counts, no content
    # The worker of this version refuses the same work with the same check, and recall works.
    start = command([sys.executable, str(b['runtime'] / NEW / 'scripts' / 'memory_runtime.py'), 'run',
                     '--profile', str(b['profile'])], b['home'])
    assert start.returncode == 3 and finish in start.stderr and snapshot(b) == before
    assert b['memory'].search('delivery Jo') is not None
    ran = command(shlex.split(re.search(r'ordinary run: (.+?) — then select again', back).group(1)), b['home'])
    assert ran.returncode in {0, 2}, ran.stderr
    if not finishable:  # v3.18.1 cannot retry its failed organization event: the switch stays refused
        assert 'staged' in refused(b, 'v3.18.1') and os.readlink(b['runtime'] / 'current') == NEW
        return
    assert select(b, 'v3.18.1', check_only=True)['state'] == 'switch_allowed'
    assert os.readlink(b['runtime'] / 'current') == NEW
    point(b['runtime'], 'v3.18.1')
    assert select(b, NEW)['state'] == 'selected'
    if path == 'capture':
        assert chapters(b['memory']) == ['Jo']  # finished once by v3.18.1, not repeated
    else:
        assert b['memory']._read_chapter(b['target'])['revision'] == 2


def test_unknown_pending_work_refuses(body):
    b = body
    with pytest.raises(RuntimeError):
        def stop(at):
            if at == 'before_stage':
                raise RuntimeError('interrupted')
        portable_producer.process_once(b['memory'], b['inbox'], b['state'], b['propose'], b['context'], _fault=stop)
    job = json.loads((b['state'] / 'batch-1.json').read_text())
    checkpoint(b['state'] / 'batch-1.json', dict(job, code_hash='f' * 64))  # a producer this check does not know
    point(b['runtime'], NEW)
    message = refused(b, 'v3.18.1')
    assert 'begun by an unknown version' in message and 'Nothing installed here can finish the unknown work' in message


def test_a_state_directory_of_another_pool_refuses(body, tmp_path):
    b = body
    assert portable_producer.process_once(b['memory'], b['inbox'], b['state'], b['propose'], b['context'])['state'] == 'complete'
    other = tmp_path / 'other.db'
    shutil.copy(b['memory'].DB_PATH, other)
    value = json.loads(b['profile'].read_text())
    checkpoint(b['profile'], dict(value, database=str(other)))
    point(b['runtime'], NEW)
    assert 'another pool' in refused(b, 'v3.18.1')


def test_at_rest_the_switch_and_the_way_back_pass_before_and_after_a_complete_write(body):
    b = body
    point(b['runtime'], 'v3.18.1')
    assert select(b, NEW)['state'] == 'selected'
    assert select(b, 'v3.18.1')['state'] == 'selected'
    assert select(b, NEW)['state'] == 'selected'
    result = portable_producer.process_once(b['memory'], b['inbox'], b['state'], b['propose'], b['context'])
    assert result['state'] == 'complete' and chapters(b['memory']) == ['Jo']
    b['memory'], b['inbox'], b['state'], b['context'], _, b['target'] = prepare(b['setup'])
    assert account_reconciliation.process_once(b['memory'], b['inbox'], b['state'], client([]), b['context'],
                                               model_policy='fixture')['state'] == 'complete'
    assert select(b, 'v3.18.1', check_only=True)['state'] == 'switch_allowed'
    assert select(b, 'v3.18.1')['state'] == 'selected'
    assert select(b, NEW)['state'] == 'selected'
