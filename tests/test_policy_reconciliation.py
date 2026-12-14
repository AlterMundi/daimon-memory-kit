"""An owner reconciles a retained policy whose implementation differs (fictional)."""

import json

import pytest

from codex_coordinator import checkpoint
from memory_models import POLICY_RECONCILIATION, Models, reconcile_policy
import memory_models
import memory_runtime
from provider_status import ProviderProblem

GENERATION = dict(provider="openai-codex-native", model="gpt-6.2-sol", effort="low",
                  output_token_limit=6000)
REQUEST = dict(phase="capture", messages=[dict(role="system", content="Selected fictional evidence only.")],
               response_schema={"type": "object"})
RETAINED = "33f9b40b0366e670556f043781aa0c822680d03289477ae9190977d6327a4f8e"
REASON = "Fictional owner consent; the remote effect of reservation a1 stays unknown."


def models(tmp_path, generation=GENERATION):
    catalog = tmp_path / "catalog.json"
    if not catalog.exists():
        checkpoint(catalog, {"models": []})
    review = dict(provider="openai-codex-native", model="gpt-6.2-sol", effort="low", catalog=str(catalog))
    return Models(generation, review, "fictional")


def terminal(path, root):
    checkpoint(root / "dispatches" / path.name, dict(
        request_sha256=path.stem, state="failed", error_type="BoundedTurnFailure",
        provider_reservation={"cycleId": "c", "attemptId": "a1", "ordinal": 1},
        native_failure={"code": "terminal_failure"}, usage=None))


def completed(path, root):
    checkpoint(root / "dispatches" / path.name, dict(
        request_sha256=path.stem, state="completed", content='{"outcome":"omitted"}',
        finish_reason="native_turn_completed", tool_calls_observed=[],
        usage={"total_tokens": 9}))


@pytest.fixture
def stranded(tmp_path, monkeypatch):
    """A failed attempt retained under another build's policy, as on the receiving body."""
    calls = []
    outcomes = [terminal, completed]

    def dispatch(path, root, catalog, **_):
        calls.append(path)
        (root / "dispatches").mkdir(exist_ok=True)
        outcomes[min(len(calls), len(outcomes)) - 1](path, root)
    monkeypatch.setattr(memory_models.native, "dispatch", dispatch)
    model, state = models(tmp_path), tmp_path / "work"
    with pytest.raises(ProviderProblem):
        model(REQUEST, state)
    checkpoint(state / "model-policy.json", dict(model.policy, implementation=RETAINED))
    return model, state, calls


def snapshot(state):
    return {p: p.read_bytes() for p in state.rglob("*") if p.is_file()}


def test_unreconciled_retained_policy_still_waits(stranded):
    model, state, calls = stranded
    with pytest.raises(ValueError, match="explicit reconciliation"):
        model(REQUEST, state)
    assert len(calls) == 1


def test_reconciliation_allows_one_superseding_attempt_and_keeps_everything(stranded):
    model, state, calls = stranded
    request_path = calls[0]
    before = snapshot(state)
    receipt = reconcile_policy(request_path, REASON, model.policy)
    assert len(calls) == 1  # the decision itself sends nothing
    assert receipt["retained_implementation"] == RETAINED
    assert receipt["current_implementation"] == model.policy["implementation"]
    assert receipt["attempts"][0]["provider_reservation"]["attemptId"] == "a1"
    assert any("strict Codex output schema" in d for d in receipt["behavior_differences"])
    assert any("completed-json-repair" in d for d in receipt["behavior_differences"])
    assert receipt["reason"] == REASON and "unknown" in receipt["remote_effect"]

    result = model(REQUEST, state)
    assert result["selection"] == {"outcome": "omitted"} and len(calls) == 2
    assert model(REQUEST, state) == result and len(calls) == 2  # never resent
    for path, data in before.items():
        assert path.read_bytes() == data  # original, receipt, reservation and policy kept
    decision = json.loads((state / "retries" / request_path.name).read_text())
    assert decision["automatic"]["prior_attempt"] == "a1"
    with pytest.raises(ValueError, match="already reconciled"):
        reconcile_policy(request_path, REASON, model.policy)


def test_reconciliation_covers_only_the_retained_requests(stranded):
    model, state, calls = stranded
    reconcile_policy(calls[0], REASON, model.policy)
    with pytest.raises(ValueError, match="explicit reconciliation"):
        model(dict(REQUEST, messages=[dict(role="system", content="Another request.")]), state)
    assert len(calls) == 1


def test_other_policy_differences_are_refused(stranded, tmp_path):
    model, state, calls = stranded
    checkpoint(state / "model-policy.json", dict(
        model.policy, implementation=RETAINED,
        generation=dict(GENERATION, output_token_limit=1000)))
    with pytest.raises(ValueError, match="beyond its implementation"):
        reconcile_policy(calls[0], REASON, model.policy)
    checkpoint(state / "model-policy.json", dict(model.policy, implementation="0" * 64))
    with pytest.raises(ValueError, match="no recorded behavioural difference"):
        reconcile_policy(calls[0], REASON, model.policy)
    assert not (state / POLICY_RECONCILIATION).exists() and len(calls) == 1


def test_a_receipt_for_another_current_build_is_not_accepted(stranded, tmp_path):
    model, state, calls = stranded
    reconcile_policy(calls[0], REASON, model.policy)
    receipt = json.loads((state / POLICY_RECONCILIATION).read_text())
    checkpoint(state / POLICY_RECONCILIATION, dict(receipt, current_implementation="1" * 64))
    with pytest.raises(ValueError, match="explicit reconciliation"):
        model(REQUEST, state)
    assert len(calls) == 1


def test_changed_request_is_refused(stranded):
    model, state, calls = stranded
    request = json.loads(calls[0].read_text())
    checkpoint(calls[0], dict(request, output_token_limit=1))
    with pytest.raises(ValueError, match="retained request changed"):
        reconcile_policy(calls[0], REASON, model.policy)


@pytest.mark.parametrize("field,value", [
    ("usage", {"total_tokens": 5}),
    ("provider_usage", {"usage": {"total_tokens": 5}}),
    ("content", "{}"),
    ("native_response_content", "{}"),
])
def test_attempts_with_usage_or_response_are_refused(stranded, field, value):
    model, state, calls = stranded
    path = state / "dispatches" / calls[0].name
    checkpoint(path, dict(json.loads(path.read_text()), **{field: value}))
    with pytest.raises(ValueError, match="without usage or output"):
        reconcile_policy(calls[0], REASON, model.policy)
    assert not (state / POLICY_RECONCILIATION).exists()


def test_reconcile_command_requires_request_and_reason(tmp_path, capsys):
    with pytest.raises(SystemExit):
        memory_runtime.main(["reconcile-policy", "--profile", str(tmp_path / "p.json")])
    with pytest.raises(SystemExit):
        memory_runtime.main(["run", "--profile", str(tmp_path / "p.json"), "--reason", "x"])
