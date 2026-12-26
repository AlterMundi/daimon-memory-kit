"""What was written under the former name: read, converted once, and exchanged with v3.24.0."""
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import codex_projection  # noqa: E402
import daimon_projection  # noqa: E402
import legacy_convert as convert  # noqa: E402
from legacy_names import NATIVE_ARTIFACT  # noqa: E402
from portable_capture import codex_sources  # noqa: E402

V3_24_0 = '3474734ed64a79863f2f95eacfbede37dcb33c28'  # the last release of the former name


@pytest.fixture(scope='session')
def old(tmp_path_factory):
    """The scripts of v3.24.0, from this repository's history."""
    archive = subprocess.run(['git', 'archive', '--format=tar', V3_24_0, 'scripts', 'schemas'], cwd=ROOT, capture_output=True)
    if archive.returncode:
        if os.environ.get('CI'):
            pytest.fail('v3.24.0 is not in this checkout: fetch the whole history')
        pytest.skip('v3.24.0 is not in this checkout')
    root = tmp_path_factory.mktemp('v3240')
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(root, filter='data')
    return root / 'scripts'


def variables(base, *prefixes):
    keep = {k: v for k, v in os.environ.items() if not k.startswith(('HMK_', 'DMK_', 'HERMES_', 'AGENT_MEMORY'))}
    for prefix in prefixes:
        keep.update({f'{prefix}AGENT_MEMORY_BASE': str(base), f'{prefix}DB_PATH': str(base / 'library.db')})
    return dict(keep, PYTHONDONTWRITEBYTECODE='1')


def call(scripts, base, *args, prefixes=('HMK_', 'DMK_')):
    return subprocess.run([sys.executable, '-B', str(scripts / 'memoryctl.py'), *args],
                          env=variables(base, *prefixes), capture_output=True, text=True, timeout=120)


