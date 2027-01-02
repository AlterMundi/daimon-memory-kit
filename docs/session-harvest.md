# Session harvest: learning from every conversation during sleep

The sleep window already consolidates captured sources into durable memory. The
session harvest adds a second input: once per night, each of the being's own
work conversations with new activity is asked what it learned that should
become tribal knowledge. This follows Nicolás's direction of 2026-12-05
(original `c46ac01f`).

What it leaves untouched: the capture worker, sleep triage, memory ownership,
existing records and every other being's sessions. It adds no model call of its
own; the only model work is the answer each conversation gives in its own turn.

## On the core ingress `harvest` path

The harvest asks and reads back new-core Topics (conversations) only. Under
the arbiter's conditions on the split of #138:

- **Ask.** `session_harvest.py ingress --request-id ID` prints, for a pending
  request, the conversation, the dedup key `harvest:<ID>` and the payload
  `{module: "harvest", dedup, text}`. The being's sleep component admits it at
  the core ingress (DaimonApp #1878), so the core writes an original authored
  by module `harvest`, routine, with an internal return. It runs as its own
  turn, and nothing is published to a person.
- **Collect.** `session_harvest.py collect --request-id ID` reads that
  Topic's `core.sqlite` read-only. The question is the one original with that
  dedup key, authored by module `harvest`, routine, internal. **Every turn
  linked to it is counted.** While any is unfinished, or none exists yet, the
  answer is `pending`. It is accepted only when exactly one turn completed, in
  the request's own conversation. That turn must carry only that original
  (**exclusive coverage**), and its deliveries must be internal and cover only
  that original. Anything else is `held`: nothing is accepted and the request
  stays pending. An answer the parser refuses, or whose turn says `stopped_early`, is `invalid`: its reason is kept
  on the request, and the cursor does not move. The sleep component runs this
  same reader at the start of each sleep ([sueno.md](sueno.md)). The answering harness is read from that turn's
  session in the core record and nowhere else. Evidence keeps `turn:<id>`.
  The text is the turn's own final reply, by the core's delivery contract
  (`Delivery` in daimon-core `model.rs`, `deliver_parts` in `engine/turns.rs`).
  Every delivery of the turn must go to the question's internal return
  address and cover exactly the question. An uncovered delivery holds the
  answer, for example interim or draft text said while the turn ran. Only
  `answer` deliveries supply text, and they must be one complete set of
  published parts `0..n-1`, each index once, joined in order. A `notice` (the
  harness's status) is skipped even when it shares a part index. Progress,
  files and late texts hold the answer.
- **Text only.** `ingest --answer-file` still accepts a text answer, but text
  names no body. Such a record has no `source_instance`, and its evidence says
  `body:unknown`. There is no `--answering-harness` option.
- **Old-engine Topics wait** (decided 2026-12-22). The harvest reads no
  old-engine (Gateway) store at all, so an old-engine Topic is neither asked
  nor listed. It is harvested once it moves to the new core and its entry is
  in the profile. There is no `requests` command: the Gateway
  `session_request` path is gone, not stubbed.
- A turn that only answered a harvest question is not new work for the next
  plan.

`source_instance` follows one invariant, fixed when the answer is accepted:
`<being>.<harness>@<host>`. The being is the owner labels registry's name for
the destination binding's `being_ref`, the host is that binding's `body_ref`
host, and the harness is the answering turn's harness. The registry is
validated by daimon-matrix `labels.validate_registry`'s rules, mirrored:
exactly `schema`, `beings` and `overrides` (`"overrides": {}` when there are
none), valid refs and names, no shared name, well-formed overrides. It may also
have `display_names`, the name that a being chose: people read it, and the
label that signs is still the one in `beings`. Here only its form is looked at:
Matrix applies the whole rule of a chosen name, with its normalization. A binding
names a body, not an embodiment, so a registry with overrides derives no
label. Either case holds the item (`attribution_hold`).

**Paths are refused, never interpreted.** Every path input of the harvest
must be absolute (start with `/`) before it is used. This is the same rule as
the #142 launcher. A relative path, `.`, a literal `~` or `~user` and an empty
value are refused with the input's name. A shared input (the profile, the
entry paths it names, state, pool, transcript roots) stops the command with
exit 2. A path inside one pair's own `entry.json` (`entry.json dir`,
`entry.json flag_store`, an adapter `--state-dir`) holds that pair only, as
`path_rejected:<field>`, and the other pairs go on. Nothing is
expanded, resolved against a working directory or taken from the environment.
Those are the only refusals: `%`, `?`, `#`, `[`, `]` and spaces are ordinary
characters in a name, and every reader opens the file it is named, literally.
SQLite stores (core stores and engine flag stores) are opened by one function,
`open_core_readonly`, which builds the URI with `Path.as_uri()` so that a name
is never decoded or cut at a query or fragment. A transcript root is
`glob.escape`d, so only the adapter's own layout below it is a pattern.
The inputs (`PATH_INPUTS` in `scripts/session_harvest.py`) are:

