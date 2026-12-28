"""Who reads for a being, and the isolated turn of Claude Code. The program and the account pool are false ones, that run
as real processes and say what they were given; no model runs, and nothing leaves this machine."""
import errno
import fcntl
import http.server
import json
import os
import socketserver
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import claude_memory_provider as claude
import harvest_permission as permission
import harvest_recovery as recovery
import harvest_sueno
from tests.test_harvest_recovery import (  # noqa: F401 - fixtures
    LESSON, READER, TURN, alone, answer_to, closed, lived_there, resume, native, night, nights, old, profile)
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
       'CLAUDE_CODE_MAX_RETRIES', 'CLAUDE_CODE_MAX_OUTPUT_TOKENS'}
MODEL = 'claude-opus-5-6'
# As Claude Code 2.1.354 says them, seen with a false provider on a local socket.
INIT = dict(type='system', subtype='init', model=MODEL)
PLAN = dict(status='allowed', resetsAt=1999999999, rateLimitType='five_hour', overageStatus='rejected', isUsingOverage=False)


def answered(text, model=MODEL, **final):
    return [INIT, dict(type='assistant', message=dict(model=model)),
            dict(type='rate_limit_event', rate_limit_info=dict(PLAN)),
            dict(dict(type='result', subtype='success', is_error=False, stop_reason='end_turn', terminal_reason='completed', result=text), **final)]


def failed(status, error, *, window=None, words='the provider\'s own words', first=(), **final):
    """What Claude Code 2.1.354 says of a provider that refuses, as seen with a false provider on a local socket."""
    return [INIT, *first, *([dict(type='rate_limit_event', rate_limit_info=dict(status='rejected', rateLimitType=window, resetsAt=9, isUsingOverage=False))] if window else []),
            dict(type='assistant', message=dict(model='<synthetic>'), error=error),
            dict(dict(type='result', subtype='success', is_error=True, api_error_status=status, terminal_reason='api_error', result=words), **final)]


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
    s.turn = lambda given, text='the text', send=lambda do: do(): answer_to(s.place, 'claude', lambda: TURN(
        harvest_sueno.load(s.cfg)[0], text, s.place, send, dict(harness='claude', adapter=given)))

    def lives(way):
        monkeypatch.setattr(recovery, 'native_turn', TURN)
        monkeypatch.setattr(recovery, 'reader_of', READER)
        change(s, 0, adapter=s.ways[way]())
    s.lives = lives
    return s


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
    with pytest.raises(recovery.Refused, match='no_reader: it lives in antigravity'):
        READER(s.profile)
    s.profile['inventory'][0]['entries'] = []
    with pytest.raises(recovery.Refused, match='no_reader'):
        READER(s.profile)


def test_with_no_reader_the_lane_stops_and_nothing_counts_against_its_part(night, monkeypatch):  # noqa: F811
    s = night
    s.export()
    monkeypatch.setattr(recovery, 'reader_of', lambda profile: (_ for _ in ()).throw(recovery.Refused('no_reader')))
    s.night()
    assert s.asked == [] and 'it stopped at a refusal (no_reader)' in last_sleep(s)
    assert not any(part.get('tries') for part in s.state()['parts']) and len(s.files()) == 1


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
    s.night()
    assert len(s.wire) == 1 and 'read-by:fixture.codex@host' in s.memories()['patience'][1]['evidence']


# What a turn of Claude Code is given.

@pytest.mark.parametrize('way', ['pool', 'proxy'])
def test_a_night_reads_with_the_claude_of_the_being_and_says_who_lived_it_and_who_read_it(body, way):
    s = body
    s.lives(way)
    s.replies(answered(LESSON.replace('{}', 'patience').replace('"kind"', '"from":["e1","e2"],"kind"', 1)))
    s.export()
    s.night()
    [call] = s.calls()
    assert 'question 0' in call['text'] and 'answer 2' in call['text'] and not any('question 0' in word for word in call['argv'])
    [(raw, meta)] = s.memories().values()
    assert {'lived-by:fixture.codex@host', 'read-by:fixture.claude@host'} <= set(meta['evidence'])
    assert 'by: fixture.codex@host. Read from its text, and written, by: fixture.claude@host.' in raw
    assert meta['source_instance'] == 'fixture.claude@host'
    assert not [p for p in (recovery.folder(s.profile) / 'turns').rglob('*') if p.is_file()] and s.files() == []


@pytest.mark.parametrize('way,account', [('pool', dict(CLAUDE_CONFIG_DIR='/seats/two')), ('proxy', GIVEN)])
def test_the_turn_has_the_model_of_the_body_one_way_to_its_account_and_nothing_else(body, way, account):
    s = body
    s.replies(answered('  an answer '))
    assert s.turn(s.ways[way]()) == '  an answer '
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
    (PROXY, dict(model='anthropic:unheard-of'), 'reader_setup')])
def test_a_body_with_no_way_of_its_own_reads_nothing_and_it_is_of_the_setup(body, env, options, code):
    s = body
    s.replies(answered('x'))
    with pytest.raises(recovery.Refused, match=f'^{code}'):
        s.turn(s.adapter(dict(s.options, **options), env))
    assert s.calls() == []


# What ends the lane, and what counts against its part.

@pytest.mark.parametrize('way', ['pool', 'proxy'])
@pytest.mark.parametrize('reply,code', [
    (failed(429, 'rate_limit', window='five_hour'), 'usageLimitExceeded'), (failed(429, 'rate_limit'), 'rateLimitExceeded'),
    (failed(529, 'server_error'), 'serverOverloaded')])
def test_the_first_refusal_for_quota_ends_the_lane_with_one_call(body, way, reply, code):
    s = body
    s.lives(way)
    s.asleep(8, 9)
    s.export()
    s.replies(reply)
    s.night()
    assert len(s.calls()) == 1 and f'it left no usable answer ({code})' in last_sleep(s) and 'own words' not in last_sleep(s)
    assert not any(part.get('tries') for part in s.state()['parts']) and len(s.files()) == 3
    if way == 'pool':
        assert s.selected() == ['[]']  # no second seat
    s.replies(answered('nothing new'))
    s.night()
    assert len(s.calls()) == 1 and closed(s) and f'({code})' in s.told()['recovery'][0][0]  # to see which ones come often
    assert recovery.off_now(s.profile)['reason'] == code and resume(s) == 0
    s.night()
    assert 'recovery' not in s.told() and s.files() == []


