"""Versions change only at rest: `dmk_release.py select` checks every configured worker.

The v3.18.1 release code (git a8533d6, the installed version before this one) leaves work
through its own process_once (version_switch_support/old_driver.py). select then refuses the
switch in both directions and touches nothing. It names the version that finishes the work and
that version's ordinary run. That command, run as printed, finishes a finishable item.

Worker subprocesses get a fixture provider transport (version_switch_support/sitecustomize.py),
so no network request is possible. HOME is a temporary directory. The worker profile is found
from the effective ExecStart the user's service manager reports (a fixture service manager,
tests/version_switch_support/fake_busctl.py), not passed in.
"""
import gc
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

import version_switch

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
    # What is tested is the switch between two releases that share a store. A v3 store is never continued by
    # v4 (docs/dmk-naming.md), so the earlier release speaks today's names here.
    former = 'h' + 'mk'
    for path in (root / 'v3.18.1' / 'scripts').iterdir():
        text = path.read_text()
        path.write_text(text.replace(former, 'dmk').replace(former.upper(), 'DMK'))
    shutil.copytree(REPO / 'scripts', root / NEW / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
    # The new release knows the earlier one by the hash of its code, which those names changed.
    code = 'import portable_producer; print(portable_producer._code_hash())'
    fingerprint = subprocess.run([sys.executable, '-B', '-c', code], cwd=root / 'v3.18.1' / 'scripts', check=True,
                                 capture_output=True, text=True).stdout.strip()
    module = root / NEW / 'scripts' / 'version_switch.py'
    module.write_text(module.read_text().replace(version_switch.V3_18_CAPTURE, fingerprint))
    return root


def point(runtime, current):
    for name in ('current', 'previous'):
        if (runtime / name).is_symlink():
            (runtime / name).unlink()
    os.symlink(current, runtime / 'current')


def environment(home):
    return dict(PATH=os.environ.get('PATH', '/usr/bin:/bin'), HOME=str(home), PYTHONPATH=str(SUPPORT),
                DMK_TEST_DEEPSEEK_KEY='fixture-key', PYTHONDONTWRITEBYTECODE='1')


def command(argv, home):
    return subprocess.run(argv, env=environment(home), capture_output=True, text=True, timeout=300)


def worker(runtime, profile, flag='--profile'):
    """A worker's effective ExecStart, as systemd reports it (drop-ins applied, %h expanded)."""
    script = str(runtime / 'current' / 'scripts' / 'memory_runtime.py')
    return [sys.executable, '-B', script, 'run', *([f'--profile={profile}'] if flag == '=' else [flag, str(profile)])]


@pytest.fixture
def body(setup, tmp_path, monkeypatch, runtime, systemd_units):  # noqa: F811
    """A worker whose profile a user service names, as on a real install."""
    memory, inbox, state, propose, context, _, _ = setup
    profile = tmp_path / 'worker.json'
    home = tmp_path / 'home'
    home.mkdir()
    systemd_units({'dmk-memory-worker.service': [worker(runtime, profile)]})
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(dmk_release, 'verify_tree', lambda dest, tag: {'tag': tag})
    b = dict(setup=setup, memory=memory, inbox=inbox, state=state, context=context, propose=propose,
             profile=profile, home=home, runtime=runtime, target=None, units=systemd_units)

    def write_profile():
        checkpoint(profile, configuration(tmp_path, b['memory'], b['inbox'], b['state'], b['context']))
    write_profile()
    b['write_profile'] = write_profile
    return b


def select(b, tag, **kwargs):
    gc.collect()  # the writers of this process are done: close their connections, as at rest
    return dmk_release.select(tag, b['runtime'].parent, **kwargs)


def snapshot(b):
    gc.collect()  # close this process's finished connections first (that checkpoints their WAL)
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


def refused(b, tag, **kwargs):
    with pytest.raises(dmk_release.ReleaseError) as error:
        select(b, tag, **kwargs)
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
        origin = 'begun by v3.18.0/v3.18.1' if path == 'capture' else 'legacy (origin not recorded)'
        assert f'1 {path} item(s)' in message and origin in message and finish in message
        assert 'keeps working and stays selected' in message and 'Jo' not in message  # counts, no content
    # The worker of this version refuses the same work with the same check, and recall works.
    start = command([sys.executable, str(b['runtime'] / NEW / 'scripts' / 'memory_runtime.py'), 'run',
                     '--profile', str(b['profile'])], b['home'])
    assert start.returncode == 3 and finish in start.stderr and snapshot(b) == before
    assert b['memory'].search('delivery Jo') is not None
    ran = command(shlex.split(re.search(r'ordinary run: (.+?) — ', back).group(1)), b['home'])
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


def interrupt(memory, inbox, state, propose, context):
    """This version's capture, stopped after the model answered and before staging."""
    def stop(at):
        if at == 'before_stage':
            raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError):
        portable_producer.process_once(memory, inbox, state, propose, context, _fault=stop)


