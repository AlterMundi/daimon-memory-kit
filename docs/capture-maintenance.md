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

## Halted source-selection titles

A record's title names the knowledge in the author's own words; it need not occur in
the sources. One rule (`dmk_scope.title_hold`) judges every writer's title (the capture
selection, the ledger and the harvest): it refuses an empty title, control characters
and a title dominated by paths, commands, references or hashes. What a title claims is
asked of the selector by its policy; no further model call checks it.

Identity is decided by the writer (`capturectl.identical_evidence`) on the evidence in
its final form: a captured record whose quoted evidence equals a current record's is
refused, naming that record; the way out is revising it. Title, key and how a source
was named (`memory:<id>` or `memory:<UID>`, a repeated reference) are not identity. The
selection asks the same function before the commit, as a correction; a refusal inside
the writer's transaction reopens the selection like a title collision. An add naming a
shelf that does not exist is a correction too.

A valid JSON selection can still exhaust its ordinary corrections because a proposed
title is refused by that rule. Inspect the retained selection; do not clear its halt
or keep invoking the generator. Transport retry does not repair a completed decision.

For this specific failure, use the installed worker runtime and its original
profile/model implementation:

```
python scripts/repair_selection_titles.py --profile <receiving-profile> \
  --sequence <current-batch> --reason 'Repair refused titles only'
```

This explicit operation uses the configured native reviewer once, without tools
or native memory. It verifies the owner, unchanged source revisions, producer
implementation and current complete canonical evidence. Only refused titles
may change; sources, record count/order, valid titles, decisions and links must
remain identical. Dropping work or changing interpretation fails validation.
The complete repaired proposal must pass the ordinary evidence contract and
canonical-title collision check. Original navigation, halt, proposal, sources and
review receipts remain retained, including unsuccessful results and costs.

The command does not write canonical memory or advance the source cursor. Resume
the same producer explicitly; it validates and admits the retained proposal using
the normal checkpoint, event and indexing path. Replaying the command reuses the
same review result. A rejected review remains pending without another model call;
uncertain dispatches follow the existing no-implicit-retry transport contract.
Other semantic failures require their own diagnosis; this is not a general
permission to rewrite a failed selection. Record real admission and alert
resolution separately from successful title repair.

For a pending job pinned to an older producer, compose only the new repair command
with that original runtime. Changing validator/navigation source changes its code
identity; adopt the clearer validator diagnostic after the pending job completes,
not by overwriting its code hash. Code rollback preserves newer journals and
canonical memory.

For a demonstrated add-title collision, the same command supports `--mode collision`.
It reads each unambiguous conflicting canonical record completely and freezes that
evidence alongside the original job. The native reviewer must judge whether the
new material continues that same remembered matter. Only the exact add-to-update
transformation is accepted: remove the add shelf, use the target's current ID and
revision, and append its `memory:<integer ID>` reference. All other fields, links,
selected sources and record order remain unchanged. The old original therefore
survives in the updated record and revision history. Renaming to bypass duplication,
dropping evidence and an unsupported continuity judgment remain pending for
inspection. Ordinary revision checks still protect concurrent canonical changes.
This mode does not admit a mere title match as proof of semantic continuity.

## When capture stops

A batch that does not move stays where it is; nothing is set aside by itself. Each new head
batch is recorded before it is worked on, at the start of a cycle and before every capture
step within it, with how many cycles have started with it (`capture-head.json` in the state
directory), so a cycle cut short during any batch is still counted. A selection again
committed into the head slot starts its count anew. The operational alert `capture_stopped`
goes out in the same cycle when a selection spends its corrections or a requested selection
again cannot be built, and at the start of the second cycle with the same head for any other cause
(including a cycle that never finished). It carries the batch, since when, the cycles and a
safe reason (a code and an exception class, never raw text), and names the operation that
gets the head out of the state it stands in; the projection the receiving Alerts service
reads carries the same batch, reason and operation in its summary and action. It withdraws
by itself when the head moves. One record (`stopped` in `capture-head.json`), derived again
from the head at the end of every cycle, is what the alert, the worker status and the night
report show, in the same words; the night report lists it under "Could not be learned" as
"Capture stopped since batch N".

```
python scripts/memory_runtime.py set-aside --profile <profile> --sequence <head batch> --reason '<why>'
python scripts/memory_runtime.py reselect  --profile <profile> --sequence <batch> --reason '<why>'
```

- A prepared batch not yet decided (awaiting the model, between lookups, after
  corrections, proposed, staged, failed, deferred, a selection again, or begun by another
  version): `set-aside`. It reads neither the original nor any answer; the next cycle
  decides the batch as omitted, keeps the original and lists it as set aside on request.
- A batch the ledger already decided: no operation. The next cycle finishes it without
  restoring its sources, which were verified when the write happened.
- No batch prepared yet (a captured source that cannot be restored or parsed): nothing to
  set aside; the alert says so. Fix the cause and the next cycle retries (#158).
- A selection again requested but not built (its original cannot be verified):
  `set-aside --sequence <the set-aside batch>`, which withdraws the request.

`reselect` puts a batch set aside on request back to be selected again. It verifies the
archived job against the ledger and the fingerprint of each source revision restored from
the inbox, and writes only the request (in `set-aside.json`); it never builds the batch. The
worker builds it in the next free head slot, before later input, verifying the original
again. If it cannot (the original was damaged since), the alert goes out at once and names
`set-aside` with the set-aside batch's number, which withdraws the request without reading
the original, from any state: the request alone, or its batch already built at the head
(which is then set aside as above). The next input then proceeds.

`set-aside`, `reselect` and the withdrawal each make one write. When that write reports an
error (an fsync after the rename, for example), they read it back and tell the truth: "not
recorded; nothing will happen", or recorded with durability not confirmed (`"durable":
false`; for `reselect`, with the `set-aside` command that withdraws it). Every later write
is the worker's and is finished by its next run without another model call.

A final selection is validated whole before anything is written, including a self-link
that vanishes, an applied selection that selects nothing once combined, and a record
without `kind` or `why_durable` (a malformed answer, corrected like any other; a declared
kind outside DMK's scope is still held and reported, never corrected). A lookup's
envelope (outcome and one to eight request objects) is checked as a correction; each
request is judged once, by its reader, and the model sees that reader's result.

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

## Halted non-applied selection with missing empty arrays

`repair_selection_shape.py --profile <existing-profile> --sequence <pending-batch>
--reason '<explicit reason>' handles one demonstrated formatting defect without a
model: an explicit omitted/deferred result with a nonempty reason left out empty
records/links arrays. It can only supply those absent empty arrays. Applied,
lookup, nonempty/malformed arrays, unknown fields, wrong owners, changed source
bytes and changed runtimes are refused. The original dispatch, navigation, halt,
source inputs and decisions remain intact. Admission still runs the ordinary
validator; the repair neither advances a cursor nor writes a memory by itself.
Interrupted application and replay reuse the same retained authorization/proposal.

Resume only that prepared batch through its original runtime; use a finite scoped
worker invocation and forbid new model/embedding calls when only formatting
recovery was authorized. Verify the omitted/deferred receipt and subsequent index
separately. Do not restart an entire paid backlog to clear an observation notice.
A human disposition of an unidentifiable old capture is a separate Alerts control,
never an omitted selection or evidence that source bytes were preserved.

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