def test_a_pool_with_no_seat_left_gives_the_text_to_nobody(body):
    s = body
    s.pool()
    with pytest.raises(recovery.Refused, match='pool_unavailable'):
        s.turn(s.ways['pool']())
    assert s.calls() == []


# A proxy with more than one account.

def test_what_a_limit_refuses_goes_to_no_other_account_of_the_proxy_and_is_read_in_another_sleep(body):
    s = body
    s.lives('proxy')
    s.asks_the_proxy()
    s.asleep(8)
    s.export()
    s.seats.spent.add('first')
    s.night()
    [(account, text)] = s.seats.sent
    assert account == 'first' and 'it left no usable answer (usageLimitExceeded)' in last_sleep(s)
    assert len(s.files()) == 2 and not any(part.get('tries') or part.get('why') for part in s.state()['parts'])
    s.night()
    assert len(s.seats.sent) == 1 and closed(s) and resume(s) == 0
    s.night()
    assert [account for account, _ in s.seats.sent] == ['first', 'second', 'second'] and s.files() == []
    assert text in [given for _, given in s.seats.sent[1:]] and s.seats.asked == ['/daimon/never-moved'] * 3


@pytest.mark.parametrize('answers', ['an older proxy', 200, 302, 500, 'nothing', 'nobody'])
def test_a_proxy_that_does_not_guarantee_it_gets_no_text(body, monkeypatch, answers):
    s = body
    monkeypatch.setattr(claude, 'PROXY_SECONDS', 0.3, raising=False)
    s.lives('proxy')
    s.asks_the_proxy()
    s.export()
    s.seats.honours, s.seats.answers = answers != 'an older proxy', answers if answers in (200, 302, 500, 'nothing') else None
    s.seats.spent.add('first')
    if answers == 'nobody':
        os.rename(SOCKET, SOCKET + '.away')
    s.night()
    if answers == 'nobody':
        os.rename(SOCKET + '.away', SOCKET)
    assert s.seats.sent == [] and 'proxy_may_change_the_account' in last_sleep(s)
    assert len(s.files()) == 1 and not any(part.get('tries') or part.get('why') for part in s.state()['parts'])
    s.seats.honours, s.seats.answers = True, None
    s.seats.spent.clear()
    s.night()
    assert len(s.seats.sent) == 1 and s.files() == []


# A seat that went past its plan, and an entry that changes.

SOON = int(time.time()) + 3600
BY_USE = dict(status='rejected', rateLimitType='overage', isUsingOverage=True, resetsAt=SOON)
WAYS = pytest.mark.parametrize('way', ['pool', 'proxy'])


def paid(text='nothing new', **info):
    events = answered(text)
    events[2]['rate_limit_info'] = dict(BY_USE, **info)
    return events


def asleep(s, way, reply):
    """Three parts that wait, of a being that lives in Claude."""
    s.lives(way)
    s.asleep(8, 9)
    s.export()
    s.replies(reply)
    return s


def answers(s):
    return sorted(recovery.harvest.state_paths(s.profile)[2].glob('*.json'))


def switched_off(s, paid_use=True, answer='saved'):
    """The lane is off: the report and the alert say it, only what was checked, and nothing of an account."""
    assert closed(s)
    [(summary, action)] = s.told()['recovery']
    for said in (last_sleep(s), summary + action):
        assert ('paid by use, past its plan' in said) == (paid_use is True)
        assert ('nobody knows whether' in said or 'is not known' in said) == (paid_use is None or answer == 'unknown')
        assert ('nswer is saved' in said) == (answer == 'saved') and ('whole in' in said) == (answer in ('whole', 'unreadable'))
        assert ('left no usable answer' in said) == (answer == 'missing')
        assert not any(name in said for name in ('two', 'three', '/seats'))
    assert not any(name in recovery.record_of(s.profile).read_text() for name in ('two', '/seats', 'paid', 'overage')) or answer == 'unknown'
    return True


def only_resume_ends_it(s, calls=1, left=2):
    """No sleep reads a part, not even without its block for a night; the harvest goes on; then `resume`, and all is read."""
    s.replies(answered('nothing new'))
    [(rid, _)] = [(rid, r) for rid, (_, r) in s.pending().items() if r['destination'] == '100:2']
    s.says(rid, LESSON.replace('{}', 'thrift'))
    s.sh('night')  # the same sleep, started again
    config = json.loads(Path(s.cfg).read_text())
    for block in (config, {k: v for k, v in config.items() if k != 'recovery'}, config):
        Path(s.cfg).write_text(json.dumps(block))
        s.night()
        assert len(s.calls()) == calls and len(s.files()) == left
    assert closed(s) and 'thrift' in s.memories()
    assert resume(s) == 0 and resume(s) == 2
    for _ in range(2):
        s.night()
    assert s.files() == [] and 'recovery' not in s.told() and len(answers(s)) >= 3
    assert len(s.calls()) == calls + left


@WAYS
@pytest.mark.parametrize('info', [dict(), dict(status='allowed'), dict(rateLimitType='five_hour'),
                                  dict(rateLimitType='five_hour', isUsingOverage=False, overageInUse=True), dict(isUsingOverage=False)])
def test_past_its_plan_the_answer_is_kept_and_nothing_else_is_read_until_somebody_says_so(body, way, info):
    s = asleep(body, way, paid(**info))
    s.night()
    assert len(s.calls()) == 1 and len(s.files()) == 2 and switched_off(s)
    only_resume_ends_it(s)


def test_what_is_paid_after_it_was_released_switches_it_off_again(body, capsys):
    s = asleep(body, 'pool', paid())
    s.night()
    capsys.readouterr()
    assert recovery.main(['status', '--config', s.cfg]) == 0
    off = json.loads(capsys.readouterr().out)['switched_off']
    assert (off['paid_by_use'], off['answer']) == (True, 'saved')
    resume(s)
    s.night()
    s.night()
    assert len(s.calls()) == 2 and len(s.files()) == 1 and switched_off(s)


def test_an_answer_with_no_paid_use_switches_nothing_off(body):
    s = asleep(body, 'pool', answered('nothing new'))
    s.night()
    assert len(s.calls()) == 3 and s.files() == [] and resume(s) == 2 and not recovery.record_of(s.profile).exists()


