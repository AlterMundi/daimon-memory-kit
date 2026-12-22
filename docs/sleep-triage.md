# Sleep triage for missed conversation evidence

The existing sleep worker can optionally review authorized forward-capture
deltas for three independent destinations. DMK considers durable experiences,
people, dated encounters, first evidenced appearances of ideas and lessons.
The shared work map considers meaningful changes to shared work. Bitácora
considers source evidence that could support a story. A casual report inside a
technical session can qualify, and one source item can qualify for several
destinations. A proposal, an attributed report and an observed result remain
distinct. Routine traffic should score low for all three.

Examples are not admission categories. A memory candidate qualifies when it
helps the being understand its history, what changed, or where to resume years
later. Consider meaningful material outside any supplied list unless that list
is explicitly exhaustive.

Use the OpenAI [Decisions API](https://developers.openai.com/api/docs/guides/decisions)
with `gpt-6-luna` at `/v1/decisions`. This is the typed predicate endpoint.
The first request includes up to eight pieces of the human side of one
captured conversation range. It asks three independent destination questions and
a question about whether the assistant's side is materially needed. A context
probability of at least 0.8 opens at most one follow-up per page, covering only
the flagged items. The worker may include at most two assistant excerpts, each
at most 900 characters, from the current and preceding admitted range of that
conversation. Assistant excerpts clarify the human text and cannot become
independent candidates. Unknown context stays visible for review. This threshold
is provisional until measured against labeled examples.

The result is probabilities and exact source pointers. No generated prose,
tools, or second model is used. Usage is recorded when the service returns it.

### Claude pool provider

Instead of an OpenAI key, a body can send the same questions to the host's
Claude pool-call service (DaimonApp `adapters/claude/pool-call.py`). That service
answers through Claude Code with `claude-haiku-5-5` on a slot of the host's
subscription pool. DMK reads no credential for it. Select it in the sleep
triage settings or the paired profile:

```json
"decisions": {"provider": "claude-pool", "socket": "/run/dmk/pool-call.sock"}
```

A body in a virtual machine names the host service as `"socket": "vsock:2:<port>"`.
The host binds that port to the VM's context ID.

The request keeps the same items, window and predicate names, without native
identifiers, and its retained hash names `claude-haiku-5-5`. Receipts keep the
same format. Claude's cache reads count as cached input. A request the service
refuses before reaching the provider is recorded with `remote_completion:
rejected`: a daily cap, exhausted pool, invalid request or unreachable socket.
A temporary rejection (rate limited, pool unavailable, socket unreachable) is
sent again by the next ordinary run, once per run, after the answer's
`resetsAt` when it has one; the status names `limit: daily_cap` (this host's
own call cap, renewed at 00:00 UTC) and `retry_after`. These attempts are kept
per request as a count and the latest refusal, outside the rejection limit. An
invalid request needs the explicit retry below. A timeout or provider error
stays uncertain and is not retried: the service has no lookup that could tell
whether the provider did the work.

When a body changes provider while it holds an OpenAI request that the
provider rejected over HTTP, the run keeps it held. The explicit retry names
that retained hash. DMK checks that the current page reproduces it with the
earlier request, archives the rejection with its reason, and sends the
current provider's request. A paired profile runs the retry with
`paired_sleep.py run --profile ... --retry-request <hash> --reason '<why>'`.

Probabilities from a different model are not calibrated like Decisions. Before
relying on them, compare on retained pages:
`sleep_memory_review.py --paired-profile ... --compare-socket <socket> --limit 20`
re-scores the most recent pages that Decisions classified. It reports only
per-route agreement at 0.5 and 0.8, mean differences and counts. It writes no
triage state and returns no text.
Reconcile actual cost with [organization Decisions usage](https://developers.openai.com/api/docs/guides/decisions#monitor-usage)
and account billing before projecting cost. Low scores remain reviewable and
refused predicates remain unresolved during qualification.

The first profile reviews human dialogue from the selected forward inbox. Its separate
cursor starts at an explicit observation, walks forward through a fixed
high-water mark per invocation, and never reopens the original native logs. Long
dialogue is paged without dropping text. Pending pages retain their place. Scope
excludes back-catalog records outside the chosen boundary, legacy snapshots, raw
tool payloads, harness instructions, and non-text media semantics. Source-family
and exact offsets/checksums stay local. The local scanner honors the forward
binding's capture bound for a retained range, including a large indivisible
record. It filters out tool payloads before forming the dialogue pages. Model
input consists of selected dialogue and its limited attribution/date context,
which may still be private. Qualify
with fictional dialogue before choosing the authorized source scope.

Private proposals retain predicate results and source pointers. Existing
foreground curation may already have captured the same matter. Reconcile a
potential memory with native record/revision history, a work-map change with its
owner's selected source packet, and a Bitácora candidate with the existing
source packet and institutional intake. Carry corrections and attribution, and
keep private evidence private. A classifier result is neither a write receipt
nor authority to share. Preserve editorial discretion and Matrix receiving choice. The finite DMK review below
applies a selected memory or records its omission. Work-map and Bitácora
application remain with their owning surfaces.

## Worker entry point and recovery

Add this optional object only to the existing worker profile selected for this
work. Choose the starting observation from the already authorized forward
inbox; the example value is a placeholder, not a backfill instruction.

```json
{
  "sleep_triage": {
    "state_dir": "/selected/worker/state/sleep-triage",
    "initial_after": 123,
    "steps": 4,
    "credential_env": "OPENAI_API_KEY",
    "source_review_report": "/selected/matrix/source-review/report.json",
    "max_age_seconds": 93600
  }
}
```

The existing `memory_runtime.py run --profile ...` invokes it after the original
phases. The ordinary worker, authority and cadence remain the owners. Keep the
step count within the actual unit's time budget (up to two external
attempts of at most 30 seconds per step); no new scheduler is required. The isolated `sleep_triage.py --binding
... --state-dir ... --after ... --steps ...` entry point uses the same state
contract. Omit `--after` after the first run. Use an API project credential
through the launcher's existing environment route.

A completed receipt is reusable across an interruption, even without a current
credential. A started or uncertain attempt blocks new dispatch. For a confirmed
HTTP rejection, fix the cause and explicitly run the same state with
`--retry-request <retained hash> --reason '<observed correction>' --steps 1`.
The original rejection and reason remain in private state. Do not authorize a
second call after a timeout or ambiguous server result without reconciliation.
The worker projects retained provider failures through the existing DMK outbox.
The same outbox reports unreadable local input before a dispatch. A verified
scan can resolve that local incident even when there is no eligible dialogue.
Restoring the Decisions credential or provider access still requires a successful
classification to resolve the provider incident. A standalone run returns the
failure directly.

Each step uses at most 12,000 bytes of human dialogue packet and 32 initial
predicates, plus the bounded optional follow-up. There are at most 32 steps per
invocation and 30 seconds per attempt. Two active receipts, 2,048 result packets and
256 retained rejection records are hard limits; no whole request or raw dialogue
copy is retained by this stage. Retire or move a packet only after its owning
review or handoff has retained its receipt and source pointer. At capacity,
preserve the cursor and reconcile the existing packets before continuing.
The capture journal remains the owner of exact sources.

## Omit one reviewed page without a provider call

An operator who has inspected a complete pending page may pass its exact
scoped Decisions request hash to `sleep_triage.py --steps 1 --omit-page HASH
--reason "reason"`. The SHA-256 uses the normal serialized request including
its window scope. The worker refuses a different page and preserves existing
initial and follow-up dispatches. The private omitted packet keeps source
pointers and the decision reason without a provider receipt. If the process
stops after the packet is committed, the next run resumes from that receipt.

## Review a candidate for the canonical library

Use the same owner-selected worker profile. Inspect one item from a retained
packet, then search the canonical library and read the relevant existing records
and revisions. The review command reconstructs the exact human excerpt and only
the assistant context already selected for that page from the original capture
journal. Run it in the owner's private environment. The output may contain
private dialogue.

```bash
python scripts/sleep_memory_review.py --profile "$profile" --packet "$packet" --item 0
python scripts/sleep_memory_review.py --profile "$profile" --packet "$packet" --item 0 --decision "$selection"
```

The decision file contains the inspected `fingerprint` and a CaptureLedger
`decision` with an explicit `applied` or `omitted` outcome and reason. Apply at
most one memory per item. Use an expected revision for a correction and omit a
duplicate that adds no meaningful evidence. The original citation and attribution
come from the capture journal. Write a self-contained memory that preserves the
subject, uncertainty, time precision and actual outcome. High probabilities
only shortlist evidence. They do not assess meaning or authorize a write.

An exact reviewed replay returns the original receipt; a changed decision is
refused. Verify the canonical read and index separately. Use the existing
consolidation preview/apply contract for a derived account only when meaningful
synthesis is supported by the selected originals. The daily worker's account
reconciler still only updates existing accounts. This foreground command is
the operator path for reviewed Decisions admission.

## Verify on every configured cycle

`worker-status.json` reports the triage outcome and `sleep_health` alongside
ordinary phases. `sleep_health.py --worker-dir ... --source-review-report ...
--max-age-seconds ...` reads the same evidence independently without triggering
workers. A blocked selection, stale backup and stale or partial Source review
remain visible. A quiet inbox and a live timer do not establish a completed
source-to-memory journey.

Matrix Source review verifies discovery only. To establish cross-daimon
learning, use the existing owner path and require, for the same selected event,
actual receiving pull/admission and local decision, the relevant use receipt for
the receiving destination, and the stated observation time. An intentional
decline is distinct from failure or use. Retain the checks in the Matrix owning
checkpoint. This release does not turn a discovery report into a receiving
learning receipt. Rolling up those exact receipts and connecting operational
failures to the existing Matrix observer remain separate from DMK's local check.

## Qualification before selecting real dialogue

Use comparable fictional conversations and hidden per-item, per-destination
labels. Include casual group visits in technical threads, first ideas and later
restatements, uncertain dates, claims corrected by a later message, minor
updates, existing records and stories, and audience-sensitive evidence. Measure
false negatives for durable events and false positives for each destination,
refusals and downstream review effort. Exercise interruption, budget boundary,
and unchanged-input replay. Require real cost and latencies for the three
destinations together. Tests with a mock transport validate invariants and the
wire shape, not classifier quality or actual provider acceptance.

Version 2 pins the human-first request policy. Retained version 1 runs require
explicit reconciliation before adopting this version. Do not reinterpret their
in-flight pages as human-first or redispatch a retained attempt.

When the selected API project has a confirmed model-access denial, select
`"provider_blocked": "access_denied"` in the optional sleep profile. The
existing daily invocation reports one scoped access incident and leaves the
triage cursor and pending evidence untouched. It submits no dialogue and makes
no API request for the blocked phase. Qualify the restored project with a
fictional example and remove the block only after it returns typed answers.
The next successful classification resolves the incident. A quiet inbox never
proves that the model is accessible.

## Read Decisions usage

`worker-status.json` includes `completed_page_usage`, the known usage and
receipt counts for the pages completed during that run. A page completed after
recovery can consume an already received response.

Run `python scripts/sleep_usage.py --state-dir "$triage_state"` for a
content-free aggregate of retained typed responses and uncertain attempts,
grouped by receipt completion day in Buenos Aires. An active response and its
published copy count once. Older undated receipts contribute to a separate
undated total. Known zeros and missing usage are distinct, and cached input is
part of the input count. Windows cover retained Decisions receipts only. This
readout does not claim full memory-job cost or reconstruct retired receipts.

## New paired receivers without a forward capture worker

Use `paired_sleep.py enroll --profile "$profile"` on an authorized receiver.
The profile selects its owner-local Conversation registry (`conversation_db`),
Codex state store (`native_db`), rollout root (`source_root`), private
`state_dir`, exact `being_ref` and `body_ref`, and an optional observation path
recorded as `source_review_report`. Set `conversation_config` to the receiving
Gateway configuration when its `[interaction]` selects the general conversation.
DMK verifies the configuration's absolute `db_path` against `conversation_db`
and matches its owner, chat and topic against the active registry entry. Existing
direct General topic profiles can omit `conversation_config`; the already
verified owner and direct General entry supply the same original-journal scope.
An older pristine triage cursor may adopt original lookup in place. A cursor
with retained decisions, dispatches or rejection history requires explicit
reconciliation first. This policy preserves the enrolled source boundary.
Keep the profile
private. Authorize the
forward source before enrollment. The operator binds the paired human's active
general entry and records its current byte boundary. New input must carry that
human's authenticated ingress attribution. For Gateway originals with the
configured Conversation, DMK verifies the exact rendered input reference and
text against the retained owner, entry and native turn. Pending native linkage
blocks review of that range until it settles. Free-form native prompts and
peer inputs cannot supply this attribution. The original input reference is
retained in the private packet and canonical evidence and omitted from the
classification request. An unresolved replacement stops intake until the
source is explicitly reconciled. A profile may explicitly select
`telegram_text: true` for its enrolled Telegram entry. This requires exact
journal text, author, topic, and confirmed native turn linkage. An in-flight
match stays pending. Text from other turns and administrative commands remain
outside that intake; audio uses its own authenticated route. The receipt keeps
the Telegram original reference privately. A profile may also select
`voice_transcripts: true` for committed Conversation voice inputs. The native
envelope must match the exact retained typed capture proof and transcript.
Classify only the retained automatic interpretation and carry its source kind
into the private decision and canonical evidence. Select
`foreground_voice_transcripts: true` to include voice originals delegated from
Avatar to the same paired Conversation. Review the exact retained input text
and distinguish grouped Live provider fragments from committed clip
transcripts. The assistant's formulation and other members' dialogue remain
outside this memory input. Select `foreground_direct_inputs: true` on an
unadvanced paired cursor to also capture the Gateway's committed single-clip
transcripts from ordinary Avatar dialogue. The receiving original and its
capture proof must match the paired entrant, session, and native entry. At
most one batch of eight originals is staged ahead of the same review cursor.
The Gateway feed continues to own these same originals after any later native
delegation. Audio-only captures and provider fragments lacking a committed
single-clip or grouped proof remain outside this route. DMK sends no audio
and performs no second transcription.

On a receiver that already has a daily worker, first reconcile the preceding
Decisions backlog and retain its receipts. Then set `sleep_triage.paired_profile`
to the private absolute paired profile in that worker's configuration. The paired
source uses the same scheduled slot, page limit and Decisions credential.
Existing operational capture, organization, indexing and backups keep their
configured budgets. A retained initial or follow-up dispatch in the prior
Decisions directory blocks this switch until reconciled. Paired failures are
published through the supervised worker's existing Alerts outbox.

To retain a worker's existing broad native review, use
`sleep_triage.foreground_profile` instead of `sleep_triage.paired_profile`.
Point it at a private, owner-local profile that identifies the actual paired
Gateway configuration and native index. Freeze its `starts_at_or_after` and
`native_observation_after` at the chosen prospective cutover and settled
Decisions cursor. The Avatar feed joins the same inbox and page allowance.
Before the cutover, the existing packets use their original inputs unchanged.
After the cutover, a validated copy of a committed Avatar clip delegated into
the native conversation is excluded from native review because the Gateway feed
owns the original. Use the existing `sleep_memory_review.py --profile` command
to review packets from either source.

### A paired general served through the Claude harness

A Gateway can serve the enrolled general entry through the Claude harness
(`general_harness = "claude"`). Its turns then run in Claude Code sessions and
record `turns.execution_harness = 'claude'` with the Claude session as
`turns.native_thread_id`, while `sessions.codex_thread_id` still names the
enrolled Codex thread. The Codex binding receives nothing from those turns.

Every paired run therefore checks the entry's turns since the binding boundary.
A turn on a native session that no binding captures blocks the run with
`native_source_unselected` and an open alert. It does not report a caught-up
cycle with zero pages. The run continues only after explicit reconciliation.
The receiving Alerts projection reports it under the accepted
`observation_unreadable` code with the precise summary and action.

1. Add `claude_source_root` to the private paired profile: the absolute Claude
   projects directory of the serving body, for example
   `/home/agent/.claude-body/projects`. A body served through a Claude account
   pool names the pool root instead, for example
   `/home/USER/.local/state/ACCOUNT-POOL`, whose slots hold
   `<slot>/config/projects/<project>/<session>.jsonl`. The pool may move a
   session to another slot by copying its transcript. Each run therefore
   locates the session by ID across the slots. Every copy must be a regular,
   owner-private file inside the root. When copies differ, every shorter copy
   must be a byte prefix of the longest, which is then current. Any other
   duplicate is refused as ambiguous.
2. Review the entry and select its Claude sessions:

   ```sh
   python3 scripts/paired_sleep.py select-claude --profile "$profile" \
     --starts-at-or-after 2026-12-10T00:00:00+00:00 \
     --reason 'Gateway serves the paired general through Claude since 2026-12-10'
   ```

   The command verifies the existing Codex binding and lists every
   Claude-served native session of the entry since the given time. It locates
   exactly one main transcript `<root>/<project>/<session>.jsonl` for each
   session. Each transcript must be a regular, owner-private file inside the
   root, and its marked prompts must run in the entry's working directory or in
   a workspace the paired binding already admits (enrolled or reselected). The
   time may not precede the paired binding's own boundary. The command records
   an immutable receipt under `claude-selections/` and the current selection in
   `claude-binding.json`. The receipt names the previous selection, the reason,
   the reviewed turn high-water mark, and any other native session it left
   unselected. Repeat the command when the Gateway renews the Claude session.
   A reselection keeps every earlier session and never captures an original
   twice.
3. Start the next run: `systemctl start dmk-paired-sleep.service`, or wait for
   the timer.

The run seals up to four batches of eight originals in the existing inbox as
`dmk.paired-claude-inputs/v1` observations. These are reviewed under the
same cursor, page allowance and Decisions provider as the Codex source. A
captured original must meet every condition below:

- it is a retained Gateway `conversation_inputs` original of the enrolled
  human and entry, with `paired_actor`, a Claude `portable` route for this
  being, and no Tribu source;
- it is linked to a turn of the same human on a selected Claude session;
- it is settled as `claude_replied`, or `claude_unconfirmed` once the
  transcript proves receipt;
- the transcript carries that exact text under its `[Gateway original <id>]`
  marker as a direct packet, a labelled `[paired-human text]` block or a queued
  steer. The match tolerates only an optional `From:` surface line, the
  trailing whitespace that the console trims, the Gateway's pasted-block
  closing tag and its `[Retained original file attachments]` block after the
  text.

Gateway deliveries, heartbeats and attributed session context remain outside
this intake. A replied original without that transcript receipt blocks the run
with `observation_unreadable`. Inspect it and, if appropriate, exclude that
exact original with `select-claude --exclude-original <id> --reason ...`. The
exclusion is retained in the next receipt. An unconfirmed original that never
reached the transcript is counted as `unreceived` and is not captured. The
packet and canonical review keep the private `conversation:<id>` reference and
omit it from the classification request. Capture makes no model call.

For a receiver without a daily worker, run
`paired_sleep.py run --profile "$profile"` from the selected receiving
service once daily at 08:00 America/Argentina/Buenos_Aires. Use the existing
systemd encrypted credential or its existing privileged delivery pipe into the
unprivileged worker. The operation captures one bounded range and classifies at
most four pages. It installs no Codex hook and sends no input to Codex. Its
receipts and outbox are in the selected private state directory. Set
`backup_profile` to the private absolute profile of the canonical owner's
existing periodic backup pool when this worker is the owner's daily service.
The same cycle maintains the one selected pool through the periodic backup
contract. A current unchanged database gets an audit when due, with no extra
copy or provider call. The safe backup state is retained alongside review;
a failed backup remains visible independently of Decisions. A suspended
service preserves its journal and checkpoint for later recovery. This receiver
performs source intake and classification. For canonical admission use the
existing review command. On a standalone paired worker use
`sleep_memory_review.py --paired-profile "$profile" --packet "$packet" --item 0`.
It opens only the already enrolled canonical library protected by the same
owner backup profile. For a receiver with a separate canonical worker, pass
`--profile "$canonical_profile"` as well. Both routes re-read the original
reference and use the same explicit review, optional `--decision` and idempotent
receipt.

### Historical intake of the enrolled conversation

The paired source is forward-only from its enrollment. When the owner
explicitly selects the same conversation's earlier history, create a second
private profile: a copy of the paired profile with its own `state_dir` and
`history_of` naming the live paired state directory. Then run

```sh
python3 scripts/paired_sleep.py enroll-history --profile "$history_profile" \
  --reason '<the owner-local review and who decided it>'
```

It verifies the live binding and enrolled entry, and activates a new inbox
from the session header through the live inbox's forward baseline (an exact
line-aligned byte offset). The binding keeps the reason, both boundaries and
the live binding hash; a repeat with the same selection is a no-op and a
different one is refused. `drain-capture` and `run` work on that profile as on
the live one: turns after the forward boundary, including Claude-served ones,
are left to the live source, and Avatar or Telegram feeds are refused. Pages
are reviewed with `sleep_memory_review.py --paired-profile "$history_profile"`.
Set `triage_steps` (1–32) in the profile to classify more pages per run;
keep them within the unit's time budget.

