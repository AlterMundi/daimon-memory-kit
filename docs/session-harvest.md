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
   store read-only: sessions and their completed turns. A session is a candidate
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
   conversation. Each call carries:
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

## Enabling

Start with `mode: dry-run`. Planning writes the night report and records no
pending request. Switch to `live` only when the sleep conversation exists and
has a standing human original to coordinate under, and when the receiving Gateway
supports the `idle` hold condition. Before that, the `capacity` condition
alone would let a question steer into a running turn.

Run it inside the existing sleep window, after the memory worker, so harvested
records are indexed on the next cycle.
