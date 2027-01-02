# The one report of the day

What a being's day did, in one message: how it closed, its [sleeps](sueno.md), its [skills](sleep-skills.md), the
[exchange](we-exchange.md) with its other bodies, the tribe and the backup. `scripts/daily_report.py` composes it from what each
step left written, with no model. The report of each night stays as the detail; this one is what is sent.

It is a message, not a question. **It wakes a turn of the being only when there is something to judge**: today, skills that are
not decided. Then it brings the exact orders, and what the being answers is what its person reads. With nothing to judge it is a
notice in the conversation and starts no turn.

Of the tribe it tells who shared what, what is no longer offered, and who could not be read. What came is in quarantine: this
version gives no orders to judge it, and it wakes nobody.

## When

The silence watcher sends it at the end of its check of every five minutes. There is no clock beside it. A day goes from 06:00 to
06:00 UTC, as for [its close](day-close.md):

| Day | What is sent |
|---|---|
| It closed | One, then. With all the sleeps that ended and were not told |
| The first try did not close it | Nothing yet. One when the second is over, with both |
| No try closed it, or none could begin | One, when the try of the latest hour (17:00 UTC) is over, or at 03:00 UTC. It says why |
| At 03:00 UTC a try or a sleep goes on | One, with what is known. The next day's has what ends later, with its date |
| There was no sleep | One, with the rest |
| A record that was set aside for another one, and one of the two changed since | Its title, every day until somebody reads both again |
| The host was off at 03:00 UTC | One, when it is back, if the next day has not ended too |

**Once.** The sending is kept, for the being and the day, before it is done, and then what came of it (`daily-report.json`, beside
the watcher's state; the texts in `daily-reports/`; 14 days of both). If the conversation did not take it, or it is not known
whether it arrived, it is not sent again: the next ones say so, until one that says it is received.

**What comes after it is not lost.** How each try of the close went is kept for 14 days in `day.json`, with the exchange before the
backup begins; a sleep is told when its run says that it wrote what it did (`report` in its wake record), and one that was cut
there is told as such, not as one with nothing new; and what was done with the skills after a report is in the next one, by what
the installer kept and not by its hour. One that changes later and keeps its old hour, as an installation
that was cut and is taken back, is told again only if that hour is of the day before the report. What was done and what is left to decide are read apart: when the second cannot be
checked, the report says so, and it brings no orders and wakes nobody.

## Where

In a conversation of the being that the harvest does not ask, or the turn that it wakes could be taken for the answer to a
question. It is refused if `not_harvested` does not name it with a reason, or if the harvest's profile has it. It enters that
conversation's core by the engine flag, as a `return` from `owner_socket`, with
`{"module": "daily_report", "dedup": "daily_report:BEING:DAY", "wake": true|false, "text": "…"}`.

The core has to know that module, and the conversation has to have been opened: a notice opens none. An earlier core takes it as
an ordinary return, whose answer nobody sees.

**One sender for each being**: a being with bodies on several hosts has this block on one of them only.

## Configuration

In [`sueno.json`](sueno.md#configuration), with the `day` block. Without it nothing of this runs:

    "report": {"conversation": "CHAT:THREAD", "language": "es"},
    "not_harvested": {"CHAT:THREAD": "the report of the day: nobody talks there of what a sleep would ask"}

`language` is the one of the being's person, `en` or `es`. The orders for the being are in English.

`daily_report.py show` prints the report as it would be now and sends nothing; `status` says what was sent. That a report could
not be sent at all is only in the watcher's log: no alert says it yet. To go back, take the block out.
