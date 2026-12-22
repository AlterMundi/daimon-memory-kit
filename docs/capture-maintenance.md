# Capture maintenance: retained work, title conflicts and opaque sources

The October 17 receiving inspection reproduced Eko's write failure on a verified
isolated canonical snapshot with networking disabled: an add reused an existing
book title. Selection shape was valid, but the transactional writer correctly
refused a duplicate. The failed source event and all subsequent input survived.

Selection now checks actual add-title collisions before admitting a decision and
returns navigation handles for the existing originals. The selector must read
and reconcile them; it must not rename a duplicate to evade the guard. The writer
still checks inside its transaction for concurrent races. A typed failed collision
can refresh evidence with bounded reconciliation; originals and prior attempts
remain. Repeated invalid responses stay visibly pending.

For an older retained generic failure, the explicit Python API
`portable_producer.reconcile_failed_title(memory, inbox, state_dir)` verifies the
established owner, frozen inputs, restored source hashes, failed ledger event and
matching decision, and demonstrates a current title collision. It archives the
exact old job and prepares reconciliation of that same event. It advances no
cursor and invokes no model. Pending/uncertain and terminal events are refused.
Use the installed release and owner-bound loader, after a verified canonical and
inbox snapshot. Configuration rollback must retain later memories, source input,
failed attempts and current producer state; never restore an old inbox over them.
A code rollback cannot silently reinterpret a prepared job's fingerprint.

Oliva's earlier read-only SQLite error no longer reproduced on October 17: its
normal SQLite writer had recovered the rollback journal before this inspection.
Both consistent snapshots passed integrity and foreign-key checks. No corruption
or source loss was established and no stale database was restored. Its independent
processing stall came from native image-containing messages and agent messages,
including mixed plaintext/encrypted parts, unsupported by the old text normalizer.

The normalizer now preserves known native forms. Readable text remains attributed;
opaque image/audio/encrypted parts become explicit uninterpreted markers with
source record, content index and hash. Exact original parts remain in retained
source bytes and, when selected, their learning artifact. External references do
not guarantee external content availability. No image/audio interpretation or
ciphertext decryption is claimed. A dependent selection must retain uncertainty
or defer if it requires inaccessible meaning. Agent author/recipient labels are
native attribution, never signed being identity or tool-success evidence. Unknown
forms still stop processing visibly; original source bytes remain intact.

Tests cover pre-write conflicts, failed-event recovery and replay, refusal to reset
uncertain work, opaque-source attribution/preservation and unknown-type refusal.
Receiving recovery, positive learning/recall and Alerts resolution must be recorded
separately after actual execution. Passing these tests alone does not close them.

## Explicit malformed-response repair

A real Oliva receiving call completed with `finish_reason=stop`, but returned DSML
markup rather than the required JSON. Its one explicit fresh semantic selection
also returned an invalid response. A completed response is not a transport failure;
transport retry is intentionally refused. Neither markup nor model text is executed.

`repair_selection_response.py --profile ... --request ... --reason ...` verifies the
current frozen job, owner, original source hashes and exact completed malformed
response. It invokes the already-configured native OpenAI Codex review adapter once
on those same selected messages plus the invalid response, without tools or native
memory. The native adapter retains its qualified review transport label; the outer
receipt identifies this as selection-response repair, not consolidation acceptance.

This is an explicit operator repair, not automatic fallback for all future calls.
It preserves the original request, response, authorization and job, stores a separate
repair receipt, and resumes normal schema/source validation and navigation. Repeated
invocation reuses the retained repair. Valid JSON, uncertain/unfinished dispatches,
observed tool execution and foreign requests are refused. Failure stays pending;
no unbounded prompt/provider retries or silent provider substitution is authorized.

## Owner-local decision after an unconfirmed dispatch

A bounded native call that failed or reached its deadline can have a provider
reservation without a usable response or observed usage. If the receiving owner has independently reviewed
the exact source, supply the resulting selection JSON to the existing repair
command with `--local-decision <private-json>` and the retained request path.
This stages that explicit decision for the ordinary producer. It never retries
the dispatch or claims that the original provider call was billed or completed.

The operation validates the original source binding, complete evidence,
decision, and uncommitted navigation step. It retains the original request,
reservation and reported failure alongside the separate local decision.
Normal producer admission and index verification are still required.

## Interrupted pre-write snapshots

A subsequent live batch completed model selection but timed out during its SQLite
pre-write snapshot, before staging a canonical event. The old helper created the
final backup filename before completing or verifying it; a later invocation could
mistake that partial file for the required checkpoint. New snapshots retain any
failed/interrupted candidate under a unique `.partial-` name and publish the final
name only after integrity/foreign-key verification and durable file flush, using a
non-overwriting atomic link. Existing recovery files and concurrent winners are
never replaced. Timeout does not authorize retrying an already-completed model call.

