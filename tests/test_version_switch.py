"""Switching DMK versions with unfinished worker work: refusal, printed way out, no loss.

The v3.18.1 release code (git a8533d6, the version installed before this one) leaves each
interrupted state through its own process_once (version_switch_support/old_driver.py). Then:

1. The new version's worker refuses to start, printing the way out.
2. That command is run exactly as printed, in a subprocess.
3. The check passes, and the new version works with no loss and no duplicate memory.

The rollback direction is covered too. In every worker subprocess the provider transport is a
fixture (version_switch_support/sitecustomize.py), so no network request is possible. HOME is a
temporary directory.
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import io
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
V3_18_1 = 'a8533d6936fa41c9793a7670149f7f6b616a3aa8'  # the release this version replaces
NEW = 'v9.9.9'


@pytest.fixture(scope='session')
def runtime(tmp_path_factory):
    """runtime/{v3.18.1,v9.9.9}: current is the new version, previous is v3.18.1."""
    root = tmp_path_factory.mktemp('dmk-root') / 'runtime'
    old = root / 'v3.18.1'
    old.mkdir(parents=True)
    archive = subprocess.run(['git', 'archive', '--format=tar', V3_18_1, 'scripts'], cwd=REPO,
                             check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(old, filter='data')
    shutil.copytree(REPO / 'scripts', root / NEW / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
    os.symlink(NEW, root / 'current')
    os.symlink('v3.18.1', root / 'previous')
    return root


def environment(home):
    return dict(PATH=os.environ.get('PATH', '/usr/bin:/bin'), HOME=str(home), PYTHONPATH=str(SUPPORT),
                HMK_TEST_DEEPSEEK_KEY='fixture-key', PYTHONDONTWRITEBYTECODE='1')


def command(argv, home):
    return subprocess.run(argv, env=environment(home), capture_output=True, text=True, timeout=300)


def body(tmp_path, setup, path):  # noqa: F811
    memory, inbox, state, propose, context, calls, _ = setup
    target = None
    if path == 'organization':
        memory, inbox, state, context, original, target = prepare(setup)
    profile = tmp_path / 'worker.json'
    checkpoint(profile, configuration(tmp_path, memory, inbox, state, context))
    home = tmp_path / 'home'
    home.mkdir()
    return dict(memory=memory, inbox=inbox, state=state, context=context, propose=propose,
                profile=profile, home=home, target=target)


def leave(runtime, b, path, point, tag='v3.18.1'):
    result = command([sys.executable, str(SUPPORT / 'old_driver.py'), str(runtime / tag / 'scripts'),
                      str(b['profile']), path, point], b['home'])
    assert result.returncode == 0, result.stderr


def chapters(memory):
    with memory.connect() as con:
        return sorted(r[0] for r in con.execute('SELECT title FROM chapters'))


def new_version_works(b, path):
    """The new version's own writers finish and stay idle; the result is the source once."""
    memory = b['memory']
    for _ in range(3):
        portable_producer.process_once(memory, b['inbox'], b['state'], b['propose'], b['context'])
    assert portable_producer.process_once(memory, b['inbox'], b['state'], b['propose'], b['context'])['state'] == 'idle'
    if path == 'capture':
        assert chapters(memory) == ['Jo']
    else:
        for _ in range(3):
            account_reconciliation.process_once(memory, b['inbox'], b['state'], client([]), b['context'],
                                                model_policy='fixture')
        assert account_reconciliation.process_once(memory, b['inbox'], b['state'], client([]), b['context'],
                                                   model_policy='fixture')['state'] == 'idle'
        row = memory._read_chapter(b['target'])
        assert row['revision'] == 2 and row['support_status'] == 'current'  # reconciled once
        assert chapters(memory).count('Delivery account') == 1


FORWARD = [(path, point, action)
           for path, points in (('capture', ['prepared', 'dispatch_unresolved', 'answered', 'staged',
                                             'committed_not_advanced']),
                                ('organization', ['prepared', 'dispatch_unresolved', 'answered', 'staged',
                                                  'committed_not_advanced']))
           for point in points
           for action in ('finish', 'settle')
           if action == 'settle' or (path, point) in {
               ('capture', 'prepared'), ('capture', 'answered'), ('capture', 'staged'),
               ('capture', 'committed_not_advanced'), ('organization', 'prepared'),
               ('organization', 'answered'), ('organization', 'committed_not_advanced')}]


