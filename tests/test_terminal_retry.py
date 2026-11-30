"""A provider-terminal native failure without output no longer halts a batch."""

import json

import pytest

from codex_coordinator import checkpoint
from memory_models import Models, authorize_retry, retry_depth
import memory_models
from provider_status import ProviderProblem

GENERATION = dict(provider="openai-codex-native", model="gpt-6.2-sol", effort="low",
                  output_token_limit=6000)
REQUEST = dict(phase="capture", messages=[dict(role="system", content="Selected fictional evidence only.")],
               response_schema={"type": "object"})


def models(tmp_path, **options):
    catalog = tmp_path / "catalog.json"
    checkpoint(catalog, {"models": []})
    review = dict(provider="openai-codex-native", model="gpt-6.2-sol", effort="low", catalog=str(catalog))
    return Models(GENERATION, review, "fictional", **options)


def terminal(path, root, native_error="responseStreamConnectionFailed"):
    failure = {"code": "terminal_failure", "native_error": native_error, "http_status": 429}
    checkpoint(root / "dispatches" / path.name, dict(
        request_sha256=path.stem, state="failed", error_type="BoundedTurnFailure",
        provider_reservation={"cycleId": "c", "attemptId": "a1", "ordinal": 1},
        native_failure=failure, usage=None))


def completed(path, root):
    checkpoint(root / "dispatches" / path.name, dict(
        request_sha256=path.stem, state="completed", content='{"outcome":"omitted"}',
        finish_reason="native_turn_completed", tool_calls_observed=[],
        usage={"total_tokens": 9}))


def install(monkeypatch, outcomes):
    calls = []

    def dispatch(path, root, catalog, **_):
        calls.append(path)
        (root / "dispatches").mkdir(exist_ok=True)
        outcomes[min(len(calls), len(outcomes)) - 1](path, root)
    monkeypatch.setattr(memory_models.native, "dispatch", dispatch)
    return calls


def test_terminal_failure_without_output_is_superseded_on_the_next_run(tmp_path, monkeypatch):
    calls = install(monkeypatch, [terminal, completed])
    model, state = models(tmp_path), tmp_path / "work"
    with pytest.raises(ProviderProblem):
        model(REQUEST, state)            # first run: provider closes the turn, nothing returned
    original = calls[0].parent.parent / "dispatches" / calls[0].name
    retained = original.read_bytes()
    result = model(REQUEST, state)       # next run: one superseding attempt, chained
    assert result["selection"] == {"outcome": "omitted"} and len(calls) == 2
    assert original.read_bytes() == retained  # original receipt and reservation untouched
    decision = json.loads((calls[0].parent.parent / "retries" / calls[0].name).read_text())
    assert decision["automatic"]["rule"] == "provider_terminal_failure_without_output/v1"
    assert decision["automatic"]["prior_attempt"] == "a1"
    assert model(REQUEST, state) == result and len(calls) == 2  # completed work is reused, never resent


def test_budget_bounds_automatic_attempts_then_waits_for_the_owner(tmp_path, monkeypatch):
    calls = install(monkeypatch, [terminal])
    model, state = models(tmp_path, terminal_retries=1), tmp_path / "work"
    for _ in range(4):
        with pytest.raises(ProviderProblem):
            model(REQUEST, state)
    assert len(calls) == 2 and retry_depth(state, calls[0].stem) == 1
    # The owner's explicit control still works on the newest attempt.
    authorize_retry(calls[-1], "Owner inspected both attempts")


@pytest.mark.parametrize("native_error", ["usageLimitExceeded", "unauthorized", "contextWindowExceeded"])
def test_failures_another_attempt_cannot_fix_stay_with_the_owner(tmp_path, monkeypatch, native_error):
    calls = install(monkeypatch, [lambda p, r: terminal(p, r, native_error)])
    model, state = models(tmp_path), tmp_path / "work"
    for _ in range(2):
        with pytest.raises(ProviderProblem):
            model(REQUEST, state)
    assert len(calls) == 1