The Gateway may append a `[Controller access for this execution]` block and,
for an original with files, a `[Retained original file attachments]` block
after the original in a native Codex input. Only these exact blocks may
follow the unchanged retained text.

## Follow a paired conversation into a moved workspace

A Gateway workspace migration can move the paired human's general conversation
to a new working directory while the native session and its rollout transcript
stay the same. Intake then stops with `observation_unreadable`, because the
enrolled entry no longer matches and later turns carry a working directory
outside the enrolled scope. `enroll` refuses the changed entry. Do not enroll
again, clear the cursor or edit `binding.json`.

After confirming the move with the receiving Gateway owner, protect the state
directory with a critical backup (`backupctl begin --critical`). Then run
`paired_sleep.py reselect-workspace --profile "$profile" --reason '<verified move>'`
from the selected runtime. The command proceeds only when the paired human,
native session, transcript path and owner (`being_ref`, `body_ref`,
`source_root`) are unchanged. Any other difference is refused. A changed source
file identity on the same path still uses `rebind_forward_source.py`.

The command holds the paired lock and checks the existing forward cursor, source
header, file identity and boundary guard. It compares every retained range,
legacy prefix and scope gap with the original bytes. It also reads, within the
binding's byte limit, every unretained byte between the activation boundary and
the cursor. If a turn there already ran in the new working directory, it was
passed over without being retained. The command then refuses and changes
nothing. That turn stays in the native original and needs separate
reconciliation.