@pytest.mark.parametrize('path,point,action', FORWARD)
def test_work_begun_on_v3_18_1_is_refused_with_a_way_out_that_works(runtime, setup, tmp_path, path, point, action):  # noqa: F811
    b = body(tmp_path, setup, path)
    leave(runtime, b, path, point)
    new = runtime / NEW / 'scripts' / 'memory_runtime.py'
    before = chapters(b['memory'])
    refused = command([sys.executable, str(new), 'run', '--profile', str(b['profile'])], b['home'])
    assert refused.returncode == 3, refused.stderr
    report = json.loads(refused.stdout)
    [item] = report['items']
    assert (report['state'], item['path'], item['state'], item['begun_here']) == ('refused', path, point, False)
    assert report['message'] in refused.stderr and 'outcome=refused_unfinished_work_of_another_version' in refused.stderr
    # The refusal changed nothing, and canonical memory stays readable (recall is untouched).
    assert chapters(b['memory']) == before and b['memory'].search('delivery Jo') is not None
    offered = {e['action']: e for e in item['exits']}
    assert set(offered) == ({'finish', 'settle'} if action == 'finish' or (path, point) in {
        ('capture', 'prepared'), ('capture', 'answered'), ('capture', 'staged'), ('capture', 'committed_not_advanced'),
        ('organization', 'prepared'), ('organization', 'answered'), ('organization', 'committed_not_advanced')}
        else {'settle'})
    if point == 'dispatch_unresolved':
        assert 'may have been billed' in offered['settle']['note']
    way_out = command(shlex.split(offered[action]['command']), b['home'])
    assert way_out.returncode in {0, 2}, way_out.stderr  # the old worker's run may end pending (index)
    if action == 'settle':
        receipt = json.loads(way_out.stdout)
        assert receipt['state'] == 'settled' and receipt['settled'][0]['state'] == point
        assert receipt['settled'][0]['memory_written'] is False
        if point == 'dispatch_unresolved':
            assert receipt['settled'][0]['second_paid_request_possible'] and receipt['settled'][0]['unresolved_requests']
    clear = command([sys.executable, str(new), 'pending', '--profile', str(b['profile'])], b['home'])
    assert clear.returncode == 0 and json.loads(clear.stdout)['state'] == 'clear', clear.stdout
    new_version_works(b, path)


def test_the_install_check_refuses_the_switch_with_the_same_way_out(runtime, setup, tmp_path, monkeypatch):  # noqa: F811
    """dmk_release select --worker-profile runs the check before switching to this version."""
    b = body(tmp_path, setup, 'organization')
    leave(runtime, b, 'organization', 'staged')
    monkeypatch.setenv('HOME', str(b['home']))
    (runtime / 'current').unlink()
    os.symlink('v3.18.1', runtime / 'current')  # before the switch: v3.18.1 is selected
    try:
        with pytest.raises(dmk_release.ReleaseError, match='organization work at sequence 1 is staged') as refused:
            dmk_release.switch_check(runtime.parent, NEW, [b['profile']])
        settle = next(part for part in str(refused.value).split('Way out: ')[1].split(' OR ') if ' settle ' in part)
        assert command(shlex.split(settle), b['home']).returncode == 0
        dmk_release.switch_check(runtime.parent, NEW, [b['profile']])  # clear: the switch may proceed
    finally:
        (runtime / 'current').unlink()
        os.symlink(NEW, runtime / 'current')
    new_version_works(b, 'organization')


@pytest.mark.parametrize('path', ['capture', 'organization'])
@pytest.mark.parametrize('action', ['finish', 'settle'])
def test_rolling_back_to_v3_18_1_with_work_begun_on_this_version(runtime, setup, tmp_path, monkeypatch, path, action):  # noqa: F811
    """Work this version began is not resumed by v3.18.1. Run directly, v3.18.1 refuses it in
    its own binding check: nothing is written, and the job is kept. The switch back is refused
    with this version's way out. After that, v3.18.1 works with no loss and no duplicate."""
    b = body(tmp_path, setup, path)
    if path == 'capture':
        def stop(at):
            if at == 'before_stage':
                raise RuntimeError('interrupted')
        with pytest.raises(RuntimeError):
            portable_producer.process_once(b['memory'], b['inbox'], b['state'], b['propose'], b['context'], _fault=stop)
        job = b['state'] / 'batch-1.json'
    else:
        from memory_models import Models
        value = json.loads(b['profile'].read_text())  # the worker's own model policy
        policy = Models(value['generation'], value['review'], value['source_scope']).policy
        assert account_reconciliation.process_once(b['memory'], b['inbox'], b['state'], client([]), b['context'],
            model_policy=policy, source_budget_bytes=1)['reason_code'] == 'source_context_budget_exceeded'
        job = b['state'] / 'organization-1.json'
    retained, before = job.read_text(), chapters(b['memory'])
    old = runtime / 'v3.18.1' / 'scripts' / 'memory_runtime.py'
    direct = command([sys.executable, str(old), 'run', '--profile', str(b['profile'])], b['home'])
    assert json.loads(direct.stdout)['phases'][path]['reason_code'] == 'phase_failed', direct.stdout
    assert chapters(b['memory']) == before and job.read_text() == retained
    if path == 'organization':
        assert b['memory']._read_chapter(b['target'])['revision'] == 1
    monkeypatch.setenv('HOME', str(b['home']))
    with pytest.raises(dmk_release.ReleaseError, match='will not switch away') as refused:
        dmk_release.switch_check(runtime.parent, 'v3.18.1', [b['profile']])
    way_out = next(part for part in str(refused.value).split('Way out: ')[1].split(' OR ')
                   if (' run ' in part) == (action == 'finish'))
    assert command(shlex.split(way_out), b['home']).returncode in {0, 2}
    dmk_release.switch_check(runtime.parent, 'v3.18.1', [b['profile']])
    after = command([sys.executable, str(old), 'run', '--profile', str(b['profile'])], b['home'])
    phases = json.loads(after.stdout)['phases']
    assert phases['capture']['state'] in {'idle', 'complete'} and phases['organization']['state'] in {'idle', 'complete'}, after.stdout
    if path == 'capture':
        assert chapters(b['memory']) == ['Jo']
    else:
        assert b['memory']._read_chapter(b['target'])['revision'] == 2
        assert chapters(b['memory']).count('Delivery account') == 1
