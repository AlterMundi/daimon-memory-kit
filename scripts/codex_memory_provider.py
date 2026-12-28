"""Explicit isolated selected-evidence narrator/reviewer through native Codex.

No API credential is read by this adapter: the supported CLI uses its existing
ChatGPT authentication. Per-invocation controls suppress private instructions,
skills, native memory, tools and session persistence. No native memory is enabled; callers own selected-source authorization and
semantic qualification.
"""

import contextlib
import fcntl
import json
import hashlib
import os
from pathlib import Path
import subprocess
import time

import bounded_native_turn
import native_response_schema
from capturectl import digest
from codex_coordinator import checkpoint

NATIVE_REVIEW_MODELS = frozenset({"gpt-6.1-sol", "gpt-6.2-sol"})


DISABLED = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "remote_plugin",
    "auth_elicitation",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "view_image",
    "image_generation",
    "multi_agent",
    "multi_agent_v2",
    "sleep_tool",
    "goals",
    "memories",
    "chronicle",
    "hooks",
    "code_mode",
    "code_mode_host",
    "code_mode_only",
    "tool_suggest",
    "skill_search",
    "skill_mcp_dependency_install",
    "request_permissions_tool",
    "default_mode_request_user_input",
    "send_message_to_user_async",
    "send_async_message",
    "current_time_reminder",
    "unbounded_connection_retries",
)


def command(request, catalog, empty_cwd, logs, binary='codex'):
    model = request.get("model")
    scope = request.get("source_scope")
    valid_source = (
        request.get("format") == "hmk-fictional-receiving-request/v1"
        and scope in (None, "fictional")
    ) or (
        request.get("format") == "hmk-selected-receiving-request/v1"
        and scope == "human-authorized-selected-context"
    )
    output_limit = request.get("output_token_limit")
    bounded = (
        request.get("format") == "hmk-fictional-bounded-memory-operation/v1"
        and scope == "fictional"
    ) or (
        request.get("format") == "hmk-selected-bounded-memory-operation/v1"
        and scope == "human-authorized-selected-context"
    )
    if bounded:
        if (model != "gpt-6.2-sol" or request.get("reasoning_effort") != "low"
                or request.get("phase") not in {"capture", "capture_review", "recall", "consolidation"}
                or type(output_limit) is not int or not 1 <= output_limit <= 32768):
            raise ValueError("explicit bounded native memory generation required")
    elif output_limit is not None:
        raise ValueError("output ceiling requires the bounded native operation")
    if (
        not (valid_source or bounded)
        or not isinstance(model, str)
        or model not in NATIVE_REVIEW_MODELS
        or (not bounded and (
            (model == "gpt-6.2-sol" and request.get("phase") != "narrative_review")
            or request.get("phase") not in {"narrative_generation", "narrative_revision", "narrative_review"}
        ))
        or request.get("reasoning_effort") not in {"low", "medium"}
        or (
            request.get("reasoning_effort") == "medium"
            and request.get("phase") != "narrative_review"
        )
        or request.get("fresh_context") is not True
        or request.get("tools_allowed") is not False
        or request.get("native_memory_allowed") is not False
    ):
        raise ValueError(
            "explicit isolated native Sol low narrative or medium review profile required"
        )
    messages = request["messages"]
    if (
        not isinstance(messages, list)
        or len(messages) < 2
        or messages[0].get("role") != "system"
        or [m.get("role") for m in messages[1:]]
        != ["user" if i % 2 == 0 else "assistant" for i in range(len(messages) - 1)]
        or messages[-1].get("role") != "user"
        or any(
            set(m) != {"role", "content"} or not isinstance(m["content"], str)
            for m in messages
        )
    ):
        raise ValueError(
            "only supplied system and alternating user/assistant textual turns are supported"
        )
    # Same task instructions/schema as the stateless API comparator. Codex adds
    # its generic base instructions; that harness difference must be reported.
    system = (
        messages[0]["content"]
        + "\nReturn only JSON conforming to this output schema. This constrains syntax, not evidence or truth:\n"
        + json.dumps(request["response_schema"])
    )
    config = dict(
        model_provider="openai",
        model_reasoning_effort=request["reasoning_effort"],
        model_reasoning_summary="none",
        model_catalog_json=str(catalog),
        project_doc_max_bytes=0,
        developer_instructions=system,
        include_environment_context=False,
        include_permissions_instructions=False,
        include_apps_instructions=False,
        include_collaboration_mode_instructions=False,
        web_search="disabled",
        forced_login_method="chatgpt",
        **{
            "skills.include_instructions": False,
            "skills.bundled.enabled": False,
            "cloud.skills.enabled": False,
            "orchestrator.mcp.enabled": False,
            "tools.update_plan.enabled": False,
            "tools.experimental_request_user_input.enabled": False,
            "analytics.enabled": False,
            "log_dir": str(logs),
        },
    )
    if bounded:
        argv = [str(binary), "app-server", "--listen", "stdio://",
                "--enable", "skip_host_skill_discovery"]
    else:
        argv = [
            str(binary), "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
            "--skip-git-repo-check", "--json", "--color", "never", "-s", "read-only",
            "-C", str(empty_cwd), "-m", model, "--enable", "skip_host_skill_discovery",
        ]
    for flag in DISABLED:
        argv += ["--disable", flag]
    for key, value in config.items():
        argv += ["-c", key + "=" + json.dumps(value)]
    # Initial pairs retain their previously qualified rendering. The CLI has
    # only one stdin prompt: repairs/revisions explicitly carry the supplied
    # text transcript, without resuming a native session or loading its memory.
    stdin = (
        messages[1]["content"]
        if len(messages) == 2
        else (
            "Continue the following supplied task transcript. Its assistant turns are "
            "previous candidate outputs, not evidence. Answer its final user turn under "
            "the task instructions and schema above. No additional context exists.\n"
            + json.dumps(messages[1:], ensure_ascii=False)
        )
    )
    return (argv if bounded else argv + ["-"]), stdin


