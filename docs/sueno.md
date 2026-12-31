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
- `harvest_sueno.py`, the **sleep**, is started only by the watcher
  (`dmk-harvest-sueno.service` has no timer). In each wake it collects the
  answers to what earlier sleeps asked, writes them, and then asks up to three
  Topics, one question each. A question goes to its conversation's own core
  ingress: a routine `harvest` module original with an internal return address.

## Writing in the sleep

With `"consolidate_in_sleep": true` in `sueno.json`, the sleep that collects an
answer also writes it, before it asks anything new. It runs the same
`consolidate` that a person runs by hand (see
[session-harvest.md](session-harvest.md)), with the sleep's own check of STOP and
of the human's return before every item. Without the key nothing changes:
`consolidate --apply --sueno-config <sueno.json>`, by hand, writes.

- **Once each.** Every effect is create-only, keyed `<request>#<item>`. A sleep
  that is cut and starts again, or that a person's `consolidate --apply` meets,
  writes each item once. The two never run at the same time: the second waits
  (`answers.lock` in the harvest state) and starts from what the first left.
- **By the body that lived it.** The record's `source_instance` was fixed when
  the answer was accepted, from the session that answered. Who runs the sleep
  plays no part.
- **One item never stops the others.** An item that cannot be written stays
  pending, with its reason, and the next sleep tries again. A writer that hangs is
  ended after 120 seconds, as a failure of that item.
- A correction is still a new record, a possible duplicate in a first answer is
  still held for a person, and `--write` and `--drop` still decide it.

The night report says, in the section of each sleep:
- `learned in <Topic>, between <A> and <B>, by <body>:` and, for each item, its
  title, its record UID (or where else it went, and why) and its
  `<request>#<item>`. This comes from the saved answers, so it is also said when
  a person applied it, or when the process that wrote it was cut before its report;
- `not applied:` each item that is still not written, with its reason. The
  `unapplied` alert stays open while there is one;
