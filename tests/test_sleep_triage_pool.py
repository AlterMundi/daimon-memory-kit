"""DMK sleep triage through the host's Claude pool-call socket."""
from io import BytesIO
import json
from pathlib import Path
import socketserver
import threading
from urllib.error import HTTPError

import pytest

from tests.test_forward_capture import append, context, line, turn
from codex_hook_capture import capture
import sleep_triage


class FakePool:
    def __init__(self, path, responses):
        self.requests, self.responses = [], list(responses)
        pool = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                request = json.loads(self.rfile.readline())
                pool.requests.append(request)
                answer = pool.responses.pop(0) if pool.responses else 'complete'
                if answer == 'complete':
                    answer = {'state': 'complete', 'model': 'claude-haiku-5-5', 'slot': 'slot-a',
                              'answers': [{'name': q['name'], 'type': 'predicate',
                                           'probability': 0.1 if q['name'].startswith('needs_context') else 0.9}
                                          for q in request['questions']],
                              'usage': {'input_tokens': 2, 'output_tokens': 30, 'cache_read_input_tokens': 40,
                                        'cache_creation_input_tokens': 5}}
                self.wfile.write(json.dumps(answer).encode() + b'\n')

        self.server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def pool(tmp_path):
    made = []

    def start(*responses):
        server = FakePool(tmp_path / f'pool{len(made)}.sock', responses)
        made.append(server)
        return server, {'provider': 'claude-pool', 'socket': str(tmp_path / f'pool{len(made) - 1}.sock')}
    yield start
    for server in made:
        server.close()


def test_pool_provider_classifies_without_a_key(context, tmp_path, pool):
    binding, source, event = context
    append(source, turn('visit', 'Renata visited the lighthouse with us.'))
    capture(binding, event)
    server, settings = pool()
    root = tmp_path / 'triage'
    result = sleep_triage.run(binding, root, after=0, decisions=settings)
    assert result['classified_pages'] == 1
    request, = server.requests
    assert request['schema'] == 'daimon.pool-call.predicates/v1' and request['model'] == 'claude-haiku-5-5'
    assert set(request) == {'schema', 'model', 'data', 'questions'}
    assert {q['name'] for q in request['questions']} >= {'memory_0', 'work_map_0', 'bitacora_0', 'needs_context_0'}
    assert request['data']['window'] and 'Renata' in request['data']['items'][0]['text']
    packet, = (root / 'packets').glob('*.json')
    retained = json.loads(packet.read_text())
    assert retained['model'] == 'claude-haiku-5-5' and retained['state'] == 'classified'
    assert retained['decision']['scores']['memory_0'] == 0.9
    assert retained['decision']['usage'] == {'input_tokens': 42, 'output_tokens': 30,
                                             'cache_creation_input_tokens': 5, 'cached_input_tokens': 40}


def test_the_hosts_daily_cap_is_retried_by_the_first_run_after_it_renews(context, tmp_path, pool, monkeypatch):
    """A refusal that did no work and passes by itself is not a dead end: the next ordinary run
    after the renewal (00:00 UTC for the host's daily cap) sends it again, with no person."""
    binding, source, event = context
    append(source, turn('visit', 'Renata visited.'))
    capture(binding, event)
    server, settings = pool({'state': 'rejected', 'code': 'daily_cap'})
    root = tmp_path / 'triage'
    noon = 1798027200  # 2026-12-23T12:00:00Z
    monkeypatch.setattr(sleep_triage.time, 'time', lambda: noon)
    with pytest.raises(ValueError, match='rate_limited'):
        sleep_triage.run(binding, root, after=0, decisions=settings)
    retained = json.loads((root / 'dispatch.json').read_text())
    assert retained['state'] == 'failed' and retained['problem']['remote_completion'] == 'rejected'
    assert retained['problem']['limit'] == 'daily_cap'  # this host's own cap, not the provider's
    assert retained['problem']['retry_after'] == 1798070400  # 2026-12-24T00:00:00Z
    with pytest.raises(ValueError, match='retried by the first run after 1798070400'):
        sleep_triage.run(binding, root, decisions=settings)
    assert len(server.requests) == 1
    monkeypatch.setattr(sleep_triage.time, 'time', lambda: 1798070401)
    result = sleep_triage.run(binding, root, decisions=settings)  # ordinary run, no --retry-request
    assert result['classified_pages'] == 1 and len(server.requests) == 2
    kept, = (root / 'rejections' / 'temporary').glob('*.json')
    assert json.loads(kept.read_text()) == dict(count=1, latest=retained)
    assert list((root / 'rejections').glob('*.json')) == []  # decisions only, unchanged


