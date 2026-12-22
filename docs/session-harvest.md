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
  that original. Anything else is `held`: nothing is recorded and the request
  stays pending for the owner. The answering harness is read from that turn's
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
none), valid refs and names, no shared name, well-formed overrides. A binding
names a body, not an embodiment, so a registry with overrides derives no
label. Either case holds the item (`attribution_hold`).

**Paths are refused, never interpreted.** Every path input of the harvest
must be absolute (start with `/`) before it is used. This is the same rule as
the #142 launcher. A relative path, `.`, a literal `~` or `~user` and an empty
value are refused with the input's name, and the command exits 2. Nothing is
expanded, resolved against a working directory or taken from the environment.
Those are the only refusals: `%`, `?`, `#`, `[`, `]` and spaces are ordinary
characters in a name, and every reader opens the file it is named, literally.
SQLite stores (core stores and engine flag stores) are opened by one function,
`open_core_readonly`, which builds the URI with `Path.as_uri()` so that a name
is never decoded or cut at a query or fragment. A transcript root is
`glob.escape`d, so only the adapter's own layout below it is a pattern.
The inputs (`PATH_INPUTS` in `scripts/session_harvest.py`) are:

- the CLI `--profile` and `--answer-file`;
- from the profile: `state_dir`, `flag_store`, `transcript_roots`, each core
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
`python -B memoryctl.py add-text --create-only ...`, with `HMK_DB_PATH` and
`HMK_AGENT_MEMORY_BASE` set to the binding's pool, whatever the environment
names. As in the workspace wrapper since #142, every pool variable
(`HMK_DB_PATH`, `HERMES_DB_PATH`, `HMK_AGENT_MEMORY_BASE`, `AGENT_MEMORY_BASE`,
`HMK_BASE_DIR`, `HERMES_AGENT_MEMORY_BASE`) is set to that one pool, and no
inherited `HMK_VAULT_DIR` is kept. A workspace wrapper (`scripts/dmk`) sources its own `.env` after
receiving its environment and can redirect the write. `routing.dmk.command`
is therefore not accepted, even beside a valid `memoryctl`, and a missing, relative or misnamed runtime holds
the item.

**A retry after a lost checkpoint** is acknowledged only when the record under
the item's title has the writer-normalized text and exactly the provenance the
item supplied: every field, `reported_at` included, and no other field. An
absent `source_instance` must be absent there too. Otherwise the item is held
and never overwritten.

## Flow

