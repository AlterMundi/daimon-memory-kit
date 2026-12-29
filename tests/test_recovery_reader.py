"""Who reads for a being, and the isolated turn of Claude Code. The program and the account pool are false ones, that run
as real processes and say what they were given; no model runs, and nothing leaves this machine."""
import fcntl
import http.server
import json
import os
import socketserver
import signal
import stat
import tempfile
import threading
from pathlib import Path

import pytest

import bounded_native_turn
import claude_memory_provider as claude
import harvest_permission as permission
import harvest_recovery as recovery
import harvest_sueno
from tests.test_harvest_recovery import (  # noqa: F401 - fixtures
    LESSON, READER, alone, limits, native, night, nights, of, old, profile)
from tests.test_session_harvest import core_profile, core_store, put_docs  # noqa: F401 - fixture
from tests.test_sueno_writes import last_sleep

PROGRAM = '''#!{python}
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
here = Path({here!r})
with open(here / 'calls.jsonl', 'a') as calls:
    calls.write(json.dumps(dict(argv=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd(), text=sys.stdin.read())) + '\\n')
for event in json.loads((here / 'reply.json').read_text()):
    print(json.dumps(event))
'''
BROKER = '''
import json
from pathlib import Path
from types import SimpleNamespace
HERE = Path({here!r})
def load_pool(path):
    return json.loads(Path(path).read_text())
def select_call(pool, *, now=None, exclude=()):
    with open(HERE / 'selected', 'a') as said:
        said.write(json.dumps(list(exclude)) + '\\n')
    return next(iter(pool['accounts']), dict(reason='claude_subscription_pool_unavailable'))
'''
SOCKET = str(Path(tempfile.gettempdir()) / f'dmk-seat-{os.getpid()}.sock')  # short: a socket's name has a limit
PROXY = dict(ANTHROPIC_UNIX_SOCKET=SOCKET, ANTHROPIC_BASE_URL='http://localhost',
             CLAUDE_CODE_OAUTH_TOKEN=claude.PLACEHOLDER, CLAUDE_CODE_SUBSCRIPTION_TYPE='team')
GIVEN = dict(PROXY, ANTHROPIC_CUSTOM_HEADERS='x-daimon-never-moved: 1')
OWN = {'HOME', 'PATH', 'LANG', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC', 'CLAUDE_CODE_DISABLE_AUTO_MEMORY',
       'CLAUDE_CODE_MAX_RETRIES', 'CLAUDE_CODE_DISABLE_REFUSAL_RETRY', 'CLAUDE_CODE_MAX_OUTPUT_TOKENS'}
MODEL = 'claude-opus-5-6'
# As Claude Code 2.1.354 says them, seen with a false provider on a local socket.
INIT = dict(type='system', subtype='init', model=MODEL)
PLAN = dict(status='allowed', resetsAt=1999999999, rateLimitType='five_hour', overageStatus='rejected', isUsingOverage=False)


def answered(text, model=MODEL, **final):
    return [INIT, dict(type='assistant', message=dict(model=model)),
            dict(type='rate_limit_event', rate_limit_info=dict(PLAN)),
            dict(dict(type='result', subtype='success', is_error=False, stop_reason='end_turn', terminal_reason='completed', result=text), **final)]


# What asks through the proxy, as Claude Code does: one session, the headers it is given, and no retry.
THROUGH = '''#!/usr/bin/python3
import http.client, json, os, socket, sys, uuid
con = http.client.HTTPConnection('localhost', timeout=20)
con.sock = socket.socket(socket.AF_UNIX)
con.sock.connect(os.environ['ANTHROPIC_UNIX_SOCKET'])
headers = dict([os.environ['ANTHROPIC_CUSTOM_HEADERS'].split(': ')]) if 'ANTHROPIC_CUSTOM_HEADERS' in os.environ else {}
con.request('POST', '/v1/messages', sys.stdin.read().encode(), {'x-claude-code-session-id': str(uuid.uuid4()), **headers})
reply = con.getresponse()
ok = reply.status == 200
print(json.dumps(dict(type='system', subtype='init', model='claude-opus-5-6')))
print(json.dumps(dict(type='rate_limit_event', rate_limit_info=dict(status='allowed' if ok else 'rejected', rateLimitType='five_hour',
                                                                    isUsingOverage=False))))
print(json.dumps(dict(type='assistant', message=dict(model='claude-opus-5-6' if ok else '<synthetic>'))))
print(json.dumps(dict(type='result', is_error=not ok, api_error_status=None if ok else reply.status, result=reply.read().decode())))
'''


