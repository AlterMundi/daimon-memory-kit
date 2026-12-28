"""One isolated turn of native Claude Code over a supplied text: the Claude counterpart of `codex_memory_provider`.

Everything of the body comes from the arguments of its own Claude adapter in its core `entry.json`: the program
(`claude`), the model (`model`, with `model-registry` when it names a family), the `effort` and the account's way:

- a pool of subscription seats (`account-pool` with `account-pool-broker`): one seat, chosen by the broker; or
- a local proxy that holds the login: `ANTHROPIC_BASE_URL` in the adapter's `--env`, on this same machine, with
  `ANTHROPIC_UNIX_SOCKET` or a port of its own. A proxy may have several accounts, so it is asked first whether it keeps a
  session in the one where it began (`NEVER_MOVED`): without that guarantee nothing is given to it.

There is no third way, and no way to pay for it apart: a key, another token or another provider's switch is never given
to the program. No credential is read here. The turn has no tools, no MCP server, no settings, no instructions of
anybody, no memory and no kept session, in a home of its own that the caller deletes. With a pool, Claude Code still writes
its own metadata, a copy of its configuration and a cache of plugins in the seat's directory, with nothing of the text.
It tries once: no second seat, and no retry of what a limit refused.

`dispatch` asks, and `said` reads what Claude Code left of it in the turn's place: its answer, how its program ended, and each
reading of use as its provider gave it, with what it says in words. It concludes nothing from them. The pool is told
nothing from here, and nothing of an account is kept.
"""
import fcntl
import http.client
import importlib.util
import json
import os
import socket
import subprocess
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

PLACEHOLDER = 'seat-proxy-placeholder-not-a-credential'  # what a seat proxy replaces by the login that it holds
EVENTS = 'events.jsonl'  # in the place of a turn: what Claude Code said of it
ENDED = 'ended'  # next to it: the exit code of its program, or that it was stopped because it took too long
NEVER_MOVED = '/daimon/never-moved'  # a seat proxy answers 204 when it honours the header below
NEVER_MOVED_HEADER = 'x-daimon-never-moved: 1'  # what a limit refuses comes back, and goes to no other account
PROXY_SECONDS = 5


class ClaudeTurnFailure(ValueError):
    """Nothing went, and why. `code` is a fixed label."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def values(adapter, flag):
    """{name: value} of each `<flag> name=value` of an adapter."""
    args = adapter.get('args') or []
    return dict(value.split('=', 1) for name, value in zip(args, args[1:]) if name == flag and '=' in value)


def absolute(path, what):
    """A path that the adapter has to name, or `no_<what>`."""
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise ClaudeTurnFailure(f'no_{what}')
    return path


def model_of(options):
    """The exact model: the one that the adapter names, or today's one of the family that it names."""
    name, registry = options.get('model'), options.get('model-registry')
    if name and ':' in name:
        name = tomllib.loads(Path(absolute(registry, 'model_registry')).read_text())['families'][name]['model']
    if not name:
        raise ClaudeTurnFailure('no_model')
    return name


def proxy(env):
    """The variables of the local proxy of an adapter's `--env`."""
    url, path = env.get('ANTHROPIC_BASE_URL', ''), env.get('ANTHROPIC_UNIX_SOCKET')
    parts = urlsplit(url)
    if parts.scheme != 'http' or parts.hostname not in ('localhost', '127.0.0.1', '::1') or parts.username or parts.password:
        raise ClaudeTurnFailure('no_way_to_the_account')
    if env.get('CLAUDE_CODE_OAUTH_TOKEN', PLACEHOLDER) != PLACEHOLDER:
        raise ClaudeTurnFailure('no_way_to_the_account')
    kept = dict(ANTHROPIC_BASE_URL=url, CLAUDE_CODE_OAUTH_TOKEN=PLACEHOLDER, ANTHROPIC_CUSTOM_HEADERS=NEVER_MOVED_HEADER)
    if path:
        kept['ANTHROPIC_UNIX_SOCKET'] = absolute(path, 'proxy_socket')
    if env.get('CLAUDE_CODE_SUBSCRIPTION_TYPE'):
        kept['CLAUDE_CODE_SUBSCRIPTION_TYPE'] = env['CLAUDE_CODE_SUBSCRIPTION_TYPE']
    return kept


def keeps_the_account(route):
    """Whether the proxy of that route guarantees that what a limit refuses goes to no other account. Any other answer, and
    none, is a no: an older proxy does not know the question."""
    parts = urlsplit(route['ANTHROPIC_BASE_URL'])
    asked = http.client.HTTPConnection(parts.hostname, parts.port, timeout=PROXY_SECONDS)
    try:
        if 'ANTHROPIC_UNIX_SOCKET' in route:
            asked.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            asked.sock.settimeout(PROXY_SECONDS)
            asked.sock.connect(route['ANTHROPIC_UNIX_SOCKET'])
        asked.request('GET', parts.path.rstrip('/') + NEVER_MOVED)
        return asked.getresponse().status == 204
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        asked.close()


def load_broker(path):
    spec = importlib.util.spec_from_file_location('claude_account_pool', path)
    broker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(broker)
    return broker


def ask(command, how, send, run=subprocess.run):
    """The one call that gives the text to the program, and with it to its provider."""
    return send(lambda: run(command, **how))


