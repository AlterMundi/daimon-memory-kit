# Sueño: the sleep component

Sueño asks a being's new-core conversations what they learned, during sleep, and
records the answers in DMK. It has no model. Two scripts ship with DMK and run
from the selected release (`runtime/current/scripts`):

- `sueno_watch.py`, the **silence watcher**, decides when the being sleeps. A
  short polling timer (`dmk-sueno-watch.timer`, every 5 minutes) runs it. It reads
  the owner's last human turn from the configured core stores and Gateway
  store. After `watch.silence_hours` of silence (2 to 3), it writes a wake record
  and starts the pipeline. It never sends anything to a conversation.
- `harvest_sueno.py`, the **sleep pipeline**, is started only by the watcher
  (`dmk-harvest-sueno.service` has no timer). It plans with DMK's
  `session_harvest` (see [session-harvest.md](session-harvest.md)) and journals
  at most one question at the conversation's own core ingress, as a routine
  `harvest` module original with an internal return address. It then accepts the
  answer the core recorded.

The units are in `templates/systemd/`, and an example configuration is in
`templates/sueno.json.example`.

## One record per request, written before each step

Every request has a record in the outbox (`<request>.json`). The record names
the phase the request is in, and it is written *before* the step that phase
describes. So an interrupted run always finds where it stopped.

| Phase | Meaning | After an interruption |
|---|---|---|
| `planned` | the request ID is recorded; nothing was sent | resumes: admitted in the next authorized sleep |
| `admitting` | the admission was about to be journaled | journaled if the engine-flag journal or the core records `harvest:<request>`; otherwise STOP. Never sent again on a missing receipt alone |
| `journaled` | the core's journal holds the question | resumes: the answer is read when the core has it |
| `accepting` | the answer was about to be accepted into DMK | `ingested` if DMK saved the answer; back to `journaled` if DMK still holds the request; otherwise STOP |
| `ingested` | DMK holds the answer; its effects wait for review | resumes: `collect --apply` |
| `applying` | the reviewed effects were about to be performed | resumes: performing again is idempotent (one row per item) |
| `empty` | a valid empty harvest | final: resolved without a receipt (no row, so no step-1 gate) |
| `applied` | every effect was performed and read back | final |
| `refused` | the admission was refused | STOP until a human reviews it |

Every transition is idempotent and keyed by the request ID. Before anything
else, every run reconciles the records with DMK, the engine-flag journal and the
core:

- **An acceptance interrupted between its two writes** (the answer, then the
  cursor) is completed from the saved answer, by `session_harvest.settle_accepted`
  (which `plan` also runs). The cursor moves to the end of the answer's range and
  never back from newer progress. The request is never waited for again. An
  answer naming another session than the cursor holding its request stops for
  review.
- **A pending DMK request with no record** was never sent, because the admission
  follows the record. It is adopted as `planned` by the current wake, if DMK
  planned it during that wake and the wake carries nothing yet. Otherwise it stops
  for review.
- **The wake's budget** is the set of records it carries: those it planned, in any
  phase including `applied`, plus those it resumed. So at most one question per
  wake per Topic, whatever was interrupted. A conversation the wake already
  carried is removed from the profile before planning.
- **Every answer shape ends in a defined phase**:
  - items give `ingested`;
  - an empty list gives `empty`;
  - anything else stops with its reason, on every retry, without raising. This
    covers a missing block, a top-level list, malformed JSON, items that are not a
    list, and more than 24 items.

The watcher adopts a wake record it wrote but did not make active, so an
interruption there never yields a second wake.

## STOP and the human's return are checked before every effect

The checks run immediately before each effect, not only when planning, because
a running pipeline can outlive a disabled timer:
- before the admission, after the owner lookup;
- before accepting an answer;
- before **each** pool write, through `session_harvest.consolidate(before_effect=...)`.
  Writes already made stay checkpointed, and the rest waits for an authorized run.
  A replay leaves exactly one row per item.

If STOP is present, nothing is performed and the request stays where it is. If
a human turn arrived after the silence began, the sleep ends `interrupted` and
its work is kept. The next authorized silence finishes it. An interrupted
canary does not spend the canary, and a resumed request counts toward the wake
that finishes it.

STOP also holds the watcher. While STOP is present it writes no wake, spends no
canary and starts no pipeline.

## The sleep ends `done` only after the read-back

The installed order is `collect` (accept, preview effects), then `night`
(carry at most one request). Neither ever applies. An accepted answer keeps the
sleep open, `waiting`, for its review. Then a human runs, once:

    harvest_sueno.py collect --config sueno.json --apply

That command checks STOP and the human's return before each write, performs
the effects, and reads each one back from its destination. The read-back needs
positive evidence for every item:
- a DMK record holding exactly this write, with every provenance field
  (`session_harvest.committed_as_expected`);
- a proposal file with exactly its body;
- a log containing its entry.

A hold, an unavailable reader or a failed read is a failure, never a success.
Only then is the request `applied` and the sleep `done`. A read-back that does
not agree stops for review and never closes the sleep.

## Crash injection

`tests/test_sueno.py` enumerates every persisted write boundary from a clean
run, so the boundaries are not hand-picked. They are:
- the Sueño records and STOP;
- the watcher's state and wakes;
- DMK's checkpoints;
- the admission;
- each pool write.

For each boundary, the test kills the run before it and after it, restarts the
deployed service until the sleep is done or stopped, and checks these invariants:
- at most one question per wake per Topic;
- exactly one row per accepted item;
- the cursor consistent with the pool;
- no `done` while work is unapplied.

The only boundary allowed to stop is the admission with an unknown outcome and no
receipt.

## Configuration

`sueno.json` paths must all be absolute. Relative paths, `.`, `~`, `~user` and
empty values exit 2, as in `session_harvest`:
- `runtime` is the release's `scripts` directory. The pipeline refuses a
  `session_harvest` imported from anywhere else.
- `profile` is a live harvest profile with `max_sessions_per_night: 1`.
- `flag_cli` and `flag_store` are the owner's `daimon-engine-flag` and its store.
  The receiving core must accept the `harvest` module at its ingress.
- `outbox` holds the request records and STOP.
- `watch` configures the watcher: `human_id`, `silence_hours`, `entries`,
  `state_dir`, `canary_once` and the fallback, which is off by default.

`sueno_watch.py check --dry-run` and `status` write nothing.

## Rollback

1. Run `systemctl --user disable --now dmk-sueno-watch.timer`, and write a STOP
   file in the outbox.
2. Keep the outbox, the wake records and the logs.
3. Reconcile the pending requests with the harvest's own commands (`ingest` or
   `expire`).