- `not asked:` each Topic that could be asked and had no place, and each one near
  its edge ([below](#who-is-asked-first)).

## Who is asked first

One sleep asks at most `max_requests_per_sleep` Topics, 1 to 3, and at most one
question to each. A question that an earlier sleep asked and nobody answered
yet takes one of the places when it is resumed.

There is one order. **The Topic whose oldest unasked turn has waited longest goes
first**, counted in whole days. That is the one nearest to the edge of its lookback
(`initial_lookback_days`). Between Topics that wait since the same day, the one with
most unasked turns goes first. A turn waits since it was finished. If a question
already covered it and got no answer, it waits since that question.

That last part keeps what v3.23.0 wanted with "the one asked longest ago goes
first": a busy Topic has only new turns after it is asked, so it goes behind the
quiet ones, and a Topic that never answers does not keep its place. The date of the
last question is no longer an order of its own.

**No turn leaves the lookback without a question or a notice.** A Topic whose
session has a cursor loses nothing: its next question starts at the cursor. A
session that never answered is asked only about the last `initial_lookback_days`,
so its older turns drop out. For those:
- `EDGE_NOTICE_DAYS` (7, or half of a shorter lookback) before its oldest unasked
  turn leaves, the Topic is named in the night report with its reason, and an
  `edge` alert opens. It closes when a question about it reaches its core; one that
  was planned and could not be admitted does not count.
- The edge moves only over what was told. Each sleep keeps, for each Topic, the
  date up to which it has spoken (`edges` in `cursors.json`). If no sleep ran for a
  month, if the Topic was held, or if the alert could not be written, the turns
  stay in reach until a sleep has told it, and leave at a later one.
- Without `alerts_worker_profile`, the night report alone counts as telling.
- The first time a sleep sees a Topic, its history before the lookback stays out,
  as before. The report says it once, with no alert: `left out:`, the
  Topic, how many turns and before when. For a Topic that an earlier release
  already asked, that is what was lived before its first question.
- What cannot be read or said of one Topic is named on its own line. The other
  Topics and the alerts go on, and none of its turns leaves.

## Collecting, and requests without an answer

A sleep starts by running `collect` on every pending request, with the same
reader the owner uses by hand. So an answer is collected by the sleep after the
one that asked it. What each request gets:

- **Answered.** The answer is accepted and the cursor moves.
- **Invalid** (the reader refuses it: no closed block, broken JSON, an
  unsupported item, or a turn that the core says was stopped before the end of its
  answer, `stopped_early`, for any reason). It is not collected and the cursor does not move. A finished
  answer never becomes valid, so the request expires in that same sleep.
- **Waiting** (never answered, held, or its record cannot be read). From the
  first later sleep that finds it so, it is told. It expires by itself in the
  `expire_after_sleeps`-th such sleep (default 2). A held or unreadable request
  gains nothing from another admission, so it does not use the wake's budget.
  Sleeps count from the one that gave the question to its core. Before that, only
  refused admissions count, against the same number.

An expiry is the same one the owner has by hand: the range is kept, and the
conversation is asked again under a new request. The sleep that expires a request
does not ask that conversation again; its place goes to another one.

No valid answer that arrived is passed over. Every sleep, before it plans, also
reads the expired requests again, whoever expired them:

- A late valid answer is collected and moves the cursor, so its range is not asked
  again. This holds also after the renewed question was asked or answered.
- A conversation is asked again only when it is known that its core is done with
  the expired question. Two harvest questions in one queue would share a turn, and
  an answer to both is held. While that lasts it is told, whoever expired the
  request.

What decides is the phase of the question in its core, not the state of its turns:

| Where the question is | Asked again |
|---|---|
| Not in the core, and in the ingress journal (the entry is down) | no |
| `queued`: it waits, also behind a Stop, a hold or a pause, or its turn was withdrawn or cut before it was sent | no |
| `submitting`: prepared, or sent and not confirmed | no |
| `accepted`: a turn works on it, or the core restarted under it | no |
| `retained_unsent`: refused by quota, by load or by a session that cannot serve; the core sends it again | no |
| A phase this release does not know, or a store or record that cannot be read | no |
| `uncertain`, `reconciliation`, `interrupted`, `unanswered`, `resolved`: the core never sends it again by itself | yes |
| `answered`, and the answer cannot be used | yes |
| Neither in the core nor in the journal | yes |

A person can still send an `uncertain`, `reconciliation` or `unanswered` question
again by hand after the renewed one was asked. The two may then share a turn: that
answer is held and told, and the range is asked again.

## What is told

At the end of each run, and of each `consolidate --apply`, the open notices are
derived from the saved requests and answers. There is one incident for each:
- a pending request that a later sleep found without a usable answer, or whose
  admission was refused (see [What stops one Topic and what stops all](#what-stops-one-topic-and-what-stops-all));
- a Topic with turns nobody asked about that will soon leave its lookback;
- a request that a sleep expired, until its conversation is asked again or
  answers, also in another session, or the profile no longer names it;
- any expired request, for as long as it keeps its conversation from being asked. If a
  conversation goes back to an engine the harvest cannot ask, take it out of the
  profile;
- an accepted answer with items that are not applied, including the ones held
  for the owner;
- an answer file that cannot be read. It is left as it is, and the sleep and
  `consolidate` go on with the others.

They are written to the capture worker's own outbox, the one the alerts observer
already reads: `alerts_worker_profile` names the worker's profile. An incident
closes when its reason ends, at the next of those runs. A closed incident is never
reopened; a reason that returns opens a new one. An incident carries the request
ID, dates, counts and a fixed reason code, never a title or any text of
an answer. Without the key, or if the outbox cannot be written, the night report
says so and the sleep goes on.

The night report has one section for each sleep, with what it collected, wrote,
expired, resumed and planned. Planning again on the same day keeps the earlier sections. A
sleep that only resumes a request writes its report too.

The watcher has two notices of its own, through the same outbox. The first: a source of
`watch.entries`, or the Gateway store, that it has not been able to read for an hour.
While that lasts it cannot know whether a person is writing, so no sleep starts, a
sleep in progress waits, and no Topic is asked. Every check reads all the sources, also
under STOP. The notice names the source as the watcher does (`core:<entry>`, no path),
since when, and the kind of error. A shorter lock tells nothing. It closes at the first
check that reads the source, or when the entry is no longer in `watch.entries`. If the
outbox cannot be written, the check's own output says so and the next one tries again.
One unreadable source holds all the Topics: the person may be writing in that one.

The second: a person wrote and no sleep has ended after it. Every other notice of the harvest is worked out by a sleep,
so none of them can say that sleeps stopped happening. It is told when the oldest of those turns is three days old (one number
of the kit), or before if by then it is about to leave what the harvest can ask: the lookback less its own notice, 23 days
with the usual 30. Under STOP somebody may want no sleep, and only the second counts; if the harvest's profile cannot be
read, only the three days.

Before the first sleep that ends, the oldest turn the watcher sees counts, by its real age: nobody there knows who learned
from it. So a being that has just moved is usually told at once, and that closes with its first sleep that
ends. If it does not close, the move is not finished for its memory.

Only a sleep that did its whole work counts (`done`): one that is interrupted or stopped each night does not close it. Once
told it stays until a sleep ends after that turn, whatever is done with STOP or cannot be read, and it is not passed on to
a later turn. All the sources are needed to say that nobody writes, and not to say that somebody waits: a turn already
seen is told in time also while another source, or its own, cannot be read. A being to whom nobody writes has no such turn, and is told nothing. The watcher reads the turns as far
back as the last sleep, or before the first one as far as the harvest can ask, so an old turn that no sleep followed is told, and starts one.

The watcher cannot say that its own timer stopped. Whoever watches the units of that machine has to look at
`dmk-sueno-watch.timer` as at any other scheduled one.

## One record per request, and every step can run again

Sueño keeps no per-request state. A request has one record: session_harvest's
pending request, then its answer. A crash needs no recovery path, because the
same command simply runs again:

- **Wakes are recorded on the request.** A live plan made for a sleep records
  the wake that created the request (`wake`, `wakes`).
  - A wake that inherits a pending request from an earlier wake writes itself
    onto that record (`claim`) before touching it.
  - The wake's budget is the number of requests it created or resumed
    (`wake_requests`), and a Topic that has one is not planned again, so there is
    at most one question per wake per Topic.
  - A request with no origin wake, such as one planned by hand, is never
    admitted.
- **The admission is idempotent.** `daimon-engine-flag admit` journals a
  `(conversation, dedup)` once: the journal has `UNIQUE(conversation, dedup)`,
  and a repeat answers `journaled` with `duplicate`. The core also receives an
  original with a dedup key once (`Core::receive_inner`, keyed by conversation
  and key). Admitting `harvest:<request>` again after an interruption changes
  nothing.
- **Every effect of the writing is create-only, keyed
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

These are checked immediately before every effect: a collection, an expiry, each
item written, the plan, the resume and each admission. A running pipeline can outlive a disabled timer, so the check is not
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

### What stops one Topic and what stops all

Any refused admission used to write STOP, which holds every Topic until a person
removes it. Now:

| What was refused | What happens |
|---|---|
| The request does not check against its Topic's current records | That request waits; the others go on |
| The engine flag says that the new core does not own the conversation | The same |
| The admission was answered, and not with "journaled for the new core" | The same |
| The engine-flag command failed for this conversation (it did not say who owns it, or `admit` ended with an error or with no answer in its form), and answered for another | The same |
| One of the two, `owner` or `admit`, failed for every conversation it was called for | STOP, as before, and the report and the STOP file name the command |

A request that its own records refuse calls no command, so it does not count for
that last line. An `admit` that takes too long may have been done, so it is tried
again in the same sleep.

A refused request is told at once and tried again by the next sleep. It expires
like any other after `expire_after_sleeps` refusals. The human's return and a STOP
placed by a person are not part of this: either one still ends everything there.

### By hand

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
in the last 24 hours and says from how many of them something has arrived: an
answer the harvest accepted, with the date of the latest one. The Topics that the
harvest profile names and that never answered are listed apart, and so are the
ones it does not name. For example:

    Coverage: 1 of 4 Topics with human turns in the last 24 h have an accepted harvest answer (latest: alpha 2026-01-20); named by the harvest, nothing arrived yet: beta; no path: Garden, gamma. Read: core:daimon-alpha, ..., gateway.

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
- `profile` is a live harvest profile with `max_sessions_per_night` from 1 to 3.
- `max_requests_per_sleep` (optional, default 1, at most 3) is how many Topics one
  sleep may ask. The smaller of this one and the profile's holds.
- `consolidate_in_sleep` (optional, default `false`) makes the sleep write what it
  collected.
- `flag_cli` and `flag_store` are the owner's `daimon-engine-flag` and its store.
  The receiving core must accept the `harvest` module at its ingress.
- `outbox` is the directory of STOP.
- `expire_after_sleeps` (optional, default 2) is how many later sleeps may find a
  request without a usable answer before it expires.
- `alerts_worker_profile` (optional) is the capture worker's profile, whose
  `inbox` holds the alerts outbox.
- `watch` configures the watcher: `human_id`, `silence_hours`, `entries`,
  `state_dir`, `canary_once` and the fallback, which is off by default.

`sueno_watch.py check --dry-run` and both `status` commands write nothing.

- `recovery` (optional) turns on what the next section says.
- `day` (optional) closes the day after its first sleep: [day-close.md](day-close.md).
- `conversation` (optional) is the sleep's own: [below](#the-sleeps-own-conversation).
- `skills` (optional) compares the being's skills with their repository in the first sleep of the day:
  [sleep-skills.md](sleep-skills.md).

`harvest_recovery.py export` without `--apply`, and its `status`, write nothing either.

## The sleep's own conversation

What the daily cycle has to ask the being about itself, as what to do with its [skills](sleep-skills.md), goes to one
conversation that is only for that: `"conversation": "<chat>:<thread>"` in `sueno.json`. It is one of the new core where the
being can run commands, its entry is in `watch.entries`, and no profile of the harvest names it. It is also in `not_harvested`,
with the reason, so that nobody takes it for a Topic that was forgotten. If one of the first three is missing nothing is asked, it
goes nowhere else, and the report says so.

**A conversation has one origin of questions, for life**, and what was asked there says which, not the configuration, because a
question can still wait there when the configuration has changed. Where the harvest asked once, the sleep does not ask; where the
sleep asked once, the harvest does not, also with `conversation` and `skills` taken out. So the conversation of the sleep is a new
one, never one of work, and to change it another new one is made. Two records say it: the harvest's `cursors.json`, in the
`state_dir` of its profile, and `asked` in `question.json`, in the `state_dir` of the watcher. Nothing prunes them, and a
`state_dir` that moves takes them with it.

It is taken back by hand only, by the being whose sleep it is or by whoever operates its machine:

1. Stop the timers of the sleep, and wait until no run is left.
2. See that no question waits there: not in the journal of the conversation, nor in its core.
3. Keep a copy of the record, and take the conversation out of it: in `question.json`, from `asked`; in `cursors.json`, its
   `core:<entry>:<conversation>~…` entries, and the harvest forgets how far it had asked there.
4. Start the timers.

One function puts the questions there (`sleep_question.py`), one at a time: two in the queue would share a turn. While one may
still wait for its turn no other is sent, nor the same again. One that nobody acknowledged counts as sent until its journal and
its core, read where it went, say that it never arrived. STOP and the human's return are looked at right before it is sent. It
goes as a routine of the `harvest` module, so its answer reaches no person.

## Recovery: what was lived before

A Topic is asked about what it lives. What a being lived before that, in another
engine or before a Topic's first question, is recovered once, from its text.
Without the `recovery` block in `sueno.json` nothing of this runs:

```json
"recovery": {"since": "2026-12-06T00:00:00+00:00", "person": "the name of who writes",
             "chats": ["<chat>"], "leave_out": {"<chat>:<thread>": "why"}, "first_question": {"<chat>:<thread>": "when"}}
```

1. **Export**, by hand: `harvest_recovery.py export --config <sueno.json>` says the
   counts, and `--apply` writes. It reads the Gateway store and, for a Topic that is asked today, its
   own core until its first question, both read-only. It takes only what the person and
   the daimon wrote to each other: no tools, commands, notices or messages between
   Topics. An answer is found by the store's own link from the message to it.
   **Whose it is comes before its text.** Of the old store, only the chats that `chats` names, and only when its own
   turns say that they are of the being in the owner's binding and of no other: the name of a pool is no
   permission. An answer is read where its message was written, when it was sent to who wrote it or to the
   paired person. Of a core, only what everyone in the conversation or the paired person may see. A guest of
   a named chat stays, with their name. The report counts what is of other chats, and nothing of it is read. Secret-like
   values are withheld. Each part has at most 120 000 characters and is a 0600 file in
   `<state_dir>/recovery/parts`; `recovery.json`, beside it, has no text. An old question that
   kept no start stops the export, until `first_question` says where it began. Made again, it adds what
   no part has yet: what was written since, and what a Topic lived in its core when the first export
   could not read it, which `status` names until then. A part that was cut keeps its text and its heading: its "part 1 of 2" counts the
   parts that there were then. It also gives its file again to a part whose
   file is not whole any more, only when its messages give the very same text. When they give fewer parts than were
   cut, `status` says how many, and the others wait.
2. **A Topic that is asked today answers for itself.** It gets an ordinary request that
   names the file, in one of the ordinary places: one, when the sleep has two or more, and those
   that nobody else needs. A Topic with several parts is asked by turns about a part and about what
   it lives now. Its own cursor does not move. "Nothing new" counts as an answer only with the code
   of the file's last line. After two answers that are not usable the part is left out; a question that was
   refused, or that nobody answered, counts nothing.
3. **The others are read by hand, one at a time.** No sleep asks a model for them: its report says how many parts are left,
   and nothing else. `harvest_recovery.py read --config <sueno.json> [<part>]` gives one part to a reader, in one turn, and ends;
   without a name it is the next one that can be read. Nothing asks for another part by itself: whoever ran it looks at what it said, and decides.
   - **What it says**: which part it was; whether the answer is saved, and was read again; the file of the turn;
     how the program ended; and what its provider said of use, as it said it, with no conclusion. It exits with 0 when the answer
     is saved, 1 when there was a turn and it is not, or nobody knows, and 2 only when nothing was asked.
   - **An answer that its provider stopped is no answer**, also an empty one: the part waits. Claude Code says it in its result
     (`safety_stops`), and is told not to ask again by itself, so that a turn is one call.
   - **What to look at**: a program can end with an error without having written its last line, so read the use beside how it
     ended. A `rate_limit_info` that is null does not mean that it was within the plan. Codex goes on with the credits of the account past
     its plan, and does not tell. Of each of its readings a summary is kept, and not all of it: whether there are credits
     (`has_credits`, `unlimited`), the highest `used_percent` of its windows, `limit_reached`, and when it came (`at`, and `came`: `before its
     attempt`, `during its answer`, `after its usage`). One from before an answer says nothing of what that answer used.
   - **A part with an earlier turn and no saved answer is not asked again** until somebody says so. `read` tells what is known of that turn.
     `read <part> --save` saves what it left, with no model, and `read <part> --ask-again` asks again, which is another turn.
     While the reader of an earlier turn is still working, both are refused.
   - When the earlier turns of a part cannot be listed, that is said, and nothing is asked.
   - Nothing deletes the files of the turns: whoever runs the readings removes `<state_dir>/recovery/turns` when all is saved.
   - One `read` at a time, and none while a sleep runs: the second is refused.

   **Who reads is a body of this same being, in the harness in which it lives today**: the one of most of
   the conversations that the harvest profile names, by their open session (of two with the same number, the first that the
   profile names). There is no option to choose another. With no isolated turn for that harness
   (DMK has Codex and Claude) nothing is asked. Each memory says who lived it and who read it.
   The turn has no tools, no kept session, no Topic and no goal, and its configuration is the being's own:
   - **Codex** (`codex_memory_provider`): the program, catalog and credential of `review` in `alerts_worker_profile`.
   - **Claude** (`claude_memory_provider`): what its Claude adapter has in the first of those entries: `claude`, `model` (with
     `model-registry` for a family), `effort`, and the way to its account. That is either `account-pool` with
     `account-pool-broker`, or a proxy on the same machine in `--env`: `ANTHROPIC_BASE_URL` (`http://localhost`, or a port
     of it), with `ANTHROPIC_UNIX_SOCKET` if it listens there. A key, another token and other providers are never
     given to it. The proxy has to guarantee that it does not repeat a refused request with another account: it is asked
     `GET /daimon/never-moved` before each part, and each request has `x-daimon-never-moved: 1`. If it does not answer 204,
     nothing is sent. It takes one seat, once: a limit is not tried again, nor on another seat. The
     reader tells the pool nothing and keeps nothing of an account. With a pool, Claude Code writes its own metadata, a copy of its configuration and a cache of plugins in the
     seat's directory; the text is not there.

   Whose the entry is and what it configures are read at once, and beside the call that gives the text the entry has to
   be still the same: if it changed, nothing is sent.

   A text is read, or asked about, only when it is, whole, the one that was made. If it is not, its part waits, and `status`
   says so. The parts of a Topic that is not asked any more are read by hand too, once no question about them waits; whoever
   answers first, a part has one answer. A request to a Topic about a part is not sent or collected by hand.
4. **Then there is one path.** A saved answer is taken up by the next sleep: compared with the memory, written and told
   as any other. The accepted answer is the mark that its part was read, and only then its file is
   deleted, whether or not its conversation is excluded by then. A possible duplicate is held, as in every first answer.
5. **What was left out can come back**: `harvest_recovery.py again <name> --config <sueno.json>`, with the name
   that `status` gives, or the key of a conversation for all its parts. The text of a
   part that is left out stays where it is until then.
   `harvest_recovery.py leave-out <name> --why <why> --config <sueno.json>` leaves one part out, and no other. Neither runs while a sleep does.

### What moved asleep

`asleep` in `sueno.json` (`{"<chat>:<thread>": epoch seconds}`) names the conversations that moved to the new core with
nobody writing to them, and when. The mover writes a key once, before it starts the new entry, and it stays.

One of them woke when its own core has a turn that began since that moment, whoever or whatever it came from (its person, a
commission, a result, its goal) and however it ended. Nothing else wakes it: that the harvest's profile names it says
nothing. It is read from `core.sqlite` each time and kept nowhere. A turn that was never committed (`preparing`,
`withdrawn`) reached nobody and does not count.

- Asleep: no sleep asks it, also when the profile names it, and a question that was planned before is not admitted. The
  report says so, and does not count it with the Topics that have no path.
- Awake: it is asked as any other, once the profile names it, and only about its turns since that moment. While the profile
  does not name it, the report lists it with those that have no path, or by itself when no person wrote to it that day. A
  question that an earlier planner left about before that moment is not admitted: it expires as any other that is refused,
  and then a new one is asked. Its notice says that nothing failed.
- Its core cannot be read: it is not asked either, and it is listed by itself, neither asleep nor awake.
- Its core is named neither by the profile nor by `watch.entries`: there is nowhere to look. It counts as asleep, unless
  the Gateway shows that its person wrote since; then it has no path.

What it lived before that moment (each turn by when it began) is read by hand in parts, whether it woke or not, as of any other conversation of an
authorized chat, and never in one part with what it lived since (being asleep does not exclude it; `not_harvested` does).
`export` and `status` list the ones that sleep in `asleep`, and the ones of which nobody can tell in `asleep_unknown`: how
many parts each one has, how many are read, and what it waits for.

With an `asleep` of another form, `export`, `again` and `leave-out` write nothing, and a night goes on and says it in its
report. Whom it may name is not asked: the one of a wrong date, or, when it is not an object, everyone.

`sueno_watch.py rules` says how the installed release reads this, for who has to know before writing there:
`"asleep": "woke-by-turn/v1"` is the above. Releases up to 3.27.0 do not know the command and end with 2. The commands of
`session_harvest.py` read only the profile, not `sueno.json`: only a sleep asks.

### What is excluded, and the one permission

What `not_harvested` in `sueno.json` names (`{"<chat>:<thread>": "why"}`) is not recovered, and neither is a chat
that `chats` does not name. Being in the list is what excludes: the reason is for people. With an empty one the
conversation is excluded all the same, and each `harvest_recovery.py` command asks somebody to write it.

**Excluding stops reading and remembering. It does not delete.** While it lasts, nothing of this opens the files of that
conversation, not even to check them, no reader gets them and nothing of them is written in the memory. The files stay
as they were, and when it ends they are used as they are. Deleting them would be another act, and there is no command
for it. An exclusion does not make a file last either: one whose part was read goes, as always.

The permission is asked **once for each effect, beside it** (`harvest_permission.py`), and there are two effects:
giving text to a reader, and writing a memory. One function asks whether the core that gave the part is still this
being's own, then what `sueno.json` says now, then STOP, and then does the effect, with nothing in between. For a
reader, that is where its one attempt is let go to the provider, after everything else of the turn is
ready; for a Topic, the admission of its question. Preparing takes nothing out and needs no permission: what was
prepared and may not go takes nothing from its part, which can be asked when the permission is back. An accepted answer waits, not written, for the same. With the block out of `sueno.json`,
nothing is permitted. A turn that ends when its part was excluded meanwhile is not taken in: it waits in its file for `--save`.

Two limits. Between the last question and the effect there is a moment, and what changes in it arrives late: nothing
revokes an effect that has begun. And what already went is not called back: a Topic that has its question can still
open the file that it names, and a reader that has the text finishes its turn.

Each message of a part has a mark in its heading, and an item gives the marks of what it comes from. By them,
and by nothing else, its record says its `events`, the bodies that lived it (`lived-by`) and who said it
(`said_by`, and `said-by-id`). Without them, or when they do not show it, it says `not known` with what it could
be: the bodies and the authors of the whole part. Somebody is the paired person only by their id, not
by their name, and never because nobody else is known. `read-by` and `source_instance` are the body that read
and wrote it. Project notes, proposals and experiment logs say the same, with the days when it was lived.

A Topic that wakes later is asked from its first turn in the core, so never about what was recovered.
`status` says each part that is left, its size, its turns and what it waits for, what was left out and why, and what was written
after the export. An item of a saved answer that can never be applied is given up with
`session_harvest.py consolidate --apply --drop <request>#<item>`.

To stop it, take the block out of `sueno.json`: the marks and the parts stay. To give it up,
delete `<state_dir>/recovery` too.

## Rollback

1. Run `systemctl --user disable --now dmk-sueno-watch.timer`, and write a STOP
   file in the outbox.
2. Keep the wake records and the logs.
3. Pending requests stay in session_harvest's state; reconcile them there with
   `collect`, `ingest` or `expire`.
4. To go back to writing by hand, take `consolidate_in_sleep` out of `sueno.json`.
   What was written stays, and what was not is told as before.
5. Before selecting v3.23.0 or earlier, set the profile's `max_sessions_per_night`
   back to 1 (those releases refuse any other value) and `max_requests_per_sleep`
   to 1. They ignore the other keys and the fields this one adds, and they do not
   know the edge notice: their next run closes it. They do not write by
   themselves.
6. Before selecting a release that has no recovery, take the block out and let a sleep
   collect, or `expire`, the requests that name a file: an older one would ask them as
   ordinary questions. It holds the items of a recovered answer that are not written yet.