@pytest.mark.parametrize('reply', ['not usable', 'refused', 'slow'])
def test_paid_use_with_no_answer_to_keep_switches_it_off_too(body, monkeypatch, reply):
    s = asleep(body, 'pool', paid('<harvest>{broken') if reply == 'not usable' else
               [paid()[2], *failed(500, 'server_error')] if reply == 'refused' else paid()[:3])
    real = claude.ask.__defaults__[0]
    if reply == 'slow':
        def slow(command, **how):
            real(command, **how)
            raise subprocess.TimeoutExpired(command, how['timeout'])
        monkeypatch.setattr(claude.ask, '__defaults__', (slow,))
    s.night()
    monkeypatch.setattr(claude.ask, '__defaults__', (real,))
    assert len(s.calls()) == 1 and len(s.files()) == 3 and switched_off(s, answer='missing')
    assert {'not usable': '(answer_not_usable)', 'refused': '(http_500)', 'slow': '(timeout)'}[reply] in s.told()['recovery'][0][0]
    only_resume_ends_it(s, left=3)


# What a turn left, read once.

@pytest.mark.parametrize('events,text,paid_use', [
    (answered('x'), 'x', False), (paid('x'), 'x', True), (failed(429, 'rate_limit', window='five_hour'), None, False),
    ([e for e in answered('x') if e['type'] != 'rate_limit_event'], 'x', None),  # nobody said it
    ([dict(e, rate_limit_info=dict(status='allowed', isUsingOverage=False)) if 'rate_limit_info' in e else e for e in answered('x')], 'x', None),
    ([paid()[2], *answered('x')], 'x', True), (paid('x')[:3], None, True), (answered('x')[:3], None, None), ([], None, None)])
def test_what_a_turn_left_says_its_answer_and_whether_it_was_paid_only_when_it_is_said(tmp_path, events, text, paid_use):
    file = tmp_path / claude.EVENTS
    file.write_text(''.join(json.dumps(event) + '\n' for event in events))
    said = claude.said(tmp_path)
    assert (said['text'], said['paid'], said['read']) == (text, paid_use, True)
    if events:
        file.write_text(file.read_text() + '{"type": "rate_lim')  # what was cut in the middle of a line may be anything
        cut = claude.said(tmp_path)
        assert (cut['text'], cut['paid']) == (text, True if paid_use else None)  # the answer is one whole line, and paid use may be in the cut one


def test_a_file_that_cannot_be_read_says_nothing_of_paid_use(tmp_path):
    assert claude.said(tmp_path)['paid'] is None and claude.said(tmp_path)['read']
    (tmp_path / claude.EVENTS).mkdir()
    said = claude.said(tmp_path)
    assert said['paid'] is None and not said['read'] and said['text'] is None


# The three faults that SabioAstra reproduced (review of #185).

@WAYS
@pytest.mark.parametrize('how', ['no permission', 'an error of the disk'])
def test_an_answer_that_cannot_be_read_gives_no_permission_for_another_call(body, monkeypatch, way, how):
    s = asleep(body, way, paid(LESSON.replace('{}', 'ORIGINAL')))
    s.night()
    [answer] = answers(s)
    before, read = answer.read_bytes(), Path.read_text
    if how == 'no permission':
        answer.chmod(0)
    else:
        monkeypatch.setattr(Path, 'read_text', lambda self, *a, **k: (_ for _ in ()).throw(OSError(errno.EIO, 'x')) if self == answer else read(self, *a, **k))
    for _ in range(2):
        s.night()
        assert len(s.calls()) == 1 and switched_off(s, answer='unreadable')
    assert resume(s) == 2 and len(s.calls()) == 1
    monkeypatch.setattr(Path, 'read_text', read)
    answer.chmod(0o600)
    s.night()
    assert len(s.calls()) == 1 and switched_off(s) and answer.read_bytes() == before and resume(s) == 0
    s.replies(answered('nothing new'))
    s.night()
    assert len(s.calls()) == 3 and s.files() == [] and 'recovery' not in s.told()


