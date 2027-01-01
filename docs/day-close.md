# The close of the day

A being's memory grows in the sleep and in the exchange with its other bodies, and is kept by the backup. With a clock of its
own for each, what a sleep wrote after the backup's hour was only in the copy of the next day. Here they go one after another:

    a sleep ends → exchange with the other bodies → what the tribe shares → backup → one file that says that the day is closed

The steps are the units that already did them: `dmk-we-exchange.service` ([docs](we-exchange.md)) and the worker that makes
the backup, `hmk-memory-worker.service`. The one of the tribe has no unit: it is a few questions, asked here.
`dmk-day-close.service` runs `scripts/day_close.py run`, which starts each one, waits for its end and reads what that run left
written. It has no model, makes no copy and changes no retention.

## When

Only the silence watcher asks for it, at the end of its check of every five minutes, so there is one place that decides and no
clock beside it:

- **After the first sleep of the day that did its whole work.** A day begins at 06:00 UTC, so the sleep of the dawn belongs to
  the day that begins. Later sleeps of that day are in the next close: there is one a day.
- **At 17:00 UTC** if the day is not closed: no sleep ended, or a step failed after the first one.

Each of the two asks once in a day, whatever comes of it, also when systemd refused to start the unit. What was asked and how it
went is in `day.json`, beside the watcher's state, for the last 14 days.
Nothing that goes wrong here is of the sleep: the watcher says it and goes on.

A closed day starts nothing. Neither does a sleep in progress: the day is closed when it ends. Under STOP a sleep writes nothing, so
it is not waited for. One that does not end is waited for until 20:00 UTC; then the file says `in_progress`, and the sleep goes on
after the close.

