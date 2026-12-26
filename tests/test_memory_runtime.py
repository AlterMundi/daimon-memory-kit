"""Production invocation: selected bindings, paid-call reuse and safe failures."""

# ruff: noqa: F811
import json
from pathlib import Path

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from capture_inbox import Inbox
from codex_coordinator import checkpoint
from memory_models import Models, authorize_retry
import memory_models
import memory_runtime
from provider_status import ProviderProblem


def configuration(tmp_path, memory, inbox, state, context):
    catalog = tmp_path / "catalog.json"
    checkpoint(catalog, {"models": []})  # No native dispatch in these tests.
    binding = tmp_path / "binding.json"
    checkpoint(binding, json.loads(inbox.binding))
    return dict(
        schema="dmk.worker-profile/v1",
        database=str(memory.DB_PATH),
        memory_base=str(memory.BASE_DIR),
        inbox=str(inbox.path),
        binding=str(binding),
        context=context,
        state_dir=str(state),
        source_scope="fictional",
        generation=dict(
            provider="deepseek",
            model="deepseek-flash",
            effort="low",
            output_token_limit=6000,
            credential_env="DMK_TEST_DEEPSEEK_KEY",
        ),
        review=dict(
            provider="openai-codex-native",
            model="gpt-6.1-sol",
            effort="low",
            catalog=str(catalog),
        ),
        budgets=dict(
            max_steps=6,
            capture_limit=32,
            index_limit=32,
            source_budget_bytes=64000,
            navigation_steps=4,
        ),
    )


def test_real_capture_binding_accepts_minimal_model_context_and_restarts(
    setup, tmp_path, monkeypatch
):
    memory, _, state, propose, context, calls, raw = setup
    binding = dict(
        context,
        schema="dmk.codex-hook-binding/v1",
        source_root=str(tmp_path / "sources"),
        allowed_cwds=[str(tmp_path)],
        inbox=str(tmp_path / "full.sqlite"),
        max_source_bytes=2000000,
    )
    inbox = Inbox(binding["inbox"], binding)
    inbox.observe("fixture", {"hook_event_name": "Stop"}, raw)
    value = configuration(tmp_path, memory, inbox, state, context)
    monkeypatch.setattr(memory_runtime, "load_memory", lambda _: memory)
    monkeypatch.setattr(
        memory,
        "embeddings_runtime_config",
        lambda **kw: dict(
            provider="local", model="fixture", output_dimensionality=None
        ),
    )
    embedded = []
    monkeypatch.setattr(
        memory,
        "embed_texts",
        lambda provider, texts, **kw: (
            embedded.extend(texts) or [[1.0, 0.0] for _ in texts]
        ),
    )
    monkeypatch.setenv("DMK_TEST_DEEPSEEK_KEY", "TEST_SECRET")

    def dispatch(path, root, credential, provider):
        assert credential == "TEST_SECRET" and provider == "deepseek"
        request = json.loads(path.read_text())
        result = propose(request, root)
        receipt = dict(
            state="completed",
            request_sha256=path.stem,
            content=json.dumps(result["selection"]),
            finish_reason="stop",
            tool_calls_observed=[],
        )
        (root / "dispatches").mkdir(exist_ok=True)
        checkpoint(root / "dispatches" / path.name, receipt)

    monkeypatch.setattr(memory_models.text_api, "dispatch", dispatch)
    first = memory_runtime.run(value)
    assert first["status"]["state"] == "idle" and len(calls) == len(embedded) == 1
    # Restart does not need credentials, repeat selection or charge for indexing.
    monkeypatch.delenv("DMK_TEST_DEEPSEEK_KEY")
    assert memory_runtime.run(value)["status"]["state"] == "idle"
    assert len(calls) == len(embedded) == 1
    assert "TEST_SECRET" not in "".join(p.read_text() for p in state.rglob("*.json"))
    assert "source_root" not in json.dumps(calls)


def test_missing_credential_is_actionable_and_does_not_advance_capture(
    setup, tmp_path, monkeypatch
):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    monkeypatch.delenv("DMK_TEST_DEEPSEEK_KEY", raising=False)
    result = memory_runtime.run(value)
    assert result["status"]["state"] == "pending"
    assert (
        result["status"]["phases"]["capture"]["reason_code"] == "authentication_failed"
    )
    assert not (state / "index.json").exists()
    assert list(state.rglob("requests/*.json"))
    assert not list(state.rglob("dispatches/*.json"))