@WAYS
@pytest.mark.parametrize('breaks', [KeyboardInterrupt(), OSError(errno.ENOSPC, 'no space')], ids=['a cut', 'a full disk'])
def test_a_paid_answer_that_was_not_saved_is_saved_later_and_is_never_asked_for_again(body, monkeypatch, way, breaks):
    s = asleep(body, way, paid(LESSON.replace('{}', 'ORIGINAL')))
    write, left = recovery.harvest.checkpoint, [True]

    def broken(path, value):
        if left and path.parent.name == 'answers':
            left.clear()
            raise breaks
        write(path, value)
    monkeypatch.setattr(recovery.harvest, 'checkpoint', broken)
    if isinstance(breaks, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            s.night()
        s.replies(answered('nothing new'))
        s.sh('night')  # which ends it with what was left
    else:
        s.night()
        assert left == [] and answers(s) == [] and switched_off(s, answer='whole')
        s.replies(answered('nothing new'))
        s.night()
    assert len(s.calls()) == 1 and switched_off(s) and 'ORIGINAL' in answers(s)[0].read_text()
    only_resume_ends_it(s)
    texts = [call['text'] for call in s.calls()]
    assert len(texts) == len(set(texts)) == 3 and 'ORIGINAL' in s.memories()


@WAYS
@pytest.mark.parametrize('fails', range(3))
def test_one_error_in_reading_what_a_turn_left_is_no_paid_use_and_no_permission(body, monkeypatch, way, fails):
    s = asleep(body, way, answered(LESSON.replace('{}', 'ORIGINAL')))
    read, reads = Path.read_bytes, []

    def once(self):
        if self.name == claude.EVENTS:
            reads.append(1)
            if len(reads) == fails + 1:
                raise OSError(errno.EIO, 'x')
        return read(self)
    monkeypatch.setattr(Path, 'read_bytes', once)
    s.night()
    assert len(s.calls()) == (fails + 1 if fails < 3 else 3)  # nobody else is asked in that sleep
    assert 'paid by use, past its plan' not in last_sleep(s)
    s.night()
    s.night()
    texts = [call['text'] for call in s.calls()]
    assert len(texts) == len(set(texts)) == 3 and s.files() == [] and 'recovery' not in s.told() and resume(s) == 2
    assert 'nobody was asked again' in s.report()


# A sleep that is cut, or that fails to read or to write, at each point of the lane.

@WAYS
def test_a_cut_after_the_answer_is_ended_by_the_next_sleep_and_asks_nobody_again(body, monkeypatch, way):
    s = asleep(body, way, answered(LESSON.replace('{}', 'ORIGINAL')))
    ask = claude.ask

    def cut(*args, **how):
        ask(*args, **how)
        raise KeyboardInterrupt
    monkeypatch.setattr(claude, 'ask', cut)
    with pytest.raises(KeyboardInterrupt):
        s.night()
    monkeypatch.setattr(claude, 'ask', ask)
    s.replies(answered('nothing new'))
    s.sh('night')
    assert 'its answer was in its file' in last_sleep(s).lower() and len(answers(s)) == 3 and len(s.calls()) == 3
    [saved] = [a for a in map(json.loads, (path.read_text() for path in answers(s))) if a['items']]
    assert saved['harness'] == 'claude' and 'ORIGINAL' in saved['items'][0]['text'] and saved['answered_by']['sleep'] == s.current_wake()['id']
    s.night()
    assert 'recovery' not in s.told() and resume(s) == 2 and len(s.calls()) == 3


ARMED = []  # who is told of each opening, renaming and deletion of this process, before it is done


def watch(event, args):
    if ARMED and event in ('open', 'os.rename', 'os.remove', 'os.listdir', 'os.scandir', 'os.rmdir', 'os.mkdir', 'sqlite3.connect'):
        ARMED[0](event, str(args[0]))


sys.addaudithook(watch)


class Points:
    """Each reading and writing of the lane, in its order. `at`: the one that breaks, once; None only counts them."""

    def __init__(self, s, monkeypatch, at=None, breaks=None):
        self.s, self.at, self.breaks, self.seen = s, at, breaks, []
        for name in ('fsync', 'lstat'):  # these two have no event of their own
            real = getattr(os, name)
            monkeypatch.setattr(os, name, lambda what, *a, real=real, name=name, **k: (self.told(f'os.{name}', str(what)), real(what, *a, **k))[1])

    def told(self, event, path):
        if self not in [getattr(one, '__self__', None) for one in ARMED] or not (path.isdigit() or path.startswith(str(self.s.tmp))):
            return
        if event == 'os.mkdir' and os.path.isdir(path) or event == 'os.lstat' and not path.endswith('.json'):
            return  # it writes nothing; or it is one of the many steps of resolving a path
        self.seen.append((event, Path(path).name))
        if len(self.seen) - 1 == self.at:
            raise self.breaks

    def sleep(self, name):
        """The lane of one sleep, as harvest_sueno has it."""
        cfg, profile, _ = harvest_sueno.load(self.s.cfg)
        run = SimpleNamespace(log=[])
        ARMED.append(self.told)
        try:
            harvest_sueno.read_recovered(cfg, profile, recovery.harvest, dict(id=name), run)
        except KeyboardInterrupt:
            run.log.append('cut')
        finally:
            ARMED.clear()
        return run.log


@pytest.fixture
def lanes(body, monkeypatch, request):
    """A fresh being for each point: the same start, copied."""
    s = body
    monkeypatch.setattr(harvest_sueno, 'guard', lambda *args: None)
    s.configure(consolidate_in_sleep=False)  # what comes after the lane has its own tests
    s.asleep(8)
    s.lives('pool')
    s.export()
    state, start = recovery.harvest.state_paths(s.profile)[0], s.tmp / 'the start'
    shutil.copytree(state, start)
    numbered = s.tmp / 'claude body' / 'claude'

    def again(way, use):
        shutil.rmtree(state)
        shutil.copytree(start, state)
        for name in ('calls.jsonl', 'selected'):
            (s.tmp / 'claude body' / name).unlink(missing_ok=True)
        change(s, 0, adapter=s.ways[way]())
        # Each answer says which call it is of.
        numbered.write_text(PROGRAM.format(python='/usr/bin/python3 -S', here=str(s.tmp / 'claude body')).replace(
            'print(json.dumps(event))', "print(json.dumps(event).replace('NUMBER', 'answer ' + str(len(open(here / 'calls.jsonl').readlines()))))"))
        s.replies((paid if use else answered)(LESSON.replace('{}', 'NUMBER')))
    s.again = again
    return s


def told_only_what_is_so(s):
    found = recovery.notice(s.profile)
    if found and found.get('off'):
        left = ''.join(path.read_text() for path in (recovery.folder(s.profile) / 'turns').rglob(claude.EVENTS))
        assert ('"result"' in left) == (found['answer'] == 'whole') or found['answer'] == 'saved'
    if found and found.get('off') and found['answer'] == 'saved':
        assert json.loads(recovery.answer_of(s.profile, next(
            p['id'] for p in s.state()['parts'] if p['id'].startswith(found['parts'][0]))).read_text())['items']
    return found


SHARDS = 4


@WAYS
@pytest.mark.parametrize('use', [False, True], ids=['plan', 'by-use'])
@pytest.mark.parametrize('breaks', [KeyboardInterrupt(), OSError(errno.EIO, 'x')], ids=['cut', 'error'])
@pytest.mark.parametrize('shard', range(SHARDS))
def test_no_break_at_any_reading_or_writing_makes_a_call_too_many_or_loses_an_answer(lanes, monkeypatch, way, use, breaks, shard):
    s = lanes
    s.again(way, use)
    with monkeypatch.context() as patch:
        control = Points(s, patch)
        control.sleep('w0')
    first = len(s.calls())
    assert first == (1 if use else 2) and len(control.seen) > 60 and {'in-progress.json', claude.EVENTS, 'recovery.json'} <= {n for _, n in control.seen}
    for at in range(shard, len(control.seen), SHARDS):
        s.again(way, use)
        with monkeypatch.context() as patch:
            log = Points(s, patch, at, breaks).sleep('w0')
            where = f'{at} {control.seen[at]} {log}'
        told_only_what_is_so(s)
        asked, resumed = len(s.calls()), 0
        for n in range(1, 6):
            with monkeypatch.context() as patch:
                Points(s, patch).sleep(f'w{n}')
            told_only_what_is_so(s)
            if use:  # one call for each time that somebody says so, and no other
                assert len(s.calls()) <= resumed + 1, where
            if recovery.in_progress(s.profile):
                if not use and isinstance(breaks, KeyboardInterrupt) and asked:  # what its reader ended, a sleep ends
                    assert not s.calls()[asked:] and recovery.in_progress(s.profile)['answer'] == 'missing', where
                before = len(s.calls())
                recovery.resume(*harvest_sueno.load(s.cfg)[:2])
                resumed += 1
                assert len(s.calls()) == before, where
        texts, said = [call['text'] for call in s.calls()], [json.loads(path.read_text())['items'][0]['text'] for path in answers(s)]
        assert len(texts) == len(set(texts)) == 2, where
        assert [sum(f'answer {n}' in text for text in said) for n in (1, 2)] == [1, 1], where
        assert not recovery.record_of(s.profile).exists() and not [p for p in (recovery.folder(s.profile) / 'turns').rglob('*') if p.is_file()], where


# What a reader who did not write this broke (an adversarial reading of #185).

ORIGINAL = LESSON.replace('{}', 'ORIGINAL')


def once_each(s, calls=3):
    """Each text went once, and the first answer is in what is saved."""
    texts = [call['text'] for call in s.calls()]
    assert len(texts) == len(set(texts)) == calls and sum('ORIGINAL' in path.read_text() for path in answers(s)) == 1
    return True


def says(s, script):
    """What the program does once it was asked: `ev` are the events of its reply."""
    here = s.tmp / 'claude body'
    (here / 'claude').write_text(PROGRAM.format(python='/usr/bin/python3', here=str(here)).partition('for event in')[0] + (
        "import time\nev, first = json.loads((here / 'reply.json').read_text()), len(open(here / 'calls.jsonl').readlines()) == 1\n"
        f"say = lambda events: [print(json.dumps(event), flush=True) for event in events]\n{script}\n"))


@pytest.mark.parametrize('script', ["first and print('Warning: something')\nsay(ev)", "say(ev)\nfirst and print('{\"type\": \"rate_lim', end='')"])
def test_a_whole_answer_with_a_line_that_nobody_can_read_is_saved_and_waits_for_somebody(body, script):
    s = asleep(body, 'pool', answered(ORIGINAL))
    says(s, script)
    s.night()
    s.replies(answered('nothing new'))
    assert switched_off(s, None) and resume(s) == 0
    s.night()
    assert once_each(s)


@pytest.mark.parametrize('after', ["", "\nsay([dict(type='rate_limit_event', rate_limit_info=dict(isUsingOverage=True, rateLimitType='overage'))])"],
                         ids=['its answer', 'paid use after its answer'])
def test_a_reader_that_outlives_the_sleep_that_was_killed_is_waited_for(body, capsys, after):
    s = asleep(body, 'pool', answered(ORIGINAL))
    go, done = s.tmp / 'go', s.tmp / 'done'
    part = '' if after else '[:3]'
    says(s, f"say(ev{part} if first else ev)\nif first:\n    while not Path({str(go)!r}).exists(): time.sleep(0.02)\n    "
            + (after.strip() if after else 'say(ev[3:])') + f"\n    Path({str(done)!r}).touch()")
    s.wake()
    s.count = 1  # `s.night` counts its sleeps
    child = os.fork()
    if not child:
        try:
            s.sh('night')
        finally:
            os._exit(0)
    end = time.time() + 30
    while not s.calls() and time.time() < end:
        time.sleep(0.02)
    os.kill(child, signal.SIGKILL)
    os.waitpid(child, 0)
    s.sh('night')  # the same sleep, started again
    assert len(s.calls()) == 1 and closed(s) and 'its reader is still working' in last_sleep(s) and '(not_readable)' in s.told()['recovery'][0][0]
    assert resume(s, '--lose-the-answer') == 2 and 'still working' in capsys.readouterr().err
    s.replies(answered('nothing new'))
    go.touch()
    while not done.exists() and time.time() < end:
        time.sleep(0.02)
    time.sleep(0.2)
    s.night()
    if after:
        assert len(s.calls()) == 1 and switched_off(s) and resume(s) == 0
        s.night()
    assert once_each(s) and resume(s) == 2


def test_what_is_saved_and_is_not_what_was_answered_never_closes_the_turn(body, monkeypatch):
    s = asleep(body, 'pool', answered(ORIGINAL))
    write, left = recovery.harvest.checkpoint, [True]

    def another(path, value):
        if left and path.parent.name == 'answers':
            left.clear()
            value = dict(value, items=[])
        write(path, value)
    monkeypatch.setattr(recovery.harvest, 'checkpoint', another)
    s.night()
    s.replies(answered('nothing new'))
    s.night()
    assert len(s.calls()) == 1 and closed(s) and 'saved_answer_unreadable' in s.told()['recovery'][0][0] and 'Its answer is saved' not in s.told()['recovery'][0][1]
    assert resume(s) == 0 and len(list(answers(s)[0].parent.glob('*.damaged-*'))) == 1  # what was there is kept
    s.night()
    assert once_each(s)


@pytest.mark.parametrize('how', ['damaged', 'not readable'])
def test_a_saved_answer_that_cannot_be_used_is_saved_again_from_its_turn_by_hand(body, monkeypatch, how):
    s = asleep(body, 'pool', answered(ORIGINAL))
    close = recovery.close
    monkeypatch.setattr(recovery, 'close', lambda profile: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        s.night()
    monkeypatch.setattr(recovery, 'close', close)
    [answer] = answers(s)
    answer.write_text('{cut') if how == 'damaged' else answer.chmod(0)
    s.replies(answered('nothing new'))
    s.sh('night')
    assert len(s.calls()) == 1 and 'whole in the file of its turn' in last_sleep(s)
    if how == 'not readable':  # it may be only for now
        assert resume(s) == 2 and resume(s, '--lose-the-answer') == 0
    else:
        assert resume(s) == 0
    s.night()
    assert once_each(s) and 'recovery' not in s.told()


@pytest.mark.parametrize('fails', ['unlink', 'sync'])
def test_a_turn_that_could_not_be_closed_is_told_as_it_is_and_the_next_sleep_ends_it(body, monkeypatch, fails):
    s = asleep(body, 'pool', answered(ORIGINAL))
    left, unlink, sync = [True], Path.unlink, recovery.sync_directory

    def broken(real, mine):
        def do(path, *a, **k):
            if left and mine(path):
                left.clear()
                raise OSError(errno.EIO, 'x')
            return real(path, *a, **k)
        return do
    if fails == 'unlink':
        monkeypatch.setattr(Path, 'unlink', broken(unlink, lambda path: path == recovery.record_of(s.profile)))
    else:
        monkeypatch.setattr(recovery, 'sync_directory', broken(sync, lambda path: is_closed(s)))
    s.night()
    assert left == [] and len(s.calls()) == 1 and 'it could not be closed (OSError)' in last_sleep(s) and 'not be saved' not in last_sleep(s)
    if fails == 'unlink':
        assert '(not_closed)' in s.told()['recovery'][0][0] and 'Its answer is saved.' in s.told()['recovery'][0][1]
    s.replies(answered('nothing new'))
    s.night()
    assert once_each(s) and 'recovery' not in s.told()


def is_closed(s):
    return bool(answers(s)) and not recovery.record_of(s.profile).exists()


def test_the_file_of_a_turn_outlives_its_record(body, monkeypatch):
    """A cut right before it is closed: what the turn left has to be there still."""
    s = asleep(body, 'pool', answered(ORIGINAL))
    close, seen = recovery.close, []

    def looks(profile):
        record = json.loads(recovery.record_of(profile).read_text())
        seen.append((recovery.turn_of(profile, record['part'], record['turn']) / claude.EVENTS).is_file())
        close(profile)
    monkeypatch.setattr(recovery, 'close', looks)
    s.night()
    assert seen == [True] * 3


def test_a_part_that_has_something_saved_is_not_begun(body):
    s = asleep(body, 'pool', answered('nothing new'))
    part = dict(s.state()['parts'][0], turns=1)
    path = recovery.answer_of(s.profile, part['id'])
    path.parent.mkdir(exist_ok=True)
    path.mkdir()
    with pytest.raises(recovery.Refused, match='something_is_in_progress'):
        recovery.begin(s.profile, part, 'claude', 'w')
    assert not recovery.record_of(s.profile).exists()


def test_an_excluded_answer_says_so_and_no_part_is_read_meanwhile(body, monkeypatch):
    s = asleep(body, 'pool', answered(ORIGINAL))
    work = recovery.work
    monkeypatch.setattr(recovery, 'work', lambda cfg, parts: work(cfg, parts) if len(parts) != 1 else [])
    s.night()
    s.night()
    assert len(s.calls()) == 1 and 'its conversation is excluded' in last_sleep(s) and answers(s) == []
    assert 'says why in its report' in s.told()['recovery'][0][1]
    monkeypatch.setattr(recovery, 'work', work)
    s.replies(answered('nothing new'))
    s.night()
    assert once_each(s)


def with_a_topic(s, monkeypatch):
    """A being with a part of a Topic too, that goes out of the profile and comes back."""
    s.lives('pool')
    lived_there(s, thread=1)
    s.export()
    before, reader = s.profile_path.read_text(), recovery.reader_of
    monkeypatch.setattr(recovery, 'reader_of', lambda profile: reader(json.loads(before)))
    state = s.state()
    state['parts'].sort(key=lambda part: part['conversation'] != '100:1')
    recovery.save(s.profile, state)

    def gone():
        value = json.loads(before)
        for source in recovery.harvest.inventory_sources(value):
            source['entries'] = [entry for entry in source['entries'] if entry['conversation'] != '100:1']
        s.profile_path.write_text(json.dumps(value))
    return gone, lambda: s.profile_path.write_text(before)


def test_the_part_in_progress_is_not_asked_to_its_topic(body, monkeypatch):
    s = body
    gone, back = with_a_topic(s, monkeypatch)
    gone()
    s.replies(answered(ORIGINAL))
    accept = recovery.harvest.accept_read
    monkeypatch.setattr(recovery.harvest, 'accept_read', lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, 'x')))
    s.night()
    back()
    s.night()
    assert not any(record.get('recovered') for _, record in s.pending().values()) and 'recovery: asked' not in last_sleep(s)
    monkeypatch.setattr(recovery.harvest, 'accept_read', accept)
    s.replies(answered('nothing new'))
    s.night()
    s.night()
    assert once_each(s, calls=2)


