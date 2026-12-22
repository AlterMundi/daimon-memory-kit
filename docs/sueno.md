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
| `applied` | every effect was performed and read back | final |
| `refused` | the admission was refused | STOP until a human reviews it |

Before anything else, every run reconciles the records with DMK. A pending DMK
request with no record means the run stopped between planning and recording, so
the request was never sent. That case stops for review. An invalid answer (no
harvest block, malformed items) stops with its reason, on every retry, without
raising.

## STOP and the human's return are checked before every effect

The checks run immediately before each effect, not only when planning, because
a running pipeline can outlive a disabled timer:
- before the admission, after the owner lookup;
- before accepting an answer;
- before the apply.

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

That command checks STOP and the human's return, performs the effects, and reads
each one back from its destination. A DMK record must hold exactly this write,
with every provenance field (`session_harvest.committed_as_expected`). Only
then is the request `applied` and the sleep `done`. A read-back that does not
agree stops for review and never closes the sleep.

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