- the CLI `--profile` and `--answer-file`;
- from the profile: `state_dir`, `transcript_roots`, each core
  `entries[].entry` and its `transcript_roots`, `quota.status_file`,
  `routing.dmk.binding` /
  `labels` / `memoryctl`, the skills and context outboxes, and experiment logs;
- from an `entry.json`: `dir`, `flag_store` and the adapter's `--state-dir`;
- from the binding: `pools[].database`;
- from harvest state: a kept answer's `pool.database`.

Profile paths are checked when the profile loads, before any source is read.
File-read paths are checked right after their file is read and before they
are used, so a pending question is never consumed with them. Native
transcript roots come only from the profile, or from an Antigravity entry's
`--state-dir`; there is no home-directory or environment default.

**The pool is resolved once, at acceptance.** The binding is checked by the
reader's own validation (`hmk_mcp.load_binding`). It must be an owner-local
regular file that is not writable by others, and its pools must have unique
absolute databases. The binding and registry are named by absolute paths. The
answer keeps that absolute database. An invalid binding holds the items, and
nothing is written or acknowledged. An answer an earlier reader accepted with
a relative database is held before the write and before any retry lookup. It
is never resolved against the consolidating process's working directory.

**The writer is the bound runtime, called directly.** `routing.dmk.memoryctl`
is the absolute path of the runtime's `scripts/memoryctl.py`. It runs as
`python -B memoryctl.py add-text --once ...`, with `HMK_DB_PATH` and
`HMK_AGENT_MEMORY_BASE` set to the binding's pool, whatever the environment
names. As in the workspace wrapper since #142, every pool variable
(`HMK_DB_PATH`, `HERMES_DB_PATH`, `HMK_AGENT_MEMORY_BASE`, `AGENT_MEMORY_BASE`,
`HMK_BASE_DIR`, `HERMES_AGENT_MEMORY_BASE`) is set to that one pool, and no
inherited `HMK_VAULT_DIR` is kept. A workspace wrapper (`scripts/dmk`) sources its own `.env` after
receiving its environment and can redirect the write. `routing.dmk.command`
is therefore not accepted, even beside a valid `memoryctl`, and a missing, relative or misnamed runtime holds
the item.

**The title says what the memory is about.** It is what navigation and search
show. A dmk item may carry its own `title` (short, in the language of the
text); otherwise it is the text's first sentence, cut at a word near 90
characters. A title dominated by technical words is replaced by the derived
one. Session, request and date live in the record's provenance, not in the
title. The title is fixed when the answer is accepted.

**The identity is the source event `<request>#<item>`, not the title**
(`source_event_id`). `memoryctl add-text --once` decides inside its own write
transaction, by an exact lookup of that event as the record carries it now or as
its first revision carried it (an update may have changed it since). None: the record is created
(titles may repeat). One whose first revision (the write itself, from its
history when it was corrected since) has the same shelf, text and provenance:
acknowledged, whatever later corrections changed in its title or content. One
that differs, or more than one: held for the owner, never overwritten.
`--create-only` keeps its meaning (one record per title) for its other
callers. Every value is passed as `--option=value`, so a title that starts
with `-` is a title. The effect reports the title really stored.

Control characters are removed when the answer is accepted. A write that fails
(to start or to run) for one item holds that item, reported and still pending,
and the other items go on. An answer accepted before titles existed (no
`title` in its items) consolidates with a derived title; a record it already
wrote under its earlier title is that item's write and is acknowledged.

## Flow