class Seats:
    """A false seat proxy with accounts of its own. `honours`: it keeps the contract of `x-daimon-never-moved`; an older one gives
    what a limit refused to its next account."""

    def __init__(self):
        self.honours, self.answers, self.spent, self.sent, self.asked, self.silent = True, None, set(), [], [], threading.Event()

    def ask(self, handler):
        self.asked.append(handler.path)
        if self.answers == 'nothing':
            return self.silent.wait(20)
        handler.send_response(self.answers or (204 if self.honours and handler.path == '/daimon/never-moved' else 403))
        handler.send_header('location', '/daimon/never-moved')
        handler.end_headers()

    def give(self, handler):
        text, kept = handler.rfile.read(int(handler.headers['content-length'])).decode(), handler.headers.get('x-daimon-never-moved')
        for account in ('first', 'second')[:1 if self.honours and kept == '1' else 2]:
            if self.honours and account in self.spent and 'second' not in self.spent and self.sent:
                account = 'second'  # a new session begins in the one that has quota
            self.sent.append((account, text))
            status = 429 if account in self.spent else 200
            if status == 200:
                break
        handler.send_response(status)
        handler.end_headers()
        handler.wfile.write(b'nothing new')


@pytest.fixture
def seats():
    s = Seats()

    class Handler(http.server.BaseHTTPRequestHandler):
        do_GET, do_POST = lambda self: s.ask(self), lambda self: s.give(self)
        log_message = lambda *args: None  # noqa: E731
    servers = [socketserver.ThreadingUnixStreamServer(SOCKET, Handler), http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)]
    s.port = servers[1].server_address[1]
    for server in servers:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=0.01), daemon=True).start()
    yield s
    s.silent.set()
    for server in servers:
        server.shutdown()
        server.server_close()
    os.unlink(SOCKET)


@pytest.fixture
def body(night, seats, tmp_path, monkeypatch):  # noqa: F811
    """`s.reads_by(way)`: the being lives in Claude, and its account goes by a pool or by a local proxy."""
    s, here = night, tmp_path / 'claude body'
    s.seats = seats
    s.asks_the_proxy = lambda: program.write_text(THROUGH)
    here.mkdir()
    program, broker, pool, registry = here / 'claude', here / 'account-pool.py', here / 'pool.json', here / 'registry.toml'
    program.write_text(PROGRAM.format(python='/usr/bin/python3', here=str(here)))
    program.chmod(0o700)
    broker.write_text(BROKER.format(here=str(here)))
    registry.write_text(f'[families."anthropic:opus"]\nharness = "claude"\nmodel = "{MODEL}"\n')
    s.pool = lambda *seats: pool.write_text(json.dumps(dict(accounts=[
        dict(slot=seat, email=seat, configurationDirectory=f'/seats/{seat}', binary='/another/claude') for seat in seats])))
    s.pool('two')
    s.replies = lambda events: (here / 'reply.json').write_text(json.dumps(events))
    s.calls = lambda: [json.loads(line) for line in (here / 'calls.jsonl').read_text().splitlines()] if (here / 'calls.jsonl').exists() else []
    s.selected = lambda: (here / 'selected').read_text().splitlines()
    s.options = {'claude': str(program), 'model': 'anthropic:opus', 'model-registry': str(registry), 'effort': 'medium'}
    s.by_pool = {'account-pool': str(pool), 'account-pool-broker': str(broker)}

    def adapter(options, env):
        return dict(program='/x', args=['--native', '/usr/bin/node', *(word for k, v in options.items() for word in ('--option', f'{k}={v}')),
                                        *(word for k, v in env.items() for word in ('--env', f'{k}={v}'))])
    s.adapter = adapter
    # What a body of Claude may have in its environment and is no way of its subscription.
    s.other = dict(HOME='/home/x', ANTHROPIC_API_KEY='a key', ANTHROPIC_AUTH_TOKEN='a token', CLAUDE_CODE_USE_BEDROCK='1')
    s.ways = dict(pool=lambda: adapter(dict(s.options, **s.by_pool), s.other), proxy=lambda: adapter(s.options, dict(s.other, **PROXY)))
    s.place = tmp_path / 'place'

    def turn(given, text='the text', send=lambda do: do()):
        recovery.claude_turn(None, text, s.place, send, dict(harness='claude', adapter=given))
        return claude.said(s.place)
    s.turn = turn

    def lives(way):
        monkeypatch.setattr(recovery, 'reader_of', READER)
        change(s, 0, adapter=s.ways[way]())
    s.lives = lives
    return s


