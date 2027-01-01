# The bodies of one being keep up to date (/we)

One being can live in several bodies, each on its own machine and with its own memory. They are one being living in
several places at once, so none is a copy of another. `scripts/we_exchange.py` keeps them in step without anybody having to
remember it: once a day, each body brings what the others have and it does not.

It is only the trigger. It moves nothing by itself:

- the signed events are moved by daimon-matrix (`daimon sync peer-pull`);
- the memories are exported, recognized and written by [`same_being_sync.py`](same-being-native-sync.md).

## What a run does

For each of the other bodies, first the events and then the memory, page by page until there is no more. Each body brings
and none pushes. No model runs and nobody is woken, in this body or in the other.

**What was lived is taken in as it arrives**, with the body that lived it and its date. A memory that another body of the
being lived is the being's own, so nobody is asked. An empty memory receives everything in its first run; that is not a
special case.

**Nothing is overwritten.** What both bodies changed stays in its two versions in both, and keeps nothing else waiting.
A record that is changed where it was lived goes on as the same one everywhere, with its history. One that is changed in
another body goes on in the same record too, in every body that still has exactly what was changed; where it was also changed
apart, both versions stay. A body with a version earlier than 3.35.0 that receives it keeps its own, with the changed one beside it.

**A memory that was restored gets back what it had given.** A version that follows from the one it has goes on in the same
record. If the record was changed again after the restore, both versions stay. Only a version that this memory went through,
by an exact version in a history that it has, is left out. Two corrections made apart that are equal in everything, number
and source included, count as one.

**What changes how a body acts is not applied.** Skills, instructions and settings go on being each body's own choice. The
signed events stay as received and not adopted, as daimon-matrix keeps them.

A run asks from what this memory has, so there is no list of what is left to do. One that was cut, or a record that
`same_being_sync.py` refuses, is asked for again by the next one. A refused record keeps no other out. Neither does one
that the other body cannot give, as one that is too large for a packet (16 MiB with its history) or one whose provenance it
does not find: what the run says has how many and why, and its links wait with it. The exchange is not whole while there is one.

## When

`dmk-we-exchange.timer` runs it once a day by itself, also if nobody writes to that body, and it does not depend on the
[sleep](sueno.md). If the machine was off or suspended at that hour, it runs when it comes back. A body that does not answer
is tried three times, ten minutes apart: a machine that has just started may have no network yet.

The units are in `templates/systemd/`. To turn it off, disable the timer. If the timer stops by itself, nothing here can say
it: whoever watches the units of that machine looks at it as at any other scheduled one.

## What is told

A try that fails is only in the journal of the unit: that another body does not answer today is normal.

There is one notice for each other body, by age: **seven days** (`TOLD_AFTER`, one number of the kit) without a whole exchange
with it, with the date of the last one. A record that is refused counts as not whole. It closes with the next whole exchange.

There is another one, with the same age, if the recovery point of these writes cannot be closed: what arrived is written, and
what fails is the backup of this memory.

Seven days because a closed laptop, a weekend or a short trip are normal, and nothing is lost by waiting. The bodies'
credentials are given for 30 days, so a week leaves three to repair it.

## When the being's list of bodies changes

Which bodies a being has is a signed list, and daimon-matrix is who verifies and applies it. When another body refuses this
one because its list is old, the service of this body receives the signed changes in that same answer. The exchange only
does what follows from its code:

- `authority_update_pending`: this body restarts by itself to apply them. The exchange asks again every ten seconds, for
  two minutes in all with what the asking takes. A second refusal is final until the next try.
- `embodiment_retired`: the being retired this body. It asks nothing more, neither events nor memory, and there is no
  notice of seven days for it. If the machine has other signed bodies in `events`, they go on. A body that is enrolled again
  is another signed body, and asks by itself. The body may have learned it in another way, by a message or a pull by hand;
  then its service is not there, and `retired_file` is where it left that written.
- `authority_chain_rejected`, `authority_update_needs_endpoint`, `authority_update_not_retained`: a change was given and not
  applied. Nothing changed, and the next run asks again.
- any other refusal is only in the journal, with its code.

A refusal is of the signed body that asked. If its client was replaced meanwhile by another enrolment, nothing is marked and
the new one asks. What is known of a body stays while its client is missing or cannot be read: only a new enrolment that is
seen changes it.

A retirement is told at once, before the other bodies and the next tries, once for each retired body, as a critical incident
with phase `embodiment_retired`, so it also reaches the person. It closes when that body is taken out of `we.json`. A change that was not applied is told at once too, to
the being, once for each body and code, also if a later try goes well. It closes when that body pulls again without that
refusal.

## Configuration

`~/.config/daimon-memory-kit/we.json`. Everything of one being is there and in the files that it names. The code is the same
for every being.

```json
{
  "state_dir": "/abs/state/dmk-we",
  "binding": "/abs/config/we-binding.json",
  "backup_config": "/abs/config/backup.json",
  "alerts_worker_profile": "/abs/worker.json",
  "bodies": {
    "laptop": {
      "events": [{"command": ["/abs/daimon", "--socket", "/abs/matrix.sock", "--client-config", "/abs/weave/client.json"],
                  "key_file": "/abs/weave/capability.key", "target": "embodiment:<of the laptop>"}],
      "memory": ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "being@laptop"]
    }
  }
}
```

- `bodies` names the other bodies, each with `events`, `memory` or both. Bodies that share one memory have only events.
  `events` is a list, since a machine can hold several signed bodies that pull for themselves. The client and the key are
  read in each run, because their renewal replaces them in place. `retired_file` (optional) is where the service of that
  signed body here leaves written that its being retired it.
- `memory` is the command that answers one page of the other body's memory: `same_being_sync.py serve` there. Over ssh, give
  the key only that, in the `authorized_keys` of the other machine; it reads and never writes:

      restrict,command="python3 -B /abs/runtime/current/scripts/same_being_sync.py serve --database /abs/library.db --binding /abs/we-binding.json" ssh-ed25519 …

- `binding` is this memory's own, with the five fields of `same_being_sync.py`. **It names the memory for its whole life.**
  Its fields are part of what identifies each record in the exchange: with another one, every record would arrive at the
  other bodies again as a different one. When the body that it names retires, the binding stays as it is.
- `backup_config` is the one of `backupctl.py`; the memory is the database that it names. A run that writes has one recovery
  point.
- `alerts_worker_profile` is the one of [`sueno.json`](sueno.md#configuration): it says where the notice goes. Without it,
  the notice is only in the journal.
- `legacy` (optional) is the list of `--legacy-…` options of `same_being_sync.py apply`, for a memory with records of the
  exchange that came before it. **The command that serves this memory to the others needs the same options** after
  `--binding …`: without them it cannot give those records.

The other body has the same file, with this one in `bodies`. Each one works also while the other has none.

## By hand

    we_exchange.py run    --config we.json     now, one try
    we_exchange.py status --config we.json     the dates, no text

The text of conversations, the goals and the commissions do not travel. A conversation is of one machine.
