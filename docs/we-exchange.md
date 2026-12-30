# The bodies of one being keep up to date (/we)

One being can live in several bodies, each on its own machine and with its own memory. They are one being living in
several places at once, so none is a copy of another. `scripts/we_exchange.py` is what keeps them in step without anybody
having to remember it. It runs when `sueno.json` has a `we` block, as part of the [sleep](sueno.md).

It is only the trigger. It moves nothing by itself:

- the signed events are moved by daimon-matrix (`daimon sync peer-pull`);
- the memories are exported, recognized and written by [`same_being_sync.py`](same-being-native-sync.md).

## What a sleep does

1. **It brings, at its end.** When the sleep has done its work, the body asks each of the others for what is new: first the
   events, then the memory, until there is no more. Each body brings and none pushes, and the other one does not have to be
   awake with a model. A laptop that was closed catches up in its next sleep. A sleep that is interrupted or stopped brings
   nothing. A pull lasts at most 8 minutes; what is left goes on in the next one.
2. **What arrives waits.** It is kept in `state_dir/arrived/`, apart from the memory. Events go to the signed ledger, where
   daimon-matrix keeps them as received and not adopted.
3. **A later sleep asks.** One conversation of the being gets the list (title, date, who lived it, the beginning of its
   summary) and says what it takes and what it leaves, with why. `we_exchange.py show --n N` gives a whole one.
4. **The sleep after that writes** what was taken, with the author and the date of who lived it, behind one recovery point.
   What it left is not brought again, unless its body changes it.

Nothing is overwritten. If both bodies changed the same record, both versions stay, and the question says that it is a
changed version. A record of this memory that comes back unchanged is recognized and not asked about.

A conversation has one question at a time. The harvest and this one take turns with it, and this one uses a place of the
sleep's budget. STOP and the person's return hold it as they hold the harvest. Whatever fails in it is said in the night
report, and the harvest goes on.

## What is told

A try that fails is said in the night report and nowhere else: that another body does not answer today is normal.

There is one notice for each body, by age: **seven days** (`TOLD_AFTER`, one number of the kit) without a whole exchange with
it, or with something of it waiting and no decision in all that time. It says since when. The [silence
watcher](sueno.md#what-is-told) gives it, because no sleep can tell that none happens. It closes with the next whole
exchange that is decided. If the block itself cannot be used, the same seven days tell that, as `we`.

Seven days because a closed laptop, a weekend or a short trip are normal. Nothing is lost by waiting: a pull always starts
from what this memory already has. The bodies' credentials are given for about 30 days, so a week leaves three to repair it.

## Configuration

Everything of one being is here and in the files that it names. The code is the same for every being.

```json
"we": {
  "state_dir": "/abs/state/dmk-sueno/we",
  "decides": "<chat>:<thread>",
  "binding": "/abs/config/we-binding.json",
  "backup_config": "/abs/config/backup.json",
  "bodies": {
    "laptop": {
      "events": [{"command": ["/abs/daimon", "--socket", "/abs/matrix.sock", "--client-config", "/abs/weave/client.json"],
                  "key_file": "/abs/weave/capability.key", "target": "embodiment:<of the laptop>"}],
      "memory": ["ssh", "-o", "BatchMode=yes", "being@laptop"]
    }
  }
}
```

- `bodies` names the other bodies, each with `events`, `memory` or both. Bodies that share one memory have only events.
  `events` is a list, since a machine can hold several signed bodies that pull for themselves.
- `memory` is the command that answers one page of the other body's memory: `same_being_sync.py serve` there. Over ssh, give
  the key only that, in the `authorized_keys` of the other machine; it reads and never writes:

      restrict,command="python3 -B /abs/runtime/current/scripts/same_being_sync.py serve --database /abs/library.db --binding /abs/we-binding.json" ssh-ed25519 …

- `binding` is this memory's own, with the five fields of `same_being_sync.py`. **It names the memory for its whole life.**
  Its fields are part of what identifies each record in the exchange: with another one, every record would arrive at the other bodies again
  as a different one. When the body that it names retires, the binding stays as it is.
- `backup_config` is the one of `backupctl.py`; the memory is the database that it names.
- `decides` is a conversation that the harvest profile already names. `consolidate_in_sleep` must be true.
- `legacy` (optional) is the list of `--legacy-…` options of `same_being_sync.py`, for a memory with records of the exchange
  that came before it.

The other body has the same block, with this one in `bodies`. Each one works also while the other has none.

## By hand

    we_exchange.py status --config sueno.json     dates and numbers, no text
    we_exchange.py pull   --config sueno.json     bring now; it writes nothing in memory
    we_exchange.py show   --config sueno.json --n N

The text of conversations, the goals and the commissions do not travel. A conversation is of one machine.