The inbox binding and its owner hash stay unchanged. That hash also owns the
triage cursor, packets, review windows and canonical event IDs. The command
appends one bounded receipt to the inbox `forward_workspaces` table. The receipt
records the previous and new working directories, reason, prior cursor,
verification digest, passed-over byte count, preserved scope gaps and the
previous receipt. Forward capture then admits turns in the enrolled working
directories and any reselected one, only for the exact selected session.
`binding.json` keeps its binding and records the new `cwd` and the ordered
receipt digests in `workspace_reselections`. Capture resumes from the existing
cursor. Originals, ranges, revisions, packets, dispatches and alerts history
remain unchanged, and no model is called.

Retained scope gaps have no turn context to verify. They stay gaps and are not
re-admitted. A gap withholds complete capture, and with it the resolution
of the paired source alert, until it is reviewed explicitly.

## Review unanswered Codex turns after a Claude failover

A Codex turn that failed before its `turn_context` (for example while the
Gateway failed over to Claude) is retained as a scope gap. Once a Claude
selection covers the conversation from before that turn, protect the state
directory with a critical backup and run
`paired_sleep.py review-scope-gaps --profile "$profile" --reason '<verified failover>'`.
The command verifies the binding, cursor, every retained range and gap against
the original bytes, and accepts each open gap only if it is exactly one closed
native turn with no `turn_context`, no assistant or agent message and no final
agent message, started at or after the Claude selection boundary. Anything else
is refused unchanged. It appends one chained receipt (reason, Claude selection
receipt, gap ranges and hashes) to the inbox `forward_gap_reviews` table and
writes the same bytes under `scope-gap-reviews/`. The gaps stay gaps, the cursor
is unchanged and no model is called. A later gap is open again.

`paired_sleep.py drain-capture --profile "$profile" --max-steps 8` then performs
the same bounded intake as a run, without review or models, so a backlog of
Claude-served originals can be sealed before the next run. An interruption after the inbox receipt keeps intake blocked until
the same command is repeated, which completes the same receipt. Repeating it
after completion is a no-op. A later move, including a move back, appends a
chained receipt. Hooks for other sessions in a reselected directory are still
skipped.