For a retained failure from the older helper, preserve the candidate and journal
companions, inspect it and the unchanged current job, and explicitly create a fresh
verified checkpoint before resuming. The helper's existing timeout argument can
bound that operator recovery independently of model/selection budgets. Never delete
or silently accept an uncertain old backup merely because its pathname exists.

## Selections still invalid after their corrections

A record's title names the knowledge in the author's own words; it need not occur in
the sources, whose provenance travels in `source_ids` and the evidence artifact.
One rule (`dmk_scope.title_hold`) judges every writer's title: the capture worker's
selection, the ledger and the harvest. It refuses an empty title, control characters
and a title dominated by paths, commands, references or hashes.

Nothing checks a title's claims against its sources apart from the selector itself:
the selection policy asks for a title that states nothing its selected sources do not
support, and no further model call reviews it. What the code checks is the record:
its `source_ids` must be supplied and new, its dependencies are added, its content is
the quoted source blocks (not the title), DMK's scope judges it, and an add whose
title already exists is a collision.

Every model answer passes one entry check (`selection_navigation.shape`) before any
other code reads it: any JSON value, any field of any type. A lookup needs its closed
request fields; a final selection needs a known outcome, a string reason and arrays
of well-typed records and links (an omitted or deferred selection without arrays gets
empty ones). An answer that fails it is a correction like any other invalid selection.

A selection still invalid after two corrections no longer halts the batch. Its
disposition is saved with the last diagnosis before anything acts on it, so a restart
returns it without another model call:
- an explicit `applied` selection: each record and each link is checked on its own;
  the valid ones are applied and every invalid one is set aside with its own reason
  (with no valid record the batch is omitted);
- an invalid `omitted` stays omitted and an invalid `deferred` stays deferred, with
  the selection set aside; nothing in it is applied;
- a malformed selection (for example a non-array `links`) is set aside whole and the
  batch is omitted.

The job file keeps what was set aside, the reasons, the original selection and every
correction step (`proposal.set_aside`, `navigation.steps`); the worker status counts
them under `set_aside` with the batch and the reasons. One function
(`selection_navigation.unresolved_conflict`) decides every recorded collision. A
record is the colliding proposal when it has the same key or the same evidence (its
sources without repeats, with their dependencies, as a set), whatever its title. It
resolves the collision only as an update of the record it collided with (that
chapter ID) or by being omitted; anything else is refused and, once corrections run
out, set aside with that reason. Collisions found at the ledger are recorded the same
way. An add naming a shelf that does not exist is refused like any invalid record.
Nothing re-sends set-aside records by itself.

## Codex terminal hook deadlines

The selected Codex0.163.0 (source93e7cf5) hard-caps SessionEnd/Interrupt at3seconds,
default1second. SessionEnd cannot run asynchronously past shutdown. Other events
have different semantics; preserve the independently qualified Stop hook.

The Alerts supervisor now budgets terminal capture separately: at most1.5seconds
for the child, further reduced by input/intent overhead against a2.5-second
process budget. Receiving SessionEnd configuration uses timeout3 and child1.5;
Stop retains its existing setting. This leaves time for a durable failure receipt
instead of letting a nominal30-second child outlive its supervisor. It does not
promise an upper bound on kernel/fsync/scheduling latency.

Qualify with the actual binary: a model-free native SessionEnd on an isolated
fictional thread must yield a complete capture receipt and exact source recovery
after removing that source. Exercise a slow child to ensure it leaves an explicit
pending gap under the native bound, with no invented preservation. Keep native
memory disabled; do not stop active production threads to obtain an event.
Config publication, trust/reload and naturally observed receiving hooks remain
separate evidence. An old session can retain cached hooks.

An attempt's source identifier is not a copy of the transcript. A hard deadline
can still interrupt capture under resource pressure; preserve the native source,
inbox/WAL and attempt and recover via the existing explicit supervisor/native
capture path. No automatic queue, detached process, timer, source discovery,
provider call or replay of human input is introduced. No unconditional guarantee
of capturing an arbitrary source at shutdown is claimed. A future durable handoff
would need separate qualification for source movement/deletion and bounded
retention; a pointer-only queue would not solve byte preservation.

## Forward cursor after a host move

A filesystem device/inode is host-local. Forward capture deliberately refuses a
replacement file even when the session ID is unchanged; do not clear the cursor,
activate again or dismiss identified capture failures to bypass this check.

Use `rebind_forward_source.py --binding <existing-binding> --payload <exact-source-hook-payload>
--reason '<verified receiving move>'` from the selected capture runtime. It checks
the existing cursor, exact path and header, boundary guard, every retained range
against restored original bytes, and any retained legacy prefix. A mutation during
verification aborts the transaction. It updates only device/inode, with a bounded
per-source receipt retaining the prior cursor. Offset, pause, scope, revisions,
source bytes and policy remain unchanged. Replay is a no-op.

