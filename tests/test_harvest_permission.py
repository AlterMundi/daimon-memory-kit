"""One permission over what is recovered, asked once for each effect, beside it: giving text to a reader, and writing a
memory. The six cases of the design are here; an effect that is added outside the permission fails the fourth."""
import ast
import json
import sys
from pathlib import Path

import pytest

import codex_memory_provider
import harvest_permission as permission
import harvest_recovery as recovery
import harvest_sueno
import session_harvest as harvest
from tests.test_harvest_recovery import (  # noqa: F401 - fixtures
    BLOCK, LESSON, NOW, DAY, admissions, alone, core_profile, early, lived_there, native, night, nights, of, old, profile)
from tests.test_sueno_writes import last_sleep

SCRIPTS = Path(recovery.__file__).parent
GIVE, WRITE = 'give text to a reader', 'write a memory'
AWAY = {'100:7': 'it moves', '100:1': 'it moves', '100:2': 'it moves'}


def stop(s):
    s.stop.parent.mkdir(parents=True, exist_ok=True)
    s.stop.touch()


# What takes the permission away, and what gives it back and goes on: with STOP the same sleep, otherwise the next one.
CHANGES = dict(excluded=(lambda s: s.configure(not_harvested=AWAY), lambda s: (s.configure(not_harvested={}), s.night())),
               stop=(stop, lambda s: (s.stop.unlink(), s.sh('night'))))


def answer_the_others(s):
    for rid, (_, record) in s.pending().items():
        if not record.get('recovered'):
            s.nothing(rid)


def without(s, conversation):
    """The harvest does not ask this Topic any more: the sleep reads its parts."""
    value = json.loads(s.profile_path.read_text())
    for source in harvest.inventory_sources(value):
        source['entries'] = [e for e in source['entries'] if e['conversation'] != conversation]
    s.profile_path.write_text(json.dumps(value))


# 1. Being in the list excludes. Its reason is for people, and never decides.

@pytest.mark.parametrize('blank', ['', '  ', None, 0, []])
def test_a_reason_that_is_empty_excludes_the_same_and_is_warned_of(night, capsys, blank):  # noqa: F811
    s, watched = night, json.loads(Path(night.cfg).read_text())['gateway_db']
    s.configure(gateway_db=str(s.old.path), not_harvested={'100:7': blank})
    assert recovery.main(['export', '--config', s.cfg, '--apply']) == 0
    assert '100:7 is in not_harvested with no reason' in capsys.readouterr().err
    s.configure(gateway_db=watched)
    s.night()
    assert s.state()['parts'] == [] and s.asked == [] and s.rows() == []
    assert '100:7 is in not_harvested with no reason' in last_sleep(s)


def test_an_empty_reason_after_the_export_reads_nothing_either(native):  # noqa: F811
    s = native
    s.reply = LESSON
    s.export()
    s.configure(not_harvested={'100:7': ''})
    for _ in range(2):
        s.night()
        assert '100:7 is in not_harvested with no reason' in last_sleep(s)
    assert s.wire == [] and s.rows() == [] and len(s.files()) == 1


# 2. The exclusion is written while it is asked whose the core is.

@pytest.fixture
def owned(monkeypatch):
    """`owned.then(act)`: what happens when the permission's own question about a core comes back, with a yes."""
    was, acts = harvest.not_owned, []

    def not_owned(*args):
        found = was(*args)
        if acts and sys._getframe(1).f_code.co_filename == permission.__file__:
            assert found is None
            acts.pop()()
        return found
    monkeypatch.setattr(harvest, 'not_owned', not_owned)
    not_owned.then, not_owned.left = acts.append, acts
    return not_owned


@pytest.mark.parametrize('change', CHANGES)
@pytest.mark.parametrize('effect', ['sleep', 'topic', 'write'])
def test_what_changes_while_the_core_is_asked_holds_the_effect(native, admissions, owned, effect, change):  # noqa: F811
    s = native
    s.old.put('DELETE FROM incoming_updates')
    early(s)
    s.export()
    s.reply = LESSON
    if effect != 'topic':
        without(s, '100:2')
    if effect == 'write':
        s.configure(consolidate_in_sleep=False)
        s.night()
        s.configure(consolidate_in_sleep=True)
        assert len(s.wire) == 1 and s.rows() == []
    owned.then(lambda: CHANGES[change][0](s))
    s.night()
    assert owned.left == [] and admissions == [] and s.rows() == [] and len(s.wire) == (effect == 'write')
    CHANGES[change][1](s)
    assert (admissions, len(s.rows()), len(s.wire)) == ((['100:2'], 0, 0) if effect == 'topic' else ([], 1, 1))


