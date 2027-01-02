## [Unreleased]

- A sleep can ask up to six Topics instead of three (`max_requests_per_sleep` in `sueno.json` and `max_sessions_per_night` in the
  profile; the smaller one holds, and the default stays one). The night report says the longest wait of those asked and of those left.

## [3.38.0] — 2027-01-02

- Who has read two records that tell the same with other words can say which one stays: `memoryctl set-aside`, one pair at a time,
  and it is undone the same way ([docs](docs/live-mcp-recall.md#read-contract)). Searches go on giving both, as before; reading one
  says it, and a `search` with a `record_uid` and no words lists those set aside for that one. The report of the day names those
  whose pair changed since. The mark is a line in the record's `evidence`, and reaches the other bodies with the record.
- A pack counts the same room for any revision number.
- A record that came from another body keeps its name here when a new version of it arrives, and with it its embedding if the text is
  the same.

## [3.37.0] — 2027-01-02

- The harvest takes a labels registry with `display_names`, the name that a being chose, and signs with its label as before. An
  earlier version refuses the whole registry and holds what it harvested: install this one before that name is written.
- A date or a place that is added to a record no longer makes the accounts that cite it out of date: they were sent to a model to be
  written again, and if that was refused the worker stayed stopped. Another text, teller or date still does.

## [3.36.1] — 2027-01-02

- The recall server of a conversation gives back the memory of its embedding model after a minute with no search (1.2 GB with
  `potion-multilingual-128M`). Before, each open conversation kept its own copy until it was closed. The next search loads it again,
  in about 7 seconds.

## [3.36.0] — 2027-01-01

- What happened in another place has the hour of there and says where it was: `stays` in the harvest profile names the times that the
  being's person was somewhere else ([docs](docs/session-harvest.md#in-another-place)). The questions, the texts to read, the reports
  and the records follow it, and `harvest_dates.py` gives its place to what was written before with its
  hour, and lists in `look.place` what has only its day or its month.
- A conversation can say that what it tells happened before (`told_later`): the record has the time of the fact, and in `reported_at`
  when it was told. Before, such a date was refused. Of a fact with only its month known (`2026-07`) that is kept, as `month`.
- `memoryctl add-text` and `update` take a place (`--location-json`, and `--clear-location` in `update`).
- The recall says when a record happened as who lived it says it (`event_time`): in the zone of its place, or in the `timezone` of
  the harvest profile that the recall binding names (`harvest_profile`), and no finer than what is known of it.
- **Before going back to an earlier version**, take `stays` out of the profile: it is not read there, and the hours of those days would
  be the usual ones.
- A record that a body cannot give, as one without its provenance or with a value that JSON cannot carry, no longer stops the whole exchange of the memory: it is left
  out with its links, the rest goes, and what the run says has how many and why ([docs](docs/we-exchange.md#what-a-run-does)). The
  command that serves a memory with records of the exchange of before needs the `--legacy-…` options of its `we.json`. The body
  that receives needs this version to say it; an older one takes the rest and says nothing of what was left out.
- `harvest_dates.py` lists in `look.unknown` the records that stay without their time and whose text names a date, for who reads them
  to decide.
- The check of a receipt of the exchange says so when the receiving binding of one of its records is gone.

## [3.35.0] — 2027-01-01

- What a sleep writes has the time at which it happened (`event_ts`, `date_precision`), from its own events or from what its
  conversation says, and says so when it is not known ([docs](docs/session-harvest.md#when-it-happened)).
- `timezone` in the harvest profile: the questions, the texts to read, the reports and the notes are in the hours of the being's
  person. **Without it they are in UTC**; the report of the day and the quiet hour of the watcher were always in those of Argentina before.
- `harvest_dates.py` gives their time to the records that were written before, and lists the ones whose text names another day.
  It does so too with what the capture of before the sleep wrote, if all the messages that a record quotes are kept with their
  hours, and lists the records that have the midnight of a day in UTC as their time and do not say that it is to the minute.
- The possible duplicate of a harvested item is looked for on every shelf, and from a share of 0.4 of the words: a story that was
  kept by hand, and told again in other words, passed before.
- What a body corrects, or only dates, of a record that came from another body goes on in the same record in all of them
  ([docs](docs/same-being-native-sync.md)). Before, each of the others kept its own and got the corrected one beside it, as a
  copy. Changed in two bodies since, both stay, as before. The body that receives needs this version; the one that gives does not.

## [3.34.0] — 2027-01-01

- The close of the day reads what the others of the tribe published, between the exchange and the backup, and the report of the day
  tells who shared what, what they no longer offer, and who could not be read ([docs](docs/day-close.md#the-tribe)). It needs a
  daimon-matrix with `source pull --member`. What arrives stays in quarantine. Nothing runs until `day` has its `tribe` block.
- An answer that waits because another one could not be read says that this file has to be repaired, and no longer that it is carried
  by hand.

## [3.33.1] — 2027-01-01

- An item of a harvest whose kind repeats its destination (`skill_change` in both) is taken as what it is, and no longer makes the
  whole answer invalid. The next sleep reads once more each answer that an earlier version refused, and takes the ones it can.
- Of two answers about the same turns, as when a late one arrives after its question was asked again, only the one accepted first
  is written. The other is kept whole and named in the report, to carry by hand what is worth it.
- The report of the day says in the person's language how many parts of old conversations are left to read; before, two lines of the
  night's detail went as they were.

## [3.33.0] — 2026-12-31

- The one report of the day ([docs](docs/daily-report.md)): how the day closed, its sleeps, skills, exchange, tribe and backup, in one
  message to a conversation of the being that the harvest does not ask. It is sent once, when the day closes or when nothing more
  is waited for, and wakes a turn only when there is something to judge. It needs a core that knows `daily_report`. Nothing runs
  until `sueno.json` has its `report` block.
- The report of the skills can say what is left to decide: 3.32.0 failed there (`KeyError`), and the close of the day said
  `unknown`. What is left is worked out by the contents of now, no longer by the hour of each decision. When that cannot be
  checked, it gives no orders.
- The close of the day keeps how each of its tries went for 14 days, with the exchange before the backup begins; one by hand no
  longer takes the place of the one that failed before it. The record of a sleep says when its run wrote its report.

## [3.32.0] — 2026-12-31

- The first sleep of the day compares the being's skills with the repository of skills, with no model ([docs](docs/sleep-skills.md)).
  If they differ, the report says it with the exact orders of the installer, and the being decides one by one: bring, keep, share,
  or not for it. The next report says what it did and why. A comparison that fails or gets stuck is said and holds no sleep.
  Nothing runs until `sueno.json` has its `skills` block.
- A run of the sleep can no longer take the turn from a close of the day that is just beginning.

## [3.31.0] — 2026-12-31

- The day is closed in one chain ([docs](docs/day-close.md)): when the first sleep of the day ends, the silence watcher asks for
  the exchange with the other bodies, then the backup, and then one file that says that the day is closed and what each step did.
  Without a sleep it asks at 17:00 UTC. An exchange that fails is said and does not hold the backup; without a verified copy of
  what the day wrote there is no file. Nothing changes until `sueno.json` has its `day` block.

## [3.30.0] — 2026-12-31

- The bodies of one being keep up to date by themselves (`we_exchange.py`, `dmk-we-exchange.timer`,
  [docs](docs/we-exchange.md)). Once a day each body brings what is new from the others and writes it, with the body that
  lived it and its date: the signed events with daimon-matrix's `sync peer-pull`, then the memory with `same_being_sync.py`,
  until there is no more. What both changed stays in its two versions. It uses no model and does not depend on the sleep.
  Skills, instructions and settings are not applied. Nothing runs until `we.json` is written and the timer enabled.
- The alerts tell when a body has had no whole exchange with another for seven days. A try that fails is only in the journal.
- An exchange tells a refusal from a body that does not answer: it waits for a body that restarts to apply its being's new
  signed list of bodies, and a body that was retired asks nothing more. The alerts tell at once a retirement, and a change
  of that list that could not be applied.
- `same_being_sync.py serve` answers one page of a memory over a pipe, read-only.
- A memory that was restored gets back, in the same record, the later versions it had given to another body; if it was changed
  again since, both versions stay. Before, `same_being_sync.py apply` refused them.

## [3.29.0] — 2026-12-30

- The silence watcher tells, through the alerts, when a person wrote and no sleep has ended after it for three days, or before
  if by then that turn is about to leave what the harvest can ask. Until now nothing did: every other notice of the harvest is
  worked out by a sleep. Under STOP only the second counts. An interrupted or stopped sleep does not close it, a store that
  cannot be read does not hide it, and a being to whom nobody writes is told nothing.
- Before the first sleep that ends, the oldest turn the watcher sees counts. A being that has just moved is usually told at
  once, and that closes with its first sleep that ends.
- A turn that no sleep followed starts one also when it is older than the watcher's 14 days.
- The date of the watcher's first check is kept from that check. The fallback, where it is on, counts from it until a sleep ends.

## [3.28.0] — 2026-12-30

- One that moved asleep (`asleep` in `sueno.json`) wakes only by a turn that its core has since then, whatever it came from.
  Until now the harvest's profile naming it was enough, and it could be asked with nobody having written to it. The sleep,
  its report and the recovery follow the same rule, read each time from the core. One whose core cannot be read is not
  asked, and is listed by itself (`asleep_unknown`). What it lived before it moved is always read by hand.
- A question that an earlier release left about what a Topic lived before it moved asleep is not sent again: it expires as any
  other that is refused, and its notice says that nothing failed.
- The report of a night names the ones that woke and that nobody enrolled, also when no person wrote to them.
- `sueno_watch.py rules` says which rule the installed release follows: `"asleep": "woke-by-turn/v1"`.
- `harvest_recovery.py status` names both readers of a conversation that has parts for each.

## [3.27.0] — 2026-12-30

- The conversations that moved to the new core with nobody writing to them (`asleep` in `sueno.json`) are named by
  themselves: in `harvest_recovery.py export` and `status`, with how many parts of each are read, and in the report of a
  night, no longer among the Topics that have no path. No sleep asks one until something comes to it, and then only from
  its first turn in the core. What it lived before is read by hand, as of any conversation of the old store.

## [3.26.1] — 2026-12-29

- An answer that its provider stopped does not count as read, also when Claude Code went on by itself and ended with an empty
  one: the part waits. The reader tells Claude Code not to ask a second time after that.
- An answer whose turn the core says was stopped before its end (`stopped_early`: a limit, a refusal, a deadline) is not
  accepted, whatever it says: neither about a part of the recovery, whose text stays, nor about what a Topic lives. It
  counts as an answer that is not usable, and its turns are asked about again.

## [3.26.0] — 2026-12-29

- No sleep calls a model for the recovery any more. The parts that no Topic answers for are read by hand, one at a time:
  `harvest_recovery.py read` asks about one part, in one turn, says whether its answer is saved, how the program ended and what its provider
  said of use, and ends. A part with an earlier turn is not asked again without `--ask-again`; `--save` saves
  what that turn left, with no model, and nothing deletes the files of the turns. The report of a night
  says how many parts are left, and the `recovery` alert is gone. A Topic that is asked today still answers for its own.
- The reader is a body of the same being, in the harness in which it lives today, and no longer always Codex: the one
  of most of the conversations that the harvest profile names. Codex reads as before. Claude reads with the program, model and account of
  the being's own Claude adapter, through its pool of seats or a proxy on the same machine that guarantees not to change it.
  Each memory still says who lived it and who read it.

## [3.25.1] — 2026-12-28

- A store that the silence watcher cannot read for an hour is told through the alerts, by its configured name.
  It held every sleep, or the one in progress, and nobody was told. It closes when the store can be read again.
- A Topic that changed of harness to Antigravity has its native transcript located: its state directory is in the
  entry's `adapters`, and only `adapter`, the one it began with, was read. The report said "not found".

## [3.25.0] — 2026-12-27

- Recovery, off without its `recovery` block in `sueno.json`: what a being lived before its Topics were asked is
  read once, from what the person and the daimon wrote to each other. `harvest_recovery.py export` makes the
  parts, read-only. A Topic that is asked today answers for itself, in an ordinary place; the sleep reads the
  others, at most three parts each night, apart from its questions, and stops at the first refusal. Only an answer
  about a part counts against it; a lane that stops in two sleeps running is one alert. No text is
  deleted before it was read; `harvest_recovery.py again` puts back what was left out.
  Accepting, comparing, writing and telling are the same as ever. Each item says, by its own events, which
  body lived it, who said it and who read and wrote it, or that it is not known and what it could be. Only the
  chats that `chats` names are read, of a store that says it is this being's, and only what the person could see.
  `not_harvested` in `sueno.json` names what is not to be read or remembered; it deletes nothing. The permission is
  asked once for each of the two effects, beside it: giving text to a reader, and writing a memory.
- A bounded native turn takes an optional `send`, which does the one call that lets its attempt go to the provider. Requests,
  transport and responses are the same, so pending work of v3.12.4 to v3.24.1 goes on.
- `consolidate --apply --drop` also gives up an item that can never be applied, not only a possible duplicate.
- The check of manual embedding receivers gives each read 25 seconds and each receiver 110, enough for all
  its reads. With 12 and 42, a loaded host was reported as an unavailable memory.

## [3.24.1] — 2026-12-27

- A Topic that came from another engine keeps what it was asked. Its session is named `~seeded-<n>`, and the
  harvest took that name for no conversation: once its answer was accepted, all its turns counted as never
  asked about, it went ahead of the others in every sleep, and its next session was asked the same again.
- The first question to a new session of a Topic says how many turns an ended session lived that nobody asked
  about, and until when, to be read with the `history` tool. They counted as asked, and no one held them.

## [3.24.0] — 2026-12-24

- The sleep writes by itself what it collects, with `"consolidate_in_sleep": true` in `sueno.json`. It is
  the owner's own `consolidate --apply`, with STOP and the human's return checked before every item, and it
  writes each item once however often it is cut or run again. Without the key nothing changes.
- The night report says what was learned: Topic, from when to when, body, title and record UID, whoever
  applied it. It also names each item that was not applied and each Topic that was not asked, with why.
- A sleep can ask up to three Topics, one question each: `max_requests_per_sleep` in `sueno.json` and
  `max_sessions_per_night` in the profile, 1 to 3, the smaller one holds.
- One order, in place of "asked longest ago goes first": the Topic whose oldest unasked turn has waited
  longest, in whole days, then the one with most unasked turns. A turn that a question covered with no
  answer waits since that question.
- No turn leaves the lookback without a question or a notice. A Topic is told 7 days before, in the report
  and by an alert, and the edge moves only over what was told, also after a long time with no sleep. What a Topic lived before the first sleep that saw it is not
  asked, and the report says so once.
- A refused admission holds its own Topic and no longer writes STOP for all. STOP stays for an engine-flag
  command, `owner` or `admit`, that fails for every conversation it was called for.
- `consolidate --apply` and a sleep never write at the same time, and a memory writer that hangs is ended
  after 120 seconds as a failure of its one item.
- Before going back to v3.23.0, set `max_sessions_per_night` to 1: it refuses any other value.

## [3.23.0] — 2026-12-24

- A Topic that moved to the new core is asked only about what it lived there. The first question of a
  session started `initial_lookback_days` ago, which could be before the move or inside what an earlier
  session had answered, and the same memory could be written twice. The question now says that nothing
  from before its start is asked, and the night report says it for a first question.
- The Topic asked longest ago goes first, and one never asked before any other; the date is the
  question's, not its answer's. With one question per sleep, the busiest Topic was asked every time and a
  quiet one could wait without end; after `initial_lookback_days` its first turns were left out with
  nothing said.
- A possible duplicate no longer only gets a note when it is in the answer to a session's first question:
  it is held before the write, and the rest of the answer goes on. `consolidate --apply` decides with
  `--write` or `--drop` and the item's `<request>#<item>`. The night report lists it; after 7 days with no
  decision it is not written, and that is told once, if a record in memory still resembles it: if none does
  it may be the only copy, and it stays for `consolidate --apply`. In every other answer the note still changes nothing.
  An item is taken as already written only when the record of its source event holds that item in its first
  revision; with other content it stays pending and is told. `add-text --once --check` asks that without writing.
  Before going back to v3.22.0, decide on the ones held: that release does not know the hold and writes them.

## [3.22.0] — 2026-12-24

- The sleep collects by itself, with the owner's own reader, what earlier sleeps asked. An answer
  that reader refuses is not collected and moves no cursor (`collect` answers `invalid`, exit 4).
  Writing to the memory stays by hand.
- A harvest request no longer holds the others' place for ever (#170). One without a usable answer
  expires by itself: at once when its answer is invalid, otherwise in the `expire_after_sleeps`-th
  later sleep that finds none (default 2). Another conversation is asked in its place.
- An answer that arrives after the expiry is collected by the next sleep, before it plans, and its
  range is not asked again. A conversation is asked again only once its core is done with the expired
  question; until then that is told, also when a person expired it.
- `collect` reads the answer of a question whose first turn was withdrawn; it waited for ever.
- An answer file that cannot be read no longer stops the sleep or `consolidate`: it is told, left as
  it is, and the others go on.
- Harvest notices, through the capture worker's alerts (`alerts_worker_profile` in `sueno.json`):
  a request that waits, one that expired by itself, an answer collected and not applied, and an
  answer file that cannot be read. Each
  closes when its reason ends. An observer pinned to an earlier release still reads them, under
  codes it knows.
- The night report's coverage counts the Topics from which an accepted answer arrived, with its
  date, instead of those the profile names. Every sleep writes its section, also one that only
  resumes a request.
- Upgrading from v3.21.0: add `alerts_worker_profile` to `sueno.json` in the same step. Without it
  the sleep works and its report says that nothing was told. Going back to v3.21.0: list first what
  was collected and not applied (`consolidate` without `--apply`), because v3.21.0 never tells it,
  and close the harvest's open notices. v3.21.0 ignores the new fields; it does not read expired
  requests, so a late answer is then collected only by hand.

## [3.21.0] — 2026-12-23

- The Sueño night report states the real coverage in one line: how many of the Topics with
  human turns in the last 24 hours have an automatic memory path (the conversations the harvest
  names), which ones, and which have none. It is derived read-only from the watched core entries
  and the Gateway store, and it never holds the night.
- A capture batch is stopped only when it makes no progress: the consultation steps it has saved,
  compared at the start of each cycle with the start of the previous one. A healthy batch that
  needs several runs no longer raises `capture_stopped`. A batch has a total limit of 64 answered
  consultation steps across all its attempts, each answer counted once (eight full runs; the most
  any processed batch used was 26); reaching it, even on a run's last step,
  alerts in the same cycle and offers `set-aside`. The three causes are corrections spent and the
  step limit (same cycle) and a cycle without new steps (start of the next, naming how it ended).
- `capture_pause` (worker profile: `reason`, `hand_over`) pauses capture between batches while
  organization, index, backup and triage keep running. A batch that has begun finishes first.
  Capture reports `idle`/`capture_paused` with the unprocessed range and count, opens no cycle
  and no alert, and the night report says what stays and to whom. Removing the field resumes.
- Upgrading from v3.20.0 reads its state as it is; a head recorded by v3.20.0 has no step count,
  and its first cycle on v3.21.0 sets that baseline without alerting. Going back to v3.20.0:
  remove `capture_pause` from the worker profile first (v3.20.0 refuses a profile with a field it
  does not know); v3.20.0 reads the head's step count and ending, and then has no total step
  limit again.

## [3.20.0] — 2026-12-23

- Capture titles follow the harvest's rule: a title names the knowledge in the author's words and
  need not be a quotation of the sources. One check, `dmk_scope.title_hold`, judges the worker's
  selection, the ledger and the harvest. An add naming a missing shelf is a correction instead of
  a crash in the writer.
- Capture identity is decided by the writer on the evidence in its final form: a record whose
  quoted evidence equals a current record's is refused, naming it; the way out is revising it.
  Title, key and how a source was named are not identity: `memory:<id>` and `memory:<UID>` of a
  read original resolve to one name where a selection enters.
- A capture batch that does not move stays where it is and is seen: every new head batch is
  recorded with its cycles before it is worked on, including later batches of the same cycle; the
  `capture_stopped` alert goes out in the same cycle when corrections run out or a state file
  cannot be read, and at the start of the second cycle with the same head for any other cause,
  with the batch, a safe reason and the operation that works from that state (also in the Alerts
  projection's summary and action), and withdraws when the head moves. The alert, the worker
  status and the night report show one record derived from the current head. `memory_runtime.py
  set-aside` sets the head batch aside from any state without reading its original (including a
  batch begun by another version, which the version switch names), answers recorded, not
  recorded or unknown, and says that what it sets aside cannot be reconsidered with a command
  today; its record keeps the original's reference, fingerprints and reason. Unknown is not
  absent: a worker or set-aside state file that cannot be read stops capture in place with an
  alert naming it, never read as "none". A decided batch whose sources cannot be restored now
  finishes. A malformed lookup envelope is a correction; each lookup request is judged once by its
  reader. A final record without `kind` or `why_durable` is a correction, not a partial write.
  Every worker and set-aside state file is read by one reader, `state_files.read_state`, which
  returns ABSENT only for a missing file and otherwise a value validated as that file's shape,
  nested objects included (a set-aside mark is exactly a non-empty note and a positive time);
  anything else stops capture in place. A source scan test keeps state reads inside it.
  A batch with a confirmed set-aside mark is only ever decided as omitted: anything else at the
  writer stops capture in place without writing, and the reader refuses a batch file whose mark,
  proposal and decision disagree. The version switch refuses while a marked batch is undecided
  and says to let this version's worker finish it.
- Retired: `repair_selection_response.py`, `repair_selection_titles.py`,
  `repair_selection_shape.py`, `portable_producer.reconcile_failed_title`,
  `portable_producer.reprepare_pending` and the trial's `--reprepare-reason`. The title rule,
  corrections and `set-aside` reach every state they repaired, including those an older version
  leaves; a stopped batch is set aside, and cannot be reconsidered with a command today.
- Upgrading from v3.19.1 reads its state as it is (pending and complete batches). Going back to
  v3.19.1 is safe only while no batch is set aside: v3.19.1 does not know the mark.

- Sleep triage no longer stays blocked after a refusal that certainly did no work and passes by
  itself (rate limited, pool unavailable, unreachable socket): the next ordinary run sends it
  again, at most once per run and not before a known reset time. Both retained dispatches
  (`dispatch.json`, `context-dispatch.json`) follow the rule. Repeated temporary refusals are kept
  as a count and the latest per request, outside the rejection limit. The status tells the host's
  own `daily_cap` (renewed at 00:00 UTC) apart from a provider limit and shows `retry_after`.
  Invalid requests and uncertain effects still need a decision.

## [3.19.1] — 2026-12-22

- Harvested DMK records get a title that says what the memory is about: the item's own optional
  `title` (asked for in the harvest question), or its text's first sentence cut at a word near
  90 characters. Session and request stay in the provenance.
- `memoryctl add-text --once`: one record per `source_event_id`, decided by an exact lookup in
  the writer's transaction against the record's first revision; titles may repeat. The harvest
  writes with it, so a retry after a lost checkpoint acknowledges its own write even after a
  later title or content correction. `--create-only` is unchanged. Harvest values are passed as
  `--option=value` (a title may start with `-`), a failing item no longer stops the others, and
  the effect reports the title really stored. The event is found as the record carries it now
  or as its first revision carried it, so an `update` that changed it does not duplicate (known
  limit: #154). Control characters are removed when an answer is accepted, and any failure to
  start or run the writer holds only that item.
- The worker's start waits up to 60 s for its writer locks, so a health probe briefly holding the
  producer lock no longer loses the run (#152). `select` still refuses at once.

## [3.19.0] — 2026-12-22 (also covers 3.15.0 to 3.18.1)

- DMK's scope governs every automatic writer (`scripts/dmk_scope.py`, docs/session-harvest.md).
  The worker wrote project detail because the scope had reached only the harvest.
  - One `SCOPE` text, used by the harvest, the worker's capture and organization, and sleep
    triage. One admission check, `CaptureLedger.assess` via `dmk_scope.admit_record`. Records
    declare `kind` and `why_durable`.
  - A record outside the scope, or with no declaration, is reported (`held`, `held_from_dmk`)
    and never written. **Behaviour change:** ledger callers that declare no scope have their
    records reported, not written.
  - Holds are recorded against the exact input they judged and reported once, including after a
    restart.
  - Each written field is checked on its own (an update's effective title, the summary, the raw
    text). Only a raw text the capture quoted from sources is exempt.
  - Keys are checked before filtering. Validation is pure. Capture merges records only among
    admitted ones.
  - Retries reuse the saved requests, organization application and capture decision.
- **Versions change only at rest** (docs/version-switch.md). Work is finished by the version
  that began it. `dmk_release.py select` (`--check` to only check) runs a read-only check in
  both directions for every worker profile, found from each user service's effective command as
  the service manager reports it (refusing if that cannot be asked or a worker's profile cannot be
  resolved). It holds the workers' writer locks from discovery through the switch, and refuses
  if a writer is running; writers outside those locks are the operator's to stop. Only a proven
  absence counts as nothing: it refuses while work is pending, when a job, cursor or file is
  present but unreadable, malformed or unexplained (cursors by the writers' own readers), and
  when pool and state directory do not match. Database and inbox are opened read-only by escaped
  URI, reading through the WAL; no database content, job or cursor changes (SQLite's own -wal
  and -shm may appear). The refusal names a compatible finisher and its ordinary run, and claims
  no origin it cannot know. The worker refuses,
  with the same check, to start on work another version began. Repair of work no version can
  finish is deferred (#150).
- Tests remove only their own session's temporary tree.

- Harvest follow-up (SabioAstra's non-blocking notes on #145):
  - Keyed log lines (experiment log, project notes) escape every line
    boundary `str.splitlines` breaks on, not only CR and LF: VT, FF, FS, GS,
    RS, NEL, U+2028 and U+2029 too. A replay of such an item is acknowledged,
    not held as divergent.
  - `already_in` refuses the nil UUID; such an item stays out of DMK as a
    project note.
- Sueño, the sleep component, ships with DMK (`scripts/sueno_watch.py`,
  `scripts/harvest_sueno.py`, `templates/systemd/dmk-sueno-watch.{service,timer}`,
  `templates/systemd/dmk-harvest-sueno.service`, `templates/sueno.json.example`,
  docs/sueno.md). The units run the selected release (`runtime/current`); there
  is no separate copy. Its scope is the first half of the sleep: silence, one
  wake, one request, one admission. Collect and consolidate stay the owner's,
  run by hand (SabioFable's rumbo on #143).
  - One record per request: session_harvest's. Sueño keeps no per-request
    state, and has no reconcile and no adoption.
  - `plan(..., wake=)` records the wake that created the request, and `claim`
    records a wake that resumes one. `wake_requests` gives the wake's budget,
    and a request with no origin wake is never admitted.
  - The admission is idempotent: the engine-flag journal is UNIQUE on
    conversation and dedup, and the core deduplicates originals by
    conversation and key.
  - Every effect is create-only, keyed `<request>#<item>`: pool records,
    experiment-log lines (now keyed) and proposal files. A retry acknowledges
    only its own write.
  - `settle_accepted` completes an acceptance interrupted between the answer
    and the cursor.
  - `consolidate(before_effect=...)` checks before each pool write. The
    hand-run `consolidate --apply` on a live profile requires
    `--sueno-config` (optionally `--stop-file`). It checks STOP and the
    human's return (the watcher's `human_since`) before every effect, and a
    halt exits 4. **Breaking** for a live `consolidate --apply` run without
    it: it now exits 2. `--stop-file` adds a marker; it never replaces
    sueno.json's STOP. The human's-return window opens on command entry.
  - STOP is the last check before every effect, after every read (Sueño's
    admission and resume, and the hand-run apply).
  - An accepted answer never holds a wake: `night` settles saved answers
    before counting its budget, and a repeated `collect` of the same answer
    completes the cursor and keeps the original record.
  - Experiment-log entries are one line (backslash, CR and LF escaped), so a
    replay of a multi-line item is acknowledged, not held as divergent.
  - `session_harvest.py` runs under `python -I` (it adds its own directory
    for its sibling modules).
  - `parse_answer` refuses a block that is not an object.
  - STOP and the human's return are checked before every effect, the watcher
    spends no wake while STOP is present, and `check --dry-run` writes
    nothing.
- The harvest keeps DMK for what is transversal (the owner's decisions of
  2026-12-22; docs/session-harvest.md, "What goes to DMK", the single
  statement of the boundary).
  - Questionnaire: the kinds are now `milestone`, `first_idea` (with its
    `context`), `people`, `lesson` and `experience`. Each `dmk` item must
    carry a `why_durable` line, and the answerer applies a plain test.
    Project decisions, state, commands, routes and traps are kind and
    destination `project`.
  - The answering Topic judges redundancy: it checks `dmk_recall`, leaves out
    what memory holds, and declares `already_in` (new field, a record UID;
    anything else keeps the item out of DMK as a project note) or `corrects`.
    The script drops or holds nothing for being similar; `consolidate --apply`
    only notes `possible duplicate of <UID>` in its output.
  - The new `project` destination never writes to DMK. It lists the item,
    with every field it carried, under its Topic in `project-notes/` and in
    the night report. Each line is create-only, keyed
    `[harvest <request>#<item>]`, with every field on that one line.
  - Consolidation guards: a `dmk` item that has no `why_durable`, is a
    `first_idea` without `context`, or has any written field (`text`,
    `context`, `corrects`, `why_durable`) dominated by paths, commands,
    references or hashes (deterministic, documented thresholds) becomes a
    `project` note.
  - Older answers: `practice` and `mistake` map to `lesson`, and
    `operational` maps to `project`.
  - The harvest turn also brings the Topic's project record up to date (the
    owner's decision of 2026-12-22). The Topic updates it with its own tools
    and lists `project_updates` (`where`, `what`, `items`) or "nothing to
    update". The answer record and the night report keep them verbatim, and
    the report flags a `project` item no update names (including a `dmk`
    item the boundary routed to a project note) as "project item not
    filed". A malformed `project_updates` is treated as absent and flagged
    ("project_updates malformed: <reason>"); the answer's items still go
    through. The script never writes project files.

- `scripts/dmk` (and its `hmk` alias) fixes runtime, workspace and pool on
  entry and refuses what it used to interpret. Before this, a workspace `.env`
  could replace the pool its caller chose (a write handed pool A's database
  landed in pool B), and relative or `~` paths meant different places from
  different directories.
  - Runtime: the scripts beside the launcher, resolved before any `cd`. A
    script is named, not given as a path.
  - Workspace and pool paths must be absolute. A relative path, a literal `~`
    or an unrendered `{{WORKSPACE_ROOT}}` is refused with exit 2. **Breaking**
    for a workspace whose `.env` or caller used relative pool paths: write
    them as absolute paths.
  - The workspace `.env` is read as literal `KEY=value` data and never
    executed. **Breaking** for a `.env` that relied on shell expansion
    (`$VAR`, `$(…)`, `~`) or double quotes in a path value: those are refused.
    Other settings pass through exactly as written, in the script's
    environment only, never on a command line. A bare path value with a
    blank or a `#` is refused (comments go on their own lines; a path with
    those characters goes in single quotes). The file cannot set `PATH`,
    `HOME`, `IFS`, `ENV`, `BASH_ENV`, `SHELL`, `CDPATH`, `LD_*`, `DYLD_*` or
    `PYTHON*`; the interpreter is the caller's `python3`, fixed on entry.
  - The pool is the caller's when it names one, else the `.env`'s. The `.env`
    never moves the workspace. A base alone means its `library.db`; a
    database or vault without a base, two bases or two databases are refused.
  - Every pool variable is set to the one resolved pool, so writing,
    verifying and clearing agree. `embed_clear.py` and `embed_verify.py` no
    longer guess `agent-memory/library.db` under the working directory; they
    need a named, absolute pool.
  - `.env.template` writes every rendered path in single quotes, so a
    workspace under a directory with a blank, a tab or a `#` in its path
    bootstraps into a `.env` the launcher accepts. An existing `.env` in such
    a directory needs its path values quoted in place. `bootstrap_agent.py`
    refuses a workspace path with a quote, `$`, a backquote, `{{`/`}}` or a
    line break instead of rendering a workspace the launcher would refuse.
- One selected runtime per host. `dmk_release.py select <tag>` points
  `runtime/current` at a verified installed tag and keeps the one it replaced
  as `runtime/previous`. `dmk_release.py selection`, which printed a systemd
  drop-in per release, is removed: stacked drop-ins were how one host came to
  run five runtimes at once.
- `scripts/dmk_host.py`: a host's own values live in one `dmk.host/v1`
  document. `render` writes each unit from it, naming `runtime/current`;
  `census` counts, without a model, the runtime each consumer resolves to
  through its own path and the files that define it, for the daily signal. A
  selection that is not installed, a separate selector and an unresolvable
  path are never healthy ([releases](docs/releases.md)).
- Session harvest ingest on the core ingress `harvest` path, under the
  arbiter's conditions on the split of #138:
  - `ingress` prints a pending request's core ingress item: conversation,
    dedup `harvest:<request>`, and payload `{module: harvest, dedup, text}`
    (DaimonApp #1878).
  - `collect` reads the answer from the Topic's core record, read-only, and
    counts every linked turn. It is pending while any turn is unfinished. It
    accepts exactly one completed turn in the request's conversation that
    carries only the harvest original (exclusive coverage: a mixed
    harvest/alert answer is held), with internal deliveries covering only
    that original.
  - The harness comes only from that turn's session. `--answering-harness`
    is gone; a text-only `ingest` names no body.
  - Only the turn's own final reply is recorded. Every delivery must cover
    exactly the question at its internal return address, and only one
    complete, uniquely numbered set of published `answer` parts supplies the
    text. Notices are skipped. Uncovered (draft or interim) deliveries,
    progress, files and late texts hold the answer (#140 review).
  - The pool is resolved once, at acceptance, by the reader's binding
    validation (absolute, unique databases). A relative retained pool is held
    before any write or retry lookup (#140 review).
  - Every path input (`PATH_INPUTS`: CLI, profile, entry.json, binding and
    harvest state) is refused unless absolute, by one rule (`absolute_path`,
    as in #142). Relative, `.`, `~`, `~user` and empty values are refused,
    with exit 2, before use; nothing is expanded or resolved. Transcript roots
    no longer default to the home directory or the environment. The whole
    internal return address (surface, requested conversation, no message)
    must match (#140 review r2).
- The dmk writer is the bound runtime's `memoryctl.py`, called directly
  (`routing.dmk.memoryctl`), with the binding's pool in `HMK_DB_PATH` and
  `HMK_AGENT_MEMORY_BASE`. `routing.dmk.command` (a workspace wrapper that
  can source another pool's `.env`) is not accepted. A test proves this with
  two real pools.
- A retry after a lost checkpoint compares every supplied provenance field,
  `reported_at` included, and requires that no other field is present.
- The labels registry is validated by daimon-matrix `validate_registry`'s
  rules (exactly `schema`, `beings`, `overrides`). A registry with overrides
  derives no label.
- The harvest no longer reads the Gateway (rumbo on #140). The
  `gateway-sqlite` inventory, the effective-target receiver, selectors,
  `destinations` (and `destinations.json`), title exclusions, the sleep-topic
  title and the `requests` command are removed, and their keys are refused
  when the profile loads. Old-engine Topics (decided 2026-12-22: they wait
  until they move) are no longer listed in the night report. A turn that only
  answered a harvest question is not new work.
- `ingress`, `collect` and `consolidate` take the plan's eligibility decision
  again from current data before use. A request that is no longer eligible
  stays pending with its reason (`ingress` exits 4) and is never admitted or
  redirected; a kept answer is held until it is eligible again. Scalar
  `transcript_roots` are refused at load.
- Eligibility is declared; sessions only answer (SabioFable's rumbo on
  eligibility, #140).
  - The profile names entry + conversation pairs. What is not named is
    neither asked nor read.
  - `exclude_conversations` and `exclude_entries` are retired. A profile
    with them, or with an entry that has no conversation key, is refused
    with a message saying how to write it.
  - `decide` takes one pair and decides it from that pair's own declarations
    only, each an exact equality: its entry.json is readable and the
    owner's, its `conversation.id` is exactly the pair key, its own store
    has that conversation's record with that `id` and `arbiter: false`, and
    the flag store its own entry.json names says `new` for the key. Absent,
    empty, padded, other-format or other-type values hold. Nothing another
    entry declares can hold or release a pair; a broken entry holds only its
    own pair. The same decision holds the pair in `plan`, `ingress`,
    `collect` and `consolidate`. The inventory-level `flag_store` is retired.
  - `decide` never raises. A path in a pair's own entry.json that is not
    absolute (`dir`, `flag_store`, an adapter `--state-dir`) holds that pair
    as `path_rejected:<field>`, and any other error reading the pair's own
    data holds it as `unreadable`; the other pairs are still asked, answered
    and written. Before this, one such value on CoreClaude stopped `plan`
    and `consolidate` for every pair (CoreCodex wrote 0 rows). Invalid
    shared inputs (the profile, its entry paths, state and pool) still stop
    the command with exit 2.
  - "No session to answer yet" is a state after the decision. `plan` and
    `collect` decode only the named pair's conversation, filtered in the
    query.
  - Consolidation validates one file list, one file at a time.
  - Follow-up (owned by Rewrite): the night report should count the being's
    existing entries that are not named. That needs a registry of a being's
    entries, which does not exist yet; one source of a being's Topics should
    also produce the pair list before Integradora.
  - Follow-up (outside this change): core health should warn when two
    entries declare the same home.
- One SQLite opener (`open_core_readonly`, a `Path.as_uri()` URI) reads core
  and engine flag stores; transcript roots are `glob.escape`d and used
  literally. `%`, `?`, `#`, `[...]` and spaces in a name are ordinary: tests
  name each store, flag store, transcript root, entry, profile, binding and
  registry `a%20b`, `a?b`, `a#b` and `a[1]b`, with the misread name beside it.

## [3.14.0] — 2026-12-22

- Session harvest is **dry-run only in code** in this release (arbiter split
  of #138). `plan` refuses a `live` profile. `requests`, `ingest` and
  `consolidate --apply` are refused (exit 3) before anything is read or
  written. No profile key, flag or option re-enables them; `expire`,
  `status` and a dry `consolidate` still work, to reconcile questions an
  earlier release left pending. The new-core inventory below is therefore
  dry-run only. Harvest ingest returns in its own release, on the core
  ingress `harvest` routine path. The attributed writer of this release is
  the native create-only add and the UID-conditional update (#136), used by
  DaimonApp's `dmk_curate` route; it calls `memoryctl.py` directly with the
  binding's database and never goes through `scripts/dmk`.
- Session harvest: a numeric topic override with thousands of leading zeroes
  (`t000…2`) no longer raises Python's integer-digit `ValueError`; sign and
  redundant zeroes are removed and significant digits bounded before
  conversion. `docs/session-harvest.md` distinguishes a withheld `dry-run`
  replan from a live pending request (review round 5 on #137).
- Session harvest: a `core-entries` inventory source reads the owner's
  new-core conversations (`entry.json`, `core.sqlite` opened read-only or
  immutable, and the adapter's native Claude, Codex or Antigravity
  transcript). `inventory` may now be a list, so one profile covers the
  Gateway store and any number of entries. A missing entry (one not created
  yet) is a note, not a failure. Core sessions use string keys
  (`core:<entry>:<session>`); Gateway profiles are unchanged. `parse_time`
  also accepts the Gateway's `@<unix seconds>` timestamps (the 2026-12-13 host
  hotfix). AlterMundi/DaimonApp#1828.
  Each destination is resolved once across sources and aliases (title,
  selector, conversation key): exclusions apply everywhere, the engine flag
  picks between a Gateway topic and the core conversation that replaced it,
  and an unresolved duplicate is deferred. A store with an incomplete
  `-wal`/`-shm` pair and an entry of the wrong JSON shape are skipped with a
  note. A pending request is kept until answered or `expire`d (its late answer
  is still accepted), and `requests` revalidates a saved plan against the
  current profile before emitting anything.
  Selectors are resolved with the receiving Gateway's rules (`/self#`/`#`
  prefixes, `general`, `tN`, configured names before whole titles; optional
  profile `destinations` block). Exclusions apply to the resolved
  conversation, and unresolved, ambiguous or conflicting selectors are
  deferred. The engine flag decides ownership even for a single candidate.
  A pending request records its conversation and turn range, and blocks new
  questions to that conversation from any source. `destinations.json` keeps
  registered conversations and arbiter exclusions held while an entry is
  unreadable or removed. A renewed request after `expire` gets a distinct
  stable ID. An out-of-range core turn time only skips its entry.
  Effective targets are read from the receiving Gateway's store the way the
  Gateway builds them: configured targets, enrollments, owned topics,
  discovery, owner titles and topic-catalog display titles. Each session is
  addressed as `general` or by its confirmed `tN` target, and a name that
  cannot be bound to its conversation is held. Ownership fails closed: a
  missing owner row means the old engine, an unavailable flag store holds
  everything, and a core question needs flag proof. Owned entries without a
  readable session keep their conversation and flag store. Legacy pending
  mappings persist in `destinations.json`, and unmapped records stay listed.
  Expired requests keep their range, snapshotted or recovered from the night
  plan, or explicitly marked unavailable. A new request ID is never one of a
  retained expired or answered request.
  A configured `selector` is now only a constraint: the controller call
  carries the canonical `general` or ASCII `tN`, and a saved plan whose
  selector is not canonical is withheld until a new plan. Topic numbers use
  the Gateway's signed ASCII i64 grammar everywhere, exclusions included, and
  the whole-title rule counts bytes and Unicode control characters like the
  Gateway. A legacy pending mapping learned while `requests` revalidates is
  persisted. A flag-store disagreement holds only that conversation.
- `memoryctl add-text --create-only` (`create_text()`) creates a record only
  when its shelf holds no record of that title. The check, the insert and the
  read of the new record's `record_uid` and revision share one `BEGIN
  IMMEDIATE` transaction, and the command prints that committed receipt. A
  title already present, including one committed by a concurrent writer, is a
  `native record conflict` and changes nothing. Plain `add-text` keeps
  replacing a record of the same title, as before.
- `memoryctl update --record-uid UID` (`update_chapter(record_uid=...)`)
  resolves the record by its immutable UID inside the writer's transaction and
  compares it there together with `--if-revision`. A UID with no current
  record, or an `--id` that is no longer that record's row, is a `native record
  conflict` and changes nothing. Before, a caller that resolved a UID to an
  integer row id before the write could change another record that SQLite gave
  the same row id after a delete.

## [3.13.0] — 2026-12-20

- Paired Codex originals: the Gateway appends its own blocks after the exact
  original in a native Codex input, a `[Controller access for this execution]`
  note and, for an original with files, `[Retained original file attachments]`.
  `paired_sleep.gateway_original` and committed voice inputs now accept exactly
  those appended blocks after the unchanged original. Before, every such input
  was dropped before triage (55 of 176 originals of one receiving body's
  general conversation, which left whole captured turns as `no_dialogue`).
  The human text still comes only from the retained original.
- Claude-served contextual packets: a `[Device-reported conversational context]`
  reference followed by `[Current input]` inside `[paired-human text]` is
  recognized as the transcript receipt of the exact original. Before, such an
  original blocked the run with `observation_unreadable`.
- `paired_sleep.py enroll-history --profile ... --reason '...'` selects the
  enrolled conversation's own history before its forward boundary, from a
  separate state directory named by the profile's `history_of`. A new inbox
  starts after the session header and ends at the exact byte where the live
  inbox's forward capture began (`forward_capture.activate(...,
  history_through=...)`, CLI `--history-through`), so nothing is captured
  twice. Its runs ignore turns after that boundary, refuse Avatar and Telegram
  feeds, and use the same resolver, review and backup contracts. The live
  paired source is unchanged.
- An optional paired profile `triage_steps` (1–32) sets the pages per run.

## [3.12.5] — 2026-12-19

- `memory_runtime.py run` writes one closed outcome line to stderr after its
  stdout receipt, so a failed or pending unit explains itself in the service
  journal: exit meaning (`idle`, `pending`, `launch_failed`), each phase's
  state, reason code and error type, sleep triage and backup state, and
  `budget_exhausted`. A launch failure names the exception type and its
  innermost DMK code location (`file:line:function`). No exception text,
  memory content, paths, context or credentials are written. Exit codes and
  the stdout receipt are unchanged.

## [3.12.4] — 2026-12-14

- `memory_runtime.py reconcile-policy --profile ... --request ... --reason '...'`
  records an owner's explicit acceptance of a pending directory's retained model
  policy whose implementation is catalogued as request-identical but differs in
  transport or response handling. It refuses any other policy difference, a
  changed request, or an attempt with usage or output, keeps every receipt and
  reservation, and lets the runtime supersede the retained failure once under
  the current implementation. It catalogues Oliva's local build `33f9b40b…`
  (no strict-schema Codex transport, no completed-JSON repair).
- Pending policies written by v3.10.0 to v3.12.3 (`bf33aa4c…`) continue under
  this release; it changes no request, transport or response handling.

## [3.12.3] — 2026-12-14

- Forward capture no longer strands its cursor when a native turn's records
  before its `turn_context` (for example a large compaction) exceed one
  `read_budget_bytes` batch. Without progress, the read widens up to the
  binding's `max_source_bytes`; beyond it, capture reports
  `source_exceeds_capture_limit` instead of an endless `capture_deferred`.
- `paired_sleep.py review-scope-gaps --profile ... --reason '...'` explicitly
  reviews retained Codex scope gaps of unanswered turns (one closed turn, no
  `turn_context`, no reply, started at or after the current Claude selection).
  The gaps stay gaps and nothing is admitted. A chained receipt in the inbox
  `forward_gap_reviews` table and under `scope-gap-reviews/` lets the source
  report complete capture; any later gap is open again.
- `paired_sleep.py drain-capture --profile ... [--max-steps N]` performs bounded,
  model-free intake of the selected Codex and Claude sources.
- The Alerts projection maps every DMK code into the receiving contract's
  accepted `problem_code` list: `native_source_unselected` is projected as
  `observation_unreadable` with its precise summary and action, so the observer
  no longer stops at that record.

## [3.12.2] — 2026-12-14

- A Claude-served paired original is recognized when the Gateway closes its
  pasted block with attributes (`</pasted_content id="...">`) or appends its
  `[Retained original file attachments]` block directly after the text. The
  match stays exact; any other difference still blocks.

## [3.12.1] — 2026-12-14

- The Claude-served paired source follows a Claude account pool:
  `claude_source_root` may name the pool root, and each run locates a selected
  session by ID across `<slot>/config/projects/`. A session the pool moved to
  another slot is followed when the older copies are byte prefixes of the
  current one; diverging copies are refused. Transcripts are streamed up to
  512 MiB. Marked prompts may run in any workspace the paired binding already
  admits (enrolled or reselected), so a backfill spanning a Gateway workspace
  move is kept.

## [3.12.0] — 2026-12-14

- `paired_sleep.py reselect-workspace --profile ... --reason '...'` follows the same
  paired conversation (same human, native session and transcript) into a working
  directory moved by the Gateway. It re-verifies retained ranges, refuses if a turn
  in the new directory was already passed over, and appends a chained receipt to
  the inbox `forward_workspaces` table. The inbox binding and every owner hash stay
  unchanged, so capture resumes from the existing cursor.
- Paired sleep fails loudly (`native_source_unselected`) when the enrolled general
  entry runs on a native session no binding captures, instead of a caught-up
  cycle with zero pages. `paired_sleep.py select-claude` explicitly selects the
  entry's Claude-served sessions (Gateway `general_harness = "claude"`) from a
  bounded time with a retained receipt; each run then captures the paired human's
  Gateway originals that the Claude transcript received exactly, without
  duplicates and without model calls (`dmk.paired-claude-inputs/v1`).

## [3.11.1] — 2026-12-07

- The Claude pool provider accepts `"socket": "vsock:2:<port>"` so a body running in
  a virtual machine reaches the host pool-call service; incus proxy devices on VMs
  cannot carry a unix socket.

## [3.11.0] — 2026-12-07

- Sleep triage can use the host's Claude pool-call service (`claude-haiku-5-5`
  through the Claude Code subscription pool) instead of an OpenAI Decisions key:
  `"decisions": {"provider": "claude-pool", "socket": ...}` in the triage settings
  or paired profile. No credential is read for it. Same receipts and packets, with
  the packet's model recorded.
- A request the provider refused before any work (`remote_completion: rejected`)
  can be released with the explicit retry, like an HTTP rejection. An OpenAI
  request rejected over HTTP moves to the pool provider only by explicit retry of
  its retained hash. `paired_sleep.py run` accepts `--retry-request`/`--reason`.
- `sleep_memory_review.py --compare-socket` re-scores retained Decisions pages
  through the pool and reports content-free agreement per route.

## [3.10.0] — 2026-12-05

- The bounded native turn deadline is configurable as `generation.timeout_seconds`
  in the worker profile (30–600 s, default 300). It is not part of the retained
  model policy, so changing it does not strand pending work (#119).
- A native turn whose deadline expires while Codex waits to retry an attempt the
  provider already failed, with no usage, output or terminal event, is superseded
  automatically on the next run (`deadline_during_provider_scheduled_retry/v1`,
  within `terminal_retries`), instead of blocking capture on
  `dispatch_unresolved`. The retry Codex scheduled could not have been sent: the
  one-attempt allowance refuses a second physical attempt. A deadline without
  that observed evidence still waits for the owner's explicit `retry`, because
  the provider may still have been producing a billed answer.
- Model policies retained by the 2026-11-30-r2 tag and v3.8.0 to v3.9.1 continue
  under this release.

## [3.9.1] — 2026-12-05

- A capture batch left pending by v3.8.0 or the 2026-11-30 tags resumes under
  this release. v3.9.0 changed the producer fingerprint without accepting the
  previous one, so a pending batch stopped with `phase_failed`
  (`pending producer code/binding changed`) instead of continuing its navigation.

## [3.9.0] — 2026-12-05

- Capture navigation converges across resumed worker invocations. A selection
  that has dispatched lookups in three invocations asks for its final decision
  (or an explicit deferral) on the next one, so a small daily
  `navigation_steps` budget can no longer keep a batch, and every later source,
  pending for weeks. Legacy journals count their retained steps as one invocation.
- Session harvest (`scripts/session_harvest.py`, [docs](docs/session-harvest.md)):
  during the sleep window, each of the being's own Gateway conversations with new
  activity is asked once per delta what it learned that should become tribal
  knowledge. The planning is model-free. Requests are attributed to the sleep
  conversation and held until the target is idle and has capacity, under
  per-night session and quota budgets. Answers are routed with provenance:
  new DMK records (never overwrites; corrections stay as new records), skill and
  context proposals, and configured experiment logs. Secret-like values are
  withheld.

## [3.8.0] — 2026-12-03

- Releases are versioned `vX.Y.Z` tags cut from `main` by the Release workflow,
  with a reproducible runtime archive, a per-file manifest and `SHA256SUMS`.
  `scripts/dmk_release.py` installs a tag (never a branch) after verifying every
  checksum and file, stages it read-only under `runtime/<tag>`, verifies installed
  trees and prints the systemd selection without applying it. CI now runs the
  test suite and a release dry run on every pull request.
- A bounded native generation that the provider closed as failed before any
  usage or output no longer blocks its batch indefinitely. The next worker run
  records an automatic, receipt-bound decision and makes one superseding attempt
  (budget `terminal_retries`, default 1). Original receipts and reservations stay
  intact; uncertain or permanent failures still wait for the owner.
- Compare local Markdown/SQLite backends and interchange profiles, and review
  transferable Hindsight mechanisms plus the current public OpenSouls source.
  Preserve native authored learning and history independently of projections;
  no competitor deployment, universal standard or lifelong qualification is claimed.

### Durable memory foundation and foreground consolidation

- `capturectl decision-schema` exposes the structural proposal contract without
  opening a pool. Invalid record fields and link references return actionable
  errors; failed links preserve pending work and roll back the entire decision.
- The lifelong-memory review compares native imports, shared memory backends and
  interchange drafts. Published fictional model-pilot evidence includes failed
  weak-cue recall and a lost meaningful action; no completed quality comparison
  or native/competitor acceptance is claimed.
- Verified SQLite online snapshots preserve committed WAL data before schema
  changes. Bootstrap refuses an existing database; upgrade preserves acquired
  skills and overwritten pre-images. Unicode title collisions no longer merge
  distinct records.
- Native records retain stable UUIDs, searchable revision pre-images, expected-
  revision updates, explicit event/source metadata and authored summaries.
  Generic delete reads its pre-image under a writer lock. Protected projections
  retain their owning correction path.
- General recall uses neutral corpus priors, complete Unicode query cues,
  distinct episode IDs, bidirectional links and provenance-bearing packs.
  Relevance gates apply before quotas/budgets; embedding outages return qualified
  lexical fallback without provider substitution. Backfill maintains indexes and
  source-version evidence. Custom graph relations survive Obsidian projection.
- Explicit finite `capturectl` journals pending source deltas separately from
  canonical memory, with atomic decisions/cursors and replay. `consolidationctl`
  binds inferred/generated accounts to complete selected episode manifests,
  preserves episodes and exposes changed/missing support versions. No automatic
  extractor, native-memory observer, timer or session hook is installed.
- Durable selection keeps lasting meaning and world references together,
  including non-instrumental experience. Select before ingesting; transient
  project state and native harness suggestions do not enter autobiography by
  default. Model quality and receiving adoption have separate acceptance gates.

### Native-first continuity migration

- New workspaces select `hmk-memory`, explicitly disable `dialogue-handoff`, and
  disable native MEMORY.md/USER.md stores. HMK provider retrieval and librarian
  remain independent; `HMK_AGENT_MEMORY_BASE` and other provider APIs are unchanged.
- Bootstrap/upgrade no longer install, reinstall, or overwrite the standalone
  dialogue plugin. Existing plugin code, opted-in configurations and user-owned
  native files are preserved. No config rewriting, schema migration or deletion
  of historical handoff data is performed.
- `continuityctl rehydrate` now returns native session/goal guidance only, with
  `restored: false`, and no file/database reads or inference. Old flags are accepted
  as deprecated no-ops; use Hermes resume/history for dialogue and librarian or
  memoryctl for explicit durable recall. Engineering `show`/`update` are retained.
- Librarian and legacy always-context guidance, ownership policy and installation
  docs no longer make shared handoff or archived native memory authoritative. No new
  session adapter or global continuity store is introduced.
- Regression tests cover poisoned legacy paths, root-free guidance, disposable
  bootstrap/upgrade configuration preservation, real temporary SQLite retrieval,
  null recall and backend failure. Embedding computation is stubbed offline;
  these tests do not claim to verify Hermes routing or model behavior.

### Added

- `HERMES_EMBED_DEVICE` selects the device used by the local
  `sentence-transformers` backend (`cuda` by default, `cpu` for zero-VRAM
  multi-session deployments). The in-process encoder cache is device-aware.
- Provenance-safe Daimon Matrix personal-memory projection API with closed
  canonical requests/receipts, exact predecessor and checkpoint enforcement,
  idempotent create/advance/retract, deterministic scoped rebuild and explicit
  retrieval origin.
- Atomic projection schema migration, protected generic mutation/publication
  boundaries, public JSON schemas and byte-reproducible interoperability
  vectors.
- Versioned memory ownership policy and documentation assigning one
  authoritative store per artifact class.
- `export_obsidian.py` now refuses projection targets that overlap the
  authoritative LLM Wiki root.
- Tests for closed ownership mappings and projection-target isolation.
- Review-gated `publish_collective.py` adapter with closed policy, plan,
  approval, state, receipt, and tombstone contracts.
- Offline tests for dual opt-in, source ownership, private/secret rejection,
  approval binding, idempotency, drift, rollback, and revocation.
- Concrete mapping and rollout documentation for Mariano's
  collective-memory corpus/index/Atlas/discovery surfaces.

### Changed

- `hermes hmk-memory status` now accepts the dispatcher namespace like every
  other plugin subcommand instead of crashing before its read-only status
  report.
- Documentation and workspace skills now distinguish the generated HMK
  projection vault from an independently authored LLM Wiki.
- `library.db` is described as authoritative for HMK-native records and as a
  retrieval index for wiki-origin records, instead of as a universal source of
  truth.
- Secret scanning accepts a caller-selected minimum length so publication can
  scan even very short chapters while ordinary ingest preserves its existing
  tiny-content behavior.

## [3.9.0] — 2026-07-29

### Added
- **Corpus policy** (`scripts/corpus_policy.py`): file-level blocking
  (never-touch filenames/globs/name-contains) + content-level secret scan
  (structural credential patterns: private keys, API tokens, JWTs, Bearer
  headers). Activated automatically on `add_file`, `add_text`, `ingest_any`,
  and `update_chapter` content changes.
- **Selective embedding**: code (`.py`, `.js`, `.sh`, etc.) and config
  (`.yaml`, `.json`, `.toml`, etc.) files are classified at ingest time and
  excluded from embedding — semantically indexed only via FTS5.
  Backed by `embed_disabled` + `embed_disable_reason` columns on chapters.
- `memoryctl stats` now reports `embed_disabled` count and
  `embed_disabled_by_reason` breakdown.
- `embedding_candidates()` / `embed-backfill` skip `embed_disabled` chapters.
- `memoryctl add_file` blocks protected files (`.env`, `*.key`, `id_rsa*`,
  `*secret*`, etc.) with exit code 2 and a rule citation.
- `scripts/default_corpus_policy.json` — shipped default, overridable via
  `HMK_CORPUS_POLICY` env var. Fail-closed on unreadable policy files.
- `tests/test_corpus_policy.py` — 30 tests covering file blocking, secret
  scan, classification, policy loading, and full integration with
  memoryctl add_file/add_text/update/stats/embed-candidates.
- **Suggest-links**: `memoryctl suggest-links` discovers link candidates
  via vector cosine similarity (K nearest neighbors from stored embeddings),
  filtering out self-links, already-linked pairs, and same-book chapters.
  Candidates are stored in the `link_suggestions` table with status
  `candidate`; `memoryctl review-links --accept/--reject` triggers the
  human-review guard. The librarian tool exposes a read-only `suggest_links`
  action — accept/reject stays CLI-side so the agent cannot self-approve
  graph mutations.

### Changed
- **Local-first embeddings**: default provider switched from `nvidia` (cloud API)
  to `local` (BAAI/bge-m3, 1024-dim, multilingual). This keeps embedding data
  on the local machine — no chapter content leaves the box for embedding.
  Previous NVIDIA vectors coexist (keyed by chapter_id, provider, model); a
  one-time `embed-backfill` with the default provider regenerates all vectors
  locally.
- `update_chapter` now re-scans content for secrets and updates
  `embed_disabled` / `embed_disable_reason` accordingly. Report includes
  the new fields.
- `ingest_any.py` enforces file-level blocking and sets `source_kind`
  classification for selective embedding.
- **Atomic projection**: `export_obsidian.py` now builds into a staging
  dir (`<vault>/.staging/<run_id>/`) and atomically swaps to
  `<vault>/live/` via `os.rename`. A `projection-manifest.json` with
  per-note content hashes enables idempotent rebuilds (unchanged notes
  are skipped; counts reported as written/unchanged/removed_orphans).
  Orphan notes for deleted chapters are pruned automatically.
  `--check` mode exits non-zero on drift (CI/cron guard).
  Takes the maintenance flock for safety.

## [3.8.1] — 2026-07-28

### Added
- `memoryctl.update_chapter(chapter_id, content=, title=, tags=, importance=)`:
  in-place chapter edit. Only passed fields change; FTS5 is kept consistent
  via the contentless-table delete+insert pair; when content or title change,
  stored embeddings are dropped so `embed-backfill` recomputes them from the
  new text. Title changes keep the parent book's title/slug in sync and abort
  cleanly on slug collisions.
- `memoryctl.delete_chapter(chapter_id, prune_book=True)`: removes the chapter,
  its FTS row, and (via ON DELETE CASCADE) its embeddings and links; prunes
  the parent book when left empty. The report includes `raw_sha256` so callers
  can archive content before deleting.
- CLI subcommands `memoryctl.py update` / `memoryctl.py delete`.
- `librarian` tool (hmk-memory plugin) gains `update` and `delete` actions.
  Plugin bumped to 1.1.0. `hermes hmk-memory` CLI gains matching `update` /
  `delete` subcommands; plugin README documents the `librarian` tool.
- `tests/test_memoryctl_update_delete.py`: 11 tests against a real temp
  library.db covering FTS consistency, embedding drop/preserve, slug
  collisions, cascade, book pruning, and the CLI roundtrip.

### Fixed
- `test_get_tool_schemas_empty` was stale since v3.8.0 (the provider exposes
  the `librarian` tool); replaced with an invariant test over the action enum.

## [3.8.0] — 2026-07-22

### Added
- `librarian` model tool exposed by the hmk-memory provider: `query`, `search`,
  `add_text`, `add_file`, `expand`, `stats`, `add_link` actions over the
  canonical library.db, plus `hermes hmk-memory` CLI commands.
  (Shipped deployed-but-uncommitted; committed retroactively with 3.8.1.)

## [3.7.3] — 2026-05-09

### Fixed
- `hmk-memory` provider now resolves `memoryctl.py` for both bootstrapped
  layouts. Previously only the workspace layout (`<hermes_home>/../scripts/`)
  was probed; deploys using the default `~/.hermes/` (root layout, with
  `scripts/` as a child of hermes_home) would fall through to a PYTHONPATH
  lookup and fail with `No module named 'memoryctl'`. The provider now also
  probes `<hermes_home>/scripts/`. `HMK_MEMORYCTL_PATH` remains supported
  as an explicit override for non-standard deploys.
- `templates/plugins/hmk-memory/plugin.yaml` bumped to `1.0.1`.
- README of the plugin documents both layouts and the autodetection order.

Reported by Nicolás (CompAII deploy at `~/.hermes/`) — prefetch was silently
falling back to `""` for ~12 hours before the regression was caught. The
diagnosis pointed to `Path(hermes_home).parent` returning the user `$HOME`
when hermes_home is the workspace root.

## [3.7.2] — 2026-05-05

Share-readiness hardening so the kit can be cloned and used by colleagues
without environment-specific surprises. **No functional changes** to
memoryctl, the hmk-memory provider, or the dialogue-handoff plugin.

### Changed

- `scripts/full_backup.sh` moved to `examples/full_backup.example.sh`. It
  is the author's personal multi-agent backup with hardcoded
  `/home/user/...` paths and was misleading at the top level of a
  shareable repo. A disclaimer header is prepended; the body is verbatim.
- `requirements.txt` split into core (informational, no third-party deps —
  the kit's core uses only Python stdlib + SQLite) and a new
  `requirements-ingest.txt` for the optional `scripts/ingest_any.py`
  multi-format ingestion (beautifulsoup4, markdownify, mammoth,
  trafilatura). `requirements-local-embeddings.txt` keeps CPU-local
  embedding extras separate.
- `ISSUE-plugin-backup-collision.md` moved out of the repo root into
  `docs/known-issues/plugin-backup-collision.md`. It is a known-issue
  write-up, not a top-level concern.

### Added

- Version tags (`v3.6.0`, `v3.7.0`, `v3.7.1`, `v3.7.2`) so colleagues can
  pin to a specific release. The repo previously had no tags.

# Changelog

All notable changes to hermes-memory-kit.

> **Note**: entries for v3.2.0 through v3.5.0 are absent from this file —
> see `git log` for shelf/tag filters (v3.5.0), CPU-only model2vec stack
> with binary quantization (v3.4.0), continuity-plugin split (v3.3.0),
> plugin-backups convention (v3.2.x). Reconstructing those entries here
> is a separate housekeeping task.

## v3.7.1 — 2026-05-02

### Fixed (critical, data-loss bug in `bootstrap_agent.py --upgrade`)

- **`bootstrap_agent.py --upgrade` no longer wipes the agent's `scripts/` directory.**
  The previous behaviour at line ~316 was
  `copy_tree_overwrite(SCRIPTS_DIR, agent_dir / "scripts", preserve_exec=True)`,
  and `copy_tree_overwrite()` does
  `shutil.rmtree(dst)` before copying. That deleted any agent-authored
  scripts (e.g. `mc_runtime.py`, `agent_state.py`, custom helpers, the
  whole `.bak` history) on every upgrade with no warning and no recovery
  path. A real deployment lost ~25 files this way during the v3.7.0
  rollout to a reference agent (recovered from off-host backup). This
  release prevents the recurrence.
- **New helper `copy_tree_merge(src, dst, *, preserve_exec, backup_dir)`**
  is the merging counterpart to `copy_tree_overwrite`. It walks `src`,
  copies each file into `dst` (overwriting collisions), and leaves files
  in `dst` that `src` does not ship untouched. When `backup_dir` is
  passed, the pre-image of every overwritten file is archived there
  before being replaced — so a botched upgrade is recoverable from disk.
- **`upgrade()` now uses `copy_tree_merge`** for `scripts/` and writes
  the pre-images into `<agent>/script-backups/scripts-merge.<ts>/`.
  Output now reports `copied=N overwritten=N preserved=N` per upgrade
  so the operator can see exactly what changed.
- **`copy_tree_overwrite` docstring** explicitly warns that it destroys
  the destination, so future callers do not accidentally re-introduce
  this class of bug. The function is still used for plugins/skills,
  where rotation is already handled by an explicit
  `shutil.move(target, plugin-backups/<name>.<ts>.bak)` step before the
  overwrite — that path was always safe.

### Smoke

A fake agent workspace upgraded with custom files in `scripts/` showed
`copied=18 overwritten=1 preserved=2`. The custom files came through
intact and the overwritten kit file was archived under
`script-backups/scripts-merge.<ts>/`.

> **Note**: entries for v3.2.0 through v3.5.0 are absent from this file —
> see `git log` for shelf/tag filters (v3.5.0), CPU-only model2vec stack
> with binary quantization (v3.4.0), continuity-plugin split (v3.3.0),
> plugin-backups convention (v3.2.x). Reconstructing those entries here
> is a separate housekeeping task.

## v3.7.0 — 2026-05-01

### New (`hmk-memory` MemoryProvider plugin)

- **`templates/plugins/hmk-memory/`** — implementation of Hermes Agent's
  formal `MemoryProvider` ABC. On every API call Hermes invokes
  `prefetch(query)` and the returned text is injected into the conversation,
  giving the LLM long-term memory it doesn't have to ask for. Companion to
  the existing `dialogue-handoff` working-memory plugin (they live in
  different planes and coexist).
- **Retriever**: defaults to `memoryctl.engram_pack` (RRF over episodic /
  semantic / procedural buckets, with per-bucket quotas). Auto-falls-back
  to `memoryctl.hybrid_pack` when ENGRAM columns are absent. Configurable
  via `HMK_PROVIDER_RETRIEVER`.
- **Render**: items come back as a `## 🧠 Memoria relevante` markdown block
  with `[engram_type|shelf]` tags when ENGRAM is active and `[shelf]` only
  when running the hybrid fallback. Each line cites `[mem:N]` for the LLM
  to use in responses.
- **`hermes hmk-memory status`** — CLI subcommand (registered only when this
  is the active provider) that prints DB path, ENGRAM presence, chapter
  counts per bucket, engram-backfill counts, and effective provider config.
- **23 pytest cases** in `tests/test_hmk_memory_provider.py` covering name,
  registration, all `is_available()` variants (no DB, only HMK_DB_PATH set,
  ENGRAM DB, legacy DB, corrupt DB), `initialize()` (defaults, env
  overrides, retriever fallback), `prefetch()` (empty query, engram_pack
  call shape, hybrid_pack fallback, empty items, exception swallowing),
  `system_prompt_block()` adaptation by retriever, and required no-op
  methods (`get_tool_schemas`, `handle_tool_call`, `get_config_schema`,
  `save_config`, `shutdown`). First pytest suite shipped by the kit.
- **`docs/memory-provider.md`** — concept, two-plane architecture (working
  vs long-term), activation, env-var contract, single-provider rule,
  performance characteristics, roadmap.

### Configuration contract

`HMK_AGENT_MEMORY_BASE` (or its legacy aliases `AGENT_MEMORY_BASE` /
`HMK_BASE_DIR`) is **mandatory** because `memoryctl.connect()` requires
BASE_DIR to resolve and `sys.exit(2)` otherwise. `HMK_DB_PATH` is documented
as an override for non-standard layouts; setting only `HMK_DB_PATH` without
a base is explicitly rejected by `is_available()` to prevent the gateway
from booting with a provider that would crash on first recall.

### Discovery

Hermes scans `__init__.py` for the strings `MemoryProvider` or
`register_memory_provider`. `plugin.yaml` carries metadata only and does
not participate in activation — `config.yaml: memory.provider: hmk-memory`
is the source of truth.

### Limitations of this MVP (deliberate)

- `sync_turn`, `on_pre_compress`, `get_tool_schemas` are no-ops. Recall is
  purely pre-emptive via `prefetch`.
- One external memory provider can be active at a time (Hermes runtime
  rule). If you have another (`mem0`, `hindsight`, `openviking`, etc.),
  pick one.

### Notes for the reference deployment

- `bootstrap_agent.py --upgrade` already copies new plugins into existing
  agents (template path: `templates/plugins/<name>/`).
- No DB migration needed for installs that don't yet use ENGRAM — the
  provider's hybrid-pack fallback covers them.

> **Note**: entries for v3.2.0 through v3.5.0 are absent from this file —
> see `git log` for shelf/tag filters (v3.5.0), CPU-only model2vec stack
> with binary quantization (v3.4.0), continuity-plugin split (v3.3.0),
> plugin-backups convention (v3.2.x). Reconstructing those entries here
> is a separate housekeeping task.

## v3.6.0 — 2026-05-01

### New (ENGRAM taxonomy)

- **`scripts/migrate-engram.py`** — idempotent schema migration that adds
  `engram_type` (`episodic`/`semantic`/`procedural` with CHECK constraint)
  plus `event_ts`, `actor`, `location_json` columns to `chapters`, with
  matching indexes. Backs up the DB to `<db>.bak.preengram.<unix_ts>`
  before any DDL. Applies a heuristic shelf→engram_type UPDATE pass
  (e.g. `mc-episodic`, `episodes` → `episodic`; `mc-skills`, `plans` →
  `procedural`; rest defaults to `semantic`).
- **`memoryctl.py engram-pack` subcommand** — Reciprocal Rank Fusion
  retrieval across the three buckets. Runs `hybrid_pack` per
  `engram_type`, then fuses the ranked lists via
  `Σ_b 1 / (k + rank_b(d))` with `k=60`. Quotas
  (`--quota-episodic`, `--quota-semantic`, `--quota-procedural`)
  guarantee a minimum number of items from each bucket before the
  remaining prompt budget is filled by RRF ranking. Each returned
  item carries its source `engram_type` so the caller can render
  bucket-aware prompt sections.
- **`engram_types` filter** propagated through `_filter_clauses_and_params`,
  `search`, `semantic_search`, and `hybrid_pack` for callers that want
  explicit single-bucket retrieval from the Python API. The CLI does not
  expose `--engram-type` directly — `engram-pack` is the typed entry point.
- **`scripts/backfill-semantic.py`** — walks every
  `engram_type='episodic'` chapter (scoped by `--shelf-pattern`, default
  `mc-%`), asks Hermes via `hermes chat -q` to extract durable facts in
  `TYPE | TEXT` format, and inserts the results as new
  `engram_type='semantic'` chapters under an auto-created
  `engram-backfill` book in the appropriate shelf. Each new chapter is
  tagged `engram-backfill`, `<fact_type>`, and `src-chapter-<source_id>`
  for traceability and easy rollback. Default prompt is generic; set
  `HMK_AGENT_NAME` and `HMK_DOMAIN_DESC` to specialize, or pass
  `--prompt-file` for a fully custom template. `--dry-run` prints
  extracted facts without writing.
- **`docs/engram.md`** — concept, schema, shelf mapping, RRF formula,
  CLI usage, backfill workflow, and the few-shot retrieval pattern used
  by the reference deployment.

### Notes for the reference deployment

- This release ports the live ENGRAM stack from the hermes-prime
  workspace (where it had been running since the Sprint 3 work on the
  Minecraft agent project) into the kit so the public repo reflects the
  shipped behavior. No data migration is required for installs that do
  not yet use ENGRAM — `engram_type` defaults to `semantic` and the new
  CLI subcommand is opt-in.

## v3.1.0 — 2026-04-23

### Fixed (critical continuity bug)

- **`_trunc()` preserves multi-line content.** Before, it did `s.splitlines()[0]` when the text had newlines, so any markdown response (tables, lists, code blocks) was reduced to its first sentence before injection. A 5,326-char response ended up as a 100-char headline. Fix: truncate by character budget, preserving newlines. Measured impact on a real session: injection grew from 458 chars to 2,464 chars (5.4×) with semantic structure intact.

### New (persistence of substantive tail)

- **`DIALOGUE-HANDOFF.md` now persists `## Recent Exchanges`** — a verbatim multi-line tail of the last N substantive turns (default N=4, cap 2000 chars per message). Written by `post_llm_call` and read by `pre_llm_call` directly, eliminating the need to reopen the session JSON on every new-session cold start.
- **Backwards-compatible**: if the handoff still lacks the Recent Exchanges block (e.g. a v3.0 handoff mid-upgrade), `pre_llm_call` falls back to the legacy tiered-JSON path. The next `post_llm_call` substantive turn upgrades the handoff to v3.1 format.

### New (anti-trivial gate)

- **`_is_substantive(user, assistant)`** threshold (default 300 chars combined) gates the Recent Exchanges update. Trivial turns like "en qué estábamos?" no longer overwrite the real conversation tail — metadata still updates (Last Turn timestamp, session_id), but the tail stays intact until a real turn arrives.

### Knobs (calibrable)

- `_SUBSTANTIVE_MIN_CHARS = 300` — below this, turn does not update tail.
- `_TAIL_EXCHANGES = 4` — how many substantive exchanges kept in handoff.
- `_TAIL_CHARS_PER_MSG = 2000` — per-message char cap in tail.

Legacy tiered knobs (`_BUDGET_CHARS`, `_TIER*_CHARS`, `_TIER3_STRIDE`) remain but are used only in the backwards-compatibility fallback path.

## v3.0.1 — 2026-04-23

### Fixed (critical)

- **`.env.template` uses absolute paths at bootstrap**. Before, rendered `.env` had `${HMK_WORKSPACE_ROOT}/hermes-home` chains that systemd `EnvironmentFile=` reads literally (systemd does NOT expand `${VAR}`). Consequence: gateway started with `HERMES_HOME=${HMK_HERMES_HOME}` string literal and failed before loading anything. Fix: template uses `{{WORKSPACE_ROOT}}` placeholder that `render_template()` replaces with the agent's absolute path — final `.env` has literal paths compatible with systemd.

### Fixed (layout)

- **`.env` canonical location moved from agent root to `hermes-home/.env`**. Hermes Agent upstream rewrites `HERMES_HOME/.env` via `os.replace()` (atomic rename) in `config.py:3292/3395/3451`. A symlink at that path would be replaced by a regular file on the first save. The new layout puts the real file in `hermes-home/.env` and a relative symlink at `agent_root/.env → hermes-home/.env`, so:
  - Hermes upstream writes to the real file; the symlink stays intact.
  - `hmk` wrapper reads from agent root (workspace) via the symlink.
  - systemd template `EnvironmentFile=%h/agents/%i/.env` resolves via the symlink.

### Fixed (UX)

- **`bootstrap_agent.py --next-steps` prints an absolute path** to the kit's systemd template (`<kit>/templates/systemd/hermes-gateway@.service`), not a relative path through the agent's `scripts/..` that does not exist (templates are not copied into agents).

### Docs

- `docs/multi-agent.md`, `docs/migration-v3.md`, and `README.md` all updated to reflect the canonical `hermes-home/.env` + inverted symlink model, with explicit references to `config.py:3292/3395/3451` as the reason for the inversion.

## v3.0.0 — 2026-04-23 (unreleased)

### Breaking

- **Repositioning**: the kit is now a scaffold for a self-contained Hermes agent, not just a memory workspace. A bootstrapped workspace includes `hermes-home/` (config, SOUL, memories, sessions, plugins, skills) alongside the existing `agent-memory/` and `wiki/`.
- **`bootstrap_workspace.py` renamed to `bootstrap_agent.py`**. The old name is kept as a deprecation shim that delegates to the new entry point. Shim may be removed in v4.
- **Canonical memory-root env var is `HMK_AGENT_MEMORY_BASE`**. `HMK_BASE_DIR` and `AGENT_MEMORY_BASE` still work as legacy fallbacks in the cascade.
- **No more hardcoded path fallbacks**. `memoryctl.py`, `continuityctl.py`, and the `dialogue-handoff` plugin now hard-fail (exit 2 for scripts, disable-plugin for the hook) when required env vars are unset, rather than silently defaulting to `/home/user/agent-memory` or the repo's own `agent-memory/`. This prevents one misconfigured agent from writing over another's state.
- **`.env.template` replaces `.env.example`**. `.env.example` is kept as a symlink for one release.
- **`dialogue-handoff` plugin bumped to v3.0**. Requires `HMK_AGENT_MEMORY_BASE` (or direct `HMK_DIALOGUE_HANDOFF_PATH` / `HMK_ALWAYS_CONTEXT_PATH`) and `HMK_HERMES_HOME` (or `HMK_SESSIONS_DIR`). If unresolved, it logs an error and becomes a no-op.
- **Agent name regex**: `bootstrap_agent.py` validates names against `^[a-z0-9][a-z0-9-]*$`. Lowercase alphanumeric plus dash, first char not a dash. Mismatched names fail the bootstrap.
- **Auto-upgrade v2 → v3 is explicitly NOT supported**. `bootstrap_agent.py` detects a v2 layout (has `agent-memory/` but no `hermes-home/`) and refuses. See `docs/migration-v3.md` for the migration playbook.

### New

- `templates/hermes-home/` — config.yaml, SOUL.md, memories/MEMORY.md, memories/USER.md as templates with `{{AGENT_NAME}}` and `{{USER_PROFILE}}` placeholders.
- `templates/systemd/hermes-gateway@.service` — systemd user-service template, enable one instance per agent with `systemctl --user enable --now hermes-gateway@<name>.service`.
- `docs/multi-agent.md` — guide for running several agents on one host.
- `docs/migration-v3.md` — migration playbook for v2.x workspaces.

### Removed

- Default fallback paths in memoryctl, continuityctl, and dialogue-handoff. Any code path that previously fell back to `/home/user/agent-memory` or `$HOME/.hermes` now errors out explicitly.

### Notes for the reference deployment

- The live hermes-prime workspace on onairam-agent is still on v2.x layout as of this release. Migration scheduled for a dedicated session.

## v2.1.x — 2026-04-23

- Added ALWAYS-CONTEXT injection layer in `dialogue-handoff` plugin (1500 char budget, prepended to tiered handoff).
- Embedding benchmark harness (`embed_benchmark.py`, `embed_clear.py`, `embed_verify.py`) with provider-aware preflight.
- README reframed as "operational memory stack".

## v2.0.x — 2026-04

- `dialogue-handoff` plugin: `pre_llm_call` hook injects tiered-compressed continuity context on first turn of each new session. Never touches the system prompt.

## v1.0.0 — initial release

- `memoryctl.py` FTS5 + embeddings hybrid retrieval.
- `continuityctl.py` rehydration.
- `bootstrap_workspace.py` self-contained workspaces.
- `hmk` wrapper.