def turns(s):
    """The place of each turn that there was."""
    return sorted((recovery.folder(s.profile) / 'turns').glob('*/*'))


def entry_of(s, which):
    path = Path(s.profile['inventory'][0]['entries'][which]['entry'])
    return path if path.name == 'entry.json' else path / 'entry.json'


def change(s, which, **values):
    path = entry_of(s, which)
    path.write_text(json.dumps(dict(json.loads(path.read_text()), **values)))


# Who reads.

def moved(s, which, name, conversation, harness):
    """That Topic goes on in another harness, in a new session."""
    put_docs(core_store(s.profile, name), ('session', dict(id=f'{conversation}~9', conversation=conversation, harness=harness,
                                                           native_session='n', state=dict(state='open'))))


def test_the_reader_is_the_harness_in_which_most_of_its_conversations_live_today(night):  # noqa: F811
    s = night
    assert READER(s.profile)['harness'] == 'claude'  # one of each: the first that the profile names
    change(s, 2, adapters=dict(codex=dict(program='/the one it changed to', args=[])))
    moved(s, 2, 'coreagy', '100:3', 'codex')
    reader = READER(s.profile)
    assert reader['harness'] == 'codex' and reader['adapter'] == json.loads(entry_of(s, 1).read_text())['adapter']
    s.profile['inventory'][0]['entries'].pop(1)
    s.profile['inventory'][0]['entries'].pop(0)
    assert READER(s.profile)['adapter']['program'] == '/the one it changed to'


def test_a_conversation_that_is_not_its_own_says_nothing_of_where_it_lives(night):  # noqa: F811
    s = night
    change(s, 0, being='somebody else')
    assert READER(s.profile)['harness'] == 'codex'


def test_a_being_whose_harness_has_no_isolated_turn_has_no_reader_and_nobody_takes_its_place(night):  # noqa: F811
    s = night
    s.profile['inventory'][0]['entries'][:2] = []
    with pytest.raises(ValueError, match='no_reader: it lives in antigravity'):
        READER(s.profile)
    s.profile['inventory'][0]['entries'] = []
    with pytest.raises(ValueError, match='no_reader'):
        READER(s.profile)


def test_with_no_reader_nothing_goes_and_there_is_no_turn(night, monkeypatch, capsys):  # noqa: F811
    s = night
    s.export()
    monkeypatch.setattr(recovery, 'reader_of', lambda profile: (_ for _ in ()).throw(ValueError('no_reader')))
    assert s.read() == 2 and 'no_reader' in capsys.readouterr().err and s.asked == [] and turns(s) == []


def test_there_is_no_option_to_choose_it(night):  # noqa: F811
    s = night
    s.configure(recovery=dict(json.loads(Path(s.cfg).read_text())['recovery'], reader='codex'))
    with pytest.raises(ValueError):
        recovery.settings(json.loads(Path(s.cfg).read_text()))


def test_a_being_that_lives_in_codex_is_read_by_its_codex(native, monkeypatch):  # noqa: F811
    s = native
    monkeypatch.setattr(recovery, 'reader_of', READER)
    monkeypatch.setattr(claude, 'dispatch', None)
    s.profile_path.write_text(json.dumps(dict(json.loads(s.profile_path.read_text()), inventory=[dict(
        s.profile['inventory'][0], entries=s.profile['inventory'][0]['entries'][1:])])))
    s.export()
    s.reply = LESSON.replace('{}', 'patience')
    s.by_hand()
    assert len(s.wire) == 1 and 'read-by:fixture.codex@host' in s.memories()['patience'][1]['evidence']


# What a turn of Claude Code is given.

@pytest.mark.parametrize('way', ['pool', 'proxy'])
def test_it_reads_with_the_claude_of_the_being_and_says_who_lived_it_and_who_read_it(body, way):
    s = body
    s.lives(way)
    s.replies(answered(LESSON.replace('{}', 'patience').replace('"kind"', '"from":["e1","e2"],"kind"', 1)))
    s.export()
    s.by_hand()
    [call] = s.calls()
    assert 'question 0' in call['text'] and 'answer 2' in call['text'] and not any('question 0' in word for word in call['argv'])
    [(raw, meta)] = s.memories().values()
    assert {'lived-by:fixture.codex@host', 'read-by:fixture.claude@host'} <= set(meta['evidence'])
    assert 'by: fixture.codex@host. Read from its text, and written, by: fixture.claude@host.' in raw
    assert meta['source_instance'] == 'fixture.claude@host'
    assert s.files() == []


