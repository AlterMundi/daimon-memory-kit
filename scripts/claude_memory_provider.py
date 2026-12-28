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

Past its plan a seat answers all the same and is paid by use. Such an answer is kept, and the pool is told
once, by the opaque name of the account, that it is out. Nothing of an account is kept here.
"""
import contextlib
import hashlib
import http.client
import importlib.util
import json
import socket
import subprocess
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

PLACEHOLDER = 'seat-proxy-placeholder-not-a-credential'  # what a seat proxy replaces by the login that it holds
PLAN_SECONDS = 7 * 24 * 3600  # how long a seat on paid use is out when nothing says until when: the plan's longest window
NEVER_MOVED = '/daimon/never-moved'  # a seat proxy answers 204 when it honours the header below
NEVER_MOVED_HEADER = 'x-daimon-never-moved: 1'  # what a limit refuses comes back, and goes to no other account
PROXY_SECONDS = 5
REFUSALS = {401: 'unauthorized', 429: 'rateLimitExceeded', 529: 'serverOverloaded'}


class ClaudeTurnFailure(ValueError):
    """`code` is a fixed label, never the provider's words. `of_the_text`: the model had the text, and gave no usable answer."""

    def __init__(self, code, of_the_text=False):
        super().__init__(code)
        self.code, self.of_the_text = code, of_the_text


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


def said_of_limits(events):
    said = [event.get('rate_limit_info') for event in events if event.get('type') == 'rate_limit_event']
    return [info for info in said if isinstance(info, dict)]


def by_use(info):
    """Whether a reading says that its seat is past its plan and paid by use, in the three ways that Claude Code says it."""
    return info.get('isUsingOverage') is True or info.get('overageInUse') is True or info.get('rateLimitType') == 'overage'


def limits(events):
    """What the provider said of its windows, as the broker takes it. A window that is being paid apart is spent."""
    return [dict(window=info.get('rateLimitType'), utilization=info.get('utilization'), resetsAt=info.get('resetsAt'),
                 status='rejected' if by_use(info) else info.get('status')) for info in said_of_limits(events)]


def paid_until(events, now):
    """Until when a seat that was paid by use is out: its plan's reset, or else the longest window. None: it was not. The
    reset of paid use says nothing of the plan's."""
    resets = [(info.get('resetsAt'), info.get('rateLimitType')) for info in said_of_limits(events) if by_use(info)]
    return max((at if type(at) is int and at > now and window != 'overage' else now + PLAN_SECONDS
                for at, window in resets), default=None)


def opaque(seat):
    """The pool's name for an account, as the core's Claude adapter takes it (`seat.py`). A seat's directory and its place can
    become another account's."""
    return hashlib.sha256(seat['email'].encode()).hexdigest()


def tell_the_pool(options, account, events, until):
    """Tell the pool, once, what the provider said of `account`, and that it is out `until` then. Whether the pool has it."""
    try:
        broker = load_broker(options['account-pool-broker'])
        pool = broker.load_pool(options['account-pool'])
        seat = next(seat for seat in pool['accounts'] if opaque(seat) == account)
        with contextlib.suppress(Exception):  # its count of the windows, which decides nothing here
            # The directory is only how it takes an account: it comes from the same reading of the pool.
            broker.record_usage(pool, None, limits(events), directory=seat['configurationDirectory'])
        if until:  # the broker's own limit: its functions take one only for a window of the plan
            with broker.Transaction(pool) as db:
                db.execute('INSERT INTO limits VALUES(?,?) ON CONFLICT(email) DO UPDATE SET resets=MAX(limits.resets, excluded.resets)',
                           (seat['email'], until))
        return True
    except Exception:  # noqa: BLE001 - an answer is not lost for it, and who asks decides what follows
        return False


def answer_of(events, model):
    """The text of the answer, or why there is none."""
    final = next((event for event in reversed(events) if event.get('type') == 'result'), None)
    if final is None:
        raise ClaudeTurnFailure('no_result')
    replies = [event for event in events if event.get('type') == 'assistant']
    used = {name for event in replies if (name := (event.get('message') or {}).get('model')) not in (None, '<synthetic>')}
    if any(name != model and not name.startswith(f'{model}-') for name in used):
        raise ClaudeTurnFailure('another_model')
    if final.get('is_error') is not False:
        errors, status = {event.get('error') for event in replies}, final.get('api_error_status')
        if final.get('terminal_reason') == 'prompt_too_long':
            raise ClaudeTurnFailure('contextWindowExceeded', of_the_text=True)
        if 'max_output_tokens' in errors:
            raise ClaudeTurnFailure('max_output_tokens', of_the_text=True)
        if final.get('stop_reason') == 'refusal':
            raise ClaudeTurnFailure('the_model_refused', of_the_text=True)
        if any(row['status'] == 'rejected' for row in limits(events)):
            raise ClaudeTurnFailure('usageLimitExceeded')
        raise ClaudeTurnFailure(REFUSALS.get(status) or (f'http_{status}' if type(status) is int else
                                'unauthorized' if 'authentication_failed' in errors else 'terminal_failure'))
    if not used or not isinstance(final.get('result'), str) or not final['result'].strip():
        raise ClaudeTurnFailure('no_text_in_the_answer', of_the_text=bool(used))
    return final['result']


def dispatch(adapter, system, text, place, *, output_tokens, timeout, send, said):
    """The answer's text, of one turn of the body that `adapter` configures. `send(do)` does the one call that lets the
    text go, or raises: then nothing went. `said` gets what the turn says of its account (`harvest_recovery.native_turn`).
    ClaudeTurnFailure: there is no answer, and why. Any other error is of the setup."""
    options, env = values(adapter, '--option'), values(adapter, '--env')
    model, binary = model_of(options), absolute(options.get('claude'), 'program')
    account_id = None
    if 'account-pool' in options or 'account-pool-broker' in options:
        broker = load_broker(absolute(options.get('account-pool-broker'), 'account_pool_broker'))
        pool = broker.load_pool(absolute(options.get('account-pool'), 'account_pool'))
        seat = broker.select_call(pool)
        if 'reason' in seat:
            raise ClaudeTurnFailure('pool_unavailable')
        account_id = opaque(seat)  # before anything goes: afterwards its directory may be another's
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
    how = dict(input=text.encode(), capture_output=True, cwd=str(empty), timeout=timeout, env=dict(
        account, HOME=str(home), PATH='/usr/bin:/bin', LANG='C.UTF-8', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
        CLAUDE_CODE_DISABLE_AUTO_MEMORY='1', CLAUDE_CODE_MAX_RETRIES='0', CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(output_tokens)))
    late = False
    try:
        out = ask(command, how, send).stdout
    except subprocess.TimeoutExpired as error:
        late, out = True, error.stdout or b''
    events = []
    for line in out.decode(errors='replace').splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            events += [event] if isinstance(event, dict) else []
    until = paid_until(events, int(time.time()))
    known = account_id is not None and tell_the_pool(options, account_id, events, until)
    if until:
        said.update(stop='paid_use', excluded=known)
    if late:
        raise ClaudeTurnFailure('timeout')
    return answer_of(events, model)