def test_a_known_reset_time_is_respected_and_repeated_refusals_never_reach_the_limit(context, tmp_path, pool, monkeypatch):
    binding, source, event = context
    append(source, turn('visit', 'Renata visited.'))
    capture(binding, event)
    monkeypatch.setattr(sleep_triage, 'MAX_REJECTIONS', 1)
    server, settings = pool({'state': 'rejected', 'code': 'rate_limited', 'resetsAt': 1798030000},
                            {'state': 'rejected', 'code': 'pool_unavailable'},
                            {'state': 'rejected', 'code': 'pool_unavailable'})
    root = tmp_path / 'triage'
    monkeypatch.setattr(sleep_triage.time, 'time', lambda: 1798027200)
    with pytest.raises(ValueError, match='rate_limited'):
        sleep_triage.run(binding, root, after=0, decisions=settings)
    assert json.loads((root / 'dispatch.json').read_text())['problem']['retry_after'] == 1798030000
    with pytest.raises(ValueError, match='retried by the first run after'):
        sleep_triage.run(binding, root, decisions=settings)
    monkeypatch.setattr(sleep_triage.time, 'time', lambda: 1798030001)
    for sent in (2, 3):  # one attempt per run, never a loop inside it
        with pytest.raises(ValueError, match='rate_limited'):
            sleep_triage.run(binding, root, decisions=settings)
        assert len(server.requests) == sent
    assert sleep_triage.run(binding, root, decisions=settings)['classified_pages'] == 1
    kept, = (root / 'rejections' / 'temporary').glob('*.json')
    assert json.loads(kept.read_text())['count'] == 3


def test_an_invalid_request_still_needs_a_decision(context, tmp_path, pool):
    binding, source, event = context
    append(source, turn('visit', 'Renata visited.'))
    capture(binding, event)
    server, settings = pool({'state': 'rejected', 'code': 'invalid_request'})
    root = tmp_path / 'triage'
    with pytest.raises(ValueError, match='invalid_request'):
        sleep_triage.run(binding, root, after=0, decisions=settings)
    with pytest.raises(ValueError, match='no automatic retry'):
        sleep_triage.run(binding, root, decisions=settings)
    assert len(server.requests) == 1
    retained = json.loads((root / 'dispatch.json').read_text())
    assert sleep_triage.run(binding, root, decisions=settings,
                            retry=(retained['request_sha256'], 'request corrected'))['classified_pages'] == 1
    assert len(list((root / 'rejections').glob('*.json'))) == 1


def test_every_retained_dispatch_follows_the_one_rule(tmp_path):
    """dispatch.json and context-dispatch.json share dispatch(): the rule lives there."""
    request = {'model': 'm', 'questions': [], 'input': [{'content': [{'data': {}}]}]}
    path = tmp_path / 'context-dispatch.json'
    calls = []

    def refuse(request):
        calls.append(1)
        raise sleep_triage.PoolProblem('service_unavailable' if len(calls) == 1 else 'timeout', len(calls) > 1)
    for expected in ('service_unavailable', 'timeout'):
        with pytest.raises(ValueError, match=expected):
            sleep_triage.dispatch(request, path, None, transport=refuse)
    assert len(calls) == 2  # the temporary refusal was sent again; the uncertain one is not
    with pytest.raises(ValueError, match='no automatic retry'):
        sleep_triage.dispatch(request, path, None, transport=refuse)
    assert len(calls) == 2


def test_uncertain_pool_failure_is_never_retried(context, tmp_path, pool):
    binding, source, event = context
    append(source, turn('visit', 'Renata visited.'))
    capture(binding, event)
    server, settings = pool({'state': 'failed', 'code': 'timeout', 'remote_completion': 'unknown'})
    root = tmp_path / 'triage'
    with pytest.raises(ValueError, match='timeout'):
        sleep_triage.run(binding, root, after=0, decisions=settings)
    retained = json.loads((root / 'dispatch.json').read_text())
    assert retained['problem']['remote_completion'] == 'unknown'
    with pytest.raises(ValueError, match='preserve uncertain effects'):
        sleep_triage.run(binding, root, decisions=settings, retry=(retained['request_sha256'], 'try again'))
    assert len(server.requests) == 1


def test_retained_openai_rejection_moves_to_the_pool_only_by_explicit_retry(context, tmp_path, pool):
    binding, source, event = context
    append(source, turn('visit', 'Renata visited the lighthouse.'))
    capture(binding, event)
    root = tmp_path / 'triage'

    def unauthorized(request, timeout):
        raise HTTPError(request.full_url, 401, 'fixture key', {}, BytesIO(b'{}'))

    with pytest.raises(ValueError, match='authentication_failed'):
        sleep_triage.run(binding, root, after=0, api_key='fixture', opener=unauthorized)
    retained = json.loads((root / 'dispatch.json').read_text())
    assert retained['problem']['http_status'] == 401
    server, settings = pool()
    with pytest.raises(ValueError, match='explicit reconciliation'):
        sleep_triage.run(binding, root, decisions=settings)
    assert server.requests == []
    with pytest.raises(ValueError):
        sleep_triage.run(binding, root, decisions=settings, retry=('0' * 64, 'wrong request'))
    assert server.requests == []
    result = sleep_triage.run(binding, root, decisions=settings,
                              retry=(retained['request_sha256'], 'Decisions moved to Claude Haiku'))
    assert result['classified_pages'] == 1 and len(server.requests) == 1
    archived, = (root / 'rejections').glob('*.json')
    assert json.loads(archived.read_text())['original'] == retained
    packet, = (root / 'packets').glob('*.json')
    assert json.loads(packet.read_text())['model'] == 'claude-haiku-5-5'