def test_unknown_pending_work_refuses(body):
    b = body
    interrupt(b['memory'], b['inbox'], b['state'], b['propose'], b['context'])
    job = json.loads((b['state'] / 'batch-1.json').read_text())
    checkpoint(b['state'] / 'batch-1.json', dict(job, code_hash='f' * 64))  # a producer this check does not know
    point(b['runtime'], NEW)
    message = refused(b, 'v3.18.1')
    assert 'of unknown origin, incompatible' in message and 'Nothing installed here is known to finish' in message


@pytest.mark.parametrize('discovery', ['--profile PATH', '--profile=PATH', 'explicit only'])
def test_the_same_pending_work_refuses_both_ways_however_the_worker_is_named(body, discovery):
    b = body
    leave(b, 'capture', 'answered')
    if discovery == '--profile=PATH':
        b['units']({'dmk-memory-worker.service': [worker(b['runtime'], b['profile'], '=')]})
    explicit = {}
    if discovery == 'explicit only':  # no unit names this worker; an explicit profile adds it
        b['units']({'unrelated.service': [['/bin/sh', '-c', 'echo "unterminated \\']]})
        explicit = dict(worker_profiles_=[b['profile']])
    pending = '1 capture item(s) unfinished, begun by v3.18.0/v3.18.1'
    point(b['runtime'], 'v3.18.1')
    assert pending in refused(b, NEW, **explicit)
    point(b['runtime'], NEW)
    assert pending in refused(b, 'v3.18.1', **explicit)
    assert os.readlink(b['runtime'] / 'current') == NEW


def test_discovery_reads_the_effective_command_and_refuses_what_it_cannot_resolve(systemd_units, tmp_path):
    root = tmp_path / 'dmk'
    script = str(root / 'runtime' / 'current' / 'scripts' / 'memory_runtime.py')
    profile, other = tmp_path / 'worker #1.json', tmp_path / 'other.json'
    profile.write_text('{}')
    other.write_text('{}')
    systemd_units({
        'a-worker.service': [['/usr/bin/python3', '-B', script, 'run', f'--profile={profile}']],
        'b-unrelated.service': [['/bin/sh', '-c', 'echo "unterminated \\']],  # never parsed as a shell line
        'c-status.service': [['/usr/bin/python3', script, 'status', '--profile', str(other)]],
        'd-elsewhere.service': [['/usr/bin/python3', '/opt/x/scripts/memory_runtime.py', 'run', '--profile', str(other)]]})
    assert dmk_release.worker_profiles(root) == {profile: 'a-worker.service'}
    for argv, reason in ((['${DMK_ROOT}/runtime/current/scripts/memory_runtime.py', 'run', '--profile', str(profile)],
                          'memory_runtime.py path is not an absolute path'),
                         (['scripts/memory_runtime.py', 'run', '--profile', str(profile)], 'memory_runtime.py path'),
                         ([script, 'run', '--profile', '$PROFILE'], 'the profile is not an absolute path'),
                         ([script, 'run'], 'no single --profile'),
                         ([script, 'run', '--profile', str(tmp_path / 'gone.json')], 'does not exist')):
        systemd_units({'a-worker.service': [['/usr/bin/python3', *argv]]})
        with pytest.raises(dmk_release.ReleaseError, match=f'a-worker.service .*{reason}'):
            dmk_release.worker_profiles(root)
    systemd_units(unreachable=True)
    with pytest.raises(dmk_release.ReleaseError, match='could not ask the user.s service manager'):
        dmk_release.worker_profiles(root)


