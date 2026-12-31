# The close of the day

A being's memory grows in the sleep and in the exchange with its other bodies, and is kept by the backup. With a clock of its
own for each, what a sleep wrote after the backup's hour was only in the copy of the next day. Here they go one after another:

    a sleep ends → exchange with the other bodies → backup → one file that says that the day is closed

The steps are the units that already did them: `dmk-we-exchange.service` ([docs](we-exchange.md)) and the worker that makes the
backup, `hmk-memory-worker.service`. `dmk-day-close.service` pulls them in and waits for each. Then `scripts/day_close.py record`
reads what they did and writes the file. It has no model, makes no copy and changes no retention.

## When

- **After the first sleep of the day that did its whole work.** The silence watcher starts the unit at its next check, within
  five minutes. A day begins at 06:00 UTC, so the sleep of the dawn belongs to the day that begins. Later sleeps of that day are
  in the next close: there is one a day.
- **At 17:00 UTC (`dmk-day-close.timer`)** if no sleep closed it, if a step failed, or under STOP. When the day is closed
  already, the steps run and the file stays as it was; the backup makes no copy inside its interval.

`interval_seconds` of the backup has to be 43200 (12 hours): from a close at the latest hour to the next one there are 13. With
the 24 hours of before, a close that comes earlier than the day before's would find that no copy is due.

A sleep writes the answers to what an earlier sleep asked, and asks again. So what is asked tonight is written by the next
sleep, and is in the copy after that one.

## The file

`day.file` of `sueno.json`. It is replaced whole, and only when the day is closed, so a `.path` unit with `PathChanged=` can
wait for it. It has no text of a memory.

```json
{"schema": "dmk.day-close/v1", "day": "2026-12-31", "state": "closed", "closed_at": "…",
 "sleep": {"state": "done", "ended_at": "…"},
 "we": {"state": "not_whole", "ended_at": "…", "missing": ["laptop"]},
 "tribe": {"state": "no_automatic_step"},
 "backup": {"state": "verified", "name": "baseline-….sqlite", "sha256": "…", "bytes": 0, "created_at": "…"}}
```

- `sleep`: `done`, or `none_this_day`.
- `we`: `whole`, `not_whole` (with who is missing), `failed`, `not_run` or `no_other_bodies`. None of them holds the backup.
- `tribe`: what is learned with others has no automatic step yet. This is its place, and the file does not say that it was done.
- `backup`: always `verified`: a copy made after the exchange and the sleep, or one of a memory that did not change since.

If the backup failed or is from before, the file is not written, the unit fails and says why in its journal. Whoever watches the
units of that machine looks at `dmk-day-close.service` and its timer as at any other scheduled one; the backup has its own alert.

## Configuration

In [`sueno.json`](sueno.md#configuration); without the block nothing of this runs:

    "day": {"file": "/abs/day-closed.json", "backup_config": "/abs/backup.json", "we_config": "/abs/we.json"}

`backup_config` is a file with the `database` and `snapshots` of the periodic backup. `we_config` is left out by a being with no
other bodies. The units are in `templates/systemd/`. With this on, `dmk-we-exchange.timer` is disabled. The worker's own timer
can stay, later than the latest hour: it makes the copy also if all this fails.

To go back: disable `dmk-day-close.timer`, take the block out, and enable `dmk-we-exchange.timer`.
