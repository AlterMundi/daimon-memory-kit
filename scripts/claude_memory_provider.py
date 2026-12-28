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

`dispatch` asks, and `said` is the one evaluation of what Claude Code left of it in the turn's place: whether there is an
answer, and whether it was paid by use, past the plan of its account, which a seat does without being asked. The pool is
told nothing from here, and nothing of an account is kept.
"""
import contextlib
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
STILL_WORKING = 'its reader is still working'
LATE = 'late'  # next to it, when it was stopped because it took too long: only a word for the report
NEVER_MOVED = '/daimon/never-moved'  # a seat proxy answers 204 when it honours the header below
NEVER_MOVED_HEADER = 'x-daimon-never-moved: 1'  # what a limit refuses comes back, and goes to no other account
PROXY_SECONDS = 5
REFUSALS = {401: 'unauthorized', 429: 'rateLimitExceeded', 529: 'serverOverloaded'}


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


def limits_in(events):
    said = [event.get('rate_limit_info') for event in events if event.get('type') == 'rate_limit_event']
    return [info for info in said if isinstance(info, dict)]


def by_use(info):
    """Whether a reading says that its seat is past its plan and paid by use, in the three ways that Claude Code says it."""
    return info.get('isUsingOverage') is True or info.get('overageInUse') is True or info.get('rateLimitType') == 'overage'


def within_the_plan(info):
    """Whether a reading says that it is not: which limit of the plan it is of, and that nothing past it is used. Without a
    limit it is only what Claude Code supposes when its provider said nothing."""
    return info.get('isUsingOverage') is False and isinstance(info.get('rateLimitType'), str) and not by_use(info)


def still_working(place):
    """Whether the program that was asked in a place has not ended, whoever asked it: it has its file until then (`dispatch`)."""
    with open(Path(place) / EVENTS, 'rb') as file:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)  # shared: who looks at the same time is no program
        except BlockingIOError:
            return True
    return False


def said(place):
    """What the turn of `place` said, whatever happened to who asked it: the only reader of its file.
    `text`: its whole answer, or None and then `why`, a fixed label and never the provider's words; `of_the_text`: the model had
    the text and gave no answer. `paid`: whether it was paid by use: True or False only when it is said, and otherwise None.
    `read`: whether its file could be read, with its turn over: when not, there may be an answer in it, or there will be."""
    not_known = dict(text=None, of_the_text=False, paid=None, read=False)
    try:
        if still_working(place):
            return dict(not_known, why=STILL_WORKING)
        raw = (Path(place) / EVENTS).read_bytes()
    except FileNotFoundError:
        raw = b''
    except OSError as error:
        return dict(not_known, why=f'its file cannot be read ({type(error).__name__})')
    events, whole, lost = [], raw.endswith(b'\n'), False
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:  # it was cut in it, or it is of nobody knows what
            event = None
        whole = whole and isinstance(event, dict)
        lost = lost or not isinstance(event, dict) and (b'"result"' in line or b'"assistant"' in line)  # there was an answer in it
        events += [event] if isinstance(event, dict) else []
    ended = any(event.get('type') == 'result' for event in events)
    whole = whole and ended  # its answer is in one line; what may be in a line that nobody can read is whether it was paid
    text, why, of_the_text = answer_in(events) if ended else (
        None, 'timeout' if (Path(place) / LATE).is_file() else 'no_result', False)
    limits = limits_in(events)
    paid = True if any(map(by_use, limits)) else False if whole and limits and all(map(within_the_plan, limits)) else None
    # Without an answer that can be taken in, only a file that shows that there is none says so.
    if text is None and (lost or ended and not whole and why in ('another_model', 'no_text_in_the_answer')):
        return dict(not_known, why='there may be an answer in its file, and it cannot be read', paid=paid)
    if text is None and (why == 'no_text_in_the_answer' or not of_the_text and why != 'another_model') and any(map(words_in, events)):
        return dict(not_known, why=f'it had begun to answer, and it did not end well: {why}', paid=paid)
    return dict(text=text, why=why, of_the_text=of_the_text, paid=paid, read=True)


def words_in(event):
    """Whether it has something that the model wrote: it had begun to answer."""
    message = event.get('message') or {} if event.get('type') == 'assistant' else {}
    content = message.get('content') if message.get('model') != '<synthetic>' else None  # that is of Claude Code itself
    return isinstance(content, list) and any(isinstance(piece, dict) and piece.get('text') for piece in content)


def answer_in(events):
    """(the text of the answer, None, False) of a turn that ended; or (None, why there is none, whether that is of the text)."""
    final = next(event for event in reversed(events) if event.get('type') == 'result')
    replies = [event for event in events if event.get('type') == 'assistant']
    asked = next((event.get('model') for event in events if event.get('subtype') == 'init'), None)  # what it was run with
    used = {name for event in replies if (name := (event.get('message') or {}).get('model')) not in (None, '<synthetic>')}
    if used and not isinstance(asked, str) or any(name != asked and not name.startswith(f'{asked}-') for name in used):
        return None, 'another_model', False
    if final.get('is_error') is not False:
        errors, status = {event.get('error') for event in replies}, final.get('api_error_status')
        for of_the_text, code in ((final.get('terminal_reason') == 'prompt_too_long', 'contextWindowExceeded'),
                                  ('max_output_tokens' in errors, 'max_output_tokens'),
                                  (final.get('stop_reason') == 'refusal', 'the_model_refused')):
            if of_the_text:
                return None, code, True
        if status in (None, 429) and any(info.get('status') == 'rejected' for info in limits_in(events)):
            return None, 'usageLimitExceeded', False
        return None, REFUSALS.get(status) or (f'http_{status}' if type(status) is int else
                                              'unauthorized' if 'authentication_failed' in errors else 'terminal_failure'), False
    if not used or not isinstance(final.get('result'), str) or not final['result'].strip():
        return None, 'no_text_in_the_answer', bool(used)
    return final['result'], None, False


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
            ask(command, dict(how, stdout=events), send)
        except subprocess.TimeoutExpired:
            (Path(place) / LATE).touch()