def use_in(reading):
    """What a reading of use says, in words: only what Claude Code says itself. An empty one says nothing."""
    if not isinstance(reading, dict):
        return 'it does not say'
    if reading.get('isUsingOverage') is True or reading.get('overageInUse') is True or reading.get('rateLimitType') == 'overage':
        return 'paid by use'
    # Without a limit of the plan it is only what Claude Code supposes when its provider said nothing.
    return 'within the plan' if reading.get('isUsingOverage') is False and isinstance(reading.get('rateLimitType'), str) else 'it does not say'


def still_working(place):
    """Whether the program that was asked in a place has not ended, whoever asked it: it has its file until then (`dispatch`)."""
    try:
        with open(Path(place) / EVENTS, 'rb') as file:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)  # shared: who looks at the same time is no program
    except BlockingIOError:
        return True
    except FileNotFoundError:
        pass
    return False


def said(place):
    """What the turn of `place` left: `text`, its whole answer, or None and then `why`; `use`: [(each reading, what it says in
    words)]; `ended`: how its program did; `working`: whether it still runs; `file`: where all of it is, as it came."""
    path, events, unread = Path(place) / EVENTS, [], 0
    working = still_working(place)
    for line in path.read_bytes().splitlines() if path.exists() else []:
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        events += [event] if isinstance(event, dict) else []
        unread += not isinstance(event, dict)
    text, why = answer_in(events) if any(event.get('type') == 'result' for event in events) else (None, 'it has no result')
    ended = 'it is still working' if working else (Path(place) / ENDED).read_text() if (Path(place) / ENDED).exists() else \
        'nobody knows how it ended: who asked it was cut'
    return dict(text=text, why=why, file=path, working=working,
                ended=ended + (f'; {unread} line(s) of its file cannot be read, and what they said is not known' if unread else ''),
                use=[(reading, use_in(reading)) for reading in (
                    event.get('rate_limit_info') for event in events if event.get('type') == 'rate_limit_event')])


def answer_in(events):
    """(the text of the answer, None) of a turn that has a result, or (None, why it has none)."""
    final = next(event for event in reversed(events) if event.get('type') == 'result')
    replies = [event for event in events if event.get('type') == 'assistant']
    asked = next((event.get('model') for event in events if event.get('subtype') == 'init'), None)  # what it was run with
    used = {name for event in replies if (name := (event.get('message') or {}).get('model')) not in (None, '<synthetic>')}
    if used and not isinstance(asked, str) or any(name != asked and not name.startswith(f'{asked}-') for name in used):
        return None, 'another model answered'
    if final.get('is_error') is not False or final.get('stop_reason') == 'refusal':
        labels = {name: final.get(name) for name in ('subtype', 'terminal_reason', 'api_error_status', 'stop_reason') if final.get(name)}
        return None, f'its result is an error: {json.dumps(labels)}'
    if not used or not isinstance(final.get('result'), str) or not final['result'].strip():
        return None, 'its result has no text of the model'
    return final['result'], None


def dispatch(adapter, system, text, place, *, output_tokens, timeout, send):
    """Ask it, in one turn of the body that `adapter` configures, and leave in `place` what Claude Code says: `said` reads it.
    `send(do)` does the one call that lets the text go, or raises: then nothing went, as with any error before it."""
    options, env = values(adapter, '--option'), values(adapter, '--env')
    model, binary = model_of(options), absolute(options.get('claude'), 'program')
    if not os.access(binary, os.X_OK):
        raise ClaudeTurnFailure('no_program')
    if 'account-pool' in options or 'account-pool-broker' in options:
        broker = load_broker(absolute(options.get('account-pool-broker'), 'account_pool_broker'))
        pool = broker.load_pool(absolute(options.get('account-pool'), 'account_pool'))
        seat = broker.select_call(pool)
        if 'reason' in seat:
            raise ClaudeTurnFailure('pool_unavailable')
        account = dict(CLAUDE_CONFIG_DIR=seat['configurationDirectory'])
    else:
        account = proxy(env)
        if not keeps_the_account(account):
            raise ClaudeTurnFailure('proxy_may_change_the_account')
    home, empty = Path(place) / 'home', Path(place) / 'empty-cwd'
    for folder in (home, empty):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    command = [binary, '-p', '--model', model, '--output-format', 'stream-json', '--verbose', '--max-turns', '1', '--tools', '',
               '--strict-mcp-config', '--setting-sources', '', '--disable-slash-commands', '--no-session-persistence',
               '--system-prompt', system, *(['--effort', options['effort']] if options.get('effort') else [])]
    how = dict(input=text.encode(), stderr=subprocess.DEVNULL, cwd=str(empty), timeout=timeout, env=dict(
        account, HOME=str(home), PATH='/usr/bin:/bin', LANG='C.UTF-8', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
        CLAUDE_CODE_DISABLE_AUTO_MEMORY='1', CLAUDE_CODE_MAX_RETRIES='0', CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(output_tokens)))
    with open(Path(place) / EVENTS, 'wb') as events:
        fcntl.flock(events, fcntl.LOCK_EX | fcntl.LOCK_NB)  # of this opening, which the program has too: also when it outlives this process
        try:
            ended = f'it ended with exit code {ask(command, dict(how, stdout=events), send).returncode}'
        except subprocess.TimeoutExpired:
            ended = f'it was stopped: it took more than {timeout} seconds'
        (Path(place) / ENDED).write_text(ended)