1. **Plan** (model-free, `session_harvest.py plan`). Reads the owner's
   new-core entries read-only (see [Inventory sources](#inventory-sources)):
   sessions and their completed turns. A session is a candidate when it has at
   least `min_completed_turns` completed turns after its harvest cursor.
   Failed and cancelled turns are not evidence. A session without a cursor is
   asked only about the last `initial_lookback_days` (default 7), never about
   its whole history. Arbiter conversations and configured exclusions are
   never asked. Candidates are ordered by new activity and capped by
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
   `session_harvest.py expire --request-id ID` gives up waiting explicitly, so
   the next plan can ask again under a new request ID. The new ID is never
   that of a retained expired or answered request, and it stays stable
   through ordinary replans. Before expiry the request's range is
   snapshotted. For a request planned before requests kept their range, the
   range is recovered from the night plan that asked it. If no plan names it,
   the answer records `since_turn: null` with a `provenance` note; the range
   is never inferred from a later cursor. The expired request is kept, and
   its late answer is still ingested. The cursor never moves backwards, and
   ingesting removes the matching expired record.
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
  "inventory": [{
    "kind": "core-entries", "owner": "compaii",
    "flag_store": "/private/engine-flag/flag.sqlite",
    "exclude_conversations": ["160773344:339431"], "exclude_entries": ["sueno"],
    "transcript_roots": {"claude": ["/private/claude/seat-a/config/projects",
                                    "/private/claude/seat-b/config/projects"],
                         "codex": ["/private/codex/sessions"]},
    "entries": [{"entry": "/private/state/daimon-rewrite/core/entry.json"},
                {"entry": "/private/state/daimon-integradora", "name": "integradora"}]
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

`inventory.owner` must equal `being`: a profile reads only its owner's own
new-core entries. Another daimon uses the same mechanism with its own profile
and entries; nobody harvests another being's sessions.

Exclusions belong on the source: `exclude_conversations` or `exclude_entries`
on the profile or on an entry is refused. `transcript_roots` maps each
harness to a list of absolute directories; a scalar is refused at load.

**Retired keys are refused, not ignored.** The Gateway addressing keys
`destinations`, `exclude_titles`, `sleep_topic`, `exclude_session_ids` and
`selector` make `load_profile` fail, wherever they appear (profile, source or
entry). Name an exclusion by conversation key (`exclude_conversations`) or by
entry name (`exclude_entries`), never by title. A `gateway-sqlite` source is
an unknown inventory kind. An unknown extra key (a `database` on a source,
say) is never read.

## Inventory sources

`inventory` is one `core-entries` source object or a list of them; every
source names the same `owner` as the profile. Session keys in cursors and
answers are `core:<entry name>:<core session ID>`, for example
`core:sabioastra:160773344:491195~2`.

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
- reads, from the entry's `flag_store` and the source's `flag_store`, which
  engine serves the conversation (the engine flag `owners` table), with the
  same opener and rules.
- takes each core `session` document of the entry's own conversation as one
  session. Sessions of any other conversation in the store are not
  addressable and are listed as not asked. Only turns that finished with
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
  | `antigravity` | `transcript_roots.antigravity`, else `<--state-dir of the adapter>/agy-sdk/app/brain` | `<root>/<native_session>/.system_generated/logs/transcript.jsonl` |

The title of a core session is the entry's `conversation.name` (set `title` on
an entry to override it); it is shown in the report and never used to
address or exclude. The `plan` output and the night report list every source
with its session and completed-turn counts, and every note.

### Who is asked: core data only

Before budgeting or recording anything, the plan decides which session, if
any, may be asked for each conversation. Only core data decides:

1. **The entry is in the profile.** Nothing else is inventoried.
2. **The conversation is the entry's own**, from its `entry.json` and its
   core record. The question goes to that conversation through the core
   ingress; there is no selector, title or target list.
3. **Exclusions** name a conversation key (`exclude_conversations`) or an
   entry (`exclude_entries`). A conversation is excluded when any entry that
   records it is excluded, or when any core record of it says `arbiter`.
   Every record must say `arbiter: false` explicitly; a missing record or
   field holds the conversation. An entry that is unreadable tonight holds
   the conversation it names.
4. **The engine flag says `new`.** The flag stores come from the entries and
   the sources (`flag_store`).
   - A conversation with no owner row is served by the old engine (the flag's
     `Owner::DEFAULT`) and is not asked.
   - A flag store that is missing or unreadable holds every conversation;
     stores that disagree about one conversation hold only that one.
   - Without any flag store, no conversation is asked: a core question needs
     ownership proof.
5. **At most one session per conversation.** If more than one active session
   remains for a conversation, from one entry or several, all of them are
   held.

Rules 2–5 are **one decision per conversation, over the whole profile**
(`conversation_decisions`). Every entry and every flag store that mentions a
conversation is evidence about it, and any disagreement, arbiter signal or
ambiguity makes it ineligible. Nothing is decided per entry.
6. **One outstanding question per conversation.** Each pending request
   records its conversation (`destination`); a pending request written
   before that is mapped through the conversation in its `core:` key. A
   session is not asked while any session key has a pending request for the
   same conversation. A pending request that names no conversation (one
   written for a Gateway session by an earlier version) stays listed in the
   plan's `unmapped_pending` and in the notes: expire it.

No old-engine store, and no other database, is opened to decide any of this,
so none can change who is asked.

**The same decision is made again before anything is used.** `ingress`,
`collect` and `consolidate` recompute the plan's whole-profile view
(`addressing`, the function `plan` uses) from current data. The
conversation's decision must be eligible, and the request's session must
still be a session of that conversation in an entry that still serves it.
An archived session stays valid, so a harness change or a late reply keeps
the request, its destination and its provenance. `ingress` also holds while
another request is outstanding for the same conversation.
- On any mismatch the request stays pending, with the reason recorded under
  `pending_request.held`, and nothing is redirected.
- `ingress` prints `{"state": "held", "reason": ...}` and exits 4; nothing is
  admitted.
- `collect` returns `held` and records nothing.
- `consolidate` holds every item of a kept answer and performs it once the
  conversation is eligible again.
- Answers record their `destination`.

Example: CompAII's new-core Topics plus the Integradora's future entry
(skipped with a note until it exists). The reviewer Topics are excluded by
conversation key, and the sleep Topic by entry.

~~~json
{
  "schema": "dmk.session-harvest-profile/v1",
  "being": "compaii",
  "mode": "dry-run",
  "state_dir": "/home/debian/.local/state/dmk-session-harvest/compaii-core",
  "inventory": [
    {"kind": "core-entries", "owner": "compaii",
     "exclude_conversations": ["<SabioAstra conversation key>", "<SabioFable conversation key>"],
     "exclude_entries": ["sueno"],
     "transcript_roots": {"claude": ["/home/debian/.claude/projects",
                                     "/home/debian/.local/state/claude-altermundi/<account>/config/projects"]},
     "entries": [
       {"entry": "/home/debian/.local/state/daimon-rewrite/core/entry.json", "name": "rewrite"},
       {"entry": "/home/debian/.local/state/daimon-ratios/core/entry.json", "name": "ratios"},
       {"entry": "/home/debian/.local/state/daimon-brainstorm/core/entry.json", "name": "brainstorm"},
       {"entry": "/home/debian/.local/state/daimon-integradora/core/entry.json", "name": "integradora"}
     ]}
  ],
  "budget": {"max_sessions_per_night": 6, "min_completed_turns": 2},
  "window": {"hold_hours": 6},
  "routing": {"dmk": {"memoryctl": "/home/debian/.local/share/daimon-memory-kit/runtime/current/scripts/memoryctl.py",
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