# 3. For each effect, a cut at each boundary of its preparation.

def after(monkeypatch, module, name, act, when=lambda *args: True):
    """Once, when `module.name` has done what it does."""
    was, left = getattr(module, name), [act]

    def then(*args, **how):
        found = was(*args, **how)
        if left and when(*args):
            left.pop()()
        return found
    monkeypatch.setattr(module, name, then)
    return left


BOUNDARIES = {
    'the request is saved': (recovery, 'checkpoint', lambda path, value: 'turns' in path.parts),
    'its text is read': (recovery, 'whole_text', lambda *args: True),
    'the attempt is written': (codex_memory_provider, 'checkpoint', lambda path, value: value.get('state') == 'started'),
    'the reservation is written': (codex_memory_provider, 'checkpoint', lambda path, value: 'provider_reservation' in value)}


@pytest.mark.parametrize('change', CHANGES)
@pytest.mark.parametrize('boundary', BOUNDARIES)
def test_nothing_goes_to_the_reader_of_the_sleep_after_a_cut_in_its_preparation(native, monkeypatch, boundary, change):  # noqa: F811
    s, requests, dispatch = native, [], codex_memory_provider.dispatch
    monkeypatch.setattr(codex_memory_provider, 'dispatch', lambda path, *args, **how: (
        requests.append((path, path.read_bytes())), dispatch(path, *args, **how))[1])
    s.export()
    [file], s.reply = s.files(), LESSON
    before = file.read_bytes()
    module, name, when = BOUNDARIES[boundary]
    left = after(monkeypatch, module, name, lambda: CHANGES[change][0](s), when)
    s.night()
    part = of(s, '100:7')
    assert left == [] and s.wire == [] and s.rows() == [] and file.read_bytes() == before
    assert not any(part.get(key) for key in ('why', 'tries', 'refused', 'turns')) and 'stopped' not in s.state()
    assert requests[0][0].exists()  # what was prepared is kept
    CHANGES[change][1](s)
    assert len(s.wire) == 1 and len(s.rows()) == 1 and len(requests) == 2 and requests[0] == requests[1]
    assert s.files() == [] and not requests[0][0].exists()


@pytest.mark.parametrize('change', CHANGES)
@pytest.mark.parametrize('boundary', ['the question is written', 'the owner is asked', 'the guard has passed'])
def test_nothing_goes_to_a_topic_after_a_cut_in_its_preparation(night, admissions, monkeypatch, boundary, change):  # noqa: F811
    s = night
    lived_there(s)
    s.reader = lambda text: 'nothing new'
    s.export()
    module, name, when = {
        'the question is written': (recovery, 'checkpoint', lambda path, value: 'turns' not in path.parts and 'sessions' in value),
        'the owner is asked': (harvest_sueno, 'flag', lambda cfg, *args: args[:2] == ('owner', '100:1')),
        'the guard has passed': (harvest_sueno, 'guard', lambda cfg, effect: effect == 'admission')}[boundary]
    left = after(monkeypatch, module, name, lambda: CHANGES[change][0](s), when)
    s.night()
    [(rid, question)] = [(rid, r['recovered']) for rid, (_, r) in s.pending().items() if r.get('recovered')]
    assert left == [] and admissions == []
    answer_the_others(s)
    CHANGES[change][1](s)
    assert admissions == ['100:1'] and s.pending()[rid][1]['recovered'] == question and s.pending()[rid][1]['admitted_at']