@pytest.mark.parametrize('mode', [0o300, 0o000])
def test_answers_that_cannot_be_listed_give_no_permission(body, monkeypatch, mode):
    s = body
    gone, _ = with_a_topic(s, monkeypatch)
    s.replies(answered('nothing new'))
    asked = s.by_topic(s.night())
    calls = len(s.calls())
    s.says(asked['100:1'], ORIGINAL)
    recovery.harvest.collect_answer(s.profile, asked['100:1'])
    gone()
    folder = recovery.harvest.state_paths(s.profile)[2]
    cfg, profile, _ = harvest_sueno.load(s.cfg)
    monkeypatch.setattr(harvest_sueno, 'guard', lambda *args: None)
    try:
        folder.chmod(mode)
        run = SimpleNamespace(log=[], reasons={}, otherwise='')
        harvest_sueno.read_recovered(cfg, profile, recovery.harvest, dict(id='w'), run)
        assert len(s.calls()) == calls and any('cannot be read' in line for line in run.log) and recovery.askable(cfg, profile, set(), 'w') == ([], [])
    finally:
        folder.chmod(0o700)


def test_a_codex_turn_whose_place_was_used_before_keeps_its_answer(native, monkeypatch):  # noqa: F811
    s = native
    monkeypatch.setattr(recovery, 'reader_of', lambda profile: dict(READER(profile), harness='codex'))
    s.export()
    s.reply = ORIGINAL
    through, left = recovery.through, [True]

    def no(*args, **how):
        if left:
            left.clear()
            raise recovery.NotPermitted('it moves now')
        return through(*args, **how)
    monkeypatch.setattr(recovery, 'through', no)
    s.night()
    assert s.wire == []
    monkeypatch.setattr(recovery, 'SYSTEM', recovery.SYSTEM + 'Another release has other words. ')
    s.night()
    assert len(s.wire) == 1 and 'recovery' not in s.told() and 'ORIGINAL' in s.memories()