A paired conversation that keeps its session and transcript while its Gateway
working directory moves uses `paired_sleep.py reselect-workspace` instead; see
[sleep triage](sleep-triage.md#follow-a-paired-conversation-into-a-moved-workspace).

For a source moved before its first capture, add
`--baseline-source-ref <source_ref from the matching retained capture attempt>`.
The control needs the exact activation-inventoried path, matching native session
identity, an intact boundary guard and line alignment, and no prior capture
history requiring a cursor. It saves a cursor at the activation boundary and
keeps the original baseline. The next capture still waits for a new independently
scoped turn. This attests the activation boundary, not the earlier prefix.

Then capture the same source explicitly through its existing supervisor, without
model/embedding/selection calls. Verify exact newly retained ranges, replay without
duplicate revisions, and resolve each original failed attempt against a later
complete attempt with the same event and source. Confirm higher-revision Alerts
resolution. Stop and SessionEnd need separate matching receipts. Installing this
control does not authorize automatic inode rebinding, intake of other sessions,
new hooks, source discovery or replay of human inputs.

When a completed selection stopped because its update target was never fully
read, use the same recovery command with `--mode missing-original`. It admits
only an existing exact target and revision already cited by the proposal. The
owner-local reviewer reads that full original and the frozen selected sources
once and must support the exact unchanged decision. Missing, stale, unsupported
or changed decisions stay pending. Recovery prepares the retained decision;
ordinary producer admission and verified read-back are still required.

A completed, retained deferral of that update can be assessed separately with
`--mode independent-add`. This uses the same original batch, restricts the
decision to its exact new source blocks and requires an independent durable
record with a literal title. It cannot change the old target, substitute
evidence or add links. It keeps the earlier decision and review receipts.

## Capture one explicitly selected native conversation

A new scoped `hmk.codex-hook-binding/v2` may set `selected_session_id` to the
exact native session UUID from the receiving Conversation binding. Both its
session and workspace must match the native source. Other sessions in the same
workspace are excluded before opening their rollouts. Forward activation
inventories only the matching rollout and verifies the session header.
Keep the owner's source selection and retention policy separate from the path
or UUID readback. Adding the selector changes the immutable inbox binding.
Do not rewrite an existing inbox or reset its cursor to install it.

When the existing conversation is explicitly selected for historical intake,
activate an unused exact-session inbox with `--include-selected-history`.
This starts after the verified header, retains the configured per-turn scope,
and reuses `drain --max-steps` to process bounded windows. Ordinary forward
activation still begins at the end of its selected file. No inference occurs
during capture or drain.

If a completed response has exactly one premature closing brace after its
outcome and reason, `repair_selection_response.py --framing-only` can preserve
the decision without another model call. It rejects duplicate keys, additional
documents and changes to the source evidence. The original dispatch and any
earlier uncertain reviewer remain retained. Normal producer admission remains
authoritative.

Selection navigation uses the existing reader with a 24,000-byte response
limit per lookup. A single selection step can request at most eight lookups.
The same revision and contiguous offsets remain required, including when a
retained batch resumes with a different page size. The interactive recall
reader keeps its existing limits.

When consecutive lookups reread pages of originals already verified at their
current revision, the next bounded selection uses those complete originals
directly. It can defer if required evidence is still missing. Earlier lookup
results and dispatch receipts remain available in the original journal. A
revision change still requires reading the current original before any update
or link can pass admission.


Accumulated lookup results are kept in the journal. When their inclusion would
take the navigation packet beyond 700,000 UTF-8 bytes, the selector receives a
final request with the same source window and completely read canonical evidence.
If that request is also too large, selection stays visibly pending without a new
provider call. This applies to navigation growth; the initial source window is
still governed by the selected worker's source budget.

For an older pending job rejected by native bounded-turn admission before any
provider reservation, the owner-local `reprepare_pending` API accepts
`preserve_navigation=True` and `refused_navigation_request=Path(...)`. Verify the
exact retained request and rejection first. The operation keeps the old request,
receipt, full job and completed navigation, and replaces only the uncommitted
final request with a compact selection. It refuses reservations, retries, usage,
results and canonically staged work. Process the replacement through ordinary
admission and verify indexing and alert resolution separately.

When a selected progressive source window reaches its configured context
ceiling, a requested earlier range can remain unread. The worker retains that
lookup and gives the selector its outcome alongside the exact visible source
and verified originals. It asks for a final bounded selection, which must defer
if required evidence depends on an unread range. The review can finish on
evidence already present when it is sufficient. A deferred decision keeps the
cursor in place. Sibling canonical lookups do not run after a source refusal.
Ordinary non-paged windows keep their existing resumable budget behavior.
The unread-source notice and any validation feedback are fields in the single
native source packet. An earlier malformed compact packet with adjacent user
roles can be replaced through the same explicit recovery API if its exact
request is retained and there is no dispatch, response or retry receipt.