@pytest.mark.parametrize('change', CHANGES)
@pytest.mark.parametrize('boundary', ['the answer is kept', 'the memory is searched', 'the guard has passed'])
def test_nothing_is_written_after_a_cut_in_its_preparation(native, monkeypatch, boundary, change):  # noqa: F811
    s = native
    s.export()
    s.reply = LESSON
    module, name, when = {
        'the answer is kept': (harvest, 'accept_read', lambda *args: True),
        'the memory is searched': (harvest, 'possible_duplicate', lambda *args: True),
        'the guard has passed': (harvest_sueno, 'guard', lambda cfg, effect: effect == 'writing')}[boundary]
    left = after(monkeypatch, module, name, lambda: CHANGES[change][0](s), when)
    s.night()
    assert left == [] and len(s.wire) == 1 and s.rows() == []
    CHANGES[change][1](s)
    assert len(s.wire) == 1 and len(s.rows()) == 1
    s.night()
    assert len(s.rows()) == 1


@pytest.mark.parametrize('effect', [
    dict(action='skill-proposal', file='to/x.md', body='b'), dict(action='context-proposal', file='to/x.md', body='b'),
    dict(action='append-log', log='x.log', entry='e [k]\n', key='[k]'), dict(action='project-note', log='to/x.log', entry='e [k]\n', key='[k]')])
def test_no_kind_of_write_is_done_before_it_is_permitted(tmp_path, effect):
    name = 'file' if 'file' in effect else 'log'
    target = tmp_path / effect[name]

    def refuse(do):
        raise permission.NotPermitted('no')
    with pytest.raises(permission.NotPermitted):
        harvest.perform(dict(effect, **{name: str(target)}), None, write=refuse)
    assert not target.exists()
    harvest.perform(dict(effect, **{name: str(target)}), None, write=lambda do: do())
    assert target.read_text() == effect.get('body', effect.get('entry'))


# 4. Each effect is reached only by the permission, and each permission has one effect and no preparation.

# What is an effect, by where it is and how it is called. In each function, nothing else calls it.
EFFECTS = {('bounded_native_turn', 'run_turn'): ("wire.send(reply)", 'send'),
           ('claude_memory_provider', 'ask'): ('run(command, **how)', 'send'),
           ('harvest_sueno', 'flag'): ('subprocess.run(command, **how)', 'send'),
           ('session_harvest', 'ask_writer'): ('runner(command, **how)', 'write'),
           ('session_harvest', 'perform'): ('put_text(target, mode, text)', 'write')}
# How the permission gets there: each function gives `do` on, and does nothing else with it.
WAYS = {('harvest_recovery', 'read_one'): 'through', ('harvest_recovery', 'send'): 'through', ('harvest_sueno', 'admit'): 'permitted', ('harvest_sueno', 'write'): 'permitted',
        ('harvest_sueno', 'permitted'): 'through', ('session_harvest', 'permit'): 'through', ('session_harvest', 'route_answers'): 'permit'}
MODULES = ('harvest_recovery', 'harvest_sueno', 'session_harvest', 'harvest_permission', 'codex_memory_provider', 'bounded_native_turn',
           'claude_memory_provider')
GATES = {'through', 'permitted', 'permit', 'send', 'write'}


def called(node):
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', None)


def functions(module, source=None):
    """(name, node) of each function, with what is inside it."""
    return [(node.name, node) for node in ast.walk(ast.parse(source or (SCRIPTS / f'{module}.py').read_text()))
            if isinstance(node, ast.FunctionDef)]


def lambdas_given(node):
    """[(gate, what its lambda does)] of the calls to something that permits, with a lambda."""
    return [(called(call), arg.body) for call in ast.walk(node) if isinstance(call, ast.Call) and called(call) in GATES
            for arg in call.args if isinstance(arg, ast.Lambda)]


def simple(call):
    """One call, of names only: nothing is computed, read or saved after the permission is given."""
    return isinstance(call, ast.Call) and all(isinstance(getattr(arg, 'value', arg) if isinstance(arg, (ast.Starred, ast.keyword)) else arg, ast.Name)
                                              for arg in [*call.args, *call.keywords])


def test_each_permission_has_exactly_one_effect_and_no_preparation():
    found = {}
    for module in MODULES:
        for name, node in functions(module):
            for gate, body in lambdas_given(node):
                assert simple(body), f'{module}.{name}: {ast.unparse(body)}'
                found.setdefault((module, name), set()).add((ast.unparse(body), gate))
    assert found == {where: {how} for where, how in EFFECTS.items()}