def told(done):
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def run(scripts, base, code, *args):
    done = subprocess.run([sys.executable, '-B', '-c', code, *map(str, args)], text=True, capture_output=True,
                          env=dict(variables(base, 'HMK_', 'DMK_'), PYTHONPATH=str(scripts)), timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# --- Reading ---------------------------------------------------------------------------------

@pytest.mark.parametrize('name', ['dmk_recall', 'mcp__dmk__dmk_recall', 'hmk_recall', 'mcp__hmk__hmk_recall',
                                  'mcp__hmk__dmk_recall'])
def test_a_recall_of_any_time_is_never_taken_for_something_lived(name):
    raw = (json.dumps(dict(type='response_item', payload=dict(
        type='function_call', call_id='r', name=name, arguments='{}'))) + '\n').encode()
    assert codex_sources(raw, source='fixture')['sources'][0]['status'] == 'earlier_context'


def test_an_old_learning_artifact_is_read_and_a_new_one_has_the_new_name():
    fields = dict(source_instance='body', subject='being', source_event_id='event')
    before = codex_projection.learning_bundle({'a.md': b'x'}, **fields, schema=NATIVE_ARTIFACT)
    now = codex_projection.learning_bundle({'a.md': b'x'}, **fields)
    assert codex_projection.restore_learning(before) == codex_projection.restore_learning(now) == {'a.md': b'x'}
    assert now['schema'] == 'dmk.native-learning-artifact/v1' and now['artifact_id'] != before['artifact_id']
    with pytest.raises(ValueError, match='integrity'):
        codex_projection.restore_learning(dict(before, schema='other/v1'))


# --- Lists and bindings ----------------------------------------------------------------------

LIST = {'servers': [{'name': 'dmk', 'command': '/usr/bin/env',
                     'args': ['HMK_DB_PATH=/pool/library.db', 'HMK_ENV_FILE=/x/.env', 'python', 'dmk_mcp.py'],
                     'tools': ['dmk_recall', 'hmk_recall'], 'env': {'HMK_WORKSPACE_ROOT': '/w'}}]}


def written(path, value):
    path.write_text(value if isinstance(value, str) else json.dumps(value))
    path.chmod(0o600)
    return path


def test_a_list_gets_both_names_then_only_the_new_one_and_can_go_back(tmp_path):
    path = written(tmp_path / 'mcp-servers.json', LIST)
    original = path.read_bytes()
    assert convert.main(['lists', str(path)]) == 0 and path.read_bytes() == original  # says, does not do
    assert convert.main(['lists', '--apply', str(path)]) == 0
    both = path.read_bytes()
    server = json.loads(both)['servers'][0]
    assert server['args'][:4] == ['HMK_DB_PATH=/pool/library.db', 'DMK_DB_PATH=/pool/library.db',
                                  'HMK_ENV_FILE=/x/.env', 'DMK_ENV_FILE=/x/.env']
    assert server['env'] == {'HMK_WORKSPACE_ROOT': '/w', 'DMK_WORKSPACE_ROOT': '/w'}
    assert convert.main(['lists', '--apply', str(path)]) == 0 and path.read_bytes() == both  # once
    assert convert.main(['lists', '--drop', '--apply', str(path)]) == 0
    server = json.loads(path.read_text())['servers'][0]
    assert server['args'] == ['DMK_DB_PATH=/pool/library.db', 'DMK_ENV_FILE=/x/.env', 'python', 'dmk_mcp.py']
    assert server['tools'] == ['dmk_recall'] and server['env'] == {'DMK_WORKSPACE_ROOT': '/w'}
    assert b'hmk' not in path.read_bytes().lower() and path.stat().st_mode & 0o777 == 0o600
    assert convert.main(['restore', '--drop', '--apply', str(path)]) == 0 and path.read_bytes() == both
    assert convert.main(['restore', '--apply', str(path)]) == 0 and path.read_bytes() == original


def test_the_commands_that_sessions_were_recorded_with_stay_word_for_word(tmp_path):
    path = tmp_path / 'profile.json'
    earlier = [['/usr/bin/env', 'HMK_DB_PATH=/x', 'python3', '/v3/dmk_mcp.py']]
    path.write_text(json.dumps(dict(
        sharedDmk=dict(command=['/usr/bin/env', 'HMK_DB_PATH=/x', 'python3', '/v4/dmk_mcp.py']), dmkResumeCommands=earlier)))
    path.chmod(0o600)
    for argv, names in ((['lists'], ['HMK_DB_PATH=/x', 'DMK_DB_PATH=/x']), (['lists', '--drop'], ['DMK_DB_PATH=/x'])):
        assert convert.main([*argv, '--apply', str(path)]) == 0
        value = json.loads(path.read_text())
        assert value['dmkResumeCommands'] == earlier
        assert value['sharedDmk']['command'][1:-2] == names


def test_an_env_file_and_a_wrapper_are_converted_by_line(tmp_path):
    path = written(tmp_path / 'dmk', "#!/bin/sh\nexport HMK_DB_PATH='/a b/library.db'\nHMK_X=1\nexec run \"$@\"\n")
    assert convert.main(['lists', '--apply', str(path)]) == 0
    assert path.read_text().count('DMK_') == 2 and path.read_text().count('HMK_') == 2
    assert convert.main(['lists', '--drop', '--apply', str(path)]) == 0
    assert path.read_text() == "#!/bin/sh\nexport DMK_DB_PATH='/a b/library.db'\nDMK_X=1\nexec run \"$@\"\n"


def test_nothing_is_dropped_that_the_new_name_does_not_say(tmp_path, capsys):
    good = written(tmp_path / 'good.json', {'env': {'HMK_X': '1', 'DMK_X': '1'}})
    for bad in ({'env': {'HMK_X': '1'}}, {'env': {'HMK_X': '1', 'DMK_X': '2'}}, {'args': ['HMK_X=1', 'DMK_X=2']}):
        path = written(tmp_path / 'bad.json', bad)
        before = good.read_bytes(), path.read_bytes()
        assert convert.main(['lists', '--drop', '--apply', str(good), str(path)]) == 2
        assert (good.read_bytes(), path.read_bytes()) == before
    assert 'HMK_X' in capsys.readouterr().err


def test_a_binding_changes_only_its_schema(tmp_path, old):
    from dmk_mcp import load_binding
    value = dict(schema='hmk.deep-recall.binding/v1', being_ref='being', body_ref='body', retrieval='hybrid',
                 pools=[dict(name='main', database='/pool/library.db')])
    path = written(tmp_path / 'binding.json', value)
    with pytest.raises(ValueError, match='binding required'):
        load_binding(path)
    assert convert.main(['bindings', '--apply', str(path)]) == 0
    assert load_binding(path) == dict(value, schema='dmk.deep-recall.binding/v1')
    assert convert.main(['restore', '--apply', str(path)]) == 0 and json.loads(path.read_text()) == value
    assert convert.main(['bindings', str(written(tmp_path / 'other.json', {'schema': 'x'}))]) == 2


def test_a_file_that_others_can_write_is_refused(tmp_path):
    path = written(tmp_path / 'list.json', LIST)
    path.chmod(0o666)
    assert convert.main(['lists', '--apply', str(path)]) == 2 and json.loads(path.read_text()) == LIST


# --- One pool, two releases --------------------------------------------------------------------

def test_both_releases_write_one_pool_and_the_wrong_name_writes_nothing(tmp_path, old):
    base = tmp_path / 'pool'
    base.mkdir()
    assert call(old, base, 'init').returncode == 0
    one = told(call(old, base, 'add-text', '--create-only', '--shelf', 'library', '--title', 'one', '--raw', 'by the old release'))
    # A list with both names serves whichever release `current` selects.
    two = told(call(SCRIPTS, base, 'add-text', '--create-only', '--shelf', 'library', '--title', 'two', '--raw', 'by the new release'))
    told(call(SCRIPTS, base, 'update', '--record-uid', one['record_uid'], '--if-revision', str(one['revision']),
              '--raw', 'corrected by the new release'))
    told(call(old, base, 'update', '--record-uid', two['record_uid'], '--if-revision', str(two['revision']),
              '--raw', 'corrected by the old release'))
    with sqlite3.connect(base / 'library.db') as con:
        assert con.execute('SELECT count(*) FROM chapters').fetchone()[0] == 2
    # A process that has only the old names is refused by the new release, never sent to another pool.
    refused = call(SCRIPTS, base, 'add-text', '--create-only', '--shelf', 'library', '--title', 'three', '--raw', 'x', prefixes=('HMK_',))
    assert refused.returncode == 2 and 'DMK_AGENT_MEMORY_BASE' in refused.stderr
    with sqlite3.connect(base / 'library.db') as con:
        assert con.execute('SELECT count(*) FROM chapters').fetchone()[0] == 2


# --- Exchange between beings and bodies on different releases -----------------------------------

EXCHANGE = '''
import json, sys
import memoryctl as memory, same_being_sync as sync
action, body, path, operation = sys.argv[1:]
owner = dict(being_ref="same-being", body_ref=body, embodiment_id="embodiment:"+body,
             incarnation_id="incarnation:"+body, pool_lineage="native-"+body)
if action == "export":
    packet = sync.export(memory.DB_PATH, owner)
    open(path, "w").write(json.dumps(packet)); print(json.dumps(len(packet["records"])))
elif action == "apply":
    result = sync.apply(memory, json.load(open(path)), owner, operation_id=operation); print(json.dumps(result))
else:
    with memory.connect() as con:
        rows = [sync.record(con, r[0]) for r in con.execute("select id from chapters order by id")]
        history = [sorted({h["raw"] for h in memory.history(r["id"])}) for r in rows]
    print(json.dumps([[r["title"], r["raw"], r["source_metadata_json"], n] for r, n in zip(rows, history)]))
'''


@pytest.mark.parametrize('first', ['old', 'new'])
def test_records_go_both_ways_between_releases_once_and_whole(tmp_path, old, first):
    side = {'a': old, 'b': SCRIPTS} if first == 'old' else {'a': SCRIPTS, 'b': old}
    base = {name: tmp_path / name for name in side}
    for name in side:
        base[name].mkdir()
        assert call(side[name], base[name], 'init').returncode == 0
    metadata = json.dumps(dict(source_instance='body:a', selection_version='hmk-portable-blocks/v1:' + '0' * 64))
    seed = 'import json,sys,memoryctl as m\ni=m.add_text("episodes","lived","first words",metadata=json.loads(sys.argv[1]))\n' \
           'm.update_chapter(i,content="corrected words")\nprint(json.dumps(i))'
    run(side['a'], base['a'], seed, metadata)
    before = run(side['a'], base['a'], EXCHANGE, 'rows', 'a', '-', '-')
    packet = tmp_path / 'ab.json'
    assert run(side['a'], base['a'], EXCHANGE, 'export', 'a', packet, '-') == 1
    assert run(side['b'], base['b'], EXCHANGE, 'apply', 'b', packet, 'one')['imported'] == 1
    received = run(side['b'], base['b'], EXCHANGE, 'rows', 'b', '-', '-')
    assert [row[1] for row in received] == ['corrected words'] and before[0][3] == ['first words'] and 'first words' in received[0][3]
    assert json.loads(received[0][2])['selection_version'].startswith('hmk-portable-blocks/v1:')  # not rewritten
    assert run(side['b'], base['b'], EXCHANGE, 'apply', 'b', packet, 'again')['imported'] == 0
    # And back, with something of its own: the first record is recognised, not written twice.
    run(side['b'], base['b'], seed.replace('"lived"', '"answered"'), '{}')
    back = tmp_path / 'ba.json'
    assert run(side['b'], base['b'], EXCHANGE, 'export', 'b', back, '-') == 2
    result = run(side['a'], base['a'], EXCHANGE, 'apply', 'a', back, 'back')
    assert result['imported'] == 1
    assert sorted(row[0].split(' ')[-1] for row in run(side['a'], base['a'], EXCHANGE, 'rows', 'a', '-', '-')) == ['answered', 'lived']


# --- Projections -------------------------------------------------------------------------------

def seed_projection(old, base):
    """One projection as v3.24.0 writes it, through its own API."""
    code = '''
import hashlib, json, memoryctl, uuid
import daimon_projection as p
memoryctl.init_db()
text = "something the being keeps"; raw = text.encode()
me = "dm:being:v1:" + "A" * 43; name = lambda label: str(uuid.uuid5(uuid.NAMESPACE_URL, label))
request = dict(schema=p.REQUEST_SCHEMA, request_id=name("r"), idempotency_key="k", operation="project",
    adapter=dict(id=p.ADAPTER_ID, version=p.API_VERSION),
    target=dict(instance_id="pool:x", api_version=p.API_VERSION, schema_version=p.SCHEMA_VERSION),
    source_instance="matrix:x", subject_me_id=me, author_me_id=me, memory_id=name("m"), category="personal-insight",
    head=dict(event_id=name("e"), event_hash="1" * 64, sequence=1,
              predecessor_event_id=None, predecessor_hash=None),
    source_checkpoint=dict(sequence=1, hash="2" * 64), projector=dict(id="matrix:projector", version="1.0.0"),
    statement=dict(sha256=hashlib.sha256(raw).hexdigest(), byte_length=len(raw), media_type="text/plain",
                   classification="personal", text=text))
print(json.dumps(p.ProjectionAPI("pool:x").apply(request)))
'''
    return run(old, base, code)


def rows(base):
    con = sqlite3.connect(base / 'library.db')
    con.row_factory = sqlite3.Row
    try:
        return {table: [dict(r) for r in con.execute(f'SELECT * FROM {table}')] for table in (
            'daimon_projection_namespaces', 'daimon_projections', 'daimon_projection_history', 'chapters', 'books')}
    finally:
        con.close()


def test_projections_are_rebuilt_under_v2_and_then_verified(tmp_path, old):
    base = tmp_path / 'pool'
    base.mkdir()
    seed_projection(old, base)
    before = rows(base)
    assert before['daimon_projections'][0]['projection_id'].startswith('hmk:')
    command = ['projections', '--database', str(base / 'library.db'), '--preimage', str(tmp_path / 'rows.json')]
    assert convert.main(command) == 0 and rows(base) == before and not (tmp_path / 'rows.json').exists()
    assert convert.main([*command, '--apply']) == 0
    after = rows(base)
    projection, namespace = after['daimon_projections'][0], after['daimon_projection_namespaces'][0]
    assert projection['projection_id'].startswith('dmk:daimon-projection:v2:')
    assert namespace['namespace_id'].startswith('dmk:daimon-namespace:v2:')
    assert after['chapters'] == before['chapters']  # same record, same UID, same text
    assert after['daimon_projection_history'] == before['daimon_projection_history']  # what was said then
    query = '''
import json, daimon_projection as p
print(json.dumps(p.ProjectionAPI("pool:x").verify(dict(schema=p.VERIFY_SCHEMA,
    target=dict(instance_id="pool:x", api_version=p.API_VERSION, schema_version=p.SCHEMA_VERSION),
    source_instance="matrix:x", subject_me_id="dm:being:v1:" + "A" * 43,
    projector=dict(id="matrix:projector", version="1.0.0")))))
'''
    verified = run(SCRIPTS, base, query)
    assert [p['projection_id'] for p in verified['projections']] == [projection['projection_id']]
    assert json.loads((tmp_path / 'rows.json').read_text())['namespaces'][0]['projections'] == before['daimon_projections']
    # Nothing is left to do, and the pre-image is not written over.
    assert convert.main([*command, '--apply']) == 0 and rows(base) == after
    # The way back, once and again, and forward again.
    assert convert.main([*command, '--undo']) == 0 and rows(base) == after
    assert convert.main([*command, '--undo', '--apply']) == 0 and rows(base) == before
    assert convert.main([*command, '--undo', '--apply']) == 0 and rows(base) == before
    again = [*command[:-1], str(tmp_path / 'again.json')]
    assert convert.main([*again, '--apply']) == 0 and rows(base) == after
    with sqlite3.connect(base / 'library.db') as con:  # v4 went on working with it
        con.execute('UPDATE daimon_projections SET head_event_hash=?', ('9' * 64,))
    con.close()
    later = rows(base)
    assert convert.main([*again, '--undo', '--apply']) == 2 and rows(base) == later


@pytest.mark.parametrize('text', ['[env]\nHMK_DB_PATH = "/x"\n', '[Service]\nEnvironment=HMK_DB_PATH=/x\n',
                                  'cd /x && HMK_DB_PATH=/x run\n', '{"args": ["-c", "HMK_DB_PATH=/x run; true"], "a": "env HMK_B=1"}'])
@pytest.mark.parametrize('drop', [[], ['--drop']])
def test_a_form_that_it_does_not_know_is_an_error(tmp_path, capsys, text, drop):
    path = tmp_path / 'file'
    path.write_text(text)
    path.chmod(0o600)
    assert convert.main(['lists', *drop, '--apply', str(path)]) == 2
    assert 'HMK_' in capsys.readouterr().err and path.read_text() == text


def test_a_projection_that_does_not_verify_stops_the_conversion(tmp_path, old):
    base = tmp_path / 'pool'
    base.mkdir()
    seed_projection(old, base)
    with sqlite3.connect(base / 'library.db') as con:
        con.execute("UPDATE daimon_projections SET head_event_hash=?", ('9' * 64,))
    con.close()
    before = rows(base)
    assert convert.main(['projections', '--database', str(base / 'library.db'),
                         '--preimage', str(tmp_path / 'rows.json'), '--apply']) == 2
    assert rows(base) == before


def test_new_identifiers_never_carry_the_old_name():
    identity = dict.fromkeys(('source_instance', 'subject_me_id', 'projector_id', 'projector_version'), 'x')
    namespace = daimon_projection.namespace_id(identity)
    assert namespace.startswith('dmk:') and daimon_projection.projection_id(namespace, 'm').startswith('dmk:')