def test_a_codex_answer_that_nobody_checked_is_not_lost_without_a_word(native, monkeypatch):  # noqa: F811
    import native_response_schema
    s = native
    s.export()
    s.reply = ORIGINAL
    decode = native_response_schema.decode
    monkeypatch.setattr(native_response_schema, 'decode', lambda *args: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        s.night()
    monkeypatch.setattr(native_response_schema, 'decode', decode)
    s.sh('night')
    assert len(s.wire) == 1 and 'is not known' in last_sleep(s) and resume(s) == 2 and resume(s, '--lose-the-answer') == 0


@pytest.mark.parametrize('how', ['noise before its result', 'its result cut', 'noise before its first line', 'noise before its words', 'cut while it answered'])
def test_an_answer_that_may_be_in_the_file_is_never_called_missing(body, capsys, how):
    events = answered(ORIGINAL)
    if how == 'cut while it answered':
        events = [events[0], dict(type='assistant', message=dict(model=MODEL, content=[dict(type='text', text=ORIGINAL)]))]
    s = asleep(body, 'pool', events)
    at = {'noise before its result': 3, 'noise before its first line': 0, 'noise before its words': 1}.get(how)
    says(s, "say(ev[:3])\nprint(json.dumps(ev[3])[:-1], end='')" if how == 'its result cut' else
         f"for n, event in enumerate(ev):\n    print(('(node) warning ' if n == {at} else '') + json.dumps(event))")
    s.night()
    assert switched_off(s, None, 'unknown') and resume(s) == 2 and 'ORIGINAL' in ''.join(
        path.read_text() for path in (recovery.folder(s.profile) / 'turns').rglob(claude.EVENTS))
    assert len(s.calls()) == 1 and resume(s, '--lose-the-answer') == 0


def held(s):
    """A program that somebody asked and has not ended has its file."""
    [file] = (recovery.folder(s.profile) / 'turns').rglob(claude.EVENTS)
    opened = open(file, 'ab')
    fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return opened


def test_no_resume_goes_on_while_a_reader_works_even_with_a_record_that_cannot_be_read(body, capsys):
    s = asleep(body, 'pool', paid(ORIGINAL))
    s.night()
    record = recovery.record_of(s.profile)
    with held(s):
        record.write_text('{cut')
        assert resume(s) == 2 and resume(s, '--lose-the-answer') == 2 and record.exists()
    assert resume(s) == 2 and resume(s, '--lose-the-answer') == 0


@pytest.mark.parametrize('what', ['its file', 'its directory', 'all of them'])
def test_no_resume_goes_on_when_nobody_can_tell_whether_a_reader_works(body, capsys, what):
    s = asleep(body, 'pool', answered(ORIGINAL)[:3])
    s.night()
    [file] = (recovery.folder(s.profile) / 'turns').rglob(claude.EVENTS)
    shut = dict(zip(('its file', 'its directory', 'all of them'), (file, file.parent.parent, recovery.folder(s.profile) / 'turns')))[what]
    mode = shut.stat().st_mode
    shut.chmod(0)
    try:
        assert resume(s) == 2 and resume(s, '--lose-the-answer') == 2 and 'move it away' in capsys.readouterr().err
    finally:
        shut.chmod(mode)
    assert resume(s) == 0


def test_words_of_claude_code_itself_are_no_answer(tmp_path):
    def left(model):
        (tmp_path / claude.EVENTS).write_text(''.join(json.dumps(event) + '\n' for event in [INIT, dict(
            type='assistant', message=dict(model=model, content=[dict(type='text', text='API Error: 500')]))]))
        return claude.said(tmp_path)
    assert left('<synthetic>')['read'] and not left(MODEL)['read'] and 'did not end' in left(MODEL)['why']


def test_who_looks_at_a_turn_is_not_taken_for_its_reader(body):
    s = asleep(body, 'pool', paid(ORIGINAL))
    s.night()
    [file] = (recovery.folder(s.profile) / 'turns').rglob(claude.EVENTS)
    with open(file, 'rb') as looking:
        fcntl.flock(looking, fcntl.LOCK_SH)
        assert claude.said(file.parent)['paid'] is True and not claude.still_working(file.parent)


def test_the_only_copy_of_an_answer_is_not_set_aside_without_a_word(body, capsys):
    s = asleep(body, 'pool', paid(ORIGINAL))
    s.night()
    [answer] = answers(s)
    answer.write_text(answer.read_text()[:-5])
    shutil.rmtree(recovery.folder(s.profile) / 'turns')
    before = answer.read_text()
    assert resume(s) == 2 and answer.read_text() == before and recovery.record_of(s.profile).exists()
    assert resume(s, '--lose-the-answer') == 0 and [path.read_text() for path in answer.parent.glob('*.damaged-*')] == [before]


@pytest.mark.parametrize('reply', [ORIGINAL.replace('ORIGINAL', 'ORIGINAL \\ud83d'), '\ud83d ' + ORIGINAL], ids=['in an item', 'around it'])
def test_half_a_letter_loses_no_answer(body, reply):
    s = asleep(body, 'pool', answered(reply))
    s.night()
    assert len(s.calls()) == 3 and 'recovery' not in s.told() and s.files() == [] and any('ORIGINAL' in text for text in s.memories())


def test_resume_says_that_it_released_when_it_did(body, monkeypatch):
    s = asleep(body, 'pool', answered(ORIGINAL))
    unlink, sync = Path.unlink, recovery.sync_directory
    fails = lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EIO, 'x'))  # noqa: E731
    monkeypatch.setattr(Path, 'unlink', lambda self, *a, **k: fails() if self.name == 'in-progress.json' else unlink(self, *a, **k))
    s.night()
    monkeypatch.setattr(Path, 'unlink', unlink)
    monkeypatch.setattr(recovery, 'sync_directory', lambda path: fails() if path.name == 'recovery' else sync(path))
    assert resume(s) == 0 and not recovery.record_of(s.profile).exists()


