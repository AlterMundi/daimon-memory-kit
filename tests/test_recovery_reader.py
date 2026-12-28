"""Who reads for a being, and the isolated turn of Claude Code. The program and the account pool are false ones, that run
as real processes and say what they were given; no model runs, and nothing leaves this machine."""
import json
import stat
import subprocess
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
from pathlib import Path
HERE = Path({here!r})
def load_pool(path):
    return json.loads(Path(path).read_text())
def select_call(pool, *, now=None, exclude=()):
    with open(HERE / 'selected', 'a') as said:
        said.write(json.dumps(list(exclude)) + '\\n')
    return pool
def record_usage(pool, native, observations, now=None, directory=None):
    (HERE / 'usage.json').write_text(json.dumps([native, observations, directory]))
    raise RuntimeError('its count could not be kept')
'''
PROXY = dict(ANTHROPIC_UNIX_SOCKET='/run/seat.sock', ANTHROPIC_BASE_URL='http://localhost',
             CLAUDE_CODE_OAUTH_TOKEN=claude.PLACEHOLDER, CLAUDE_CODE_SUBSCRIPTION_TYPE='team')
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


@pytest.fixture
def body(night, tmp_path):  # noqa: F811
    """`s.reads_by(way)`: the being lives in Claude, and its account goes by a pool or by a local proxy."""
    s, here = night, tmp_path / 'claude body'
    here.mkdir()
    program, broker, pool, registry = here / 'claude', here / 'account-pool.py', here / 'pool.json', here / 'registry.toml'
    program.write_text(PROGRAM.format(python='/usr/bin/python3', here=str(here)))
    program.chmod(0o700)
    broker.write_text(BROKER.format(here=str(here)))
    registry.write_text(f'[families."anthropic:opus"]\nharness = "claude"\nmodel = "{MODEL}"\n')
    s.pool = lambda **seat: pool.write_text(json.dumps(seat))
    s.pool(slot='slot-2', configurationDirectory='/seats/two', binary='/another/claude')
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
        harvest_sueno.load(s.cfg)[0], text, s.place, send, dict(harness='claude', adapter=given))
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
    assert READER(s.profile) == dict(harness='codex', adapter=json.loads(entry_of(s, 1).read_text())['adapter'])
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
def test_a_night_reads_with_the_claude_of_the_being_and_says_who_lived_it_and_who_read_it(body, monkeypatch, way):
    s = body
    monkeypatch.setattr(recovery, 'native_turn', TURN)
    monkeypatch.setattr(recovery, 'reader_of', READER)
    change(s, 0, adapter=s.ways[way]())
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


@pytest.mark.parametrize('way,account', [('pool', dict(CLAUDE_CONFIG_DIR='/seats/two')), ('proxy', PROXY)])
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
    s.turn(s.adapter(dict(s.options, model='claude-opus-5-6'), dict(ANTHROPIC_BASE_URL='http://127.0.0.1:8123')))
    [call] = s.calls()
    assert call['env']['ANTHROPIC_BASE_URL'] == 'http://127.0.0.1:8123' and 'ANTHROPIC_UNIX_SOCKET' not in call['env']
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
def test_the_first_refusal_for_quota_ends_the_lane_with_one_call(body, monkeypatch, way, reply, code):
    s = body
    monkeypatch.setattr(recovery, 'native_turn', TURN)
    monkeypatch.setattr(recovery, 'reader_of', READER)
    change(s, 0, adapter=s.ways[way]())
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
    s.pool(reason='claude_subscription_pool_unavailable')
    with pytest.raises(recovery.Refused, match='pool_unavailable'):
        s.turn(s.ways['pool']())
    assert s.calls() == []


def test_an_answer_that_was_paid_apart_leaves_that_seat_as_spent(body):
    s = body
    events = answered('x')
    events[2]['rate_limit_info'].update(isUsingOverage=True)
    s.replies(events)
    assert s.turn(s.ways['pool']()) == 'x' and s.usage()[1][0]['status'] == 'rejected'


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