@pytest.mark.parametrize('way,account', [('pool', dict(CLAUDE_CONFIG_DIR='/seats/two')), ('proxy', GIVEN)])
def test_the_turn_has_the_model_of_the_body_one_way_to_its_account_and_nothing_else(body, way, account):
    s = body
    s.replies(answered('  an answer '))
    assert s.turn(s.ways[way]()) ['text'] == '  an answer '
    [call] = s.calls()
    env, argv = call['env'], call['argv']
    assert {k: v for k, v in env.items() if k not in OWN | {'LC_CTYPE', 'PWD', 'SHLVL', '_'}} == account
    assert env['HOME'] == str(s.place / 'home') and call['cwd'] == str(s.place / 'empty-cwd')
    assert env['CLAUDE_CODE_MAX_RETRIES'] == '0' and env['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] == str(recovery.OUTPUT_TOKENS)
    after = {word: argv[n + 1] for n, word in enumerate(argv[:-1])}
    assert (after['--model'], after['--effort'], after['--tools'], after['--setting-sources'], after['--max-turns']) == (MODEL, 'medium', '', '', '1')
    assert {'-p', '--strict-mcp-config', '--no-session-persistence', '--disable-slash-commands'} <= set(argv)
    assert call['text'] == 'the text' and stat.S_IMODE((s.place / 'home').stat().st_mode) == 0o700


def test_a_proxy_on_a_port_of_this_machine_serves_too(body):
    s = body
    s.replies(answered('x'))
    s.turn(s.adapter(dict(s.options, model='claude-opus-5-6'), dict(ANTHROPIC_BASE_URL=f'http://127.0.0.1:{s.seats.port}')))
    [call] = s.calls()
    assert call['env']['ANTHROPIC_BASE_URL'] == f'http://127.0.0.1:{s.seats.port}' and 'ANTHROPIC_UNIX_SOCKET' not in call['env']
    assert call['env']['CLAUDE_CODE_OAUTH_TOKEN'] == claude.PLACEHOLDER


@pytest.mark.parametrize('env,options,code', [
    ({}, {}, 'no_way_to_the_account'), (dict(ANTHROPIC_API_KEY='a key'), {}, 'no_way_to_the_account'),
    (dict(PROXY, ANTHROPIC_BASE_URL='https://api.example.com'), {}, 'no_way_to_the_account'),
    (dict(PROXY, ANTHROPIC_BASE_URL='http://localhost.example.com'), {}, 'no_way_to_the_account'),
    (dict(PROXY, CLAUDE_CODE_OAUTH_TOKEN='a login'), {}, 'no_way_to_the_account'),
    (dict(PROXY, ANTHROPIC_UNIX_SOCKET='seat.sock'), {}, 'no_proxy_socket'),
    (PROXY, dict(claude='claude'), 'no_program'), (PROXY, dict(model=''), 'no_model'),
    (PROXY, {'account-pool': '/pool.json'}, 'no_account_pool_broker'), (PROXY, dict(claude='/no/such/program'), 'no_program'),
    (PROXY, dict(model='anthropic:unheard-of'), 'anthropic:unheard-of')])
def test_a_body_with_no_way_of_its_own_reads_nothing_and_it_is_of_the_setup(body, env, options, code):
    s = body
    s.replies(answered('x'))
    with pytest.raises((ValueError, KeyError), match=code):
        s.turn(s.adapter(dict(s.options, **options), env))
    assert s.calls() == []


def test_a_pool_with_no_seat_left_gives_the_text_to_nobody(body):
    s = body
    s.pool()
    with pytest.raises(ValueError, match='pool_unavailable'):
        s.turn(s.ways['pool']())
    assert s.calls() == []


def test_what_a_limit_refuses_goes_to_no_other_account_of_the_proxy(body, capsys):
    s = body
    s.lives('proxy')
    s.asks_the_proxy()
    s.export()
    s.seats.spent.add('first')
    assert s.read() == 1 and s.read() == 2
    [(account, _)] = s.seats.sent
    assert account == 'first' and s.seats.asked == ['/daimon/never-moved'] and '"api_error_status": 429' in capsys.readouterr().out


@pytest.mark.parametrize('answers', ['an older proxy', 200, 302, 500, 'nothing', 'nobody'])
def test_a_proxy_that_does_not_guarantee_it_gets_no_text(body, monkeypatch, capsys, answers):
    s = body
    monkeypatch.setattr(claude, 'PROXY_SECONDS', 0.3, raising=False)
    s.lives('proxy')
    s.asks_the_proxy()
    s.export()
    s.seats.honours, s.seats.answers = answers != 'an older proxy', answers if answers in (200, 302, 500, 'nothing') else None
    if answers == 'nobody':
        os.rename(SOCKET, SOCKET + '.away')
    assert s.read() == 2
    if answers == 'nobody':
        os.rename(SOCKET + '.away', SOCKET)
    assert s.seats.sent == [] and 'proxy_may_change_the_account' in capsys.readouterr().err and turns(s) == []
    s.seats.honours, s.seats.answers = True, None
    assert s.read() == 0 and len(s.seats.sent) == 1


@pytest.mark.parametrize('when', ['it is read', 'the text is asked for'])
@pytest.mark.parametrize('what', ['its being', 'its adapter'])
def test_an_entry_that_changes_after_it_was_proved_gives_no_text_to_what_it_names_now(body, monkeypatch, capsys, when, what):
    s = body
    s.lives('pool')
    s.replies(answered('nothing new'))
    s.export()
    before, left = entry_of(s, 0).read_text(), [True]
    module, name = (recovery, 'lives_in') if when == 'it is read' else (recovery.harvest, 'file_question')
    real = getattr(module, name)

    def swapped(*args, **how):
        if left:
            left.clear()
            change(s, 0, adapter=s.ways['proxy'](), **(dict(being='somebody else') if what == 'its being' else {}))
        return real(*args, **how)
    monkeypatch.setattr(module, name, swapped)
    assert s.read() == 2 and left == [] and s.calls() == [] and 'the entry of its reader' in capsys.readouterr().err and turns(s) == []
    entry_of(s, 0).write_text(before)
    assert s.read() == 0 and 'CLAUDE_CONFIG_DIR' in s.calls()[0]['env']


@pytest.mark.parametrize('reply,why', [
    ([INIT, dict(type='assistant', message=dict(model='<synthetic>'), error='rate_limit'), dict(
        type='result', subtype='success', is_error=True, api_error_status=429, result="the provider's own words")], '"api_error_status": 429'),
    (answered('x', stop_reason='refusal'), '"stop_reason": "refusal"'), (answered(LESSON, safety_stops=1), 'provider stopped'), (answered('  '), 'no text of the model'),
    (answered('x', model='claude-haiku-5-5'), 'another model'), (answered('x', model='<synthetic>'), 'no text of the model'), ([INIT], 'no result'), ([], 'no result')])
def test_what_is_no_answer_says_why_without_the_words_of_its_provider(body, reply, why):
    s = body
    s.replies(reply)
    left = s.turn(s.ways['proxy']())
    assert left['text'] is None and why in left['why'] and 'own words' not in left['why'] and len(s.calls()) == 1


def test_a_dated_name_of_the_model_is_that_model(body):
    s = body
    s.replies(answered('x', model=f'{MODEL}-20261224'))
    assert s.turn(s.ways['proxy']())['text'] == 'x'


@pytest.mark.parametrize('way', ['pool', 'proxy'])
def test_without_the_permission_the_program_does_not_even_start(body, way):
    s = body
    s.replies(answered('x'))

    def no(do):
        raise permission.NotPermitted('STOP is present', stop=True)
    with pytest.raises(permission.NotPermitted):
        s.turn(s.ways[way](), send=no)
    assert s.calls() == []


# One order, at most one turn, and what it says.

def asleep(s, reply, way='pool'):
    """Three parts that wait, of a being that lives in Claude."""
    s.lives(way)
    s.asleep(8, 9)
    s.export()
    s.replies(reply)
    return s


def answers(s):
    return sorted(recovery.harvest.state_paths(s.profile)[2].glob('*.json'))


def test_no_sleep_calls_a_model_for_the_recovery(body):
    s = asleep(body, answered('nothing new'))
    for _ in range(2):
        s.night()
        assert 'recovery: 3 part(s) not read yet' in last_sleep(s)
    assert s.calls() == [] and turns(s) == [] and 'recovery' not in s.told()


@pytest.mark.parametrize('way', ['pool', 'proxy'])
def test_one_order_is_one_turn_and_it_says_what_there_is_to_look_at(body, capsys, way):
    s = asleep(body, answered(LESSON), way)
    assert s.read() == 0 and len(s.calls()) == 1 and len(answers(s)) == 1
    title, answer, file, program, use = capsys.readouterr().out.splitlines()
    [place] = turns(s)
    assert title == f"Asleep, part 1 of 1 [{of(s, '100:7')['id'][:8]}]" and answer == 'answer: saved, and read again: 1 item(s)'
    assert file == f'file of the turn: {place}/events.jsonl' and Path(file.partition(': ')[2]).is_file()
    assert program == 'program: it ended with exit code 0' and use == f'use: {json.dumps(PLAN)}'


def test_each_reading_of_use_is_said_as_it_came_and_nothing_is_concluded(body, capsys):
    reply, readings = answered('nothing new'), [PLAN, dict(PLAN, isUsingOverage=True), None, {}, dict(isUsingOverage=False, rateLimitType='unknown')]
    reply[2:3] = [dict(type='rate_limit_event', rate_limit_info=one) for one in readings]
    s = asleep(body, reply)
    assert s.read() == 0
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith('use')] == [f'use: {json.dumps(one)}' for one in readings]