# The record itself.

@pytest.mark.parametrize('content', ['', '{', '[]', '{"schema": "another"}', '[' * 200000, 'a directory'], ids=lambda content: content[:12] or 'empty')
def test_a_record_that_cannot_be_read_closes_the_lane_and_only_that(body, capsys, content):
    s = asleep(body, 'pool', answered('nothing new'))
    record = recovery.record_of(s.profile)
    record.mkdir() if content == 'a directory' else record.write_text(content)
    s.night()
    assert s.calls() == [] and closed(s) and len(s.pending()) == 2  # the harvest asks as every night
    assert resume(s) == 2 and 'in-progress.json cannot be read' in capsys.readouterr().err
    if content == 'a directory':
        record.rmdir()
    else:
        assert resume(s, '--lose-the-answer') == 0
    s.night()
    assert len(s.calls()) == 3 and 'recovery' not in s.told()


def test_with_no_room_for_the_record_nothing_is_asked(body, monkeypatch):
    s = asleep(body, 'pool', answered('nothing new'))
    write = recovery.checkpoint

    def full(path, value):
        if path == recovery.record_of(s.profile):
            raise OSError(errno.ENOSPC, 'no space')
        write(path, value)
    monkeypatch.setattr(recovery, 'checkpoint', full)
    s.night()
    assert s.calls() == [] and 'nothing was sent' in last_sleep(s)
    monkeypatch.setattr(recovery, 'checkpoint', write)
    s.night()
    assert len(s.calls()) == 3 and resume(s) == 2


def test_an_answer_that_nobody_can_read_and_that_no_turn_explains_holds_the_lane(body):
    """It may be the answer of a part that seems to wait: whose it is, only its text says."""
    s = asleep(body, 'pool', answered('nothing new'))
    folder = recovery.harvest.state_paths(s.profile)[2]
    folder.mkdir(exist_ok=True)
    unread = folder / f"{s.state()['parts'][1]['id']}.json"
    unread.write_text('{cut')
    s.night()
    assert s.calls() == [] and 'saved answer(s) cannot be read' in last_sleep(s)
    s.night()
    assert any('saved_answer_unreadable' in summary for summary, _ in s.told()['recovery']) and unread.read_text() == '{cut'
    unread.rename(folder / '.a note.json')
    s.night()
    assert s.calls() == [] and '1 saved answer(s) cannot be read' in last_sleep(s)
    (folder / '.a note.json').unlink()
    s.night()
    assert len(s.calls()) == 3


