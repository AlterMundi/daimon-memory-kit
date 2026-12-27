"""One permission over what is recovered, read at each effect: every effect goes through it, and one that is added outside
it fails here."""
import ast
import json
import re
from pathlib import Path

import pytest

import harvest_permission as permission
import harvest_recovery as recovery
import harvest_sueno
import session_harvest as harvest
from tests.test_harvest_recovery import (  # noqa: F401 - fixtures
    BLOCK, LESSON, NOW, DAY, admissions, alone, core_profile, early, lived_there, native, night, nights, of, old, profile)

SCRIPTS = Path(recovery.__file__).parent
# What can get to a text, a reader, a record, a Topic or a memory, by the name it is called with.
SINKS = {'execute', 'open', 'fdopen', 'read_text', 'read_bytes', 'write_text', 'write_bytes', 'replace', 'copy', 'copyfile', 'checkpoint',
         'dispatch', 'turn', 'native_turn', 'accept_read', '_accept', 'ingest', 'collect_answer', 'flag', 'perform', 'consolidate', 'run',
         'Popen', 'run_native_turn'}
# What gives the permission: the name, and which argument is the effect that is done only then.
GATES = {'harvest_recovery': {'through', 'read', 'get'}, 'harvest_sueno': {'permitted'}, 'session_harvest': {'permit'}}
# Everything else that has the name of one, and why it is no effect over a recovered text.
APART = {
    'harvest_recovery': {
        ('load', 'read_text'): 'the state, which has no text', ('save', 'checkpoint'): 'the state, which has no text',
        ('message_text', 'replace'): None, ('stamp', 'replace'): None,
        ('add', 'read_text'): 'an entry.json', ('native_turn', 'read_text'): "the worker's profile, and the receipt of the turn that was made",
        ('write_text', 'open'): 'only `publish` calls it, through the permission', ('write_text', 'fdopen'): 'the same',
        ('write_text', 'replace'): 'the same'},
    'harvest_sueno': {
        ('load', 'read_text'): 'sueno.json', ('stop', 'write_text'): 'STOP', ('main', 'read_text'): 'STOP',
        ('flag', 'run'): 'the command itself: `admit` calls it for a question, through the permission',
        ('admit', 'flag'): 'who owns the conversation', ('in_journal', 'flag'): 'what the journal has',
        ('tell_and_report', 'read_text'): 'the night report', ('tell_and_report', 'write_text'): 'the night report',
        ('write', 'consolidate'): 'it is given `permit`, for each item'},
}
# What the exporter may read of a store before the permission: ids, places, times and kinds.
METADATA = {
    'execution_body': {'$.beingRef'}, 'doc': {'$.origin.chat_id', '$.origin.thread_id', '$.internal', '$.entry.chat_id',
                                              '$.entry.thread_id', '$.client.surface'},
    'u.payload_json': {'$.message.chat.id', '$.message.message_thread_id', '$.message.from.id', '$.message.from.is_bot'},
    'body': {'$.' + key for key in (
        'audience.kind', 'audience.id', 'author.kind', 'conversation', 'receipts.reception', 'harness', 'session', 'state.at', 'state.state',
        'originals', 'turn', 'kind', 'covers', 'part', 'destination.surface', 'destination.conversation')}}
TEXTS = re.compile(r'\b(body|doc|payload_json|assistant_text|forwarded_origin_json|execution_body|text|raw|\*)(?!\w)')


def called(node):
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', None)


def sql_reads_a_text(node, constants):
    """Whether a statement takes more than ids: a text column, or a field of a document that is not in METADATA."""
    said = ''.join(part.value for part in ast.walk(node.args[0]) if isinstance(part, ast.Constant) and isinstance(part.value, str))
    names = {part.id for part in ast.walk(node.args[0]) if isinstance(part, ast.Name)}
    if not said or names - set(constants):
        return True  # it cannot be seen here what it reads
    said += ''.join(constants[name] for name in names)
    for column, path in re.findall(r"json_extract\(([\w.]+), '([^']+)'\)", said):
        if path not in METADATA.get(column, ()):
            return True
    return bool(TEXTS.search(re.sub(r"json_extract\([\w.]+, '[^']+'\)", '', said)))


def outside(source, module):
    """[(function, sink, line)]: each sink that is not done by the permission."""
    tree, found, constants = ast.parse(source), [], dict(SEEN=recovery.SEEN)

    def walk(node, function, gated, in_gate):
        for child in ast.iter_child_nodes(node):
            where, inside, gate = function, gated, in_gate
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                where, inside, gate = child.name, False, False
            elif isinstance(child, ast.Lambda):
                inside = gated or in_gate  # what is given to a gate is done by it; what is only computed for it is not
            elif isinstance(child, ast.Call):
                name = called(child)
                if name in SINKS and not inside and (name != 'execute' or child.args and sql_reads_a_text(child, constants)):
                    found.append((function, name, child.lineno))
                gate = name in GATES[module]
            walk(child, where, inside, gate)
    walk(tree, None, False, False)
    return found