def test_a_worker_pinned_to_a_tag_is_not_switched_and_a_link_is_not_a_pin(systemd_units, tmp_path):
    root = tmp_path / 'dmk'
    runtime = root / 'runtime'
    for tag in ('v3.24.0', 'v4.0.0'):
        (runtime / tag / 'scripts').mkdir(parents=True)
        (runtime / tag / 'scripts/memory_runtime.py').write_text('')
    (runtime / 'current').symlink_to('v4.0.0')
    (runtime / 'v9.9.9').symlink_to('v4.0.0')  # named like a tag, and a link
    profile = tmp_path / 'worker.json'
    profile.write_text('{}')

    def found(where):
        script = str(runtime / where / 'scripts/memory_runtime.py')
        systemd_units({'w.service': [['/usr/bin/python3', script, 'run', '--profile', str(profile)]]})
        return dmk_release.worker_profiles(root)
    assert found('v3.24.0') == {}
    for where in ('current', 'v9.9.9', 'v3.24.0/../current'):
        assert found(where) == {profile: 'w.service'}, where


@pytest.mark.parametrize('case,reason', [
    ('null job', '1 capture item(s) unknown, of unknown origin'),
    ('job beyond the cursor', 'unexplained capture work beyond the next sequence'),
    ('malformed job', 'the capture job is not valid JSON'),
    ('unreadable job', 'the capture job could not be read'),
    ('null cursor', 'the capture cursor is malformed'),
    ('cursor without after', 'the capture cursor is malformed'),
    ('cursor with null after', 'the capture cursor is malformed'),
    ('job named outside a sequence', 'a capture job file is named outside any sequence'),
    ('history neither complete nor committed', 'a capture job at or before the cursor is neither complete')])
def test_present_but_unrecognized_work_is_never_absence(body, case, reason):
    b = body
    state, job = b['state'], b['state'] / 'batch-1.json'
    if case.startswith('history') or case.startswith('cursor'):
        assert portable_producer.process_once(b['memory'], b['inbox'], state, b['propose'], b['context'])['state'] == 'complete'
        job.write_text(json.dumps(dict(json.loads(job.read_text()), state='prepared')))
        con = b['memory'].connect()  # and the pool holds no committed event for it
        with con:
            con.execute('DELETE FROM capture_events')
        con.close()
    else:
        interrupt(b['memory'], b['inbox'], state, b['propose'], b['context'])
    if case == 'null job':
        job.write_text('null')
    elif case == 'job beyond the cursor':  # batch-2.json with no batch-1.json and no cursor
        job.rename(state / 'batch-2.json')
    elif case == 'malformed job':
        job.write_text('{')
    elif case == 'unreadable job':
        job.unlink()
        job.mkdir()
    elif case == 'null cursor':
        (state / 'index.json').write_text('null')
    elif case.startswith('cursor'):  # the cursor of a completed capture; jobs, receipts, owner untouched
        index = json.loads((state / 'index.json').read_text())
        if case == 'cursor without after':
            del index['after']
        else:
            index['after'] = None
        (state / 'index.json').write_text(json.dumps(index))
        with pytest.raises(portable_producer.StateUnreadable, match='index.json'):  # the writer's own reader agrees
            portable_producer.process_once(b['memory'], b['inbox'], state, b['propose'], b['context'])
    elif case == 'job named outside a sequence':
        job.rename(state / 'batch-01.json')
    point(b['runtime'], NEW)
    message = refused(b, 'v3.18.1')
    assert reason in message and 'Jo' not in message


