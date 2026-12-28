"""Run one isolated Codex turn with a durable reservation and provider token ceiling."""

import json
import os
import select
import subprocess
import time
from uuid import UUID, uuid4

MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_FRAME_BYTES = 2 * 1024 * 1024
MAX_FRAMES = 4096
MAX_WIRE_BYTES = 16 * 1024 * 1024
# The native allowance refuses deadlines further than 600 s ahead.
DEFAULT_TIMEOUT_SECONDS = 300
MAX_TIMEOUT_SECONDS = 600


_NATIVE_ERROR_TYPES = frozenset({
    "contextWindowExceeded", "sessionBudgetExceeded", "usageLimitExceeded",
    "rateLimitExceeded", "flexUnavailable", "serverOverloaded", "modelNotFound",
    "policyCapacityUnavailable", "httpConnectionFailed", "responseStreamConnectionFailed",
    "internalServerError", "unauthorized", "badRequest", "sandboxError",
    "responseStreamDisconnected", "responseTooManyFailedAttempts",
})


def native_category(native_error):
    """Only the fixed native error category and HTTP status; never provider text."""
    evidence = {}
    if not isinstance(native_error, dict):
        return evidence
    info = native_error.get("codexErrorInfo")
    detail = None
    if isinstance(info, dict) and len(info) == 1:
        info, detail = next(iter(info.items()))
    if not isinstance(info, str) or info not in _NATIVE_ERROR_TYPES:
        return evidence
    evidence["native_error"] = info
    status = detail.get("httpStatusCode") if isinstance(detail, dict) else None
    if type(status) is int and 100 <= status <= 599:
        evidence["http_status"] = status
    return evidence


def limits_reading(params):
    """A summary of one `account/rateLimits/updated`: what it says of paying by use, and nothing else of the account. None: it does not say it."""
    said = params.get("rateLimits")
    said = said if isinstance(said, dict) else {}
    credits, *windows = (value if isinstance(value, dict) else {} for value in map(said.get, ("credits", "primary", "secondary")))
    has, unlimited = (value if type(value) is bool else None for value in map(credits.get, ("hasCredits", "unlimited")))
    used = [window["usedPercent"] for window in windows if type(window.get("usedPercent")) is int]
    return dict(has_credits=has, unlimited=unlimited, used_percent=max(used, default=None),
                limit_reached=said.get("rateLimitReachedType") is not None or said.get("spendControlReached") is True)


class BoundedTurnFailure(ValueError):
    """A fixed protocol failure label, separate from private provider messages."""

    def __init__(self, code, message, native_error=None):
        super().__init__(message)
        self.evidence = {"code": code, **native_category(native_error)}


class NotSent(ValueError):
    """What `send` raises when the authorized attempt may not go: nothing left, and the same request may go later."""


def at_once(do):
    return do()


class Stdio:
    def __init__(self, process, deadline):
        self.process = process
        self.deadline = deadline
        self.buffer = bytearray()
        self.read_bytes = 0
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)

    def wait(self, *, reading=False):
        source = [self.process.stdout] if reading else []
        destination = [] if reading else [self.process.stdin]
        remaining = max(0, self.deadline - time.monotonic())
        readable, writable, _ = select.select(source, destination, [], remaining)
        if not (readable or writable):
            raise TimeoutError("bounded native I/O deadline")

    def send(self, packet):
        data = (json.dumps(packet, ensure_ascii=False) + "\n").encode()
        if len(data) > MAX_REQUEST_BYTES:
            raise BoundedTurnFailure("request_frame_limit", "bounded native input exceeds its transport limit")
        while data:
            self.wait()
            try:
                sent = os.write(self.process.stdin.fileno(), data)
            except BlockingIOError:
                continue
            data = data[sent:]

    def receive(self):
        while True:
            end = self.buffer.find(b"\n")
            if end >= 0:
                if end > MAX_FRAME_BYTES:
                    raise BoundedTurnFailure("response_frame_limit", "oversize native response frame")
                packet = json.loads(self.buffer[:end])
                del self.buffer[:end + 1]
                if not isinstance(packet, dict):
                    raise BoundedTurnFailure("invalid_response_frame", "invalid native response frame")
                return packet
            if len(self.buffer) > MAX_FRAME_BYTES:
                raise BoundedTurnFailure("response_frame_limit", "oversize native response frame")
            self.wait(reading=True)
            try:
                chunk = os.read(self.process.stdout.fileno(), 65536)
            except BlockingIOError:
                continue
            if not chunk:
                raise EOFError("native observer closed before the terminal receipt")
            self.read_bytes += len(chunk)
            if self.read_bytes > MAX_WIRE_BYTES:
                raise BoundedTurnFailure("response_wire_limit", "native response exceeds the observation limit")
            self.buffer.extend(chunk)


def valid_identifier(value):
    try:
        return str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