def test_each_effect_is_reached_only_by_the_permission():
    for (module, name), (effect, _) in EFFECTS.items():
        [node] = [node for this, node in functions(module) if this == name]
        given = {id(part) for _, body in lambdas_given(node) for part in ast.walk(body)}
        sink = effect.partition('(')[0]
        calls = [call for call in ast.walk(node) if isinstance(call, ast.Call) and ast.unparse(call.func) == sink]
        loose = [ast.unparse(call) for call in calls if id(call) not in given]
        # The other lines to the reader's program: none of them lets it send anything.
        assert all(name == 'run_turn' and ("'authorized': False" in call or 'authorized' not in call) for call in loose), loose
        assert not any(isinstance(call, ast.Call) and called(call) in ('open', 'write_text', 'write_bytes') for call in ast.walk(node))
    where = {(module, name) for module in MODULES for name, node in functions(module) for call in ast.walk(node)
             if isinstance(call, ast.Call) and called(call) in ('through', 'permitted', 'permit')}
    assert where == set(WAYS) | {('session_harvest', 'permit_now')}  # which has `permit` inside


@pytest.mark.parametrize('module,callee,needs', [
    ('harvest_recovery', 'dispatch', 'send'), ('session_harvest', 'perform', 'write'), ('codex_memory_provider', 'execute', 'send')])
def test_who_calls_the_one_that_has_the_effect_gives_it_the_permission(module, callee, needs):
    calls = [call for name, node in functions(module) for call in ast.walk(node) if isinstance(call, ast.Call) and called(call) == callee]
    assert calls and all(any(keyword.arg in (needs, None) for keyword in call.keywords) for call in calls)


def test_the_question_to_a_topic_is_admitted_with_the_permission():
    calls = [(name, [k.arg for k in call.keywords]) for name, node in functions('harvest_sueno') for call in ast.walk(node)
             if isinstance(call, ast.Call) and called(call) == 'flag'
             and any(isinstance(arg, ast.Constant) and arg.value == 'admit' for arg in call.args)]
    assert calls == [('admit', ['send'])]


def test_there_are_two_effects_and_the_permission_asks_in_its_order(monkeypatch):
    assert set(permission.EFFECTS) == {GIVE, WRITE}
    asked = []
    for module, name in ((permission, 'core_lost'), (permission, 'part_excluded'), (permission.sueno_watch, 'stop_present')):
        monkeypatch.setattr(module, name, lambda *args, name=name: asked.append(name))
    assert permission.through({}, {}, GIVE, {}, lambda: asked.append('the effect') or 'done') == 'done'
    assert asked == ['core_lost', 'part_excluded', 'stop_present', 'the effect']
    with pytest.raises(KeyError):
        permission.through({}, {}, 'something else', {}, lambda: None)


@pytest.mark.parametrize('added', [
    "def f(cfg, part):\n    return through(cfg, None, 'x', part, lambda: (checkpoint(path, request), dispatch(path)))",
    "def f(cfg, part):\n    return send(lambda: wire.send(json.dumps(reply)))", "def f(cfg, part):\n    return write(lambda: runner(command + ['x']))"])
def test_a_permission_over_more_than_its_effect_is_seen(added):
    [(_, node)] = functions(None, added)
    assert not any(simple(body) for _, body in lambdas_given(node))


# 5. Excluding deletes nothing, and nothing opens the file while it lasts.

OPENED, WATCHED = [], []
sys.addaudithook(lambda event, args: WATCHED and event in ('open', 'os.remove', 'os.rename', 'shutil.rmtree') and OPENED.extend(
    (event, str(arg)) for arg in args[:2] if isinstance(arg, (str, Path)) and str(arg).startswith(WATCHED[0])))