**One writes at a time.** A run of the sleep pipeline and the close share one turn (`turn.lock`, beside the watcher's state), and
each holds it for as long as its process lives. From when the close is asked for until it ends, well or not, no check starts a
sleep or goes on with one. The close waits for a run that is writing, 25 minutes at most (its unit gives that run 20). Without the
turn there is no copy and no file: the unit fails and says so. A run that finds the close at work does nothing, and its sleep goes
on later.

What the file promises is this: no run of the sleep wrote during the copy, and the copy was begun after the last one that ended.
The live conversations of the being write memories too, outside this turn; what they write after the copy began is in the next one.

`interval_seconds` of the backup has to be 43200 (12 hours): with 24 the worker would find that no copy is due, since a sleep can
close the next day earlier than this one. After a close as late as 20:00 UTC, one of the first hours of the next day may still
find it so; that day is then closed at the latest hour.

A sleep writes the answers to what an earlier sleep asked, and asks again. So what is asked tonight is written by the next
sleep, and is in the copy after that one.

## The file

`day.file` of `sueno.json`. It is replaced whole, and only when the day is closed, so a `.path` unit with `PathChanged=` can
wait for it. It has no text of a memory.

```json
{"schema": "dmk.day-close/v1", "day": "2026-12-31", "state": "closed", "trigger": "sleep", "closed_at": "…",
 "sleep": {"state": "done", "ended_at": "…"},
 "we": {"state": "not_whole", "ended_at": "…", "missing": ["laptop"]},
 "tribe": {"state": "whole", "members": {"olive": "read"}},
 "backup": {"state": "verified", "name": "baseline-….sqlite", "sha256": "…", "bytes": 0, "created_at": "…"}}
```

- `trigger`: `sleep`, `latest` or `by_hand`.
- `sleep`: `done`, `none_this_day` or `in_progress`.
- `we`: `whole`, only if each of the other bodies was brought whole in this run; `not_whole`, with who is missing; `failed`;
  `not_run`, also when a condition of its unit held it; `unknown`, if what it did could not be read; or `no_other_bodies`. None of
  them holds the backup or the file.
- `tribe`: `whole`, if each member was read whole this day; `not_whole`, with how each went (`read`, `in_part`, `not_read`,
  `unknown`, or `own` for the being itself); `unknown`, if the step itself failed or was ended; `wrong`, if its block is; or `no_automatic_step`, without one. None
  of them holds the backup or the file.
- `backup`: always `verified`. The worker says that this run's backup phase ended well, no attempt is left open, and the copy was
  begun after the exchange; or it is of before and the memory is known to be as it was then.

- `skills`, only if that step is configured: `compared`, `not_compared` (the day had no sleep), `not_seen`, `failed`, `begun` (it was
  cut) or `unknown`. What was decided is in [its own part of the report](sleep-skills.md#the-report).

If that cannot be proved the file is not written, the unit fails and says why in its journal. The monitor of units cannot watch
`dmk-day-close.service`: it has no timer of its own, and systemd forgets one that ended. That a day was not closed is said by the
[report of the day](daily-report.md); the backup has its own alert.

## The tribe

`scripts/tribe_reading.py` asks each member that the configuration names with daimon-matrix's `source pull --member`. What that
member published as `tribe-shared` and is new lands in quarantine in this body, signed by its author. Nothing is used by
arriving: no model runs, no memory is written and nobody is woken.

How each reading went is kept in a ledger, `tribe.json` beside the watcher's state; what came is in the quarantine of Matrix, and
which ones they were is asked there. It has one row for each being and day: how many publications are new, were withdrawn, are
no longer offered or could not be taken, how the reading went and why. A being is its reference in all of it; its name is only
for reading, and can change. A reason that is not a plain code is kept as `other_reason`. Something told as no longer offered is
not told again if its author withdraws it later.

The report of the day keeps which rows it told, by their `id`, and tells each one once, whichever try or day read it. After 14
days with readings, the rows of a being that nobody was told are added up in one, and the report says of how many days it is.

**Each member is asked once in a day.** That it is going to be is kept before; if that cannot be, it is not asked. A reading that
was cut, or whose answer was lost, is `unknown`: something may have arrived that is not told. It is not asked again until the
next day. If the body here does not take connections it may be starting: it is waited for, 20 seconds at most, before anything is
sent. Only one whose row says that nothing was sent (`asked`) can be asked by the next try of the day.

Nothing that goes wrong here holds the backup or changes what is kept of the exchange. The step is a process of its own, which is
ended after 15 minutes whatever it waits for; the time of the backup is apart. A `tribe` block that is wrong turns off only this
step, and the report says why. With a ledger that cannot be read, or has a row that is not one, nobody is asked: it could be the
one that says who was asked already. The report says it every day until it is repaired, and tells the rows that are right; the
one that was repaired is told then.

If the being names itself, what comes is how many of its own sources are not offered, and why.

Once a body has read another being, an earlier daimon-matrix can fail on its sources: turn this on only when that version is not
what the body would go back to.

## Configuration

In [`sueno.json`](sueno.md#configuration); without the block nothing of this runs:

    "day": {"file": "/abs/day-closed.json", "worker_profile": "/abs/worker.json", "we_config": "/abs/we.json"}

`worker_profile` is the one of the worker that makes the backup: its `database`, `snapshots` and `state_dir` are read. `we_config`
is left out by a being with no other bodies. To read others, `day` has also:

    "tribe": {"command": ["/abs/daimon", "--socket", "/abs/matrix.sock", "--client-config", "/abs/sources/client.json"],
              "key_file": "/abs/sources/capability.key", "members": {"olive": "dm:being:v1:…"}}

with the socket of a body that has the being's mailbox and its `sources` client, not the one of the tribe's conversation. A body
without a mailbox answers `source_reading_unavailable`. To try it, put the being itself as the only member: that brings nothing.

The unit is in `templates/systemd/`. With this on, `dmk-we-exchange.timer` is
disabled. The worker's own timer stays, moved to after 20:00 UTC: it makes the copy also if all this fails.

To go back: take the block out and enable `dmk-we-exchange.timer`.
