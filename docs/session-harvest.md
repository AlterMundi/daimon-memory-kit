# Session harvest: learning from every conversation during sleep

The sleep window already consolidates captured sources into durable memory. The
session harvest adds a second input: once per night, each of the being's own
work conversations with new activity is asked what it learned that should
become tribal knowledge. This follows Nicolás's direction of 2026-12-05
(original `c46ac01f`).

What it leaves untouched: the capture worker, sleep triage, memory ownership,
existing records and every other being's sessions. It adds no model call of its
own; the only model work is the answer each conversation gives in its own turn.

## Flow

1. **Plan** (model-free, `session_harvest.py plan`). Reads the owner's Gateway
   store and the owner's new-core entries read-only (see
   [Inventory sources](#inventory-sources)): sessions and their completed turns. A session is a candidate
   when it has at least `min_completed_turns` completed turns after its harvest
   cursor. Failed and cancelled turns are not evidence. A session without a
   cursor is asked only about the last `initial_lookback_days` (default 7), never
   about its whole history. The sleep conversation
   itself, arbiter topics and configured exclusions are never asked. Candidates
   are ordered by new activity and capped by `max_sessions_per_night`. An
   optional account-pool snapshot (`quota.status_file`, `remaining_fraction`)
   defers the whole night when below `min_remaining_fraction`. The plan and a
   human-readable night report are written under `state_dir/nights/YYYY-MM-DD/`.
2. **Ask** (`session_harvest.py requests`). Prints one Gateway controller call
   per planned session. The being's sleep conversation sends them with
   `session_request` in its own turn, so each question is attributed to that
   conversation. Before printing, each saved request is revalidated against
   the current profile: it is sent only if its session is still an active
   destination with the same selector and, in `live` mode, is still that
   session's pending request. A plan made before a rollback (for example back
   to the Gateway store alone) or a new exclusion therefore emits nothing
   stale; withheld requests are listed on stderr and keep their pending
   cursor, so an answer that does arrive is still ingested. Each call carries:
   - a request ID derived from (being, session, last turn of the delta), so the
     same delta is asked at most once even if the plan runs again;
   - `report_to_topic: false` (private; no notice in the human's topic);
   - `hold: {start: {all: [{idle: target}, {capacity: target}]}}`: Gateway
     releases it only while the target conversation has no running turn and its
     provider has capacity. A harvest question never steers into running work.
     The `idle` hold condition is added in DaimonApp (see below).
3. **Ingest** (`session_harvest.py ingest`). The answer must end with a closed
   `<harvest>{...}</harvest>` block, or say "nothing new". Malformed answers
   are rejected before the cursor moves. Secret-like values (private keys,
   provider/API tokens, `token: ...`) are replaced and the item is held for the
   owner. The cursor advances to the asked delta only after a valid answer.
   A session's pending request stays its request until it is answered: new
   turns that arrive meanwhile wait, and are asked about after the answer.
   `session_harvest.py expire --request-id ID` gives up waiting explicitly, so
   the next plan can ask again; the expired request is kept, and its late
   answer is still ingested (the cursor never moves backwards).
4. **Consolidate** (`session_harvest.py consolidate [--apply]`). Without
   `--apply`, or in `dry-run` mode, it only prints the effects. With `--apply`
   in `live` mode each item is performed once:

| Destination | Effect |
|---|---|
| `dmk` | A new record through the supported `memoryctl.py add-text` path, tagged `session-harvest`, with provenance metadata (being, session, request, delta end, harvest date). Never `--if-revision`: nothing is overwritten. An item that `corrects` an earlier belief becomes a new record tagged `correction`, so the original stays. |
| `skill_change`, `new_skill` | A proposal file in the skills outbox, named after the target skill, for a pull request to AlterMundi/Skills. CompAII reviews and merges; the harvest never pushes. |
| `context` | A proposal file (role contract, AGENTS context) for the owning repository. |
| `experiment` | One dated line appended to the configured experiment log, only for experiments named in the profile. Unknown experiments are held. |

## The questionnaire

~~~text
What did you learn in this conversation since <last harvest> that should become tribal knowledge?
1. Practices that worked. 2. Operational knowledge and traps. 3. People and context not yet in memory.
4. Mistakes and how they were fixed. 5. For each item, where it should live:
dmk, skill_change (name the skill), new_skill, context (role contract or AGENTS), or experiment (name it).
~~~

The exact text, including the closed answer block, is `QUESTIONNAIRE` in
`scripts/session_harvest.py`.

## Profile

~~~json
{
  "schema": "dmk.session-harvest-profile/v1",
  "being": "compaii",
  "mode": "dry-run",
  "state_dir": "/private/state/session-harvest",
  "inventory": {"kind": "gateway-sqlite", "owner": "compaii",
                "database": "/private/gateway/store.sqlite3",
                "sleep_topic": "Sueño", "exclude_titles": ["SabioGPT", "SabioClaude"]},
  "budget": {"max_sessions_per_night": 6, "min_completed_turns": 2, "initial_lookback_days": 7},
  "window": {"hold_hours": 6},
  "quota": {"status_file": "/private/account-pool/status.json", "min_remaining_fraction": 0.25},
  "routing": {
    "dmk": {"command": ["/owner/workspace/scripts/dmk", "memoryctl.py"], "shelf": "library"},
    "skills": {"repo": "AlterMundi/Skills", "outbox": "/private/state/session-harvest/skills-outbox"},
    "context": {"outbox": "/private/state/session-harvest/context-outbox"},
    "experiments": [{"name": "integradora-replicability", "log": "/owner/goals/experiment-log.md"}]
  }
}
~~~

`inventory.owner` must equal `being`: a profile reads only its owner's own
Gateway store. Another daimon uses the same mechanism with its own profile,
store and sleep conversation; nobody harvests another being's sessions.

## Inventory sources

`inventory` is one source object (the shape above) or a list of sources. A
profile reads at most one `gateway-sqlite` store and any number of
`core-entries` sources; every source names the same `owner` as the profile.

| Kind | Reads | Session key in cursors and answers |
|---|---|---|
| `gateway-sqlite` | the old engine's Gateway store (`sessions`, `turns`) | the Gateway session ID (an integer) |
| `core-entries` | each entry's `entry.json`, its `core.sqlite` (daimon-core store) and the adapter's native transcript | `core:<entry name>:<core session ID>`, for example `core:sabioastra:160773344:491195~2` |

For each registered new-core entry the harvest:

- reads `entry.json` (an entry path may be the file or its directory). An entry
  that does not exist yet, such as a conversation that has not moved to the new
  core, is skipped with a note in the night report. An entry whose `being` is
  not the profile owner (compared case-insensitively) is skipped with a note,
  and so is an unreadable entry; the rest of the night goes on.
- validates the shape of `entry.json` and of every core document it reads; a
  wrong shape (for example a JSON array) is an "unreadable" note for that
  entry only.
- opens `<entry.dir>/core.sqlite` read-only. While the core runs, its `-wal`
  and `-shm` both exist and are read as committed state; when neither exists
  the store is opened `immutable`. With only one of them (for example a copy
  of the store and its WAL without the SHM) the entry is skipped with a note:
  an immutable open would ignore committed WAL pages, and a read-only open
  could create the missing file. The harvest never writes to the store or
  beside it. To dry-run on a copy, copy the store and its WAL and checkpoint
  the copy.
- reads, when the entry names a `flag_store`, which engine serves the
  conversation (the engine flag `owners` table), with the same read-only rules.
- takes each core `session` document as one session. Only turns that finished
  with result `completed` count (originals and own-goal continuations);
  refused, interrupted and uncertain turns are not evidence. The turn number
  is the store counter in the turn ID (`t-e0000000263` is 263), and its time is
  the turn's finish time. A session with a running turn is `busy_now`.
- never asks an archived native session (the conversation was renewed): the
  conversation answers from its open session, which does not hold the old
  context.
- locates the session's native transcript, without opening it for writing,
  and records its path in the plan as evidence of what the conversation holds.
  A missing transcript is a note, not a skip. Where it looks, per harness
  (override with `transcript_roots`, glob patterns allowed, per source or per
  entry):

  | Harness | Default roots | File |
  |---|---|---|
  | `claude` | `$CLAUDE_CONFIG_DIR/projects`, `~/.claude/projects` | `<root>/*/<native_session>.jsonl` (newest copy when several account directories have one) |
  | `codex` | `$CODEX_HOME/sessions` or `~/.codex/sessions` | `<root>/YYYY/MM/DD/rollout-*-<native_session>.jsonl` |
  | `antigravity` | `<--state-dir of the adapter>/agy-sdk/app/brain` | `<root>/<native_session>/.system_generated/logs/transcript.jsonl` |

The title of a core session is the entry's `conversation.name`, and it is also
the `selector` of its controller call. Set `title` or `selector` on an entry to
override them. The `plan` output and the night report list every source with
its session and completed-turn counts, and every note.

### One destination, decided once

Before budgeting or recording anything, the plan resolves which session owns
each destination:

- A session's aliases are its title, its selector (compared trimmed and
  case-insensitively) and its conversation key (`chat:thread`; the Gateway's
  `chat_id:thread_id`, the core's conversation ID). Sessions sharing any alias
  are one destination.
- Exclusions from every source apply to every source and alias:
  `exclude_titles` and `sleep_topic` match titles and selectors,
  `exclude_session_ids` matches session IDs, core session IDs and
  conversation keys. A core conversation the core marks `arbiter` is
  excluded. An excluded session excludes every session of its destination,
  so a selector override can never reach the sleep conversation, and
  excluding a core title also excludes the Gateway topic it replaced.
- When a destination has an active Gateway session and an active core session
  (the old topic and the new-core conversation that replaced it), the engine
  flag decides: `new` keeps the core session, any other engine keeps the
  Gateway session. Without a flag, or with several active core sessions,
  every session of that destination is deferred with a note to resolve it
  (`exclude_session_ids` for the inactive one, or the entry's `flag_store`).
  Nothing is asked twice.

Example: CompAII's Gateway store plus its five new-core entries and the
Integradora's future entry (skipped with a note until it exists). The
reviewer conversations are excluded, as SabioGPT and SabioClaude are.

~~~json
{
  "schema": "dmk.session-harvest-profile/v1",
  "being": "compaii",
  "mode": "dry-run",
  "state_dir": "/home/debian/.local/state/dmk-session-harvest/compaii",
  "inventory": [
    {"kind": "gateway-sqlite", "owner": "compaii",
     "database": "/home/debian/.local/state/compaii-telegram/telegram.sqlite3",
     "sleep_topic": "Sueño", "exclude_titles": ["SabioGPT", "SabioClaude"]},
    {"kind": "core-entries", "owner": "compaii",
     "sleep_topic": "Sueño", "exclude_titles": ["SabioAstra", "SabioFable"],
     "transcript_roots": {"claude": ["/home/debian/.claude/projects",
                                     "/home/debian/.local/state/claude-altermundi/*/config/projects"]},
     "entries": [
       {"entry": "/home/debian/.local/state/daimon-rewrite/entry.json"},
       {"entry": "/home/debian/.local/state/daimon-ratios/entry.json"},
       {"entry": "/home/debian/.local/state/daimon-sabioastra/entry.json"},
       {"entry": "/home/debian/.local/state/daimon-sabiofable/entry.json"},
       {"entry": "/home/debian/.local/state/daimon-brainstorm/entry.json"},
       {"entry": "/home/debian/.local/state/daimon-integradora/entry.json"}
     ]}
  ],
  "budget": {"max_sessions_per_night": 6, "min_completed_turns": 2},
  "window": {"hold_hours": 6},
  "routing": {"dmk": {"command": ["/owner/workspace/scripts/dmk", "memoryctl.py"], "shelf": "library"}}
}
~~~

Entry names default to the entry directory without its `daimon-` prefix
(`rewrite`, `ratios`, ...); set `name` to choose another. Names must be unique.

A harvest question to a new-core conversation is still a Gateway
`session_request` from the sleep conversation; the Gateway hands requests for
conversations served by the new core through their door. The Gateway checks
its `idle` and `capacity` holds against its own sessions and turns, not
against the core conversation that will run the question. Keep profiles with
core entries in `dry-run` until idle and capacity are verified at the actual
core destination, and choose the first `initial_lookback_days` after reading
a dry-run plan: a first harvest of an active conversation can span hundreds
of turns.

## Enabling

Start with `mode: dry-run`. Planning writes the night report and records no
pending request. Switch to `live` only when the sleep conversation exists and
has a standing human original to coordinate under, and when the receiving Gateway
supports the `idle` hold condition. Before that, the `capacity` condition
alone would let a question steer into a running turn.

Run it inside the existing sleep window, after the memory worker, so harvested
records are indexed on the next cycle.
