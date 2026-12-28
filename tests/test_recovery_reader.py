"""Who reads for a being, and the isolated turn of Claude Code. The program and the account pool are false ones, that run
as real processes and say what they were given; no model runs, and nothing leaves this machine."""
import http.server
import json
import os
import socketserver
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

import claude_memory_provider as claude
import harvest_permission as permission
import harvest_recovery as recovery
import harvest_sueno
from tests.test_harvest_recovery import (  # noqa: F401 - fixtures
    LESSON, READER, TURN, alone, native, night, nights, old, profile)
from tests.test_session_harvest import core_profile, core_store, put_docs  # noqa: F401 - fixture
from tests.test_sueno_writes import last_sleep

PROGRAM = '''#!{python}
import json, os, sys
from pathlib import Path
here = Path({here!r})
with open(here / 'calls.jsonl', 'a') as calls:
    calls.write(json.dumps(dict(argv=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd(), text=sys.stdin.read())) + '\\n')
for event in json.loads((here / 'reply.json').read_text()):
    print(json.dumps(event))
print('not an event')
'''
BROKER = '''
import json
import sqlite3
import time
from pathlib import Path
HERE = Path({here!r})
def load_pool(path):
    return json.loads(Path(path).read_text())
def Transaction(pool):
    if (HERE / 'locked').exists():
        raise sqlite3.OperationalError('database is locked')
    db = sqlite3.connect(HERE / 'rotation.sqlite3')
    db.execute('CREATE TABLE IF NOT EXISTS limits(email TEXT PRIMARY KEY, resets INTEGER NOT NULL)')
    return db
def slot_for_directory(pool, directory):
    return next((seat for seat in pool['accounts'] if seat['configurationDirectory'] == directory), None)
def select_call(pool, *, now=None, exclude=()):
    with open(HERE / 'selected', 'a') as said:
        said.write(json.dumps(list(exclude)) + '\\n')
    with Transaction(pool) as db:
        out = {{email for (email,) in db.execute('SELECT email FROM limits WHERE resets > ?', (time.time(),))}}
    return next((seat for seat in pool['accounts'] if seat['slot'] not in out), dict(reason='claude_subscription_pool_unavailable'))
def record_usage(pool, native, observations, now=None, directory=None):
    (HERE / 'usage.json').write_text(json.dumps([native, observations, directory]))
    raise RuntimeError('its count could not be kept')
'''
SOCKET = str(Path(tempfile.gettempdir()) / f'dmk-seat-{os.getpid()}.sock')  # short: a socket's name has a limit
PROXY = dict(ANTHROPIC_UNIX_SOCKET=SOCKET, ANTHROPIC_BASE_URL='http://localhost',
             CLAUDE_CODE_OAUTH_TOKEN=claude.PLACEHOLDER, CLAUDE_CODE_SUBSCRIPTION_TYPE='team')
GIVEN = dict(PROXY, ANTHROPIC_CUSTOM_HEADERS='x-daimon-never-moved: 1')
OWN = {'HOME', 'PATH', 'LANG', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC', 'CLAUDE_CODE_DISABLE_AUTO_MEMORY',
       'CLAUDE_CODE_MAX_RETRIES', 'CLAUDE_CODE_MAX_OUTPUT_TOKENS'}
MODEL = 'claude-opus-5-6'


def answered(text, model=MODEL, **final):
    return [dict(type='system', subtype='init'), dict(type='assistant', message=dict(model=model)),
            dict(type='rate_limit_event', rate_limit_info=dict(status='allowed', rateLimitType='five_hour', utilization=0.4, resetsAt=9)),
            dict(dict(type='result', subtype='success', is_error=False, stop_reason='end_turn', terminal_reason='completed', result=text), **final)]