def test_resume_saves_the_answer_first_and_loses_one_only_when_it_is_told_to(body, monkeypatch, capsys):
    s = asleep(body, 'pool', paid(LESSON.replace('{}', 'ORIGINAL')))
    accept = recovery.harvest.accept_read
    monkeypatch.setattr(recovery.harvest, 'accept_read', lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, 'x')))
    s.night()
    assert switched_off(s, answer='whole') and resume(s) == 2 and 'it stays switched off' in capsys.readouterr().err
    monkeypatch.setattr(recovery.harvest, 'accept_read', accept)
    assert resume(s) == 0 and 'ORIGINAL' in answers(s)[0].read_text() and len(s.calls()) == 1
    s.night()
    monkeypatch.setattr(recovery.harvest, 'accept_read', lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, 'x')))
    assert resume(s) == 0
    s.night()
    assert resume(s, '--lose-the-answer') == 0 and len(s.calls()) == 3 and len(answers(s)) == 2


def test_one_place_begins_a_turn_and_one_ends_it_and_nobody_else_reads_what_it_left():
    source = {name: Path(recovery.__file__).with_name(f'{name}.py').read_text() for name in ('harvest_recovery', 'harvest_sueno', 'session_harvest')}
    assert source['harvest_recovery'].count('checkpoint(record_of(') == source['harvest_recovery'].count('record_of(profile).unlink') == 1
    assert source['harvest_recovery'].count('    begin(') + source['harvest_recovery'].count('SAID[') == 2
    assert not any('in-progress' in source[name] or 'in_progress' in source[name] for name in ('harvest_sueno', 'session_harvest'))


@pytest.mark.parametrize('when', ['it is read', 'the text is asked for'])
@pytest.mark.parametrize('what', ['its being', 'its adapter'])
def test_an_entry_that_changes_after_it_was_proved_gives_no_text_to_what_it_names_now(body, monkeypatch, when, what):
    s = body
    s.lives('pool')
    s.replies(answered(LESSON.replace('{}', 'patience')))
    s.export()
    before, left = entry_of(s, 0).read_text(), [True]
    module, name = (recovery, 'lives_in') if when == 'it is read' else (recovery, 'whole_text')
    real = getattr(module, name)

    def swapped(*args):
        if left:
            left.clear()
            change(s, 0, adapter=s.ways['proxy'](), **(dict(being='somebody else') if what == 'its being' else {}))
        return real(*args)
    monkeypatch.setattr(module, name, swapped)
    s.night()
    assert left == [] and s.calls() == [] and s.memories() == {} and len(s.files()) == 1 and 'the entry of its reader' in last_sleep(s)
    [part] = s.state()['parts']
    assert not any(part.get(key) for key in ('why', 'tries', 'refused', 'turns')) and 'stopped' not in s.state()
    entry_of(s, 0).write_text(before)
    s.night()
    assert len(s.calls()) == 1 and 'CLAUDE_CONFIG_DIR' in s.calls()[0]['env'] and s.files() == []


REAL = [dict(type='assistant', message=dict(model=MODEL))]


@pytest.mark.parametrize('reply,kind,code', [
    (failed(400, 'invalid_request', terminal_reason='prompt_too_long'), ValueError, 'contextWindowExceeded'),
    (failed(None, 'max_output_tokens', first=REAL), ValueError, 'max_output_tokens'),
    (failed(None, 'invalid_request', first=REAL, stop_reason='refusal'), ValueError, 'the_model_refused'),
    (answered('  '), ValueError, 'no_text_in_the_answer'),
    (failed(401, 'authentication_failed'), recovery.Refused, 'unauthorized'),
    (failed(None, 'authentication_failed', words='Not logged in'), recovery.Refused, 'unauthorized'),
    (failed(403, 'authentication_failed'), recovery.Refused, 'http_403'), (failed(500, 'server_error'), recovery.Refused, 'http_500'),
    (failed(None, 'unknown'), recovery.Refused, 'terminal_failure'), (answered('x', model='claude-haiku-5-5'), recovery.Refused, 'another_model'),
    (answered('x', model='<synthetic>'), recovery.Refused, 'no_text_in_the_answer'), ([INIT], recovery.Refused, 'no_result'), ([], recovery.Refused, 'no_result')])
def test_what_is_of_the_text_is_told_from_what_is_not(body, reply, kind, code):
    s = body
    s.replies(reply)
    with pytest.raises(kind, match=code) as why:
        s.turn(s.ways['proxy']())
    assert 'own words' not in str(why.value) and len(s.calls()) == 1


def test_a_dated_name_of_the_model_is_that_model(body):
    s = body
    s.replies(answered('x', model=f'{MODEL}-20261224'))
    assert s.turn(s.ways['proxy']()) == 'x'


def test_a_turn_that_takes_too_long_is_not_of_the_text(body, monkeypatch):
    def slow(command, **how):
        raise subprocess.TimeoutExpired(command, how['timeout'])
    monkeypatch.setattr(claude.ask, '__defaults__', (slow,))
    with pytest.raises(recovery.Refused, match='^timeout$'):
        body.turn(body.ways['proxy']())


@pytest.mark.parametrize('way', ['pool', 'proxy'])
def test_without_the_permission_the_program_does_not_even_start(body, way):
    s = body
    s.replies(answered('x'))

    def no(do):
        raise permission.NotPermitted('STOP is present', stop=True)
    with pytest.raises(permission.NotPermitted):
        s.turn(s.ways[way](), send=no)
    assert s.calls() == []


@pytest.mark.parametrize('end', [dict(subtype='error_during_execution', is_error=True), dict(subtype='success', is_error=False, result='')])
def test_an_answer_that_its_last_line_does_not_have_is_not_called_missing(body, end):
    events = answered('nothing new')
    events[1] = dict(type='assistant', message=dict(model=MODEL, content=[dict(type='text', text=ORIGINAL)]))
    events[3] = dict(end, type='result')
    s = asleep(body, 'pool', events)
    s.night()
    assert switched_off(s, False, answer='unknown') and resume(s) == 2 and len(s.calls()) == 1