def test_with_no_reading_of_use_it_says_so(body, capsys):
    reply = answered('nothing new')
    del reply[2]
    s = asleep(body, reply)
    assert s.read() == 0 and 'use: its provider said nothing of it' in capsys.readouterr().out


def test_a_program_that_could_not_write_its_last_line_says_its_exit_code_and_calls_nobody_else(body, capsys):
    """The one that stopped #185: a paid use whose notice was never written. Its answer is saved, and somebody sees that it ended badly."""
    s = asleep(body, answered(LESSON) + [dict(type='rate_limit_event', rate_limit_info=dict(PLAN, isUsingOverage=True))])
    here = s.tmp / 'claude body'
    program = (here / 'claude').read_text()
    (here / 'claude').write_text(program.partition('for event in')[0] + '''import resource, signal
events = json.loads((here / 'reply.json').read_text())
for event in events[:-1]:
    print(json.dumps(event), flush=True)
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (os.fstat(1).st_size,) * 2)
try:
    os.write(1, (json.dumps(events[-1]) + '\\n').encode())
except OSError:
    os._exit(1)
''')
    assert s.read() == 0
    out = capsys.readouterr().out
    assert 'program: it ended with exit code 1' in out and 'answer: saved' in out and 'use: ' in out and json.dumps(dict(PLAN, isUsingOverage=True)) not in out and len(s.calls()) == 1