@pytest.mark.parametrize('module', APART)
def test_no_effect_is_outside_the_permission(module):
    found = {(function, sink) for function, sink, _ in outside((SCRIPTS / f'{module}.py').read_text(), module)}
    assert found <= set(APART[module]), 'an effect over what is recovered goes through harvest_permission.through'
    assert {key for key, why in APART[module].items() if why} <= found  # and the list has nothing that is gone


@pytest.mark.parametrize('added', [
    "def more(cfg, part):\n    return Path(part['file']).read_text()", "def more(con):\n    return con.execute('SELECT payload_json FROM incoming_updates')",
    "def more(con):\n    return con.execute(\"SELECT json_extract(body, '$.text') FROM docs\")", "def more(con, sql):\n    return con.execute(sql)",
    "def more(cfg, text):\n    return turn(cfg, text, None)", "def more(state, path):\n    checkpoint(path, state)",
    "def more(cfg, part):\n    return through(cfg, None, 'read a part', part, harvest.accept_read(part))",  # done before it is asked
    "def more(cfg, part):\n    through(cfg, None, 'read a part', part, lambda: 1)\n    write_text(part, 'x')"])
def test_an_effect_that_is_added_outside_it_is_seen(added):
    assert [function for function, _, _ in outside(added, 'harvest_recovery')] == ['more']


def test_every_effect_that_is_named_is_done_somewhere_and_no_other():
    used = set()
    for module, gates in GATES.items():
        for node in ast.walk(ast.parse((SCRIPTS / f'{module}.py').read_text())):
            if isinstance(node, ast.Call) and called(node) in ('through', 'permitted') and len(node.args) == 5:
                used |= {part.value for part in node.args[2:3] if isinstance(part, ast.Constant)}
    assert used == set(permission.EFFECTS)


def test_a_write_in_the_consolidation_is_by_the_permission_or_of_an_ordinary_answer():
    sites = [f for f, sink, _ in outside((SCRIPTS / 'session_harvest.py').read_text(), 'session_harvest') if sink == 'perform']
    assert sites == ['route_answers']  # the branch of an answer that is not recovered


# And each one, when the permission is lost at the last moment.

CHANGES = dict(excluded=lambda s: s.configure(not_harvested={'100:7': 'it moves', '100:1': 'it moves'}),
               chat=lambda s: s.configure(recovery=dict(BLOCK, chats=['-300'])),
               stop=lambda s: (s.stop.parent.mkdir(parents=True, exist_ok=True), s.stop.touch()))


@pytest.mark.parametrize('change', CHANGES)
@pytest.mark.parametrize('effect', permission.EFFECTS)
def test_an_effect_is_not_done_when_its_permission_is_lost_just_before(native, monkeypatch, effect, change):  # noqa: F811
    s, was, done, lost = native, permission.through, [], []
    lived_there(s)
    s.reply = LESSON.replace('{}', 'read by the sleep').replace('"kind"', '"from":["e1"],"kind"', 1)
    if effect not in ('read an original', 'write a part'):
        s.export()

    def through(cfg, profile, name, part, do):
        if name == effect and not lost:
            lost.append(name)
            CHANGES[change](s)
        return was(cfg, profile, name, part, lambda: (done.append((name, bool(lost))), do())[1])
    monkeypatch.setattr(permission, 'through', through)
    monkeypatch.setattr(recovery, 'through', through)
    if effect in ('read an original', 'write a part'):
        with pytest.raises(permission.NotPermitted):
            s.export()
    else:
        s.night()
    assert lost == [effect]
    after = {name for name, late in done if late}
    assert after <= (permission.ALSO_UNDER_STOP if change == 'stop' else set())
    if effect != 'write a part' and effect != 'read an original':
        assert not any(p.get('why') or p.get('tries') or p.get('refused') for p in s.state()['parts'])
        assert s.rows() == []


def test_what_was_kept_before_it_was_excluded_is_written_only_when_that_ends(night, monkeypatch):  # noqa: F811
    s, was = night, harvest.route_answers
    s.export()
    s.reader = lambda text: (s.configure(consolidate_in_sleep=False), LESSON.replace('{}', 'kept and not written'))[1]
    s.night()
    s.configure(consolidate_in_sleep=True, not_harvested={'100:7': 'it moves'})
    s.night()
    assert s.rows() == [] and 'it moves' in s.report()
    s.configure(not_harvested={})
    s.night()
    assert list(s.memories()) == ['kept and not written']


def test_a_recovered_request_is_not_handled_by_hand(night, capsys):  # noqa: F811
    s = night
    lived_there(s)
    s.export()
    [rid] = [r for r in s.night() if s.pending()[r][1].get('recovered')]
    for name in ('ingress', 'collect'):
        with pytest.raises((SystemExit, ValueError), match='only a sleep|2'):
            harvest.command(type('Args', (), dict(command=name, request_id=rid)), s.profile)