def run_turn(wire, *, model, cwd, text, schema, output_limit, deadline_ms, retain, send=at_once):
    """Consume a private stdio exchange, reserving at most one physical attempt.

    retain must durably write the exact reservation before it can be authorized.
    A caller must persist its dispatch intent before entering this function.
    `send(do)` does the one call that authorizes the attempt, after everything is
    written: only then does anything go to the provider. It raises NotSent if not.
    """
    if model != "gpt-6.2-sol" or type(output_limit) is not int or not 1 <= output_limit <= 32768:
        raise BoundedTurnFailure("invalid_generation_selection", "expected Sol 6.2 with an explicit bounded output budget")
    if not 0 < deadline_ms - int(time.time() * 1000) <= MAX_TIMEOUT_SECONDS * 1000:
        raise BoundedTurnFailure("invalid_deadline", "invalid native generation deadline")

    cycle = str(uuid4())
    allowance = {
        "maxProviderAttempts": 1,
        "maxRequestBytes": MAX_REQUEST_BYTES,
        "deadlineUnixMs": deadline_ms,
    }
    thread = turn_id = completed_turn = None
    attempt = None
    usage = None
    final = None
    observed_turn = None
    scheduled_retries = 0
    limits = []
    step = 1
    wire.send({"id": step, "method": "initialize", "params": {
        "clientInfo": {"name": "dmk-bounded-generation", "version": "1"},
        "capabilities": {"experimentalApi": True},
    }})
    for _ in range(MAX_FRAMES):
        packet = wire.receive()
        if time.time() * 1000 >= deadline_ms:
            raise TimeoutError("bounded native turn deadline")
        method = packet.get("method")
        packet_id = packet.get("id")
        params = packet.get("params", {})
        if method is None:
            if packet_id != step or "error" in packet or not isinstance(packet.get("result"), dict):
                error = BoundedTurnFailure("admission_refused", "native admission refused or unconfirmed")
                error.evidence["stage"] = ("initialize", "thread_start", "bounded_turn_start")[step-1]
                details = packet.get("error")
                rpc_code = details.get("code") if isinstance(details, dict) else None
                if packet_id == step and type(rpc_code) is int and -32768 <= rpc_code <= 0:
                    error.evidence["rpc_code"] = rpc_code
                raise error
            result = packet["result"]
            if step == 1:
                wire.send({"method": "initialized"})
                step += 1
                wire.send({"id": step, "method": "thread/start", "params": {
                    "model": model, "modelProvider": "openai", "cwd": cwd,
                    "approvalPolicy": "never", "sandbox": "read-only", "ephemeral": True,
                    "dynamicTools": [], "serviceName": "dmk-bounded-generation",
                }})
            elif step == 2:
                thread = result["thread"]["id"]
                if not isinstance(thread, str) or not thread or len(thread) > 200:
                    raise BoundedTurnFailure("invalid_thread_identity", "invalid ephemeral thread identity")
                if result.get("model") != model or result.get("modelProvider") != "openai":
                    raise BoundedTurnFailure("effective_model_or_route_changed", "native model or provider differs from the selected route")
                step += 1
                wire.send({"id": step, "method": "turn/startBoundedIfIdle", "params": {
                    "turn": {"threadId": thread, "input": [{"type": "text", "text": text}],
                             "model": model, "effort": "low", "outputSchema": schema},
                    "allowance": allowance,
                    "hostRestrictions": {
                        "permissions": ":read-only", "tools": [], "environment": {},
                        "codeModeLimits": {"maxHeapSizeBytes": 32 * 1024 * 1024,
                                           "maxYieldTimeMs": 1000},
                    },
                    "providerReservationCycleId": cycle,
                    "providerUsageObservations": True,
                    "providerMaxOutputTokens": output_limit,
                }})
            elif step == 3 and turn_id is None:
                turn_id = result["turn"]["id"]
                if not isinstance(turn_id, str) or not turn_id or len(turn_id) > 200:
                    raise BoundedTurnFailure("invalid_turn_identity", "invalid bounded turn identity")
            else:
                raise BoundedTurnFailure("unexpected_native_response", "unexpected native response")
        elif packet_id is not None:
            common = {
                "cycleId": params.get("cycleId", ""),
                "attemptId": params.get("attemptId", ""),
            }
            matching = thread is not None and params.get("threadId") == thread and common["cycleId"] == cycle
            if method == "turn/providerAttempt/reserve":
                authorized = (
                    matching and step == 3 and completed_turn is None and attempt is None
                    and type(params.get("ordinal")) is int and params["ordinal"] == 1
                    and valid_identifier(common["attemptId"])
                    and params.get("maxRequestBytes") == allowance["maxRequestBytes"]
                    and params.get("deadlineUnixMs") == deadline_ms
                )
                if authorized:
                    attempt = {**common, "ordinal": 1}
                    retain("provider_reservation", {
                        **attempt, "max_request_bytes": MAX_REQUEST_BYTES,
                        "max_output_tokens": output_limit, "deadline_unix_ms": deadline_ms,
                    })
                    reply = {"id": packet_id, "result": {**common, "authorized": True}}
                    send(lambda: wire.send(reply))
                else:
                    wire.send({"id": packet_id, "result": {**common, "authorized": False}})
                    raise BoundedTurnFailure("reservation_mismatch", "unexpected or repeated provider reservation")
            elif method == "turn/providerAttempt/usage":
                observed = params.get("tokenUsage")
                response_id = params.get("responseId")
                observed_model = params.get("model")
                recorded = (
                    matching and attempt is not None and usage is None
                    and params.get("ordinal") == attempt["ordinal"]
                    and common["attemptId"] == attempt["attemptId"]
                    and isinstance(response_id, str) and 0 < len(response_id) <= 200
                    and (observed_model is None
                         or isinstance(observed_model, str) and 0 < len(observed_model) <= 200)
                    and isinstance(observed, dict)
                    and all(type(observed.get(k)) is int and observed[k] >= 0
                            for k in ("inputTokens", "outputTokens", "totalTokens"))
                )
                if recorded:
                    usage = {"prompt_tokens": observed["inputTokens"],
                             "completion_tokens": observed["outputTokens"],
                             "total_tokens": observed["totalTokens"]}
                    retain("provider_usage", {**attempt, "usage": usage,
                                              "response_id": response_id,
                                              "observed_model": observed_model})
                wire.send({"id": packet_id, "result": {**common, "recorded": recorded}})
                if not recorded:
                    raise BoundedTurnFailure("usage_mismatch", "provider usage absent or mismatched")
                if observed_model not in (None, model) or usage["completion_tokens"] > output_limit:
                    raise BoundedTurnFailure("model_or_usage_ceiling", "provider response model or usage outside the ceiling")
            else:
                raise BoundedTurnFailure("unexpected_approval_or_tool_request", "unexpected native approval or tool request")
        elif method == "account/rateLimits/updated":  # of the account: it names no thread, and comes before the turn completes
            limits.append(dict(limits_reading(params), at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                               came="before its attempt" if attempt is None else "during its answer" if usage is None else "after its usage"))
            retain("provider_limits", limits)
        elif thread is not None and params.get("threadId") == thread:
            if method in ("item/started", "item/completed"):
                item = params["item"]
                if item.get("type") not in ("userMessage", "agentMessage", "reasoning"):
                    raise BoundedTurnFailure("unexpected_turn_item", "isolated native turn attempted a tool or other operation")
                item_turn = params.get("turnId")
                if not isinstance(item_turn, str) or (observed_turn and item_turn != observed_turn):
                    raise BoundedTurnFailure("turn_item_identity_mismatch", "item belongs to another native turn")
                observed_turn = item_turn
                if method == "item/completed" and item["type"] == "agentMessage":
                    if final is not None or not isinstance(item.get("text"), str) or not item["text"]:
                        raise BoundedTurnFailure("invalid_final_message", "expected exactly one final native message")
                    final = item["text"]
            elif method == "error":
                # The provider closed the one authorized physical attempt with a
                # transient error and native Codex scheduled its own retry. That
                # retry needs a second attempt, which maxProviderAttempts=1 refuses
                # before sending. Retain only the category, never provider text,
                # so a deadline that expires during the backoff is recognisable.
                if (params.get("willRetry") is True and attempt is not None and usage is None
                        and final is None and completed_turn is None
                        and (turn_id is None or params.get("turnId") == turn_id)):
                    scheduled_retries += 1
                    retain("native_retry_scheduled", {
                        "attempt_id": attempt["attemptId"], "ordinal": attempt["ordinal"],
                        "notifications": scheduled_retries,
                        **native_category(params.get("error")),
                    })
            elif method == "turn/completed":
                ended = params["turn"]
                if ended.get("status") != "completed" or ended.get("error") is not None:
                    raise BoundedTurnFailure(
                        "terminal_failure", "bounded native turn did not complete successfully", ended.get("error")
                    )
                completed_turn = ended["id"]
                if not isinstance(completed_turn, str) or not completed_turn:
                    raise BoundedTurnFailure("invalid_terminal_identity", "invalid terminal native turn identity")
        if turn_id and completed_turn:
            if turn_id != completed_turn or observed_turn != turn_id or not (attempt and usage and final):
                raise BoundedTurnFailure("missing_completion_evidence", "bounded native completion lacks a matched reservation, usage or message")
            json.loads(final)
            retain("native_response_content", final)  # before its program is waited for: a cut there loses no answer
            return final, usage
    raise BoundedTurnFailure("response_frame_count_limit", "too many native frames")


def execute(argv, *, credential_fd, timeout=DEFAULT_TIMEOUT_SECONDS, **request):
    """Run only the caller's isolated child. Never attach to a shared daemon."""
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise BoundedTurnFailure("invalid_deadline", "invalid native generation deadline")
    deadline = time.monotonic() + timeout
    deadline_ms = int(time.time() * 1000) + timeout * 1000
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, pass_fds=(credential_fd,)) as process:
        try:
            return run_turn(Stdio(process, deadline), deadline_ms=deadline_ms, **request)
        except BoundedTurnFailure as error:
            request["retain"]("native_failure", error.evidence)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