def test_unreachable_pool_records_an_unsent_request(context, tmp_path):
    binding, source, event = context
    append(source, turn('visit', 'Renata visited.'))
    capture(binding, event)
    root = tmp_path / 'triage'
    settings = {'provider': 'claude-pool', 'socket': str(tmp_path / 'absent.sock')}
    with pytest.raises(ValueError, match='transport_error'):
        sleep_triage.run(binding, root, after=0, decisions=settings)
    assert json.loads((root / 'dispatch.json').read_text())['problem']['remote_completion'] == 'rejected'


@pytest.mark.parametrize('settings', [
    {'provider': 'openai'}, {'provider': 'claude-pool', 'socket': 'relative.sock'},
    {'provider': 'claude-pool', 'socket': '/run/x.sock', 'model': 'claude-opus-5-5'},
    {'provider': 'claude-pool', 'socket': '/run/x.sock', 'key': 'no'}, 'claude-pool'])
def test_provider_settings_are_validated(settings):
    with pytest.raises(ValueError, match='unsupported Decisions provider'):
        sleep_triage.provider(settings)


def test_vm_guest_reaches_the_pool_over_vsock(context, tmp_path, pool):
    import socket
    binding, source, event = context
    append(source, turn('visit', 'Renata visited.'))
    capture(binding, event)
    server, settings = pool()
    assert sleep_triage.provider({'provider': 'claude-pool', 'socket': 'vsock:2:41271'})
    for bad in ('vsock:3:41271', 'vsock:2:80', 'vsock:2:'):
        with pytest.raises(ValueError):
            sleep_triage.provider({'provider': 'claude-pool', 'socket': bad})
    seen = []

    class Bridge(socket.socket):
        """Record the vsock address, then reach the fixture over its unix socket."""

        def __init__(self, family, kind):
            seen.append(family)
            super().__init__(socket.AF_UNIX, kind)

        def connect(self, address):
            seen.append(address)
            super().connect(settings['socket'])

    send = sleep_triage.pool_transport('vsock:2:41271', connect=Bridge)
    page = [dict(source_id='s', channel='c', received_at='t', start_char=0, text='Renata visited.')]
    request = sleep_triage.request_for(page, model=sleep_triage.POOL_MODEL)
    assert send(request)['answers'][0]['probability'] in (0.1, 0.9)
    assert seen == [socket.AF_VSOCK, (2, 41271)]


def test_an_interrupted_retry_keeps_the_refusal_active_and_counts_it_once(context, tmp_path, pool, monkeypatch):
    """SabioAstra #156: a crash between archiving the refusal and recording the new attempt must
    leave the active refusal in place, so a restart with another provider still refuses to send;
    archiving it again after the interruption counts the same refusal once."""
    binding, source, event = context
    append(source, turn('visit', 'Renata visited.'))
    capture(binding, event)
    server, settings = pool({'state': 'rejected', 'code': 'pool_unavailable'})
    root = tmp_path / 'triage'
    with pytest.raises(ValueError, match='rate_limited'):
        sleep_triage.run(binding, root, after=0, decisions=settings)
    retained = json.loads((root / 'dispatch.json').read_text())
    original = sleep_triage.checkpoint

    def crash(path, value):
        if value.get('state') == 'started':
            raise RuntimeError('interrupted before the new attempt was recorded')
        return original(path, value)

    monkeypatch.setattr(sleep_triage, 'checkpoint', crash)
    for _ in range(2):  # interrupted twice at the same point
        with pytest.raises(RuntimeError):
            sleep_triage.run(binding, root, decisions=settings)
    monkeypatch.setattr(sleep_triage, 'checkpoint', original)
    assert json.loads((root / 'dispatch.json').read_text()) == retained
    kept, = (root / 'rejections' / 'temporary').glob('*.json')
    assert json.loads(kept.read_text()) == dict(count=1, latest=retained)

    def openai(request, timeout):
        raise AssertionError('another provider must not be sent without --retry-request')

    with pytest.raises(ValueError, match='explicit reconciliation'):
        sleep_triage.run(binding, root, api_key='fixture', opener=openai)
    assert len(server.requests) == 1