def test_usage_or_timeout_keeps_the_original_unresolved(tmp_path, monkeypatch):
    def billed(path, root):
        terminal(path, root)
        receipt = json.loads((root / "dispatches" / path.name).read_text())
        receipt["provider_usage"] = {"usage": {"total_tokens": 5}}
        checkpoint(root / "dispatches" / path.name, receipt)

    def timeout(path, root):
        checkpoint(root / "dispatches" / path.name, dict(
            request_sha256=path.stem, state="failed", error_type="TimeoutError",
            provider_reservation={"attemptId": "a1"}))
    for outcome in (billed, timeout):
        calls = install(monkeypatch, [outcome])
        model, state = models(tmp_path), tmp_path / outcome.__name__
        for _ in range(2):
            with pytest.raises(ProviderProblem):
                model(REQUEST, state)
        assert len(calls) == 1


def test_disabled_budget_preserves_the_previous_behaviour(tmp_path, monkeypatch):
    calls = install(monkeypatch, [terminal])
    model, state = models(tmp_path, terminal_retries=0), tmp_path / "work"
    for _ in range(2):
        with pytest.raises(ProviderProblem):
            model(REQUEST, state)
    assert len(calls) == 1
    with pytest.raises(ValueError):
        models(tmp_path, terminal_retries=4)


def test_failure_before_any_reservation_is_retried_as_certainly_unsent(tmp_path, monkeypatch):
    def missing_file(path, root):
        checkpoint(root / "dispatches" / path.name, dict(
            request_sha256=path.stem, state="failed", error_type="FileNotFoundError", usage=None))
    calls = install(monkeypatch, [missing_file, completed])
    model, state = models(tmp_path), tmp_path / "work"
    with pytest.raises(ProviderProblem):
        model(REQUEST, state)
    assert model(REQUEST, state)["selection"] == {"outcome": "omitted"} and len(calls) == 2
    decision = json.loads((calls[0].parent.parent / "retries" / calls[0].name).read_text())
    assert decision["automatic"]["rule"] == "failed_before_provider_reservation/v1"
    assert decision["automatic"]["prior_error_type"] == "FileNotFoundError"


def test_terminal_failure_without_native_category_qualifies(tmp_path, monkeypatch):
    def bare(path, root):
        terminal(path, root)
        receipt = json.loads((root / "dispatches" / path.name).read_text())
        receipt["native_failure"] = {"code": "terminal_failure"}  # Oliva's retained shape
        checkpoint(root / "dispatches" / path.name, receipt)
    calls = install(monkeypatch, [bare, completed])
    model, state = models(tmp_path), tmp_path / "work"
    with pytest.raises(ProviderProblem):
        model(REQUEST, state)
    assert model(REQUEST, state)["selection"] == {"outcome": "omitted"} and len(calls) == 2


@pytest.mark.parametrize("fingerprint", sorted(memory_models.COMPATIBLE_POLICY_IMPLEMENTATIONS))
def test_tagged_policy_continues_with_identical_settings(tmp_path, monkeypatch, fingerprint):
    calls = install(monkeypatch, [terminal, completed])
    model, state = models(tmp_path), tmp_path / "work"
    legacy_policy = dict(model.policy, implementation=fingerprint)
    state.mkdir()
    policy_path = state / "model-policy.json"
    checkpoint(policy_path, legacy_policy)
    retained_policy = policy_path.read_bytes()
    with pytest.raises(ProviderProblem):
        model(REQUEST, state)
    original = state / "dispatches" / calls[0].name
    retained_dispatch = original.read_bytes()

    result = model(REQUEST, state)
    assert model(REQUEST, state) == result
    assert len(calls) == 2
    assert policy_path.read_bytes() == retained_policy
    assert original.read_bytes() == retained_dispatch

    with pytest.raises(ValueError, match="explicit reconciliation"):
        Models(
            dict(GENERATION, output_token_limit=1000), model.review, model.scope,
        )(REQUEST, state)
    assert len(calls) == 2