def test_status_reads_without_database_catalog_or_credentials(setup, tmp_path, capsys):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    value["database"] = str(tmp_path / "absent.sqlite")
    value["review"]["catalog"] = str(tmp_path / "absent-catalog.json")
    path = tmp_path / "profile.json"
    checkpoint(path, value)
    assert memory_runtime.main(["status", "--profile", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "unobserved"
    assert not state.exists() and not Path(value["database"]).exists()


def test_launch_failure_keeps_old_observation_and_has_nonzero_exit(
    setup, tmp_path, capsys
):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    value["database"] = str(tmp_path / "SECRET-absent.sqlite")
    state.mkdir()
    checkpoint(
        state / "worker-status.json",
        dict(schema="dmk.worker-status/v1", state="pending", phase=None),
    )
    before = (state / "worker-status.json").read_bytes()
    path = tmp_path / "profile.json"
    checkpoint(path, value)
    assert memory_runtime.main(["run", "--profile", str(path)]) == 1
    captured = capsys.readouterr()
    result = captured.out
    assert "SECRET" not in result and json.loads(result)["state"] == "failed"
    assert (state / "worker-status.json").read_bytes() == before
    # The journal line names the exit meaning, type and code location only.
    line = captured.err.strip().splitlines()[-1]
    assert line.startswith("dmk-worker command=run exit=1 outcome=launch_failed error_type=")
    assert " at=" in line and ".py:" in line
    assert "SECRET" not in captured.err and str(tmp_path) not in captured.err


def test_outcome_line_reports_pending_phase_codes_without_private_values(capsys):
    status = dict(
        state="pending",
        budget_exhausted=True,
        phases=dict(
            capture=dict(state="pending", reason_code="navigation_budget_exhausted",
                         processed_through=59),
            organization=dict(state="idle", reason_code="accounts_current"),
            index=dict(state="pending", reason_code="phase_failed",
                       error_type="OperationalError"),
            other=dict(state="pending", reason_code="SECRET text /home/x"),
        ),
        sleep_triage=dict(state="pending", after=367),
        backup=dict(state="current"),
    )
    memory_runtime.outcome_line("run", 2, status=status)
    line = capsys.readouterr().err.strip()
    assert line == (
        "dmk-worker command=run exit=2 outcome=pending"
        " capture=pending/navigation_budget_exhausted"
        " organization=idle/accounts_current"
        " index=pending/phase_failed/OperationalError"
        " other=pending sleep_triage=pending backup=current budget_exhausted=true"
    )


def test_selected_scope_paid_receipt_reuse_policy_change_and_no_fallback(
    setup, tmp_path, monkeypatch
):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    model = Models(
        value["generation"], value["review"], "human-authorized-selected-context"
    )
    request = dict(
        messages=[
            dict(role="system", content="Selected evidence."),
            dict(role="user", content="Facts."),
        ],
        response_schema={"type": "object"},
    )
    monkeypatch.setenv("DMK_TEST_DEEPSEEK_KEY", "TEST_SECRET")
    calls = []

    def dispatch(path, root, credential, provider):
        supplied = json.loads(path.read_text())
        assert supplied["source_scope"] == "human-authorized-selected-context"
        assert (
            memory_models.text_api.parameters(supplied, provider)["model"]
            == "deepseek-flash"
        )
        calls.append(supplied)
        (root / "dispatches").mkdir(exist_ok=True)
        checkpoint(
            root / "dispatches" / path.name,
            dict(
                request_sha256=path.stem,
                state="completed",
                content="{}",
                finish_reason="stop",
                tool_calls_observed=[],
            ),
        )

    monkeypatch.setattr(memory_models.text_api, "dispatch", dispatch)
    first = model(request, state)
    monkeypatch.delenv("DMK_TEST_DEEPSEEK_KEY")
    assert model(request, state) == first and len(calls) == 1
    changed = Models(
        dict(value["generation"], output_token_limit=7000), value["review"], model.scope
    )
    with pytest.raises(ValueError, match="policy changed"):
        changed(request, state)
    # A failed request is never implicitly sent again, even after credentials recover.
    receipt = next((state / "dispatches").glob("*.json"))
    data = json.loads(receipt.read_text())
    data.update(state="failed", problem={"code": "payment_required"})
    checkpoint(receipt, data)
    with pytest.raises(ProviderProblem, match="payment_required"):
        model(request, state)
    assert len(calls) == 1

    frozen = receipt.read_bytes(), (state / "model-policy.json").read_bytes()
    upgraded = Models(value["generation"], dict(value["review"], model="gpt-6.2-sol"), model.scope)
    with pytest.raises(ProviderProblem, match="payment_required"):
        upgraded(request, state)
    new_request = dict(request, messages=[dict(role="user", content="Different request.")])
    with pytest.raises(ValueError, match="policy changed"):
        upgraded(new_request, state)
    assert (receipt.read_bytes(), (state / "model-policy.json").read_bytes()) == frozen
    assert len(calls) == 1


def test_generation_provider_migration_reuses_old_receipts_and_bounds_new_dispatches(
    setup, tmp_path, monkeypatch
):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    review = dict(
        value["review"], model="gpt-6.2-sol",
        credential_file=str(tmp_path / "existing-credential"),
        binary=str(tmp_path / "codex"),
    )
    Path(review["binary"]).write_text("synthetic pinned executable")
    before = Models(value["generation"], review, "fictional")
    request = dict(
        messages=[dict(role="system", content="Fixture."), dict(role="user", content="Facts.")],
        response_schema={"type": "object"}, phase="capture",
    )
    calls = []
    monkeypatch.setenv(value["generation"]["credential_env"], "fixture")
    monkeypatch.setattr(memory_models.text_api, "dispatch", lambda path, root, *_:
                        record(path, root, "deepseek", "stop"))
    monkeypatch.setattr(memory_models.native, "dispatch", lambda path, root, *_a, **_k:
                        record(path, root, "native", "native_turn_completed"))

    def record(path, root, provider, finish):
        supplied = json.loads(path.read_text())
        calls.append((provider, supplied))
        target = root / "dispatches" / path.name
        target.parent.mkdir(exist_ok=True)
        checkpoint(target, dict(request_sha256=path.stem, state="completed", content="{}",
                                tool_calls_observed=[], finish_reason=finish))

    old = state / "old"
    final = before(request, old)
    retained = next((old / "dispatches").glob("*.json"))
    frozen = retained.read_bytes(), (old / "model-policy.json").read_bytes()
    limit = value["generation"]["output_token_limit"]
    generation = dict(provider="openai-codex-native", model="gpt-6.2-sol",
                      effort="low", output_token_limit=limit)
    path = tmp_path / "new-profile.json"
    checkpoint(path, dict(value, generation=generation, review=review))
    assert memory_runtime.profile(path)["generation"] == generation
    after = Models(generation, review, "fictional")
    assert after(request, old) == final
    assert (retained.read_bytes(), (old / "model-policy.json").read_bytes()) == frozen
    assert len(calls) == 1
    with pytest.raises(ValueError, match="policy changed"):
        after(dict(request, phase="recall"), old)
    assert len(calls) == 1

    after(request, state / "fresh")
    provider, sent = calls[-1]
    assert provider == "native" and sent["model"] == "gpt-6.2-sol"
    assert sent["output_token_limit"] == limit and sent["reasoning_effort"] == "low"
    assert sent["format"] == "dmk-fictional-bounded-memory-operation/v1"



@pytest.mark.parametrize("review_model", ["gpt-6.1-sol", "gpt-6.2-sol"])
def test_native_review_route_uses_selected_evidence_and_reuses_receipt(
    setup, tmp_path, monkeypatch, review_model
):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    value["review"]["model"] = review_model
    model = Models(
        value["generation"], value["review"], "human-authorized-selected-context"
    )
    request = dict(
        phase="consolidation_review",
        messages=[
            dict(role="system", content="Review."),
            dict(role="user", content="Evidence."),
        ],
        response_schema={"type": "object"},
    )
    calls = []

    def dispatch(path, root, catalog, credential_file=None):
        supplied = json.loads(path.read_text())
        calls.append(supplied)
        assert (
            supplied["model"] == review_model
            and supplied["format"] == "dmk-selected-receiving-request/v1"
        )
        assert supplied["source_scope"] == "human-authorized-selected-context"
        assert (
            supplied["native_memory_allowed"] is False
            and supplied["tools_allowed"] is False
        )
        (root / "dispatches").mkdir(exist_ok=True)
        checkpoint(
            root / "dispatches" / path.name,
            dict(
                request_sha256=path.stem,
                state="completed",
                content="{}",
                tool_calls_observed=[],
            ),
        )

    monkeypatch.setattr(memory_models.native, "dispatch", dispatch)
    monkeypatch.setattr(
        memory_models.text_api,
        "dispatch",
        lambda *a, **k: pytest.fail("wrong provider"),
    )
    assert model(request, state) == model(request, state) and len(calls) == 1

    if review_model == "gpt-6.1-sol":
        upgraded = Models(value["generation"], dict(value["review"], model="gpt-6.2-sol"), model.scope)
        assert upgraded(request, state) == model(request, state)
        assert len(calls) == 1


def test_native_review_pins_explicit_binary(setup,tmp_path,monkeypatch):
    memory,inbox,state,_,context,_,_=setup
    value=configuration(tmp_path,memory,inbox,state,context)
    binary=tmp_path/'qualified-codex'
    binary.write_bytes(b'qualified version')
    value['review']['binary']=str(binary)
    path=tmp_path/'profile.json'
    checkpoint(path,value)
    assert memory_runtime.profile(path)['review']['binary']==str(binary)
    model=Models(value['generation'],value['review'],'fictional')
    calls=[]
    def dispatch(path,root,catalog,credential_file=None,**kwargs):
        calls.append(kwargs)
        (root/'dispatches').mkdir(exist_ok=True)
        checkpoint(root/'dispatches'/path.name,dict(request_sha256=path.stem,
            state='completed',content='{}',tool_calls_observed=[]))
    monkeypatch.setattr(memory_models.native,'dispatch',dispatch)
    request=dict(phase='consolidation_review',messages=[dict(role='system',content='Review.'),
        dict(role='user',content='Evidence.')],response_schema={'type':'object'})
    assert model(request,state)==model(request,state)
    assert calls==[{'binary':str(binary)}]
    binary.write_bytes(b'changed version')
    changed=Models(value['generation'],value['review'],'fictional')
    with pytest.raises(ValueError,match='policy changed'):
        changed(request,state)
    assert len(calls)==1


def test_profile_rejects_silent_model_substitution_and_unsupported_budgets(
    setup, tmp_path
):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    path = tmp_path / "profile.json"
    checkpoint(path, value)
    assert memory_runtime.profile(path) == value
    value["review"]["provider"] = "nous"
    checkpoint(path, value)
    with pytest.raises(ValueError, match="native OpenAI"):
        memory_runtime.profile(path)
    value["review"]["provider"] = "openai-codex-native"
    value["budgets"]["navigation_steps"] = 33
    checkpoint(path, value)
    with pytest.raises(ValueError, match="budgets"):
        memory_runtime.profile(path)


def test_profile_selects_the_native_turn_deadline(setup, tmp_path):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    value["generation"]["timeout_seconds"] = 300
    path = tmp_path / "profile.json"
    checkpoint(path, value)
    with pytest.raises(ValueError, match="generation profile"):
        memory_runtime.profile(path)  # the text API keeps its own fixed deadline
    value["generation"] = dict(provider="openai-codex-native", model="gpt-6.2-sol", effort="low",
                               output_token_limit=6000, timeout_seconds=600)
    value["review"].update(model="gpt-6.2-sol", credential_file=str(tmp_path / "auth.json"),
                           binary=str(tmp_path / "codex"))
    checkpoint(path, value)
    assert memory_runtime.profile(path)["generation"]["timeout_seconds"] == 600
    for bad in (29, 601, "600"):
        value["generation"]["timeout_seconds"] = bad
        checkpoint(path, value)
        with pytest.raises(ValueError, match="timeout_seconds"):
            memory_runtime.profile(path)


def test_explicit_credit_recovery_preserves_failure_and_retries_only_once(
    setup, tmp_path, monkeypatch
):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    monkeypatch.setenv("DMK_TEST_DEEPSEEK_KEY", "TEST_SECRET")
    attempts = []

    def dispatch(path, root, credential, provider):
        attempts.append(path)
        (root / "dispatches").mkdir(exist_ok=True)
        receipt = dict(
            request_sha256=path.stem,
            state="failed",
            problem={"code": "payment_required"},
        )
        if len(attempts) > 1:
            receipt = dict(
                request_sha256=path.stem,
                state="completed",
                content="{}",
                finish_reason="stop",
                tool_calls_observed=[],
            )
        checkpoint(root / "dispatches" / path.name, receipt)

    monkeypatch.setattr(memory_models.text_api, "dispatch", dispatch)
    # Real worker establishes owner, leaves selected source pending and exposes credit failure.
    result = memory_runtime.run(value)
    assert result["status"]["phases"]["capture"]["reason_code"] == "payment_required"
    request_path = attempts[0]
    failed = request_path.parent.parent / "dispatches" / request_path.name
    original = failed.read_bytes()
    receipt = memory_runtime.retry(
        value, request_path, "Credit restored; failed call inspected."
    )
    assert receipt["network_invoked"] is False and len(attempts) == 1
    with pytest.raises(ValueError, match="already authorized"):
        memory_runtime.retry(value, request_path, "Accidental repeated command")
    model = Models(value["generation"], value["review"], "fictional")
    request = json.loads(request_path.read_text())
    first = model(request, request_path.parent.parent)
    assert model(request, request_path.parent.parent) == first
    assert len(attempts) == 2 and failed.read_bytes() == original
    with pytest.raises(ValueError, match="completed output"):
        authorize_retry(attempts[1], "Do not repeat successful paid work")
    # Altering the failure after authorization cannot silently select another attempt.
    checkpoint(failed, dict(request_sha256=request_path.stem, state="started"))
    with pytest.raises(ValueError, match="retry decision"):
        model(request, request_path.parent.parent)


def test_completed_invalid_selection_uses_one_review_and_keeps_both_receipts(setup, tmp_path, monkeypatch):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    model = Models(value['generation'], value['review'], 'fictional')
    request = dict(phase='capture', messages=[dict(role='system', content='Selected fictional evidence only.')], response_schema={'type': 'object'})
    calls = []
    monkeypatch.setenv('DMK_TEST_DEEPSEEK_KEY', 'TEST_SECRET')

    def dispatch(path, root, credential, provider):
        calls.append('generation')
        checkpoint(root/'dispatches'/path.name, dict(request_sha256=path.stem, state='completed', finish_reason='stop', content='[1] trailing text', usage={'total_tokens': 11}))

    def review(path, root, catalog, **kwargs):
        calls.append('review')
        sent = json.loads(path.read_text())
        assert sent['messages'][:-2] == request['messages']
        assert sent['messages'][-2]['content'] == '[1] trailing text'
        assert sent['tools_allowed'] is False and sent['native_memory_allowed'] is False
        checkpoint(root/'dispatches'/path.name, dict(request_sha256=path.stem, state='completed', content='{"outcome":"lookup","requests":[]}', usage={'total_tokens': 17}))

    monkeypatch.setattr(memory_models.text_api, 'dispatch', dispatch)
    monkeypatch.setattr(memory_models.native, 'dispatch', review)
    first = model(request, state)
    assert first['selection']['outcome'] == 'lookup'  # Structural/evidence validation still belongs to navigation.
    assert first['response_repair']['original_usage']['total_tokens'] == 11
    assert first['response_repair']['review_usage']['total_tokens'] == 17
    monkeypatch.delenv('DMK_TEST_DEEPSEEK_KEY')
    assert model(request, state) == first and calls == ['generation', 'review']
    upgraded = Models(value['generation'], dict(value['review'], model='gpt-6.2-sol'), 'fictional')
    assert upgraded(request, state) == first and calls == ['generation', 'review']
    original = next((state/'dispatches').glob('*.json'))
    assert json.loads(original.read_text())['content'] == '[1] trailing text'
    repaired = next((state/'completed-json-repair'/'dispatches').glob('*.json'))
    receipt = json.loads(repaired.read_text()); receipt['content'] = 'invalid review too'
    checkpoint(repaired, receipt)
    with pytest.raises(ProviderProblem, match='response_incomplete'):
        model(request, state)
    assert calls == ['generation', 'review']


@pytest.mark.parametrize('change', [dict(state='started'), dict(state='failed'), dict(finish_reason='length'), dict(tool_calls_observed=True)])
def test_format_repair_never_retries_uncertain_truncated_or_tool_output(setup, tmp_path, monkeypatch, change):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    model = Models(value['generation'], value['review'], 'fictional')
    monkeypatch.setenv('DMK_TEST_DEEPSEEK_KEY', 'TEST_SECRET')
    def dispatch(path, root, credential, provider):
        receipt = dict(request_sha256=path.stem, state='completed', finish_reason='stop', content='invalid')
        receipt.update(change); checkpoint(root/'dispatches'/path.name, receipt)
    monkeypatch.setattr(memory_models.text_api, 'dispatch', dispatch)
    monkeypatch.setattr(memory_models.native, 'dispatch', lambda *a, **kw: pytest.fail('repair not authorized by completed output'))
    with pytest.raises(ProviderProblem):
        model(dict(phase='capture', messages=[dict(role='system', content='Fixture')], response_schema={'type':'object'}), state)


def test_worker_profile_selects_progressive_capture_without_changing_provider(setup,tmp_path,monkeypatch):
    from tests.test_source_windows import message, omitted
    from capturectl import wire

    memory,inbox,state,_,context,_,raw=setup
    oversized=raw+message('Historia ficticia con ñ y 🐦. '*8200,'large')
    inbox.observe('session-a',{'hook_event_name':'Stop'},oversized)
    value=configuration(tmp_path,memory,inbox,state,context)
    value['budgets'].update(max_steps=3,source_max_bytes=128000,source_page_bytes=16000)
    config=tmp_path/'worker.json'
    checkpoint(config,value)
    seen=[]
    class SelectedProvider:
        policy='fixture-policy'
        def __call__(self, request, directory):
            sources=json.loads(request['messages'][1]['content'])['sources']
            seen.append(sources)
            assert len(wire(sources).encode()) <= value['budgets']['source_max_bytes']
            return omitted(request,directory)
    def configured_provider(generation,review,scope):
        assert generation==value['generation'] and review==value['review'] and scope=='fictional'
        return SelectedProvider()
    monkeypatch.setattr(memory_runtime,'Models',configured_provider)
    monkeypatch.setattr(memory_runtime,'load_memory',lambda _:memory)
    for _ in range(12):
        receipt=memory_runtime.run(memory_runtime.profile(config))
        if receipt['status']['phases']['capture'].get('source_group_complete'):
            break
    else:
        pytest.fail('bounded worker invocations did not consume the source')
    index=json.loads((state/'index.json').read_text())
    assert index['after']==2 and 'window_paging' not in index
    assert len(seen)>1 and inbox.restore(2)==oversized
    assert memory_runtime.run(memory_runtime.profile(config))['status']['state']=='idle'


def test_profile_accepts_only_a_valid_claude_pool_decisions_provider(setup, tmp_path):
    memory, inbox, state, _, context, _, _ = setup
    value = configuration(tmp_path, memory, inbox, state, context)
    value["sleep_triage"] = dict(state_dir=str(Path(value["state_dir"]) / "triage"), initial_after=0, steps=1,
                                 credential_env="DMK_DECISIONS_API_KEY",
                                 source_review_report=str(tmp_path / "report.json"), max_age_seconds=93600,
                                 decisions=dict(provider="claude-pool", socket="/run/dmk/pool-call.sock"))
    path = tmp_path / "profile.json"
    checkpoint(path, value)
    assert memory_runtime.profile(path)["sleep_triage"]["decisions"]["provider"] == "claude-pool"
    value["sleep_triage"]["decisions"]["model"] = "claude-opus-5-5"
    checkpoint(path, value)
    with pytest.raises(ValueError, match="unsupported Decisions provider"):
        memory_runtime.profile(path)


@pytest.mark.parametrize("held,wait,code", [(2, 60, 0), (30, 1, 1)])
def test_the_worker_start_waits_briefly_for_a_held_producer_lock(tmp_path, monkeypatch, capsys, held, wait, code):
    """#152: the embedding health probe holds <inbox>.producer.lock for a few seconds. The
    worker's start waits for it, up to START_LOCK_WAIT; held beyond that, it fails as before.
    (select never waits: tests/test_version_switch.py.)"""
    import subprocess
    import sys
    import time
    import version_switch
    inbox = tmp_path / "capture.sqlite"
    monkeypatch.setattr(memory_runtime, "profile", lambda path: dict(inbox=str(inbox)))
    monkeypatch.setattr(version_switch, "inspect", lambda value, path: dict(
        schema=version_switch.SCHEMA, state="clear", items=[], problems=[], message=None))
    monkeypatch.setattr(memory_runtime, "run", lambda value, *_: dict(status=dict(state="idle")))
    monkeypatch.setattr(memory_runtime, "START_LOCK_WAIT", wait)
    probe = subprocess.Popen([sys.executable, "-c", (
        "import fcntl, sys, time\n"
        f"lock = open({str(inbox) + '.producer.lock'!r}, 'a+b')\n"
        "fcntl.flock(lock, fcntl.LOCK_EX)\nprint('held', flush=True)\n"
        f"time.sleep({held})\n")], stdout=subprocess.PIPE, text=True)
    try:
        assert probe.stdout.readline() == "held\n"
        began = time.monotonic()
        assert memory_runtime.main(["run", "--profile", str(tmp_path / "worker.json")]) == code
        waited = time.monotonic() - began
    finally:
        probe.kill()
        probe.wait()
    if code == 0:
        assert 1 <= waited < 30  # started once the probe let go
    else:
        assert wait <= waited < 10 and "BlockingIOError" in capsys.readouterr().out
