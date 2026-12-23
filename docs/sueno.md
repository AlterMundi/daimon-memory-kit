# Sueño: the sleep component

Sueño asks a being's new-core conversations what they learned, during sleep. It
has no model. Two scripts ship with DMK and run from the selected release
(`runtime/current/scripts`). The units are in `templates/systemd/`, and an
example configuration is in `templates/sueno.json.example`.

- `sueno_watch.py`, the **silence watcher**, decides when the being sleeps. A
  short polling timer (`dmk-sueno-watch.timer`, every 5 minutes) runs it. It reads
  the owner's last human turn from the configured core stores and Gateway
  store. After `watch.silence_hours` of silence (2 to 3), it writes a wake record
  and starts the pipeline. It never sends anything to a conversation.
- `harvest_sueno.py`, the **first half of the sleep**, is started only by the
  watcher (`dmk-harvest-sueno.service` has no timer). In each wake it carries at
  most one request to its conversation's own core ingress: a routine `harvest`
  module original with an internal return address.

The second half belongs to the owner, who runs it by hand with
`session_harvest.py` (see [session-harvest.md](session-harvest.md)): `collect`
reads the answer the core recorded, and `consolidate --apply --sueno-config
<sueno.json>` writes it, checking STOP and the human's return before every
effect.
Automating that half is a later step.

## One record per request, and every step can run again

Sueño keeps no per-request state. A request has one record: session_harvest's
pending request, then its answer. A crash needs no recovery path, because the
same command simply runs again:

- **Wakes are recorded on the request.** A live plan made for a sleep records
  the wake that created the request (`wake`, `wakes`).
  - A wake that inherits a pending request from an earlier wake writes itself
    onto that record (`claim`) before touching it.
  - The wake's budget is the number of requests it created or resumed
    (`wake_requests`), so there is at most one question per wake per Topic.
  - A request with no origin wake, such as one planned by hand, is never
    admitted.
- **The admission is idempotent.** `daimon-engine-flag admit` journals a
  `(conversation, dedup)` once: the journal has `UNIQUE(conversation, dedup)`,
  and a repeat answers `journaled` with `duplicate`. The core also receives an
  original with a dedup key once (`Core::receive_inner`, keyed by conversation
  and key). Admitting `harvest:<request>` again after an interruption changes
  nothing.
- **Every effect of the owner's half is create-only, keyed
  `<request>#<item>`.** This covers the pool record (`add-text --create-only`
  under a title naming the key), the experiment-log line (ending in
  `[harvest <request>#<item>]`) and the proposal files (named by request and
  item). A retry acknowledges only its own identical write. Anything else is
  held, never overwritten or duplicated.
- **An acceptance interrupted between its two writes** (the answer, then the
  cursor) is completed from the saved answer by `settle_accepted`. `night`
  runs it first, before any budget is counted, and `plan` runs it too, so a
  request whose answer was saved never holds a wake. A repeated `collect` of
  the same answer completes the cursor and keeps the saved record and its
  original evidence.

## STOP and the human's return

These are checked immediately before every effect: the plan, the resume and the
admission. A running pipeline can outlive a disabled timer, so the check is not
only made when the run starts. STOP is read last, after the human's-return read
and every other read that can be slow, so a STOP placed during them still holds
the effect.
- If STOP (a file in `outbox`) is present, nothing is performed.
- If a human turn arrived after the silence began, the sleep ends
  `interrupted`.
- In both cases the request stays pending with its wake, and the next
  authorized run continues it.
- An interrupted canary is not spent.

STOP also holds the watcher. While STOP is present it writes no wake, spends no
canary and starts no pipeline.

The owner's hand-run apply is guarded the same way. On a live profile,
`session_harvest.py consolidate --apply` refuses to run (exit 2) without
`--sueno-config <sueno.json>`. Before every effect it checks:
- a human turn since the command was entered, before any file is loaded, read
  by the watcher's own `human_since` over the sources `sueno.json` names. A
  source that cannot be read also halts.
- then, last, STOP: the file in `outbox` and, in addition, any file named by
  `--stop-file`. Either one present stops.

A halt performs nothing more and exits 4. The item stays unconsolidated, and
running the command again once STOP is cleared writes it exactly once.

## Coverage in the night report

The night report has one line on coverage. It counts the Topics with a human turn
in the last 24 hours and says how many of them have an automatic memory path,
meaning the conversations the harvest profile names. It lists the covered ones
by name and the rest by title. For example:

    Coverage: 2 of 4 Topics with human turns in the last 24 h have an automatic memory path (covered: alpha, beta); no path: Garden, gamma. Read: core:daimon-alpha, ..., gateway.

The line is derived only from the stores the watcher already reads: the watched
core entries and the Gateway store. Each is opened read-only and closed as soon
as it has been read. A reader that stays open delays the store's WAL checkpoint,
so the reads are kept short; they are not free of effect. A Topic is its chat
and thread, as the Gateway names it, and a message outside any thread is
thread 0. So a conversation that the Gateway relays to a core counts once,
including the chat's General. Turns after the current time are not counted, and
neither are turns that no human started (for example, goal continuations). A
title that is not text is ignored. If anything goes wrong while building the
line, it says the coverage is unknown. The line is a statement only: it never
holds the night or changes what is asked.

## Configuration

`sueno.json` paths must all be absolute. Relative paths, `.`, `~`, `~user` and
empty values exit 2, as in `session_harvest`:
- `runtime` is the release's `scripts` directory. The pipeline refuses a
  `session_harvest` imported from anywhere else.
- `profile` is a live harvest profile with `max_sessions_per_night: 1`.
- `flag_cli` and `flag_store` are the owner's `daimon-engine-flag` and its store.
  The receiving core must accept the `harvest` module at its ingress.
- `outbox` is the directory of STOP.
- `watch` configures the watcher: `human_id`, `silence_hours`, `entries`,
  `state_dir`, `canary_once` and the fallback, which is off by default.

`sueno_watch.py check --dry-run` and both `status` commands write nothing.

## Rollback

1. Run `systemctl --user disable --now dmk-sueno-watch.timer`, and write a STOP
   file in the outbox.
2. Keep the wake records and the logs.
3. Pending requests stay in session_harvest's state; reconcile them there with
   `collect`, `ingest` or `expire`.