def test_a_line_that_nobody_can_read_is_told(body, capsys):
    s = asleep(body, answered('nothing new'))
    program = s.tmp / 'claude body' / 'claude'
    program.write_text(program.read_text() + "print('{cut', end='')\n")
    assert s.read() == 0 and '1 line(s) of its file cannot be read' in capsys.readouterr().out


def test_a_part_with_a_turn_that_is_not_saved_is_not_asked_again_without_a_word(body, monkeypatch, capsys):
    s = asleep(body, answered(LESSON))
    accept, name = recovery.harvest.accept_read, of(s, '100:7')['id'][:8]
    monkeypatch.setattr(recovery.harvest, 'accept_read', lambda *a, **k: (_ for _ in ()).throw(OSError(28, 'no space')))
    assert s.read() == 1 and 'answer: NOT saved: OSError' in capsys.readouterr().out
    for args in ((), (name,)):
        assert s.read(*args) == 2
        said = capsys.readouterr().err
        assert f'read {name} --save' in said and f'read {name} --ask-again' in said and 'program: it ended' in said
    monkeypatch.setattr(recovery.harvest, 'accept_read', accept)
    assert len(s.calls()) == 1 and answers(s) == []
    assert s.read(name, '--save') == 0 and len(s.calls()) == 1 and len(answers(s)) == 1
    assert s.read(name) == 2 and s.read(of(s, '100:8')['id'][:8], '--save') == 2 and len(s.calls()) == 1


def test_an_empty_answer_after_its_provider_stopped_one_is_not_nothing_new(body, capsys):
    """As Claude Code 2.1.354 leaves it: it asked a second time by itself, and that answer ended well, with an empty block."""
    s = asleep(body, answered('It was stopped. <harvest>{"items":[]}</harvest>', num_turns=2, safety_stops=1))
    name = of(s, '100:7')['id'][:8]
    assert s.read(name) == 1 and 'its provider stopped an answer' in capsys.readouterr().out
    assert s.read(name, '--save') == 1 and answers(s) == [] and s.calls()[0]['env']['CLAUDE_CODE_DISABLE_REFUSAL_RETRY'] == '1'
    s.night()
    s.night()
    assert Path(of(s, '100:7')['file']).exists() and len(s.calls()) == 1


