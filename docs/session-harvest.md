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
- **Gateway Topics wait** (decided 2026-12-22). A live `plan` skips old-engine
  (Gateway) sessions and records no pending request for them. `requests`, the
  Gateway `session_request` path, is refused (exit 3). They are harvested once
  they move to the new core.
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
The inputs (`PATH_INPUTS` in `scripts/session_harvest.py`) are:

- the CLI `--profile` and `--answer-file`;
- from the profile: `state_dir`, the Gateway `database`, `flag_store`,
  `transcript_roots`, each core `entries[].entry` and its `transcript_roots`,
  `destinations.database`, `quota.status_file`, `routing.dmk.binding` /
  `labels` / `memoryctl`, the skills and context outboxes, and experiment logs;
- from an `entry.json`: `dir`, `flag_store` and the adapter's `--state-dir`;
- from the binding: `pools[].database`;
- from harvest state: `destinations.json` `flag_stores[]` and a kept answer's
  `pool.database`.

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
2. **Ask.** For a new-core Topic: `ingress` (above). For a Gateway Topic
   (`requests`, refused in live use since 2026-12-22, kept for reference): prints one Gateway controller call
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
3. **Ingest** (`session_harvest.py collect`, or a text-only `ingest`). The answer must end with a closed
   `<harvest>{...}</harvest>` block, or say "nothing new". Malformed answers
   are rejected before the cursor moves. Secret-like values (private keys,
   provider/API tokens, `token: ...`) are replaced and the item is held for the
   owner. The cursor advances to the asked delta only after a valid answer.
   A session's pending request stays its request until it is answered: new
   turns that arrive meanwhile wait, and are asked about after the answer.
   `session_harvest.py expire --request-id ID` gives up waiting explicitly, so
   the next plan can ask again under a new request ID (the Gateway keeps a
   request ID's identity, so a renewed question never reuses one). The new ID
   is never that of a retained expired or answered request, and it stays
   stable through ordinary replans. Before expiry the request's range is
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
  "inventory": {"kind": "gateway-sqlite", "owner": "compaii",
                "database": "/private/gateway/store.sqlite3",
                "sleep_topic": "Sueño", "exclude_titles": ["SabioGPT", "SabioClaude"]},
  "budget": {"max_sessions_per_night": 6, "min_completed_turns": 2, "initial_lookback_days": 7},
  "window": {"hold_hours": 6},
  "quota": {"status_file": "/private/account-pool/status.json", "min_remaining_fraction": 0.25},
  "routing": {
    "dmk": {"memoryctl": "/owner/dmk/runtime/vX/scripts/memoryctl.py", "shelf": "library",
            "binding": "/owner/bindings/claude-dmk.json", "pool": "main",
            "labels": "/owner/labels/registry.json"},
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

The title of a core session is the entry's `conversation.name`. Set `title` on
an entry to override it. A `selector` set on an entry is a constraint, not
what is sent: it must resolve to the session's own conversation (below), and
the controller call always carries the canonical selector. The `plan` output and the night report list every source with
its session and completed-turn counts, and every note.

### One destination, decided once

Before budgeting or recording anything, the plan decides which session, if
any, may be asked for each conversation. The same decision is repeated when
`requests` emits a saved plan.

1. **Effective targets come from the receiving Gateway.** The profile block
   `destinations` describes the Gateway: `human` (owner ID), `chat`, the
   `general` topic, configured `targets` (`thread`, `name`),
   `discover_owned_sessions` (default `true`) and optionally `database`
   (default: the `gateway-sqlite` source's store). From that store, read-only,
   the harvest builds the effective target inventory the way the Gateway does
   (DaimonApp `store/creation.rs` `interaction_profile_on`):
   - configured targets;
   - enrollments (the Gateway's own enrollment query);
   - owned new-topic sessions;
   - discovered owned sessions;
   - owner titles that rename a target.

   Display titles come from the topic catalog (`interaction_target_labels`),
   not from the sessions being harvested.
2. **Each session is addressed by a selector that can only reach it:**
   `general` for the general topic, or `tN` when topic N is a confirmed
   target. A session whose topic is not a target is held. A configured
   selector (`selector` on an entry) is resolved with the Gateway's rules
   (`selected`, `interaction.rs` `resolve`, `interaction_select`):
   - strip `/self#` or `#`;
   - then `general`;
   - then `tN`/`TN`, where `N` is read as the Gateway reads it: a signed
     ASCII 64-bit integer (`t+2`, `t002` and `T2` all mean topic 2; `t٢`
     with a non-ASCII digit is not a topic number but a name);
   - then target names (without case);
   - then whole display titles. These are trimmed, with runs of whitespace
     read as one space, and without case. A title longer than 128 bytes, one
     with a control character or any of ``#`"'<>``, `general` (ASCII, any
     case), or one shaped like an ASCII `tN` never matches.

   The selector must reach exactly the session's own conversation, or the
   session is held. Only the canonical selector (`general` or the ASCII
   `tN`) goes on the wire. A configured selector is only a check that must
   reach the same conversation. The same rules apply again when a saved plan
   is generated, so an enrollment added later cannot redirect a question. A
   saved plan whose selector is not the session's current canonical selector
   (for example a plan written by an earlier version with a name selector) is
   withheld: run `plan` again. A withheld plan from `dry-run` recorded no
   pending request, so a new plan may ask at once. One from `live` did: its
   request ID stays the session's pending request, and a new plan skips the
   session as already asked. Keep that plan, reconcile the pending question
   first (ingest its answer, or `expire` it once it is known not to have been
   sent or no answer is expected), and only then plan again. A withheld
   regeneration is never evidence that the question was not sent.
   Without `destinations` only the earlier Gateway-only behaviour remains: a
   Gateway topic is addressed by its title (two topics with one title are
   held), and no core conversation is asked.
3. **Exclusions apply to the resolved conversation.** `exclude_titles` and
   `sleep_topic` from every source are resolved like selectors.
   `exclude_session_ids` matches session IDs, core session IDs and
   conversation keys. A core conversation marked `arbiter` is excluded. Any
   session whose own conversation, or the conversation its selector reaches,
   is excluded is never asked.
4. **Ownership fails closed.** The engine flag stores come from the entries
   (`flag_store`), from any source's `flag_store` and from earlier nights.
   - Readable flag: a conversation with no owner row is served by the old
     engine (the flag's `Owner::DEFAULT`). A core session is asked only when
     the flag gives its conversation to `new`. A Gateway session is never
     asked when the flag gives its conversation to `new`.
   - Unavailable flag, decided per conversation. A flag store that is
     missing or unreadable cannot answer for any conversation, so every
     conversation is held. When all stores are readable but disagree about
     one conversation, only that conversation is held. The others are
     decided normally.
   - No flag integration at all: Gateway topics behave as before, a core
     session is never asked, and a moved conversation is held.
   - An owned entry whose `core.sqlite` is missing or has no session yet
     still contributes its declared conversation and flag store.
5. **At most one session per conversation.** If more than one active
   session remains for a conversation, all of them are held.
6. **One outstanding question per conversation.** Each pending request
   records its conversation (`destination`) and its own turn range. A session
   is not asked while any session key, in any source, has a pending request
   for the same conversation. A pending request written before this version
   is mapped through its session's conversation, or through the conversation
   in its `core:` key. The mapping is kept in `destinations.json` whenever it
   is learned, by `plan` or by `requests` revalidating a saved plan, so it
   survives the source being removed. The record's own cursor and turn range
   are not changed. A request that cannot be mapped stays
   listed in the plan's `unmapped_pending` and in the notes: answer it or
   expire it.

`state_dir/destinations.json` keeps:
- what readable entries said about their conversations: key, title, arbiter
  flag and flag store;
- the pending mappings.

While an entry is unreadable, or after it is removed from the profile (a
rollback to the Gateway store alone), its conversation stays held. Its
arbiter exclusion still applies, and its moved status still requires a
readable engine flag. A core turn whose finish time is out of range makes
only that entry unreadable.

Example: CompAII's Gateway store plus its five new-core entries and the
Integradora's future entry (skipped with a note until it exists). The
reviewer conversations are excluded, as SabioGPT and SabioClaude are.

~~~json
{
  "schema": "dmk.session-harvest-profile/v1",
  "being": "compaii",
  "mode": "dry-run",
  "state_dir": "/home/debian/.local/state/dmk-session-harvest/compaii",
  "destinations": {"human": 160773344, "chat": 160773344, "general": 352477,
                   "targets": [{"thread": 339431, "name": "Nexus"}, {"thread": 348249, "name": "Field"}],
                   "discover_owned_sessions": true},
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
a dry-run plan with representative existing cursors: a first harvest of an
active conversation can span hundreds of turns. Before a rollout or a rollback,
explicitly exclude moved conversations that a Gateway-only profile still
lists, and reconcile pending IDs and saved plans while a reader that knows
these records is installed. Keep `cursors.json`, `answers/` and
`destinations.json`, including expired requests, through any runtime
downgrade.

## Enabling

Start with `mode: dry-run`. Planning writes the night report and records no
pending request. Switch to `live` only when the sleep conversation exists and
has a standing human original to coordinate under, and when the receiving Gateway
supports the `idle` hold condition. Before that, the `capacity` condition
alone would let a question steer into a running turn.

Run it inside the existing sleep window, after the memory worker, so harvested
records are indexed on the next cycle.
