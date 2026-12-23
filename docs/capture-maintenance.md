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

An older version's generic failed title event has no repair tool any more: `set-aside`
gets it out (see "When capture stops"); its original and fingerprints are kept.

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

## Retired repair tools

`repair_selection_response.py`, `repair_selection_titles.py`, `repair_selection_shape.py`,
`portable_producer.reconcile_failed_title` and `portable_producer.reprepare_pending` were
removed. Each rewrote or archived a retained head batch to recover one past failure (a
malformed response, a refused or colliding title, missing empty arrays, an older generic
title failure, a refused native request). With the title rule, writer identity, corrections
and `set-aside` in place, every state they handled, including those an older version can
leave, has an exit without them: the batch is corrected by the selector, or set aside, its
original and fingerprints kept (#162 tracks reconsidering it). Their artifacts in an older
state directory (`batch-N-title-repair-*`, `batch-N-superseded-*`) stay as history.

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
title is refused by that rule; the head then stops visibly, and `set-aside` is its exit.

## One start goes on while the batch advances

A start of the worker (the daily timer) does not leave a batch that is advancing for the next
day. When a run ends only because its consultation steps ran out (`navigation_steps`, 8 on
CompAII) and it saved new steps or moved the head, the worker begins another capture run at
once, in its own loop: no model waits or watches and the per-run budget stays the same. Only
capture continues, one capture step per continuing run: organization, index, backup and triage
run once per start, and a continuing run never begins the next batch (it waits for the next
start). Anything else ends the start: the batch completes, a provider refusal, a spent batch, an
error, or a run that saved nothing.

The bounds of a start are its runs and its time. No daily call cap bounds capture: the host's
`daily_cap` belongs to the Decisions pool that sleep triage uses, not to capture's native
dispatch. So a start runs at most 8 times (one batch's whole step limit at 8 steps per run),
and it begins another run only if a whole worst-case run still fits in its own time budget:
`budgets.start_seconds` in the profile (default 1500, at most 1700, below the generated unit's
30-minute `TimeoutStartSec`), where a worst-case run is every navigation step at the native turn
deadline with its terminal retries (`navigation_steps` x `generation.timeout_seconds` x
(1 + `terminal_retries`)). With the defaults (8 x 300 s x 2) no second run fits; a profile that
wants continuation lowers the turn deadline or raises both the unit's timeout and
`start_seconds`.

The runs of one start are one cycle: the head keeps the step count it had when the start began,
so the next start compares against that. Ending for time or runs after progress is a normal end
and raises nothing; a start that saved nothing is said by the next start. The start's report
(the worker status) keeps every phase's latest receipt and every hold of all its runs, once
each, and says which run it is (`run`).

## When capture stops

A batch that does not move stays where it is; nothing is set aside by itself. Stopped means
no progress, not "still the same batch": a healthy batch often needs several runs (CompAII's
batches 133-154 took 2 to 4 runs of 8 consultation steps). Each new head batch is recorded
before it is worked on, at the start of a cycle and before every capture step within it, with
how many cycles have started with it and how many consultation steps the batch had saved when
the cycle started (`capture-head.json` in the state directory). Progress is that durable
count: a step counts once the selector's answer is saved, so a cut, an error or a cycle that
saved nothing all count as no progress. The count belongs to the batch, not to one attempt: the
navigations archived when a batch is reopened (a title conflict) and answers set aside when a
deferred source resumes all count, each answer once by its identity, so the number only grows.
Progress and the total limit read the same number, and the total is checked before the run's
own step budget, so a batch that reaches it on a run's last step alerts in that cycle. The operational alert `capture_stopped` has three
causes:

- the selection spent its corrections (`corrections_exhausted`), in the same cycle;
- the batch reached its total limit of 64 answered consultation steps (`step_limit_reached`),
  in the same cycle. 64 is eight full runs, about 2.5 times the most any processed batch used
  (13 to 26 steps, median about 20); reaching it means the selector consults without converging;
- a cycle saved no new step (`no_new_steps`, with how that cycle ended), at the start of the
  next one.

A state file that cannot be read stops capture at once as well (unknown is not absent). A
head recorded before the step count existed sets its baseline in the cycle that reads it. A
stop for want of progress withdraws once the batch saves steps again; a spent batch (the first
two causes) stays stopped until it is set aside. The alert carries the batch, since when, the
cycles and a safe reason (a code and an exception class, never raw text), and names the
operation that gets the head out of the state it stands in; the projection the receiving
Alerts service reads carries the same batch, reason and operation in its summary and action.
It withdraws by itself when the head moves. One record (`stopped` in `capture-head.json`),
derived again from the head at the end of every cycle, is what the alert, the worker status
and the night report show, in the same words; the night report lists it under "Could not be
learned" as "Capture stopped since batch N".

```
python scripts/memory_runtime.py set-aside --profile <profile> --sequence <head batch> --reason '<why>'
```

- A prepared batch not yet decided (awaiting the model, between lookups, after
  corrections, proposed, staged, failed, deferred, or begun by another version):
  `set-aside`. It reads neither the original nor any answer; the next cycle decides the
  batch as omitted, keeps the original and lists it as set aside on request.
- A batch the ledger already decided: no operation. The next cycle finishes it without
  restoring its sources, which were verified when the write happened.
- No batch prepared yet (a captured source that cannot be restored or parsed): nothing to
  set aside; the alert says so. Fix the cause and the next cycle retries (#158).
- A state file that cannot be read: no operation; the alert names the file.

A batch with a confirmed mark is only ever decided as omitted. Immediately before the writer,
if the mark is there and what would be applied is not exactly that omission (the saved proposal
or decision says anything else), the worker writes nothing, does not advance and stops with
`state_unreadable` naming the batch file; the reader also refuses a batch file whose mark,
proposal and decision disagree.

Only this version knows the mark. While a marked batch is undecided, the version switch refuses
to select another version and says to let this version's worker finish it; an older worker
(v3.19.1 or before) run on that state would not know the mark and could apply the batch. Keep the
install order: never run an older worker on a state directory this version has written a mark in.

What is set aside cannot be reconsidered with a command today; `set-aside` says so when it
runs. `set-aside.json` keeps, for each batch, what such a command would need: the archived
job and its ledger event, each source revision's fingerprint and the reason given.

`set-aside` makes one write and then reads the batch file back: its answer describes the file
on disk after the attempt, whoever left the mark. `recorded` (the mark is there; with
`"durable": false` when this attempt's write reported an error), `not_recorded` (the file reads
and has no mark; nothing will happen) or `unknown` (it cannot be read back), naming where to look.

Unknown is not absent. One reader serves every worker and set-aside state file: it returns
absent only when the system says the file does not exist, and otherwise the value checked
against that file's shape (`capture-head.json`, `index.json`, `batch-N.json`,
`source-group-after-N.json`, `set-aside.json`, the embedding indexes, `worker-status.json`).
Any other read error, contents that do not parse, or a wrong shape (`null`, a list, a wrong
field type) is never read as "none": `set-aside` changes nothing and says which file; the
worker decides nothing from it, stops capture in place and alerts at once (`state_unreadable`,
naming the file), writing nothing over it; the night report says that file cannot be read.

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
