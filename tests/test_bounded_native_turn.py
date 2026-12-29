"""Verify narrow host accounting and the one-attempt native generation contract."""

import time
from uuid import uuid4

import pytest

from bounded_native_turn import BoundedTurnFailure, execute, run_turn


class Exchange:
    def __init__(self, condition):
        self.condition = condition
        self.sent = []
        self.retained = []
        self.frames = self.exchange()

    def send(self, packet):
        if packet.get("result", {}).get("authorized"):
            assert len(self.retained) == 1
        if packet.get("result", {}).get("recorded"):
            assert len(self.retained) == 2
        self.sent.append(packet)

    def receive(self):
        return next(self.frames)

    def retain(self, key, value):
        if self.condition == "journal-write-failure":
            raise OSError("simulated durable write failure")
        self.retained.append((key, value))

    def exchange(self):
        yield {"id": 1, "result": {}}
        yield {"id": 2, "result": {
            "thread": {"id": "own-ephemeral"},
            "model": "gpt-6.2-sol", "modelProvider": "openai",
        }}
        start = self.sent[-1]
        assert start["method"] == "turn/startBoundedIfIdle"
        params = start["params"]
        assert params["providerMaxOutputTokens"] == 50
        assert params["hostRestrictions"]["tools"] == []
        assert params["turn"]["effort"] == "low"
        assert params["allowance"]["maxProviderAttempts"] == 1
        reservation = dict(
            threadId="own-ephemeral", cycleId=params["providerReservationCycleId"],
            attemptId=str(uuid4()), ordinal=1,
            maxRequestBytes=params["allowance"]["maxRequestBytes"],
            deadlineUnixMs=params["allowance"]["deadlineUnixMs"],
        )
        if self.condition == "wrong-ceiling":
            reservation["maxRequestBytes"] -= 1
        yield {"id": 70, "method": "turn/providerAttempt/reserve", "params": reservation}
        if self.condition == "second-reservation":
            yield {"id": 71, "method": "turn/providerAttempt/reserve",
                   "params": dict(reservation, attemptId=str(uuid4()))}
        if self.condition in ("scheduled-retry", "scheduled-retry-after-usage"):
            yield {"id": 3, "result": {"turn": {"id": "own-turn"}}}
            if self.condition == "scheduled-retry-after-usage":
                usage = {k: v for k, v in reservation.items() if k not in ("deadlineUnixMs", "maxRequestBytes")}
                usage.update(model=None, responseId="receipt-1",
                             tokenUsage={"inputTokens": 100, "outputTokens": 0, "totalTokens": 100})
                yield {"id": 72, "method": "turn/providerAttempt/usage", "params": usage}
            for _ in range(2):
                yield {"method": "error", "params": {
                    "threadId": "own-ephemeral", "turnId": "own-turn", "willRetry": True,
                    "error": {"message": "Private provider capacity text",
                              "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": 503}}}}}
            # Native Codex now sleeps through the provider backoff; nothing arrives.
            raise TimeoutError("bounded native I/O deadline")
        if self.condition == "terminal-provider-error":
            yield {"id": 3, "result": {"turn": {"id": "own-turn"}}}
            yield {"method": "turn/completed", "params": {
                "threadId": "own-ephemeral", "turn": {"id": "own-turn", "status": "failed",
                    "error": {"message": "Private provider response",
                              "additionalDetails": "Private request data",
                              "codexErrorInfo": {"responseStreamConnectionFailed": {"httpStatusCode": 429}}}},
            }}
            return
        if self.condition != "no-usage":
            usage = {k: v for k, v in reservation.items() if k not in ("deadlineUnixMs", "maxRequestBytes")}
            usage.update(
                model=None, responseId="receipt-1",
                tokenUsage={"inputTokens": 100, "outputTokens": 51 if self.condition == "over-cap" else 2,
                            "totalTokens": 102},
            )
            yield {"id": 72, "method": "turn/providerAttempt/usage", "params": usage}
        yield {"id": 3, "result": {"turn": {"id": "own-turn"}}}
        yield {"method": "item/completed", "params": {
            "threadId": "own-ephemeral", "turnId": "own-turn",
            "item": {"type": "commandExecution" if self.condition == "tool" else "agentMessage", "text": "{}"},
        }}
        yield {"method": "turn/completed", "params": {
            "threadId": "own-ephemeral", "turn": {"id": "own-turn", "status": "completed"},
        }}


def run_fixture(wire):
    return run_turn(
        wire, model="gpt-6.2-sol", cwd="/unused", text="Fictional data only.",
        schema={"type": "object"}, output_limit=50,
        deadline_ms=int(time.time() * 1000) + 12000, retain=wire.retain,
    )


def test_capped_native_turn_requires_retained_reservation_and_usage():
    wire = Exchange("ordinary")
    content, usage = run_fixture(wire)
    assert content == "{}" and usage == {
        "prompt_tokens": 100, "completion_tokens": 2, "total_tokens": 102,
    }
    assert [key for key, _ in wire.retained] == ["provider_reservation", "provider_usage", "native_response_content"]
    assert wire.retained[1][1]["observed_model"] is None
    assert len([p for p in wire.sent if p.get("result", {}).get("authorized")]) == 1


