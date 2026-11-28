# Native extraction candidate intake (experimental)

This contract separates candidate preservation from selected memory. The native
producer patch is qualified on the bounded fictional corpus; stock Codex has no such outbox. The live
CompAII/Eko/Oliva installations do not enable it. See the
[V1/V2 quality gate](https://github.com/AlterMundi/daimon-memory-kit/blob/pre-refactor-2026-11-28/research/agent-memory-2026-10-06/pilots/2026-10-12-native-producer-qualification.md)
and [producer diagnosis](codex-native-producer-diagnostic.md).

## Native side

The experimental fork adds `memories.extraction_only=true`, default false. With
startup processing and the memories feature enabled, this mode reuses native
eligibility, model invocation and source filtering but skips native workspace
creation, pruning and consolidation. The qualified extraction contract is V2;
consumption remains disabled. Generation eligibility is a separate setting.
This is a proposed opt-in producer, not an extraction-complete lifecycle hook.

An accepted owned job commits an immutable `codex.extraction-candidate/v1`
envelope and its completion watermark in one transaction. Native
`stage1_outputs` and consolidation jobs are not changed. A candidate contains
source rollout text, actual submitted input messages/instructions/schema, exact
generated JSON, parsed output, model/version/effort and available token usage.
Native output truncation remains visible beside the unmodified generated JSON.
Malformed source items or a source changed while loading cause failure rather
than a silently mismatched committed candidate. Prepared input is a frozen source
revision, retained with a snapshot timestamp; later source edits or loss do not
discard its generated result. This initial source-preservation
path accepts UTF-8 JSONL; compressed rollouts are not yet qualified.

The versioned memory database contains:

- `memory_extraction_stream`: stable stream UUID in singleton row 1.
- `memory_extraction_events`: monotonically increasing sequence, immutable event
  UUID, thread ID, source watermark, envelope JSON and creation time. The only
  mutable delivery field is `acknowledged_receipt`.

The V2 database name is `memories_v2_1.sqlite`, not `memories_2.sqlite`. An isolated
home and selected eligible sources are required during qualification. A 256 MiB
candidate-envelope cap stops new commits instead of pruning evidence. Receipt
acknowledgement does not delete originals or reclaim that capacity; owner archive
management is outside this first delivery. Full original source evidence can
contain private material: it stays in the authorized local stores and must not
be published with public experiment results.

## Receiving side

Run explicitly against the receiving pool binding and an authorized native
producer database:

```sh
HMK_AGENT_MEMORY_BASE=/path/to/fictional-canon \
  python scripts/codex_candidates.py \
  --producer-db /path/to/isolated-home/memories_v2_1.sqlite \
  --source-instance fixture:desk --subject fixture:ilex
```

The receiver validates the envelope, creates a verified SQLite backup, stages a
stable event through `CaptureLedger`, and retains exact bytes in existing native
learning artifacts. Only after verifying those artifacts does it acknowledge the
native row. The receipt proves preservation, not truth, novelty, canonical
selection, identity, authority or Matrix admission. The supplied being/body
binding is the caller's responsibility; native text cannot grant it.

Intake is finite: default 32 events, maximum 128 per invocation. Continue with
`--after-sequence N` using the last returned sequence. Start at zero to replay or
restore a receiving copy: acknowledged candidates are still offered and existing
events are idempotent. A receipt for another binding or changed source bytes
fails visibly. Interruption after staging or immediately before acknowledgement
leaves preserved pending work that can be replayed.

Use existing `capturectl.py pending` and `assess` to make a source-qualified
selection. No new automatic selector is installed. Check original tool outcomes,
participants, dates and current-body applicability. Generated candidates remain
generated evidence. Correct existing records by expected revision; keep their
history. Retrieved/projected material is evidence for the earlier episode, not
another independent event. Select only an actual new encounter, attributed report,
correction or meaningful later interpretation. A no-output candidate is a native
producer result, never a retraction of canonical experience.

## Qualification and next boundary

The [compiled delivery report](https://github.com/AlterMundi/daimon-memory-kit/blob/pre-refactor-2026-11-28/research/agent-memory-2026-10-06/pilots/2026-10-13-native-candidate-delivery.md) records real extraction, interrupted
intake/replay, explicit correction/history, original preservation, producer
restart and source-free conversational recall. Native transaction/config/startup
checks and seven receiving tests passed. The selector was an explicit evaluator
using existing CaptureLedger APIs; candidate receipts are not an automatic
canonical decision. No production, hook, timer or autonomous attention was enabled.

Next, qualify an owner-approved selection policy and explicit coordinator before
separately authorized real-source adoption. Preserve the qualified evidence and
address archive lifecycle/current official Codex compatibility in that delivery.