# What says something about the request itself. Any other failure is of the account, the provider or the setup.
OF_THE_REQUEST = {'contextWindowExceeded', 'request_frame_limit', 'response_frame_limit', 'response_wire_limit',
                  'response_frame_count_limit', 'unexpected_turn_item', 'unexpected_approval_or_tool_request',
                  'invalid_final_message'}
ONCE_ANSWERED = {'model_or_usage_ceiling', 'terminal_failure', 'missing_completion_evidence'}  # with the usage of an answer


@contextlib.contextmanager
def at_work(root):
    """While somebody asks the one bounded turn of `root`: its receipt gets the answer only at the end, and `said` waits for it."""
    with open(Path(root) / "at-work.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def being_asked(root):
    """Whether that is so now. Its program does not outlive who asks (`--die-with-parent`)."""
    try:
        with open(Path(root) / "at-work.lock", "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)  # shared: who looks at the same time asks nothing
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def said(root):
    """What the one bounded turn of `root` said, whatever happened to who asked it, as `claude_memory_provider.said`.
    `paid`: past its plan, native Codex goes on with the credits of the account when it has them, and does not say that it did. It says
    whether there are any (`provider_limits`). False: every reading of the turn says that there are none, so it was the plan. None: there
    are credits, or no reading. Each reading comes before the answer is complete, so what was left of the plan then is kept, and proves
    nothing of how the turn ended."""
    out = dict(text=None, why='no_result', of_the_text=False, paid=None, read=True)
    try:
        if being_asked(root):
            return dict(out, why="its reader has not ended", read=False)
        receipts = [json.loads(path.read_text()) for path in (Path(root) / "dispatches").iterdir() if path.suffix == ".json"]
    except FileNotFoundError:
        return out
    except (OSError, ValueError) as error:
        return dict(out, why=f'its file cannot be read ({type(error).__name__})', read=False)
    receipts = [one for one in receipts if one.get("state") != "not_sent"]
    if len(receipts) > 1:
        return dict(out, why='it has more than one receipt', read=False)
    if not receipts:
        return out
    [receipt] = receipts
    state, usage, failure = receipt.get("state"), receipt.get("provider_usage"), receipt.get("failure") or {}
    if state == "completed":
        limits = receipt.get("provider_limits")
        paid = False if limits and all(one["has_credits"] is False and one["unlimited"] is False for one in limits) else None
        try:
            text = json.loads(receipt["content"])["answer"]
        except (ValueError, KeyError, TypeError):
            text = None
        return dict(out, text=text, why=None, paid=paid) if isinstance(text, str) else dict(
            out, why='the answer has not the form that was asked', of_the_text=True, paid=paid)
    if state != "failed":  # it was cut
        return out
    if failure:
        code = failure.get("native_error") or failure["code"]
        return dict(out, why=code, of_the_text=code in OF_THE_REQUEST or code in ONCE_ANSWERED and bool(usage) and usage.get(
            "observed_model") in (None, receipt["requested_model"]))
    if receipt["error_type"] == "TimeoutError":  # the provider refused, and native Codex was waiting to try again; or it was slow
        retry = receipt.get("native_retry_scheduled")
        return dict(out, why='timeout' if retry is None else retry.get("native_error") or 'provider_retry_scheduled')
    if usage and receipt["error_type"] in ("ValueError", "JSONDecodeError", "KeyError", "TypeError"):
        return dict(out, why='the answer has not the form that was asked', of_the_text=True)
    # Interrupted with its answer in hand: it is in the receipt, and nobody checked it.
    return dict(out, why=receipt["error_type"], read="native_response_content" not in receipt)


def dispatch(request_path, root, catalog, runner=subprocess.run, credential_file=None, binary='codex',
             timeout=bounded_native_turn.DEFAULT_TIMEOUT_SECONDS, send=None):
    """`send(do)`, of a bounded request, does the one call that lets its attempt go to the provider, or raises
    `bounded_native_turn.NotSent`: then nothing went, and the same request may be dispatched again."""
    if type(timeout) is not int or not 1 <= timeout <= bounded_native_turn.MAX_TIMEOUT_SECONDS:
        raise ValueError("native turn timeout must be an integer from 1 to 600 seconds")
    root, catalog, request_path = (
        Path(root).resolve(),
        Path(catalog).resolve(),
        Path(request_path).resolve(),
    )
    request = json.loads(request_path.read_text())
    d = digest(request)
    if request_path.stem != d:
        raise ValueError("request filename/hash mismatch")
    model = request.get("model")
    if not isinstance(model, str) or model not in NATIVE_REVIEW_MODELS:
        raise ValueError("explicit supported native Sol review model required")
    models = json.loads(catalog.read_text())["models"]
    selected = [m for m in models if m.get("slug") == model]
    if len(selected) != 1 or any(
        selected[0].get(k) != v
        for k, v in dict(
            apply_patch_tool_type=None,
            shell_type="disabled",
            experimental_supported_tools=[],
            supports_search_tool=False,
            node_repl_disabled=True,
        ).items()
    ):
        raise ValueError(
            "native catalog must disable all selected model tool capabilities"
        )
    effort = request.get("reasoning_effort")
    if (model == "gpt-6.2-sol" or effort == "medium") and effort not in {
        level.get("effort")
        for level in selected[0].get("supported_reasoning_levels", [])
    }:
        raise ValueError(f"native catalog does not establish {effort} reasoning support")
    cwd = root / "empty-cwd"
    cwd.mkdir(mode=0o700, exist_ok=True)
    argv, stdin = command(request, catalog, cwd.resolve(), (root / "logs").resolve(), binary=binary)
    receipt_path = root / "dispatches" / (d + ".json")
    response_path = root / "responses" / (d + ".json")
    not_sent = receipt_path.exists() and json.loads(receipt_path.read_text()).get("state") == "not_sent"
    if receipt_path.exists() and not not_sent or response_path.exists():
        raise ValueError("preserve observed or unresolved dispatch; no implicit retry")
    receipt_path.parent.mkdir(exist_ok=True)
    codex_home = Path(
        os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
    ).resolve()
    credential_file = (
        Path(credential_file) if credential_file else codex_home / "auth.json"
    )
    # --ignore-user-config and project_doc_max_bytes=0 do NOT suppress global
    # AGENTS.md. Hide the entire Codex home only in this process's mount namespace,
    # exposing the existing auth file read-only through an open descriptor. No
    # credentials are copied, no environment home is repurposed and other
    # sessions' instructions, history, config and native memory remain untouched.
    receipt = dict(
        state="started",
        provider="openai-codex-native",
        source_scope=request.get("source_scope", "fictional"),
        requested_model=model,
        actual_response_model=None,
        request_sha256=d,
        reasoning_effort=request["reasoning_effort"],
        catalog_sha256=hashlib.sha256(catalog.read_bytes()).hexdigest(),
        command=argv,
        native_memory_allowed=False,
        tools_allowed=False,
        fresh_context_basis="new ephemeral CLI thread; no resume/fork, private instructions or skills",
        task_instructions_role="developer; generic native Codex base remains",
        task_transcript_rendering=(
            "initial-user-text"
            if len(request["messages"]) == 2
            else "explicit-role-labelled-json-transcript"
        ),
        isolation="private tmpfs over existing Codex home; original auth file mounted read-only by descriptor",
        usage=None,
        billed_cost_usd=None,
        qualification=False,
        timeout_seconds=timeout,
    )
    bounded = request.get("output_token_limit") is not None
    if send and not bounded:
        raise ValueError("only a bounded request can say when its attempt goes")
    if bounded:
        receipt.pop("command")
        receipt.update(
            max_output_tokens=request["output_token_limit"],
            fresh_context_basis="new tool-less ephemeral app-server thread; no resume or fork",
        )
    checkpoint(receipt_path, receipt)
    started = time.monotonic()
    credential_fd = None
    try:
        credential_fd = os.open(credential_file, os.O_RDONLY)
        isolated = [
            "bwrap",
            "--die-with-parent",
            "--bind",
            "/",
            "/",
            "--tmpfs",
            str(codex_home),
            "--ro-bind",
            f"/proc/self/fd/{credential_fd}",
            str(codex_home / "auth.json"),
            "--",
            *argv,
        ]
        if bounded:
            original_schema = native_response_schema.decision_schema(
                request["response_schema"], request["phase"],
            )
            strict_schema, wrapped = native_response_schema.for_codex(original_schema)
            receipt["native_response_schema_sha256"] = digest(strict_schema)
            if wrapped:
                stdin += "\nReturn the decision under the single result field."

            def retain(key, evidence):
                receipt[key] = evidence
                checkpoint(receipt_path, receipt)

            content, usage = bounded_native_turn.execute(
                isolated, credential_fd=credential_fd, model=model, cwd=str(cwd.resolve()),
                text=stdin, schema=strict_schema, timeout=timeout,
                output_limit=request["output_token_limit"], retain=retain,
                **({"send": send} if send else {}),
            )
            receipt["native_response_content"] = content
            content = native_response_schema.decode(content, original_schema, wrapped)
            receipt.update(
                state="completed", content=content, usage=usage, tool_calls_observed=[],
                actual_response_model=receipt["provider_usage"]["observed_model"],
                finish_reason="native_turn_completed",
            )
        else:
            result = runner(
                isolated,
                input=stdin,
                text=True,
                capture_output=True,
                timeout=timeout,
                pass_fds=(credential_fd,),
            )
            events = [
                json.loads(line) for line in result.stdout.splitlines() if line.strip()
            ]
            receipt["exit_code"] = result.returncode
            receipt["event_types"] = [e.get("type") for e in events]
            items = [e["item"] for e in events if e.get("type") == "item.completed"]
            receipt["item_types"] = [i.get("type") for i in items]
            # Only final messages and usage survive; no reasoning, stderr or auth
            # data from CLI diagnostics is copied to the shared evidence.
            receipt["warnings"] = [
                i.get("message") for i in items if i.get("type") == "error"
            ]
            turns = [e for e in events if e.get("type") == "turn.completed"]
            if turns:
                receipt["native_usage"] = turns[-1].get("usage")
                u = receipt["native_usage"]
                if u is not None:
                    receipt["usage"] = dict(
                        prompt_tokens=u["input_tokens"],
                        completion_tokens=u["output_tokens"],
                        total_tokens=u["input_tokens"] + u["output_tokens"],
                    )
            unexpected = [
                i.get("type")
                for i in items
                if i.get("type") not in {"error", "agent_message"}
            ]
            messages = [i for i in items if i.get("type") == "agent_message"]
            if result.returncode or not turns or unexpected or len(messages) != 1:
                raise ValueError(
                    "native attempt failed, used tools or did not return one final message"
                )
            receipt.update(
                state="completed", content=messages[0]["text"], tool_calls_observed=[]
            )
    except BaseException as error:
        # Preserve every ended attempt, including foreground interruption,
        # without exporting exception text, authentication data or CLI stderr.
        # What was refused before its one attempt went out may be dispatched later.
        not_sent = isinstance(error, bounded_native_turn.NotSent)
        receipt.update(state="not_sent" if not_sent else "failed", error_type=type(error).__name__)
        if isinstance(error, bounded_native_turn.BoundedTurnFailure):
            receipt["failure"] = error.evidence  # fixed labels only
        raise
    finally:
        if credential_fd is not None:
            os.close(credential_fd)
        receipt["seconds"] = time.monotonic() - started
        checkpoint(receipt_path, receipt)
    response_path.parent.mkdir(exist_ok=True)
    checkpoint(
        response_path,
        dict(
            request_sha256=d,
            requested_model=model,
            response_model=receipt["actual_response_model"],
            fresh_context=True,
            tool_calls_observed=[],
            dispatch_receipt=str(receipt_path),
            usage=receipt["usage"],
            seconds=receipt["seconds"],
            content=receipt["content"],
            finish_reason="native_turn_completed",
        ),
    )
    return receipt_path