@pytest.mark.parametrize(("condition", "reason"), [
    ("wrong-ceiling", "reservation"),
    ("second-reservation", "reservation"),
    ("over-cap", "outside the ceiling"),
    ("no-usage", "lacks a matched"),
    ("tool", "attempted a tool"),
])
def test_native_turn_fails_closed(condition, reason):
    wire = Exchange(condition)
    with pytest.raises(ValueError, match=reason):
        run_fixture(wire)
    assert len([p for p in wire.sent if p.get("result", {}).get("authorized")]) <= 1
    if condition == "over-cap":
        assert wire.retained[-1][1]["usage"]["completion_tokens"] == 51


def test_no_ack_if_reservation_was_not_retained():
    wire = Exchange("journal-write-failure")
    with pytest.raises(OSError, match="durable"):
        run_fixture(wire)
    assert not any(p.get("result", {}).get("authorized") for p in wire.sent)


def test_terminal_failure_retains_category_without_provider_text():
    wire = Exchange("terminal-provider-error")
    with pytest.raises(BoundedTurnFailure) as error:
        run_fixture(wire)
    assert error.value.evidence == {
        "code": "terminal_failure", "native_error": "responseStreamConnectionFailed", "http_status": 429,
    }
    assert [name for name, _ in wire.retained] == ["provider_reservation"]
    assert "Private" not in str(error.value)


def test_deadline_during_scheduled_retry_retains_category_only():
    wire = Exchange("scheduled-retry")
    with pytest.raises(TimeoutError):
        run_fixture(wire)
    reservation = wire.retained[0][1]
    assert [name for name, _ in wire.retained] == [
        "provider_reservation", "native_retry_scheduled", "native_retry_scheduled"]
    assert wire.retained[-1][1] == {
        "attempt_id": reservation["attemptId"], "ordinal": 1, "notifications": 2,
        "native_error": "responseStreamDisconnected", "http_status": 503,
    }
    assert "Private" not in repr(wire.retained)


def test_scheduled_retry_after_usage_is_not_recorded_as_unbilled():
    wire = Exchange("scheduled-retry-after-usage")
    with pytest.raises(TimeoutError):
        run_fixture(wire)
    assert [name for name, _ in wire.retained] == ["provider_reservation", "provider_usage"]


def test_deadline_accepts_the_native_ceiling_only():
    wire = Exchange("ordinary")
    assert run_turn(
        wire, model="gpt-6.2-sol", cwd="/unused", text="Fictional data only.",
        schema={"type": "object"}, output_limit=50,
        deadline_ms=int(time.time() * 1000) + 590_000, retain=wire.retain,
    )[0] == "{}"
    with pytest.raises(BoundedTurnFailure, match="deadline"):
        run_turn(
            Exchange("ordinary"), model="gpt-6.2-sol", cwd="/unused", text="x",
            schema={"type": "object"}, output_limit=50,
            deadline_ms=int(time.time() * 1000) + 601_000, retain=lambda *_: None,
        )
    for timeout in (0, 601, 30.5):
        with pytest.raises(BoundedTurnFailure, match="deadline"):
            execute(["/bin/false"], credential_fd=0, timeout=timeout)


def test_terminal_failure_omits_unknown_provider_data():
    error = BoundedTurnFailure("terminal_failure", "bounded failure", {
        "codexErrorInfo": {"PRIVATE_TYPE": {"httpStatusCode": 403}},
        "message": "PRIVATE_RESPONSE",
    })
    assert error.evidence == {"code": "terminal_failure"}


def test_admission_evidence_identifies_routing_failure_before_reservation():
    wire = Exchange("ordinary")
    wire.frames = iter([
        {"id": 1, "result": {}},
        {"id": 2, "result": {"thread": {"id": "ephemeral"}, "model": "gpt-6.2-sol",
                             "modelProvider": "openai"}},
        {"id": 3, "error": {"code": -32600, "message": "Private request detail"}},
    ])
    with pytest.raises(BoundedTurnFailure) as error:
        run_fixture(wire)
    assert error.value.evidence == {
        "code": "admission_refused", "stage": "bounded_turn_start", "rpc_code": -32600,
    }
    assert wire.retained == []


def test_preflight_ceases_before_acknowledging_any_reservation():
    from native_generation_preflight import ReservationReached

    wire = Exchange("ordinary")

    def stop(key, value):
        assert key == "provider_reservation"
        raise ReservationReached()

    wire.retain = stop
    with pytest.raises(ReservationReached):
        run_fixture(wire)
    assert not any(packet.get("result", {}).get("authorized") for packet in wire.sent)


def test_the_attempt_is_authorized_only_by_the_one_call_that_is_given_to_send():
    from bounded_native_turn import NotSent

    def attempt(wire, send):
        return run_turn(wire, model="gpt-6.2-sol", cwd="/", text="x", schema={"type": "object"}, output_limit=50,
                        deadline_ms=int(time.time() * 1000) + 60_000, retain=wire.retain, send=send)

    def refuse(do):
        assert [key for key, _ in held.retained] == ["provider_reservation"]
        raise NotSent("not now")
    held, sent = Exchange("ok"), Exchange("ok")
    with pytest.raises(NotSent):
        attempt(held, refuse)
    assert not any("authorized" in packet.get("result", {}) for packet in held.sent)
    asked = []
    assert attempt(sent, lambda do: asked.append(1) or do())[0] == "{}" and asked == [1]
    assert sum(packet.get("result", {}).get("authorized") is True for packet in sent.sent) == 1