def test_an_answer_cut_in_parts_is_the_same_after_a_night_excluded_and_nothing_opened_it(night):  # noqa: F811
    s = night
    s.old.message(7, 'a question with a long answer', NOW - 9 * DAY, answer='a word ' * (125_000 // 7))
    s.export()
    before = {path: path.read_bytes() for path in s.files()}
    assert len(before) >= 2 and len({event for p in s.state()['parts'] for event in p['events']}) < sum(len(p['events']) for p in s.state()['parts'])
    s.configure(not_harvested={'100:7': 'it moves'})
    OPENED.clear()
    WATCHED.append(str(recovery.folder(s.profile) / 'parts') + '/')
    try:
        s.night()
        s.night()
    finally:
        WATCHED.clear()
    assert OPENED == [] and s.asked == []
    s.configure(not_harvested={})
    assert {path: path.read_bytes() for path in s.files()} == before
    s.reader = lambda text: 'nothing new'
    s.night()
    assert len(s.asked) == len(before) and s.files() == []


@pytest.mark.parametrize('reader', ['sleep', 'topic'])
def test_an_exclusion_that_arrives_in_the_night_leaves_the_files_shut_from_then_on(night, admissions, monkeypatch, reader):  # noqa: F811
    s = night
    if reader == 'topic':
        lived_there(s)
        of_it = lambda: of(s)
    else:
        s.asleep(8)
        of_it = lambda: of(s, '100:8')

    def away(*_):
        if not WATCHED:
            s.configure(not_harvested=dict(AWAY, **{'100:8': 'it moves'}))
            WATCHED.append(str(recovery.folder(s.profile) / 'parts') + '/')
        return 'nothing new'
    s.export()
    s.reader = away
    if reader == 'topic':  # its question is written, and not sent yet
        ask = recovery.ask
        monkeypatch.setattr(recovery, 'ask', lambda *args: (ask(*args), away())[0])
    OPENED.clear()
    try:
        s.night()
        assert WATCHED and not [path for _, path in OPENED if path.endswith(of_it()['file'].rpartition('/')[2])]
    finally:
        WATCHED.clear()
    assert admissions == [] and len(s.asked) == (reader == 'sleep')


def shut(s, part):
    """Exclude everything, and note from then on what opens the file of a part."""
    def away():
        s.configure(not_harvested=dict(AWAY, **{'100:8': 'it moves'}))
        WATCHED.append(part['file'][:-len('.txt')])
    OPENED.clear()
    return away


@pytest.mark.parametrize('path', ['the sleep takes it up', 'a topic is chosen', 'the night is told', 'an export looks at another',
                                  'an export gives it again', 'it is put back', 'a question is made ready'])
def test_an_exclusion_after_a_part_was_chosen_leaves_its_file_shut(native, admissions, monkeypatch, path):  # noqa: F811
    """Each path that opens a file, with the exclusion written between the choice of the part and the opening."""
    s, conversation = native, '100:7'
    s.reply = 'nothing new'
    if path in ('a topic is chosen', 'a question is made ready'):
        conversation = '100:1'
        lived_there(s)
    if path.startswith('an export'):
        conversation = '100:8'
        s.asleep(8)
    s.export()
    part, before = of(s, conversation), Path(of(s, conversation)['file']).read_bytes()
    if path == 'an export gives it again':
        before = b'damaged'
        Path(part['file']).write_bytes(before)
    cfg, profile, _ = harvest_sueno.load(s.cfg)
    if path == 'it is put back':
        recovery.leave_out(cfg, profile, part['id'][:8], 'no')
    away = shut(s, part)
    module, name, when, do = {
        'the sleep takes it up': (recovery, 'save', lambda _, state: any(p.get('turns') for p in state['parts']), s.night),
        'a topic is chosen': (harvest, 'eligibility', lambda *_: True, lambda: recovery.askable(cfg, profile, set(), 'a-wake')),
        'the night is told': (harvest, 'eligibility', lambda *_: True, lambda: recovery.told(cfg, profile)),
        'an export looks at another': (recovery, 'code_of', lambda *_: True, s.export),
        'an export gives it again': (recovery.os, 'chmod', lambda *_: True, s.export),
        'it is put back': (permission, 'excluded', lambda *_: True, lambda: recovery.again(cfg, profile, part['id'][:8])),
        'a question is made ready': (harvest, 'pending_requests', lambda *_: bool(harvest_pending(s)), s.night)}[path]
    left = after(monkeypatch, module, name, away, when)
    try:
        if path in ('an export gives it again', 'it is put back'):
            with pytest.raises(permission.NotPermitted if path.startswith('an') else ValueError):
                do()
        else:
            do()
        assert left == [] and OPENED == []
    finally:
        WATCHED.clear()
    assert s.wire == [] and admissions == [] and Path(part['file']).read_bytes() == before
    assert not any(of(s, conversation).get(key) for key in ('tries', 'refused', 'turns')) and 'stopped' not in s.state()


def harvest_pending(s):
    """The questions about a part that are written and wait to be sent."""
    path = harvest.state_paths(s.profile)[1]
    return path.exists() and [e for e in json.loads(path.read_text())['sessions'].values() if (e.get('pending_request') or {}).get('recovered')]


@pytest.mark.parametrize('way', ['excluded', 'off'])
def test_a_question_whose_file_was_not_looked_at_waits_and_is_checked_when_it_is_tried_again(night, admissions, monkeypatch, way):  # noqa: F811
    s, was = night, recovery.ask
    s.reader = lambda text: 'nothing new'
    lived_there(s)
    s.export()
    path = Path(of(s)['file'])
    whole = path.read_bytes()
    block = json.loads(Path(s.cfg).read_text())['recovery']

    def cut_and_away(*args):
        rid = was(*args)
        path.write_bytes(whole[:90])
        s.configure(**(dict(not_harvested=AWAY) if way == 'excluded' else dict(recovery=None)))
        return rid
    monkeypatch.setattr(recovery, 'ask', cut_and_away)
    left = after(monkeypatch, harvest_sueno, 'flag', lambda: s.configure(not_harvested={}, recovery=block),
                 lambda cfg, *args: args[:2] == ('owner', '100:1'))
    s.night()
    monkeypatch.setattr(recovery, 'ask', was)
    assert admissions == [] and [rid for rid, (_, r) in s.pending().items() if r.get('recovered')]
    left.clear()
    s.configure(not_harvested={}, recovery=block)
    answer_the_others(s)
    s.sh('night')
    s.night()
    assert admissions == [] and path.read_bytes() == whole[:90]
    s.export()
    assert path.read_bytes() == whole
    for _ in range(4):
        if not admissions:
            answer_the_others(s)
            s.night()
    assert admissions == ['100:1']


def test_a_request_that_waits_is_the_same_after_an_export_that_adds_a_part(native, monkeypatch):  # noqa: F811
    s, requests, dispatch = native, [], codex_memory_provider.dispatch
    monkeypatch.setattr(codex_memory_provider, 'dispatch', lambda path, *args, **how: (
        requests.append((path, path.read_bytes())), dispatch(path, *args, **how))[1])
    s.reply = 'nothing new'
    s.export()
    module, name, when = BOUNDARIES['the reservation is written']
    after(monkeypatch, module, name, lambda: CHANGES['excluded'][0](s), when)
    s.night()
    assert len(requests) == 1 and s.wire == []
    s.configure(not_harvested={})
    s.old.message(7, 'written later', NOW - 1 * DAY)
    assert len(s.export()['parts']) == 2
    s.night()
    assert len(requests) == 3 and requests[1] == requests[0] and len(s.wire) == 2


def test_an_export_that_gives_fewer_parts_than_were_cut_says_so_and_the_others_wait(night):  # noqa: F811
    s = night
    s.old.message(7, 'a question with a long answer', NOW - 9 * DAY, answer='a word ' * (125_000 // 7))
    s.export()
    before = {path: path.read_bytes() for path in s.files()}
    for path in before:
        path.unlink()
    s.reader = lambda text: 'nothing new'
    s.night()
    assert last_sleep(s).count('its text is not whole') == len(before) and s.asked == []
    s.export()
    assert {path: path.read_bytes() for path in s.files()} == before  # also the message that is in two parts by one id
    for path in before:
        path.unlink()
    s.old.put("DELETE FROM incoming_updates WHERE payload_json LIKE '%question 2%'")
    s.export()
    given = {path: path.read_bytes() for path in s.files()}
    assert 0 < len(given) < len(before) and all(before[path] == text for path, text in given.items())
    s.night()
    said = last_sleep(s)
    assert f'gave again {len(given)} of the {len(before)} part(s) of Asleep' in said
    assert len(s.asked) == len(given) and 'recovery ended' not in said


def test_a_topic_that_is_excluded_for_many_nights_is_asked_once_when_that_ends(night, admissions):  # noqa: F811
    s = night
    s.reader = lambda text: 'nothing new'
    lived_there(s)
    s.export()
    CHANGES['excluded'][0](s)
    before = {path: path.read_bytes() for path in s.files()}
    for _ in range(4):
        s.night()
        answer_the_others(s)
    assert admissions == [] and {path: path.read_bytes() for path in s.files()} == before and not of(s).get('why')
    s.configure(not_harvested={})
    for _ in range(3):
        if not admissions:
            s.night()
            answer_the_others(s)
    assert admissions == ['100:1'] and [r['recovered']['id'] for _, r in s.pending().values() if r.get('recovered')] == [of(s)['id']]


def test_an_exclusion_keeps_nothing_that_is_read_already(night):  # noqa: F811
    """What was read has no more use for its file: that goes on, excluded or not."""
    s = night
    s.export()
    [path] = s.files()
    s.reader = lambda text: 'nothing new'
    s.night()
    path.write_text('what a cut left of a part that was read')
    s.configure(not_harvested={'100:7': 'it moves'})
    s.night()
    assert s.files() == []


def test_a_part_is_one_of_the_pieces_of_its_own_messages(monkeypatch):
    """What an export gives again: each fragment of a long message, by its id, and the parts around it."""
    import datetime as dt
    monkeypatch.setattr(recovery.cut, '__defaults__', (340,))
    for sizes in ([30, 900, 40], [239, 240, 241, 5], [1200], [150, 700, 700, 20, 20], [5] * 30 + [500] + [5] * 30):
        events = [(NOW + dt.timedelta(minutes=n), 'codex', None, f'{n} ' + 'ab ' * (size // 3), None, f'result:{n}') for n, size in enumerate(sizes)]
        parts = [(part['events'], ''.join(part['text'])) for part in recovery.cut(events, lambda harness: harness)]
        assert len(parts) > 1
        for ids, text in parts:
            assert text in [''.join(one['text']) for one in recovery.cut([e for e in events if e[5] in ids], lambda harness: harness)]


# 6. What worked goes on working.

def test_a_stop_during_a_turn_keeps_its_answer_and_the_same_sleep_writes_it(native):  # noqa: F811
    s = native
    s.export()
    s.reply = lambda request: (stop(s), LESSON)[1]
    s.night()
    assert len(s.wire) == 1 and s.rows() == []
    s.stop.unlink()
    s.sh('night')
    assert len(s.wire) == 1 and len(s.rows()) == 1


def test_an_answer_that_ends_when_its_part_is_excluded_is_not_taken_in_and_waits_in_its_file(native, capsys):  # noqa: F811
    s = native
    s.export()
    s.reply = lambda request: (s.configure(not_harvested=AWAY), LESSON)[1]
    for _ in range(2):
        s.night()
        assert len(s.wire) == 1 and s.rows() == [] and recovery.read_parts(s.profile) == {}
        assert 'its conversation is excluded' in last_sleep(s) and 'is not saved yet' in s.told()['recovery'][0][1]
    assert recovery.main(['resume', '--config', s.cfg]) == 2 and '--lose-the-answer' in capsys.readouterr().err
    s.reply = 'nothing new'
    s.configure(not_harvested={})
    s.night()  # and nobody is asked again
    assert len(s.wire) == 1 and len(s.rows()) == 1 and 'recovery' not in s.told()


def test_an_accepted_answer_waits_while_the_recovery_is_off_and_is_written_once(native):  # noqa: F811
    s = native
    s.configure(consolidate_in_sleep=False)
    s.export()
    s.reply = LESSON
    s.night()
    config = json.loads(Path(s.cfg).read_text())
    block = config.pop('recovery')
    Path(s.cfg).write_text(json.dumps(dict(config, consolidate_in_sleep=True)))
    s.night()
    assert len(recovery.read_parts(s.profile)) == 1 and s.rows() == []
    s.configure(recovery=block)
    s.night()
    s.night()
    assert len(s.wire) == 1 and len(s.rows()) == 1


def test_a_recovered_request_is_not_handled_by_hand(night, capsys):  # noqa: F811
    s = night
    lived_there(s)
    s.export()
    [rid] = [r for r in s.night() if s.pending()[r][1].get('recovered')]
    for name in ('ingress', 'collect'):
        with pytest.raises((SystemExit, ValueError), match='only a sleep|2'):
            harvest.command(type('Args', (), dict(command=name, request_id=rid)), s.profile)