1. **Plan** (model-free, `session_harvest.py plan`). Reads the owner's
   new-core entries read-only (see [Inventory sources](#inventory-sources)):
   sessions and their completed turns. A session is a candidate when it has at
   least `min_completed_turns` completed turns after its harvest cursor.
   Failed and cancelled turns are not evidence. A session without a cursor is
   asked only about the last `initial_lookback_days` (default 7), never about
   its whole history. Its first question also starts no earlier than the
   conversation's first turn in this core, nor than what an earlier session of
   the same conversation already had harvested. So a Topic that moved to the
   new core is asked only about what it lived there: what it lived before, part
   of which its session may still hold, is not asked, and the question and the
   night report say so. Arbiter conversations and configured exclusions are
   never asked. The Topic whose oldest unasked turn has waited longest goes first, and between
   those of the same day the one with most unasked turns
   ([the one order](sueno.md#who-is-asked-first)). They are capped by
   `max_sessions_per_night`. An optional account-pool snapshot
   (`quota.status_file`, `remaining_fraction`) defers the whole night when
   below `min_remaining_fraction`. The plan and a human-readable night report
   are written under `state_dir/nights/YYYY-MM-DD/`.
2. **Ask** (`session_harvest.py ingress`, above). Each request ID is derived
   from (being, session, last turn of the delta), so the same delta is asked
   at most once even if the plan runs again. The core ingress dedup key
   `harvest:<ID>` makes a repeated admission one original.
3. **Ingest** (`session_harvest.py collect`, or a text-only `ingest`). The answer must end with a closed
   `<harvest>{...}</harvest>` block, or say "nothing new". Malformed answers
   are rejected before the cursor moves. Secret-like values (private keys,
   provider/API tokens, `token: ...`) are replaced and the item is held for the
   owner. The cursor advances to the asked delta only after a valid answer.
   A session's pending request stays its request until it is answered: new
   turns that arrive meanwhile wait, and are asked about after the answer.
   A sleep expires a request that has no usable answer after a bounded number of
   sleeps, and tells ([sueno.md](sueno.md)).
   `session_harvest.py expire --request-id ID` gives up waiting explicitly, so
   the next plan can ask again under a new request ID. The new ID is never
   that of a retained expired or answered request, and it stays stable
   through ordinary replans. Before expiry the request's range is
   snapshotted. For a request planned before requests kept their range, the
   range is recovered from the night plan that asked it. If no plan names it,
   the answer records `since_turn: null` with a `provenance` note; the range
   is never inferred from a later cursor. The expired request is kept, and
   its late answer is still ingested: every sleep reads it again before it
   plans. The cursor never moves backwards, and
   ingesting removes the matching expired record.
4. **Consolidate** (`session_harvest.py consolidate [--apply]`). Without
   `--apply`, or in `dry-run` mode, it only prints the effects. With `--apply`
   in `live` mode, it needs `--sueno-config <sueno.json>` (optionally
   `--stop-file`). It checks STOP and the human's return before every effect,
   as [sueno.md](sueno.md) describes; a halt exits 4 and leaves the item for
   the next run. A sleep with `consolidate_in_sleep` runs this same step by itself,
   with no command. Each item is performed once:

| Destination | Effect |
|---|---|
| `dmk` | Only inside the boundary in [What goes to DMK](#what-goes-to-dmk); anything else becomes a `project` note. A new record through the supported `memoryctl.py add-text` path, tagged `session-harvest`, with provenance metadata (being, session, request, delta end, harvest date, `why_durable`, `already_in`). Never `--if-revision`: nothing is overwritten. An item that `corrects` an earlier belief becomes a new record tagged `correction`, so the original stays. |
| `project` | Never DMK. One line under its Topic in `<state_dir>/project-notes/<conversation>.md`, with every field the item carried (`context`, `corrects`, `why_durable`, `already_in`), listed in the night report, so the Topic keeps it in its own project record. Create-only: the line ends with its key `[harvest <request>#<item>]`, and every field is written on that one line (the backslash and every line boundary `str.splitlines` breaks on are escaped: LF, CR, VT, FF, FS, GS, RS, NEL, U+2028 and U+2029). A replay finds the identical keyed line and acknowledges it; a different line under the same key is held for the owner. |
| `skill_change`, `new_skill` | A proposal file in the skills outbox, named after the target skill, for a pull request to AlterMundi/Skills. CompAII reviews and merges; the harvest never pushes. |
| `context` | A proposal file (role contract, AGENTS context) for the owning repository. |
| `experiment` | One dated line appended to the configured experiment log, only for experiments named in the profile. Unknown experiments are held. |

## What goes to DMK

This section is the single statement of the boundary. Other documents link here.

The scope governs every path that writes DMK by itself, not only the harvest.
`scripts/dmk_scope.py` holds the one scope text (`SCOPE`) and the one admission
check (`hold`, `hold_update`, `admit_record`):

| Writer | States `SCOPE` in | Admitted by |
|---|---|---|
| Session harvest | the questionnaire | `route` (`dmk_scope.hold`) |
| Worker capture (`portable_producer`) | the proposer's policy (`portable_capture.BLOCK_POLICY`); each record declares `kind` and `why_durable` | the capture ledger |
| Worker organization (`account_reconciliation`, through `consolidationctl.apply`) | the account prompt; the account declares `scope` | the capture ledger |
| Sleep triage and its review (`sleep_memory_review`) | the triage memory route | the capture ledger |
| Dream consolidation, Codex projection | the caller's declaration | the capture ledger |

The capture ledger (`capturectl.CaptureLedger.assess`) is the single write path of
every automatic writer except the harvest's `add-text`. Each record carries a
`scope` declaration (`kind`, `why_durable`, and `context`, `corrects` or
`already_in` when they apply). A record with no declaration, a `project` kind or
any other guard failure is not written. It is reported in the receipt (`held`,
with its reason), links to it are not made, and a batch with nothing admitted is
`omitted`. The worker's status counts these as `held_from_dmk`.

**A held decision is not repeated.** Each hold is recorded against the exact input it judged,
under the current scope text:
- **Organization:** an account's revision, its supports' revisions and the scope text
  (`account_reconciliation.held_fingerprint`). It is not offered to the model again until one of
  them changes. After a restart following the commit, the hold is restored from the retained job
  and receipt.
- **Capture:** a batch whose records are all held ends `omitted`, and its cursor moves on. A
  repeated hold of the same record, at the same revision and under the same scope text, carries
  `reported_before` (ledger table `dmk_scope_holds`).

The worker's run status keeps `held_from_dmk` (a count and each ledger event key) across idle
steps, with no double count on replay.

**Retries reuse the saved record.** Each model request, the organization's application and the
capture's decision (bound to its proposal) are saved before the first dispatch or commit. A retry
uses them and never rebuilds them from today's code. Work begun by another version is not
resumed; versions change only at rest ([version-switch.md](version-switch.md)).

**How an update is judged.** As the record it leaves: the same guards as a new record, and it
must say what it `corrects`. The title it leaves (its own, or the current one) is checked. An
existing record changes only to correct it or to add a genuinely new interpretation of the same
thing.

**Each written field is checked on its own:** the title, the summary and the raw text. A summary
not given is derived from the raw text. Exempt: a raw text that the worker's capture built itself
by quoting source blocks (`raw_origin: source_excerpt`, set only by
`source_selection.source_decision`). It is evidence, and is judged through the declared kind. The
ledger refuses `raw_origin` from any other writer.

The ledger checks record keys over the whole selection, before filtering. A duplicate is an
explicit error, and the batch stays pending. Validation is pure: only an admitted update changes
its support edges, and links to a held record are dropped, by key or by chapter ID. Capture merges
records that cover the same sources only among admitted records, in any order.

Writers that are not automatic keep their own authority: the being's deliberate
curation (`memoryctl add-text`/`revise` and the curation tool), operator imports
(`ingest_any.py`, `backfill-semantic.py`) and replication of records already
written (`same_being_sync.py`).

The owner's decisions (2026-12-22):

> "decisiones y lecciones puede contaminarse con muchas cosas específicas de
> proyectos, eso no tiene que ir a DMK"

> "Hitos importantes de proyectos, los festejables, los logros importantes,
> ideas que aparecen por primera vez y su contexto completo y conexiones,
> personas vinculadas, presentes, no presentes que tienen sentido. Pero tampoco
> en ese sentido llenar de cosas redundantes. En DMK va lo transversal, lo que
> afecta la experiencia como un todo."

DMK keeps what is transversal: what shapes the being's experience as a whole,
across projects. It has five kinds:

| Kind | What it is |
|---|---|
| `milestone` | an important project milestone or achievement worth celebrating |
| `first_idea` | an idea at its first appearance, with its full context (`context`: where it appeared, who was there, what it connects to) |
| `people` | people and relationships linked to the work, present or absent when they matter |
| `lesson` | a lesson that generalizes beyond the project |
| `experience` | a lived experience or a place that matters |

The answerer's test is: *does this shape the being's experience as a whole, or
is it a milestone or first idea worth remembering across projects?* If not, it
is not `dmk`. Project decisions, state, commands, routes, paths and traps are
kind `project` and go to the `project` destination: the Topic keeps them in its
own project record.

Consolidation enforces the boundary deterministically and conservatively. An
item that fails a guard is never written to DMK. Each guard is checked in order:

1. **Kind.** A kind outside the five above becomes a `project` note. Answers to
   older questions map `practice` and `mistake` to `lesson`, and `operational`
   to `project`.
2. **`why_durable`.** Every `dmk` item needs a one-line reason why it lasts. If
   it is missing or blank, the item becomes a `project` note. A `first_idea`
   also needs `context`.
3. **Technical text.** Every field that reaches the pool is checked: `text`,
   `context`, `corrects` and `why_durable`. Words are counted after splitting
   on whitespace and trimming punctuation. These words count as technical:
   - a path with two segments, or an absolute path;
   - a URL;
   - a PR or issue number (`#142`, `PR 12`);
   - a hash (7 to 40 hex characters mixing digits and letters);
   - a command flag, or a `key=value` pair;
   - a file name with a code or config extension;
   - a `code span`.

   The item is held, becoming a `project` note with all its fields, when any
   one field has at least `TECHNICAL_MIN` (2) technical words *and* at least
   `TECHNICAL_RATIO` (30%) of its words technical. A single path or PR number
   never holds a lesson.

The script does not judge redundancy. The answering Topic does: the
questionnaire asks it to check memory with `dmk_recall` first, to leave out
what memory already holds, to name in `already_in` the record an item adds to,
and to say in `corrects` what an item corrects. `already_in` must be a record
UID (never the nil UUID); a `dmk` item whose `already_in` is anything else becomes a `project` note,
so the material is kept outside DMK. No item is dropped or held for being
similar to a record, with one exception, a session's first answer (below). A correction is always a new record tagged
`correction`.

For the owner's review, `consolidate --apply` adds a note to an item's output
line, `possible duplicate of <UID>`, when a pool record looks close. The check
is a lexical search on every shelf by up to 12 of its longest content
words, then a content-word Jaccard of at least `POSSIBLE_DUPLICATE_JACCARD`
(0.4) against the record's first paragraph (texts under
`POSSIBLE_DUPLICATE_MIN_WORDS`, 5, content words must be equal). It is skipped
for items that declare `corrects` or `already_in`, and a search that cannot run
only says so in the line. The note never changes what is written, with one
exception.

**The exception: a session's first answer.** The first session of a moved
Topic, and one that continues another, start with the end of what was said
before, which may already be in memory. The question leaves it out, and a model
can still answer with it. So in the answer to a session's first question, a
possible duplicate is held before the write. The rest of the answer goes on.

- The hold is kept in the answer (`duplicates`), and each sleep lists it in the
  night report by `<request>#<item>` and the record's UID, never with its text.
- Whoever runs `consolidate --apply` decides there, with
  `--write '<request>#<item>'` or `--drop '<request>#<item>'` (both repeatable).
  `--drop` also gives up any other item that waits, such as one whose experiment has no log.
  Naming anything else stops the command before any effect (exit 2).
- After `POSSIBLE_DUPLICATE_HOLD_DAYS` (7) without a decision, the next sleep
  looks at the memory again. If a record still resembles the item, the hold
  ends: the item is not written, its text stays in the answer file, and the
  report says it, once (again if that report could not be written). If none
  does, the item may be the only copy: it stays held, with no limit, until
  someone applies it or drops it. If the memory cannot be checked, it stays too.
- If the record it resembles is gone when `consolidate --apply` runs, the item is
  written.
- If the check cannot run, the item stays pending, as after a failed write.
- An item already written, whose note was lost to a cut, is recognized by its
  source event and the content of its first revision before anything resembling
  it is looked for (`add-text --once --check`, the writer's own comparison,
  without writing). It is acknowledged, never held again nor told as dropped,
  also when the record was corrected later.
- A record that carries that source event with other content is not its write.
  The item stays pending and the report says it, also after the 7 days and
  with `--drop`.

The check compares words, so a memory told again in other words is not held.

**Two answers about the same turns.** A question that expired and the one that took its place can both be answered. Only
the answer accepted first is written. The other is saved whole and nothing of it is written from the harvest, to memory or
anywhere else: the report names it, in one line with how many items it has, and whoever reads it carries by hand what is
worth keeping. `--drop '<request>#<item>'` ends each; `--write` is refused. Which is which is fixed when the second is accepted
(`second_to`, in its file), so neither a cut nor the order of the files changes it. Nothing compares what the two say.
If another answer could not be read at that moment, the new one keeps which (`unread_before`) and nothing of it is written
until that one can be read and is known not to be about the same turns.

The thresholds are constants in `scripts/session_harvest.py`, with tests in
`tests/test_dmk_scope.py`.

## When it happened

Each record of the sleep has the time of what it tells in `event_ts`, and in its source metadata `date_precision` (`minute`,
`day` or `month`), `event_end_ts` when it has an end, and one line of evidence, `event-time:`, that says how it is known:

- **recovered from a text:** the hours of the events that the item comes from, from the first to the last. No model says them;
- **told by its conversation:** the `happened` of its answer, only if it is inside the time that was asked about;
- neither, and all that was asked about is of one day: that day.

If nothing says it, `event_ts` stays empty, `date_precision` is `unknown` and the evidence says why. The time of the harvest is
never used. A day with no hour is kept as its noon, or, if what was asked about ended before, as a moment of it that was before.

**The hours are of the being's person.** `timezone` in the profile is a name of the IANA database, as `America/Argentina/Cordoba`.
What a model reads and writes, the reports and the notes are in it; what the machine keeps is in UTC. Without the key the hours
are UTC, and say so. Two things stay in UTC: the names of the folders of the nights, and where a day of the cycle begins
([day-close.md](day-close.md)).

### In another place

`stays` in the profile names the times that the person was somewhere else, in order and with both days of there:

    "timezone": "America/Argentina/Cordoba",
    "stays": [{"from": "2026-07-01", "to": "2026-07-20", "place": "Kanazawa", "country": "Japan",
               "timezone": "Asia/Tokyo"}]

The hours of those days are of there, wherever they are written, and say the place: `2026-07-03 22:00 (Kanazawa)`. A record of
what happened in a stay keeps where it was in `location_json`: `{place, country, timezone}`. What is at home has none. `to` is
the last day that is known to be there: after a return whose day is not known the hours are the usual ones, and nothing is said of a
place. Give a place only as exact as it holds for all of the stay; the city of one record goes in that record.

A conversation can name the place of one item (`place`, as `City, Country`). Inside a stay of that country it is the place of
the record. Anywhere else its zone is not known, so the record keeps what was said and only the day.

When something from before is told, `told_later` in the answer says so: `event_ts` and the place are of the fact, and `reported_at` is
the end of the time in which it was told. A date after that is never taken.

Of something from before often only the month is known (`2026-07`). It is kept as its middle, with `date_precision` `month`. It was in
a stay if all of that month is of it, or if the conversation names a place of that country; of any other month that was in part
in a stay nobody knows, and nothing is said.

On the day of a trip the same hour can be of two places, and a moment can be of the last day of one stay and of the first of the
next. An hour that a conversation says is taken in the place where its person can have been then, in the time that was asked about.
If that was possible in two, and it does not say which, only the day is kept, without a place. So is an hour that the clocks of there
skipped, or had twice, when they changed: it keeps its day, and its place if it is known.

A question keeps the hours that it was written in, and its answer is read with those, also if it comes after a stay was added. The
records are given their place with the `stays` that the profile has now, so a stay that is added later reaches them with
`harvest_dates.py`. It takes the time of the record as it is now, not the one of its answer, and never changes a place
that is there. A record that has only its day or its month gets none: when its answer was accepted, the time that was asked about
could say where it was, and the record does not keep that time. `look.place` lists those of a stay, each time anew, for who knows
where they were. A day that the command finds itself is kept as that same date in the hours in which the record is read: those of
the place that it has already, or of home. If that day had not begun there when it was told, the record stays without its time,
and is listed there too.

Of a place whose zone is not known, a day that had begun there and not yet at home can be left with no date.

**Before going back to a version earlier than 3.36.0**, take `stays` out of the profile: it is not read there, and the hours of those
days would be the usual ones, with nothing that says it.

**What was written before** gets its time with a command of its own, in the memory of the being that runs it:

    python3 <runtime>/scripts/harvest_dates.py --config /abs/sueno.json            # what it would do; writes nothing
    python3 <runtime>/scripts/harvest_dates.py --config /abs/sueno.json --apply

It reads which events each answer came from, asks their hours to the stores that gave them, and for a conversation takes also
the one day that the text names if it is of the time asked about. What happened in a stay and has no place gets it too; one that
is there is never changed. Each record gets a new revision with its history kept. A time
that is there is never changed, so it can be run again. In `look` it lists the records whose text names a day that is not of their
events: `utc` is how an earlier version wrote the evenings, and `other` can be right. `unknown` are the ones that stay without
their time and whose text names whole dates. Any of them can be the day of a meeting to come, or the one on which it was told:
who knows what the record tells reads it, and corrects it by hand. The command never does.

It does the same for what the capture of before the sleep wrote (`portable-batch`): each of those records quotes its messages by
their hash, and the artifact that it names keeps them with their hours. It needs those of all of them, also of the ones that came
with a memory that it took in: with some, nobody knows when it began or ended, and it stays without its time, counted with why.
A hash that a message only mentions is not a source, and a day without its hour is no hour. `received` is when they were captured, and is not used.

A day with no hour, whoever writes it, is kept as an hour of that day where the person lives, and its noon is of that day almost
everywhere. Midnight in UTC is not: in Córdoba it is the evening before. `look.midnight` lists the records of the memory that have
such a time and do not say that it is to the minute; whether it is wrong is for who knows what it tells, and nothing changes it here.

## Project knowledge converges in the project's own record

The owner's decision (2026-12-22): the harvest turn also brings the
conversation's project context up to date, so the project's cold state
converges. Project knowledge goes to the project's own record through that
turn, never to DMK. In the same answer, the Topic updates that record with its
own tools, wherever its project keeps state (repository docs, goal record,
cockpit, its own notes), with the period's decisions, state and traps. It then
lists what it updated in the block as `project_updates`, each with `where`,
`what` and the numbers of the `project` items it files (`items`), or gives
`"nothing to update"`. The script never writes project files. It keeps
`project_updates` verbatim in the answer record (secret-like values withheld)
and shows them in the night report, under "Project updates, by Topic". A
`project` item that no update names, including a `dmk` item the boundary
routed to a project note, is flagged there as `project item not filed`. A malformed `project_updates` never refuses the answer. It is treated
as absent: the items still go through, the report says `project_updates
malformed: <reason>`, and every `project` item is flagged as not filed.

## The questionnaire

The questionnaire states the boundary above to the answering conversation,
with its kinds, the test and the `why_durable` and `context` fields. It asks
the answerer to check `dmk_recall` and declare `already_in` or `corrects`. It
also says that project knowledge is `project`, and asks the Topic to update its
own project record in the same turn and list it in `project_updates`. The exact text, including the closed
answer block, is `QUESTIONNAIRE` in `scripts/session_harvest.py`.

## Profile

~~~json
{
  "schema": "dmk.session-harvest-profile/v1",
  "being": "BEING",
  "mode": "dry-run",
  "timezone": "America/Argentina/Cordoba",
  "state_dir": "/private/state/session-harvest",
  "inventory": [{
    "kind": "core-entries", "owner": "BEING",
    "transcript_roots": {"claude": ["/private/claude/seat-a/config/projects",
                                    "/private/claude/seat-b/config/projects"],
                         "codex": ["/private/codex/sessions"]},
    "entries": [{"entry": "/private/state/daimon-TOPIC/entry.json", "conversation": "<chat>:<thread>"},
                {"entry": "/private/state/daimon-OTHER", "name": "other", "conversation": "<chat>:<thread>"}]
  }],
  "budget": {"max_sessions_per_night": 6, "min_completed_turns": 2, "initial_lookback_days": 7},
  "window": {"hold_hours": 6},
  "quota": {"status_file": "/private/account-pool/status.json", "min_remaining_fraction": 0.25},
  "routing": {
    "dmk": {"memoryctl": "/owner/dmk/runtime/current/scripts/memoryctl.py", "shelf": "library",
            "binding": "/owner/bindings/claude-dmk.json", "pool": "main",
            "labels": "/owner/labels/registry.json"},
    "skills": {"repo": "AlterMundi/Skills", "outbox": "/private/state/session-harvest/skills-outbox"},
    "context": {"outbox": "/private/state/session-harvest/context-outbox"},
    "experiments": [{"name": "integradora-replicability", "log": "/owner/goals/experiment-log.md"}]
  }
}
~~~

`timezone` is where the being's person lives, and `stays` the times that they were in another place
([When it happened](#when-it-happened)).

`inventory.owner` must equal `being`: a profile reads only its owner's own
new-core entries. Another daimon uses the same mechanism with its own profile
and entries; nobody harvests another being's sessions.

**The profile names pairs.** Each entry is an `entry` path plus the
`conversation` key of the Topic it is expected to serve. A conversation is
named once. What is not named is neither asked nor read; to stop harvesting
a Topic, remove its pair. `transcript_roots` maps each harness to a list of
absolute directories; a scalar is refused at load.

**Retired keys are refused, not ignored.** `load_profile` fails, with a
message saying how to write the pair, on an entry without a conversation key
and wherever these appear (profile, source or entry):
- the Gateway addressing keys `destinations`, `exclude_titles`, `sleep_topic`,
  `exclude_session_ids` and `selector`;
- the negative lists `exclude_conversations` and `exclude_entries`.

A `gateway-sqlite` source is an unknown inventory kind. An unknown extra key
(a `database` on a source, say) is never read.

**Not named, not counted (follow-up).** The night report should count the
being's existing entries that are not named. There is no registry of a
being's entries to count from without reading them, so this stays an owned
follow-up (see the CHANGELOG).

## Inventory sources

`inventory` is one `core-entries` source object or a list of them; every
source names the same `owner` as the profile. Session keys in cursors and
answers are `core:<entry name>:<core session ID>`, for example
`core:<entry name>:<chat>:<thread>~2`.

For each registered new-core entry the harvest:

- reads `entry.json` (an entry path may be the file or its directory). An entry
  that does not exist yet, such as a conversation that has not moved to the new
  core, is skipped with a note in the night report. An entry whose `being` is
  not the profile owner (compared case-insensitively) is skipped with a note,
  and so is an unreadable entry; the rest of the night goes on.
- validates the shape of `entry.json` and of every core document it reads; a
  wrong shape (for example a JSON array) is an "unreadable" note for that
  entry only.
- opens `<entry.dir>/core.sqlite` read-only with `open_core_readonly`. While
  the core runs, its `-wal` and `-shm` both exist and are read as committed
  state; when neither exists the store is opened `immutable`. With only one
  of them (for example a copy of the store and its WAL without the SHM) the
  entry is skipped with a note: an immutable open would ignore committed WAL
  pages, and a read-only open could create the missing file. The harvest
  never writes to the store or beside it. To dry-run on a copy, copy the
  store and its WAL and checkpoint the copy.
- reads, from the `flag_store` each named entry.json names, which
  engine serves the conversation (the engine flag `owners` table), with the
  same opener and rules.
- after the decision, takes each core `session` document of the pair's
  conversation as one session; nothing else in the store is read. Only turns that finished with
  result `completed` count (originals and own-goal continuations); refused,
  interrupted and uncertain turns are not evidence. The turn number is the
  store counter in the turn ID (`t-e0000000263` is 263), and its time is the
  turn's finish time. A session with a running turn is `busy_now`.
- never asks an archived native session (the conversation was renewed): the
  conversation answers from its open session, which does not hold the old
  context.
- locates the session's native transcript, without opening it, and records
  its path in the plan as evidence of what the conversation holds. A missing
  transcript is a note, not a skip. Roots come only from `transcript_roots`
  (per source or per entry), each an absolute directory used literally: list
  each account directory explicitly; a root is never a pattern.

  | Harness | Roots | File |
  |---|---|---|
  | `claude` | `transcript_roots.claude` | `<root>/*/<native_session>.jsonl` (newest copy when several roots have one) |
  | `codex` | `transcript_roots.codex` | `<root>/YYYY/MM/DD/rollout-*-<native_session>.jsonl` |
  | `antigravity` | `transcript_roots.antigravity`, else `<--state-dir>/agy-sdk/app/brain` of `adapters.antigravity` (a conversation that changed of harness) and of `adapter`, in `entry.json` | `<root>/<native_session>/.system_generated/logs/transcript.jsonl` |

The title of a core session is the entry's `conversation.name` (set `title` on
an entry to override it); it is shown in the report and never used to
address. The `plan` output and the night report list every source
with its session and completed-turn counts, and every note.

### Who is asked: each pair by its own declarations

A pair is asked only if its own declarations say yes, each with an exact
value. `decide` takes one pair, receives no sessions, and checks:
- its `entry.json` is readable and belongs to the profile's being;
- its `conversation.id` is exactly the pair key;
- its own store holds that conversation's record, with that `id` and an
  explicit `arbiter: false`;
- the flag store its own `entry.json` names says `new` for the key.

Anything absent, empty, padded, in another format or of another type does
not match, so the pair is held. Nothing another entry declares can hold or
release a pair, and a broken entry holds only its own pair. `decide` never
raises: a path of the pair's own that is not absolute holds it as
`path_rejected:<field>`, and any other error while reading the pair's own data
holds it as `unreadable (...)`. Two named entries
cannot both be eligible for one conversation: pair keys are unique and each
home must equal its own key. Core health should warn when two entries declare
the same home (a follow-up outside the harvest).

Only after the decision are the pair's sessions read, and only the pair's
conversation is ever decoded: `plan` and `collect` filter in the query, so
another Topic's turns and deliveries in the same store never reach the
decoder. An open session
answers. Archived or opening sessions, none at all ("no session to answer
yet") or two open ones mean nothing is asked tonight; the decision itself is
unchanged. One question per conversation is outstanding at a time.

`ingress`, `collect` and `consolidate` take the same decision from current
declarations (`ineligibility`); the request's entry must still be named with
that pair. A held request stays pending, with the reason under
`pending_request.held`, and is never redirected. `ingress` then exits 4,
`collect` returns `held`, and `consolidate` holds the answer until it is
eligible again. A renewal, a harness change or a late reply keeps the request.

Example: a being's harvested Topics, each named with its conversation key.
A named entry that is missing or broken holds only its own pair. A Topic that is
not named, such as the reviewers or the sleep Topic, is neither asked nor
read.

~~~json
{
  "schema": "dmk.session-harvest-profile/v1",
  "being": "BEING",
  "mode": "dry-run",
  "state_dir": "/home/USER/.local/state/dmk-session-harvest/BEING-core",
  "inventory": [
    {"kind": "core-entries", "owner": "BEING",
     "transcript_roots": {"claude": ["/home/USER/.claude/projects",
                                     "/home/USER/.local/state/ACCOUNT-POOL/<account>/config/projects"]},
     "entries": [
       {"entry": "/home/USER/.local/state/daimon-TOPIC-A/entry.json", "conversation": "<TOPIC-A key>"},
       {"entry": "/home/USER/.local/state/daimon-TOPIC-B/entry.json", "conversation": "<TOPIC-B key>"},
       {"entry": "/home/USER/.local/state/daimon-TOPIC-C/entry.json", "conversation": "<TOPIC-C key>"}
     ]}
  ],
  "budget": {"max_sessions_per_night": 6, "min_completed_turns": 2},
  "window": {"hold_hours": 6},
  "routing": {"dmk": {"memoryctl": "/home/USER/.local/share/daimon-memory-kit/runtime/current/scripts/memoryctl.py",
                      "shelf": "library", "binding": "<owner binding>", "labels": "<owner labels registry>"}}
}
~~~

Entry names default to the entry directory without its `daimon-` prefix; set
`name` to choose another. Names must be unique and simple.

Keep `cursors.json` and `answers/`, including expired requests, through any
runtime downgrade. A profile that shared its `state_dir` with an earlier
Gateway harvest keeps that harvest's pending Gateway requests as
`unmapped_pending`; use a new `state_dir`, or expire them first.

## Enabling

Start with `mode: dry-run`. Planning writes the night report and records no
pending request. Switch to `live` only when the core release with the
ingress `harvest` routine path (DaimonApp #1878) runs and the being's sleep
component admits the questions.

Run it inside the existing sleep window, after the memory worker, so harvested
records are indexed on the next cycle.