def test_to_ask_again_is_another_turn_and_the_first_one_stays(body, capsys):
    s = asleep(body, answered('no block here'))
    name = of(s, '100:7')['id'][:8]
    assert s.read(name) == 1 and 'answer: NOT saved: ValueError: answer has no <harvest> block' in capsys.readouterr().out
    assert s.read(name, '--save') == 1 and len(s.calls()) == 1
    s.replies(answered('nothing new'))
    assert s.read(name, '--ask-again') == 0 and len(s.calls()) == 2 and [place.name for place in turns(s)] == ['1-claude', '2-claude']


@pytest.mark.parametrize('dies', ['before', 'after'])
def test_what_was_cut_is_an_earlier_turn_and_what_it_left_can_be_saved(body, dies):
    s = asleep(body, answered(LESSON))
    child = os.fork()
    if not child:
        ask = claude.ask
        claude.ask = lambda *args: (ask(*args) if dies == 'after' else None, os.kill(os.getpid(), signal.SIGKILL))
        s.read()
    os.waitpid(child, 0)
    name = of(s, '100:7')['id'][:8]
    assert s.read(name) == 2 and s.read(name, '--save') == (0 if dies == 'after' else 1) and len(s.calls()) == (dies == 'after')


def test_while_its_reader_works_nothing_is_asked_or_saved(body, capsys):
    s = asleep(body, answered(LESSON))
    name = of(s, '100:7')['id'][:8]
    assert s.read(name) == 0
    [saved], [place] = answers(s), turns(s)
    saved.unlink()
    with open(place / claude.EVENTS, 'rb') as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        assert s.read(name) == s.read(name, '--save') == s.read(name, '--ask-again') == 2 and 'still working' in capsys.readouterr().err
    assert len(s.calls()) == 1


def test_of_two_at_once_the_second_is_refused(body, capsys):
    s = asleep(body, answered('nothing new'))
    with recovery.alone(s.profile):
        assert s.read() == 2 and 'another `read` is at work' in capsys.readouterr().err
    assert s.calls() == [] and s.read() == 0


def test_nothing_deletes_what_a_turn_left(body):
    s = asleep(body, answered(LESSON))
    assert s.read() == 0
    s.replies([])
    assert s.read() == 1
    s.night()
    s.night()
    assert len(turns(s)) == 2 and all((place / claude.EVENTS).exists() for place in turns(s))


@pytest.mark.parametrize('way', ['pool', 'proxy'])
def test_turns_that_cannot_be_listed_are_not_none_and_nothing_of_them_is_lost(body, monkeypatch, capsys, way):
    s = asleep(body, answered(LESSON), way)
    accept, name = recovery.harvest.accept_read, of(s, '100:7')['id'][:8]
    monkeypatch.setattr(recovery.harvest, 'accept_read', lambda *a, **k: (_ for _ in ()).throw(OSError(28, 'no space')))
    assert s.read(name) == 1
    monkeypatch.setattr(recovery.harvest, 'accept_read', accept)
    [place] = turns(s)
    place.parent.chmod(0o300)  # it can be reached and deleted by its name, and not listed
    try:
        for args in ((), ('--save',), ('--ask-again',)):
            assert s.read(name, *args) == 2 and 'nobody knows which turns' in capsys.readouterr().err
        assert recovery.main(['status', '--config', s.cfg]) == 0 and 'nobody knows which turns' in capsys.readouterr().out
        with pytest.raises(ValueError, match='nobody knows which turns'):
            recovery.askable(harvest_sueno.load(s.cfg)[0], s.profile, set(), 'a-wake')
        with monkeypatch.context() as m:  # and what a call did not make, it does not delete
            m.setattr(recovery, 'turns_of', lambda *args: [])
            assert s.read(name) == 2
    finally:
        place.parent.chmod(0o700)
    assert len(s.calls()) == 1 and s.read(name, '--save') == 0 and len(s.calls()) == 1 and len(answers(s)) == 1


def test_what_fails_after_it_was_asked_is_not_told_as_nothing_asked(body, monkeypatch, capsys):
    s = asleep(body, answered(LESSON))
    real, name = Path.read_bytes, of(s, '100:7')['id'][:8]

    def broken(path):
        if path.name == claude.EVENTS:
            raise OSError(5, 'Input/output error')
        return real(path)
    with monkeypatch.context() as m:
        m.setattr(Path, 'read_bytes', broken)
        assert s.read(name) == 1
    [place], out = turns(s), capsys.readouterr().out
    assert 'nobody knows how it went' in out and f'file of the turn: {place}/events.jsonl' in out and len(s.calls()) == 1
    assert s.read(name, '--save') == 0 and len(s.calls()) == 1