def failed(status, error, *, window=None, words='the provider\'s own words', first=(), **final):
    """What Claude Code 2.1.354 says of a provider that refuses, as seen with a false provider on a local socket."""
    return [*first, *([dict(type='rate_limit_event', rate_limit_info=dict(status='rejected', rateLimitType=window, resetsAt=9))] if window else []),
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
if not ok:
    print(json.dumps(dict(type='rate_limit_event', rate_limit_info=dict(status='rejected', rateLimitType='five_hour'))))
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
    s.pool = lambda *seats, directories=None: pool.write_text(json.dumps(dict(accounts=[
        dict(slot=seat, email=seat, configurationDirectory=directory, binary='/another/claude')
        for seat, directory in zip(seats, directories or [f'/seats/{seat}' for seat in seats])])))
    s.pool('two')

    def limits():
        with closing(sqlite3.connect(here / 'rotation.sqlite3')) as con:
            return dict(con.execute('SELECT * FROM limits'))
    s.limits = limits
    s.lock = here / 'locked'
    s.replies = lambda events: (here / 'reply.json').write_text(json.dumps(events))
    s.calls = lambda: [json.loads(line) for line in (here / 'calls.jsonl').read_text().splitlines()] if (here / 'calls.jsonl').exists() else []
    s.selected = lambda: (here / 'selected').read_text().splitlines()
    s.usage = lambda: json.loads((here / 'usage.json').read_text())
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
    s.turn = lambda given, text='the text', send=lambda do: do(): TURN(
        harvest_sueno.load(s.cfg)[0], text, s.place, send, dict(harness='claude', adapter=given, said=s.said))
    s.said = {}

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
    if way == 'pool':  # a count that could not be kept loses no answer
        assert s.usage() == [None, [dict(window='five_hour', utilization=0.4, resetsAt=9, status='allowed')], '/seats/two']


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
    (PROXY, {'account-pool': '/pool.json'}, 'no_account_pool_broker'), (PROXY, dict(claude='/no/such/program'), 'reader_setup'),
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
    assert len(s.calls()) == 1 and f'it stopped at a refusal ({code})' in last_sleep(s) and 'own words' not in last_sleep(s)
    assert not any(part.get('tries') for part in s.state()['parts']) and len(s.files()) == 3
    if way == 'pool':
        assert s.selected() == ['[]']  # no second seat
        assert [row['status'] for row in s.usage()[1]] == (['rejected'] if code == 'usageLimitExceeded' else [])
    s.night()
    assert code in s.told()['recovery'][0][0]
    s.replies(answered('nothing new'))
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
    assert account == 'first' and 'it stopped at a refusal (usageLimitExceeded)' in last_sleep(s)
    assert len(s.files()) == 2 and not any(part.get('tries') or part.get('why') for part in s.state()['parts'])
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


def paid(text='nothing new', **info):
    events = answered(text)
    events[2]['rate_limit_info'] = dict(BY_USE, **info)
    return events


@pytest.mark.parametrize('info,least,most', [
    ({}, time.time() + 6.9 * 86400, time.time() + 7.1 * 86400),  # the reset of paid use says nothing of the plan's
    (dict(status='allowed'), time.time() + 6.9 * 86400, time.time() + 7.1 * 86400),
    (dict(resetsAt=None), time.time() + 6.9 * 86400, time.time() + 7.1 * 86400),
    (dict(rateLimitType='five_hour'), SOON, SOON)],
    ids=['by its own window', 'allowed', 'with no reset', 'by a window of the plan'])
def test_past_its_plan_the_answer_is_kept_no_other_part_goes_and_the_pool_takes_another_seat(body, info, least, most):
    s = body
    s.lives('pool')
    s.asleep(8, 9)
    s.export()
    s.replies(paid(**info))
    s.night()
    assert len(s.calls()) == 1 and len(s.files()) == 2 and 'it stopped (paid_use)' in last_sleep(s)  # its part is read, and it is over
    assert least <= s.limits()['two'] <= most
    s.replies(answered('nothing new'))
    s.night()
    assert len(s.calls()) == 1 and 'pool_unavailable' in last_sleep(s)  # the next choice: there is no other seat
    s.pool('two', 'three')
    s.night()
    assert [call['env']['CLAUDE_CONFIG_DIR'] for call in s.calls()] == ['/seats/two', '/seats/three', '/seats/three']
    assert len({call['text'] for call in s.calls()}) == 3 and s.files() == []  # none was read twice


def switched_off(s, why='paid_use_not_recorded'):
    """The lane is off: the report and the alert say it, with nothing of an account."""
    [(summary, action)] = s.told()['recovery']
    assert 'switched off' in summary and why in summary and 'resume' in action
    assert 'it is switched off since' in last_sleep(s) and why in last_sleep(s)
    for name in ('two', 'three', '/seats', *map(claude.opaque, (dict(email='two'), dict(email='three')))):
        assert name not in summary + action + last_sleep(s) + json.dumps(s.state())
    return True


def test_past_its_plan_by_a_proxy_nobody_knows_that_the_account_is_out_and_the_lane_is_off(body):
    s = body
    s.lives('proxy')
    s.asleep(8)
    s.export()
    s.replies(paid())
    s.night()
    assert len(s.calls()) == 1 and len(s.files()) == 1 and switched_off(s)


def test_a_paid_answer_that_is_not_usable_stops_the_lane_too(body):
    s = body
    s.lives('pool')
    s.asleep(8)
    s.export()
    s.replies(paid('<harvest>{broken'))
    s.night()
    assert len(s.calls()) == 1 and len(s.files()) == 2 and 'it stopped (paid_use)' in last_sleep(s) and s.limits()


@pytest.fixture
def after_the_answer(monkeypatch):
    """`after_the_answer(act)`: what happens between the provider's answer and what the pool is told."""
    ask, acts = claude.ask, []

    def then(*args, **how):
        done = ask(*args, **how)
        while acts:
            acts.pop()()
        return done
    monkeypatch.setattr(claude, 'ask', then)
    return acts.append


@pytest.mark.parametrize('why', ['its store is locked', 'it does not have the account now'])
def test_when_the_pool_does_not_confirm_it_nothing_is_read_in_any_sleep_until_somebody_says_so(body, after_the_answer, capsys, why):
    s = body
    s.lives('pool')
    s.asleep(8, 9)
    s.export()
    s.replies(paid())
    after_the_answer((lambda: s.lock.write_text('')) if 'locked' in why else lambda: s.pool('three'))
    asked = s.by_topic(s.night())
    assert len(s.calls()) == 1 and len(s.files()) == 2 and switched_off(s)  # what was answered is kept
    s.lock.unlink(missing_ok=True)
    s.pool('two', 'three')
    s.replies(answered('nothing new'))
    s.says(asked['100:2'], LESSON.replace('{}', 'patience'))
    for _ in range(3):
        s.night()
        assert len(s.calls()) == 1 and switched_off(s)
    assert 'patience' in s.memories()  # the harvest goes on
    block = json.loads(Path(s.cfg).read_text())['recovery']
    config = json.loads(Path(s.cfg).read_text())
    del config['recovery']
    Path(s.cfg).write_text(json.dumps(config))
    s.night()
    s.configure(recovery=block)
    s.night()
    assert len(s.calls()) == 1 and switched_off(s)  # nor does taking the block out and putting it back
    assert recovery.main(['status', '--config', s.cfg]) == 0 and 'paid_use_not_recorded' in capsys.readouterr().out
    assert recovery.main(['resume', '--config', s.cfg]) == 0 and recovery.main(['resume', '--config', s.cfg]) == 2
    s.night()
    assert len(s.calls()) == 3 and s.files() == [] and 'recovery' not in s.told()


@pytest.mark.parametrize('when', ['between sleeps', 'before the pool is told'])
def test_two_accounts_that_change_directories_and_no_part_goes_to_the_one_that_was_paid(body, after_the_answer, when):
    s = body
    s.lives('pool')
    s.pool('two', 'three')
    s.asleep(8, 9)
    s.export()
    s.replies(paid())

    def swap():
        s.pool('two', 'three', directories=('/seats/three', '/seats/two'))
    if when != 'between sleeps':
        after_the_answer(swap)
    s.night()
    assert len(s.calls()) == 1 and list(s.limits()) == ['two'] and 'recovery' not in s.told()
    if when == 'between sleeps':
        swap()
    s.replies(answered('nothing new'))
    s.night()
    # `three` has the directory that was of `two`
    assert [call['env']['CLAUDE_CONFIG_DIR'] for call in s.calls()] == ['/seats/two'] * 3 and s.files() == []
    assert list(s.limits()) == ['two']


@pytest.mark.parametrize('said', [dict(rateLimitType='five_hour', isUsingOverage=False, overageInUse=True, resetsAt=SOON),
                                  dict(rateLimitType='overage', isUsingOverage=False, resetsAt=SOON)])
def test_each_way_in_which_claude_code_says_that_it_is_paid(said):
    until = claude.paid_until([dict(type='rate_limit_event', rate_limit_info=said)], SOON - 60)
    assert until == (SOON if said['rateLimitType'] == 'five_hour' else SOON - 60 + claude.PLAN_SECONDS)


def test_a_slow_turn_that_already_said_it_is_paid_leaves_its_seat_out(body, monkeypatch):
    s = body

    def slow(command, **how):
        raise subprocess.TimeoutExpired(command, how['timeout'], output='\n'.join(map(json.dumps, paid()[:3])).encode())
    monkeypatch.setattr(claude.ask, '__defaults__', (slow,))
    with pytest.raises(recovery.Refused, match='^timeout$'):
        s.turn(s.ways['pool']())
    assert s.said == dict(stop='paid_use', excluded=True) and 'two' in s.limits()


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
    assert not any(part.get(key) for key in ('why', 'tries', 'refused', 'begun', 'turns')) and 'stopped' not in s.state()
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
    (answered('x', model='<synthetic>'), recovery.Refused, 'no_text_in_the_answer'), ([], recovery.Refused, 'no_result')])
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