def test_completed_history_and_retained_evidence_are_not_pending(body):
    b = body
    assert portable_producer.process_once(b['memory'], b['inbox'], b['state'], b['propose'], b['context'])['state'] == 'complete'
    for name in ('batch-1-superseded-0.json', 'organization-1-superseded-0.json', 'source-group-after-1.json',
                 'batch-1-title-conflict-0.json'):
        (b['state'] / name).write_text('null')
    (b['state'] / 'batch-1-title-repair-0').mkdir()
    index = json.loads((b['state'] / 'index.json').read_text())  # a partial source window: after behind sequence
    (b['state'] / 'index.json').write_text(json.dumps(dict(index, after=0, window_group='0' * 64,
                                                            window_progress={'source': 1})))
    point(b['runtime'], NEW)
    assert select(b, 'v3.18.1', check_only=True)['state'] == 'switch_allowed'


@pytest.mark.parametrize('writers_open', [False, True])
def test_the_check_never_writes_even_with_odd_paths(tmp_path, monkeypatch, writers_open):
    """'#', '?', '%' and spaces stay part of each name. No database content, job or cursor
    changes; SQLite's own -wal and -shm may appear, as with any reader."""
    import gc
    import importlib.util
    import sqlite3
    import version_switch
    from capture_inbox import Inbox
    base = tmp_path / 'odd #?% dir'
    monkeypatch.setenv('DMK_AGENT_MEMORY_BASE', str(base / 'canon'))
    monkeypatch.setenv('DMK_DB_PATH', str(base / 'canon' / 'library #1?%.db'))
    spec = importlib.util.spec_from_file_location('odd_memory', REPO / 'scripts' / 'memoryctl.py')
    memory = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(memory)
    memory.init_db()
    context = {'subject': 'fixture:ilex', 'source_instance': 'fixture:desk'}
    inbox = Inbox(base / 'capture#old ?%.sqlite', context)
    inbox.observe('session-a', {'hook_event_name': 'Stop'}, (json.dumps({'type': 'response_item', 'payload': {
        'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Jo taught a clamp.'}]}}) + '\n').encode())

    def propose(request, path):
        sources = json.loads(request['messages'][1]['content'])['sources']
        return {'selection': dict(outcome='applied', reason='Significant encounter', links=[], records=[dict(
            key='jo', operation='add', shelf='episodes', title='Jo', source_ids=[sources[0]['id']], kind='experience',
            why_durable='it shapes the shared story')]), 'dispatch': {'model': 'fixture', 'calls': 1}}
    state = base / 'producer #?%'
    interrupt(memory, inbox, state, propose, context)
    value = dict(database=str(memory.DB_PATH), inbox=str(inbox.path), state_dir=str(state))
    gc.collect()  # at rest: the writers' connections are closed, and with them -wal and -shm
    held = [sqlite3.connect(p) for p in (memory.DB_PATH, inbox.path)] if writers_open else []
    for con in held:  # a writer holding each file open keeps its -wal and -shm
        con.execute('SELECT count(*) FROM sqlite_master').fetchone()

    def files():  # every name and every file's bytes, SQLite's -wal and -shm aside
        return {str(p.relative_to(tmp_path)): None if p.is_dir() else
                hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(tmp_path.rglob('*'))
                if not p.name.endswith(('-wal', '-shm'))}
    before = files()
    assert any(p.name.endswith('-wal') for p in tmp_path.rglob('*')) is writers_open
    items, problems = version_switch.pending(value)
    assert files() == before
    assert (items, problems) == ([dict(path='capture', sequence=1, state='unfinished', version='this')], [])
    for con in held:
        con.close()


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