def test_a_saved_answer_that_cannot_be_read_stops_every_question(body, capsys):
    s = asleep(body, answered('nothing new'))
    folder = recovery.harvest.state_paths(s.profile)[2]
    folder.mkdir(exist_ok=True)
    (folder / f"{of(s, '100:8')['id']}.json").write_text('{cut')
    assert s.read() == 2 and 'these saved answers cannot be read' in capsys.readouterr().err and s.calls() == []


def test_an_answer_whose_conversation_was_excluded_meanwhile_waits_in_its_file(body, capsys):
    s = asleep(body, answered(LESSON))
    program, name = s.tmp / 'claude body' / 'claude', of(s, '100:7')['id'][:8]
    config = json.loads(Path(s.cfg).read_text())
    program.write_text(program.read_text() + f'Path({s.cfg!r}).write_text({json.dumps(dict(config, not_harvested={"100:7": "it moves"}))!r})\n')
    assert s.read(name) == 1 and 'NOT saved: its conversation is excluded' in capsys.readouterr().out and answers(s) == []
    assert s.read(name, '--save') == 2
    s.configure(not_harvested={})
    assert s.read(name, '--save') == 0 and len(s.calls()) == 1


def test_a_sleep_that_runs_holds_the_orders_by_hand(body, capsys):
    s = asleep(body, answered('nothing new'))
    s.wake()
    assert s.read() == 2 and 'a sleep is running' in capsys.readouterr().err and s.calls() == []


# With native Codex.

def test_codex_says_each_reading_of_its_credits_and_when_it_came(native, monkeypatch, capsys):  # noqa: F811
    s = native
    s.export()
    s.reply, s.limits = LESSON, [limits(), limits((True, False), 40, secondary=dict(usedPercent=100), rateLimitReachedType='x')]
    assert s.read() == 0 and len(s.wire) == 1
    out = capsys.readouterr().out.splitlines()
    readings = [json.loads(line.partition(': ')[2]) for line in out if line.startswith('use: ')]
    assert [{k: v for k, v in one.items() if k != 'at'} for one in readings] == [
        dict(has_credits=False, unlimited=False, used_percent=3, limit_reached=False, came='after its usage'),
        dict(has_credits=True, unlimited=False, used_percent=100, limit_reached=True, came='after its usage')]
    assert all(recovery.harvest.parse_time(one['at']) for one in readings) and 'program: its turn was completed, and then it was stopped' in out
    assert '/dispatches/' in out[2] and Path(out[2].partition(': ')[2]).is_file()


def test_a_codex_turn_that_failed_says_why_and_is_not_asked_again_without_a_word(native, capsys):  # noqa: F811
    s = native
    s.export()
    s.reply = lambda request: s.failure('terminal_failure', native=dict(codexErrorInfo='usageLimitExceeded'))
    assert s.read() == 1 and 'its turn failed (usageLimitExceeded)' in capsys.readouterr().out
    assert s.read() == 2 and len(s.wire) == 1


@pytest.mark.parametrize('dies', ['before its program is closed', 'while it is closed'])
def test_an_answer_of_codex_is_kept_before_its_program_is_waited_for(native, monkeypatch, dies):  # noqa: F811
    s, run_turn = native, bounded_native_turn.run_turn
    s.export()
    s.reply, name = LESSON, of(s, '100:7')['id'][:8]

    def then(*args, **how):
        content, _ = run_turn(*args, **how)
        assert json.loads(content)['answer'] == LESSON
        if dies == 'while it is closed':
            raise TimeoutError
        os.kill(os.getpid(), signal.SIGKILL)
    child = os.fork()
    if not child:
        bounded_native_turn.run_turn = then
        s.read(name)
        os._exit(0)
    os.waitpid(child, 0)
    if dies.startswith('before'):
        assert s.read(name) == 2 and answers(s) == []
        assert s.read(name, '--save') == 0
    assert s.wire == [] and len(answers(s)) == 1


def test_an_answer_of_codex_that_is_not_valid_is_not_kept_as_one(native, capsys):  # noqa: F811
    s = native
    s.export()
    s.reply = 7
    assert s.read() == 1 and 'NOT saved: no answer that can be used' in capsys.readouterr().out
    assert s.read(of(s, '100:7')['id'][:8], '--save') == 1 and answers(s) == [] and len(s.wire) == 1