def test_a_running_writer_refuses_and_the_locks_cover_the_whole_switch(body, monkeypatch):
    """SabioAstra's first timing case: v3.18.1's producer answered between the check's listing and
    its inbox read, and the check said clear. select now holds the writer locks from discovery
    through the switch of the link, so that producer cannot start; a held lock refuses."""
    import fcntl
    b = body
    point(b['runtime'], 'v3.18.1')
    inbox = json.loads(b['profile'].read_text())['inbox']
    with open(inbox + '.worker.lock', 'a+b') as running:
        fcntl.flock(running, fcntl.LOCK_EX | fcntl.LOCK_NB)
        message = refused(b, NEW)
    assert 'a writer is running' in message and 'systemctl --user stop dmk-memory-worker.service first' in message
    check, point_link = dmk_release.switch_check, dmk_release._point
    seen = []

    def during_check(*args):
        late = command([sys.executable, str(SUPPORT / 'old_driver.py'), str(b['runtime'] / 'v3.18.1' / 'scripts'),
                        str(b['profile']), 'capture', 'answered'], b['home'])
        seen.append(late.returncode)
        return check(*args)

    def during_switch(runtime, name, tag):
        for suffix in ('.worker.lock', '.producer.lock'):
            with open(inbox + suffix, 'a+b') as lock, pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        point_link(runtime, name, tag)
    monkeypatch.setattr(dmk_release, 'switch_check', during_check)
    monkeypatch.setattr(dmk_release, '_point', during_switch)
    assert select(b, NEW)['state'] == 'selected'
    assert seen and seen[0] != 0 and not (b['state'] / 'batch-1.json').exists()  # the producer could not start


def start(b):
    """This version's worker, started as its unit starts it."""
    return command([sys.executable, str(b['runtime'] / NEW / 'scripts' / 'memory_runtime.py'), 'run',
                    '--profile', str(b['profile'])], b['home'])


@pytest.mark.parametrize('reader', ['closed', 'open'])
def test_an_ordinary_reader_never_blocks_the_switch_or_the_worker(body, reader):
    """SabioAstra's regression: a read_scope (as deep recall reads) leaves an empty -wal after it
    closes, or holds the pool open during the check. Neither is a writer: the switch passes both
    ways and the worker starts."""
    b = body
    assert portable_producer.process_once(b['memory'], b['inbox'], b['state'], b['propose'], b['context'])['state'] == 'complete'
    gc.collect()
    scope = b['memory'].read_scope(b['memory'].DB_PATH)
    scope.__enter__()
    assert b['memory'].connect().execute('SELECT count(*) FROM chapters').fetchone()[0] == 1
    if reader == 'closed':
        scope.__exit__(None, None, None)
    gc.collect()
    assert Path(str(b['memory'].DB_PATH) + '-wal').exists()
    point(b['runtime'], NEW)
    assert select(b, 'v3.18.1', check_only=True)['state'] == 'switch_allowed'
    assert select(b, 'v3.18.1')['state'] == 'selected'
    assert select(b, NEW)['state'] == 'selected'
    started = start(b)
    assert started.returncode != 3 and 'only at rest' not in started.stderr, started.stderr
    if reader == 'open':
        scope.__exit__(None, None, None)


def test_pending_work_committed_in_the_wal_is_seen(body):
    """A staged event still in the WAL (not checkpointed) refuses: the check reads through it."""
    b = body
    keep = b['memory'].connect()  # a connection held open keeps the commit in the WAL
    keep.execute('SELECT count(*) FROM chapters').fetchone()

    def staged(at):
        if at == 'after_stage':
            raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError):
        portable_producer.process_once(b['memory'], b['inbox'], b['state'], b['propose'], b['context'], _fault=staged)
    assert Path(str(b['memory'].DB_PATH) + '-wal').stat().st_size > 0
    point(b['runtime'], NEW)
    assert '1 capture item(s) staged, begun by this version' in refused(b, 'v3.18.1')
    assert start(b).returncode != 3  # its own work: the worker of this version resumes it
    keep.close()
