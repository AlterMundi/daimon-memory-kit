# Names, and the update from v3

The project is **DaimonMemoryKit (DMK)**, https://github.com/AlterMundi/daimon-memory-kit. Its former name,
Hermes Memory Kit or HMK, was retired in v4.0.0. The compatibility window that this page used to give is over.

## The rule

- What is written has the DMK name: commands, variables, tools, schemas, units, files, identifiers, messages.
- What was written before keeps its name where changing it would break a digest, a lineage shared with
  others or somebody's history. Only `scripts/legacy_names.py` knows those names, and only readers import it:
  recall calls in past transcripts, `hmk-native-sync:` and `hmk-snapshot:` lineage, and past learning
  artifacts. `hmk-portable-blocks/v1` in the metadata of past records is passed on and never compared.
- Memories, revisions, past receipts, old issue and PR links and dated reviews are not rewritten.
- `tests/test_retired_name.py` fails if the name comes back outside its list of exceptions, or if an
  exception is no longer needed.

There is one projection domain, `dmk:daimon-…:v2:`. Projections can be rebuilt from their own rows, and no signed
document depends on their former identifiers, so v1 is converted and not kept, not even to verify.

## Updating an installation from v3

v4 does not read `HMK_*` nor a v3 binding. It refuses, writes nothing and goes to no other pool. Both
releases can use the same `library.db` at the same time. Records travel between them in both directions
(`tests/test_legacy_names.py`), so bodies and beings can update on different days.

`legacy_convert.py` says what it would change, changes it with `--apply`, and keeps a copy of each file. A file
with the old variables in a form that it does not know, such as TOML or `Environment=` in a unit, is an error: change it by hand.

1. **Any day before.** `legacy_convert.py lists --apply FILE...` adds `DMK_*` beside `HMK_*` in MCP lists,
   env files and wrappers. v3 ignores the added names. Each reader and writer has to start again
   once to have them. The program that starts them has to accept both binding schemas.
   A binding can also be read by a program that runs a kit pinned to a version before v4. That reader does not accept
   a converted binding: give it a copy of its own, or move it to the selected kit, before step 2.
2. **At rest, in one act.** Select v4, `bindings --apply FILE...`, then for the database of each binding
   `projections --database DB --preimage NEW_FILE --apply`. This is the only moment to convert the projections. Without it
   v4 recalls them, but it cannot verify or renew them. Pin to its v3 directory whatever still runs the old capture: its worker, and
   the kit that an alerts observer reads, because v4 computes other incident identifiers.
   To go back: `projections --undo --database DB --preimage FILE --apply`, select v3 and `restore --apply FILE...`. The undo refuses if
   v4 has projected since. That does not stop the way back: v3 recalls those projections, and cannot verify or renew them.
   If step 4 was done, undo it first with `restore --drop --apply FILE...`.
3. **The capture store is not converted.** Its binding is part of the identity of every stream it wrote. Let the v3
   worker finish what it has, then give v4 a new private state directory and inbox, with the units and
   profiles rendered by v4. Capture starts at its own activation baseline, and everything already learned stays in the library.
   Alerts start empty too: resolve the open ones first.
4. **When nothing reads the old names.** `lists --drop --apply FILE...` removes them. A Gateway profile's `dmkResumeCommands` stays as it is: it is how earlier sessions are recognised. It refuses if a `HMK_*`
   has no equal `DMK_*`. Then remove the `hmk` command.

The conversion module is deleted when the last installation has updated.

## Receiving adoption — 2026-10-15

CompAII, Eko and Oliva have the pinned `daimon-memory-kit` shared skill,
`dmk` command, updated active guidance and the new MCP entry point. Actual
read-only receiving probes found the same owner-bound pools (one, two and one,
respectively), equal results through both recall names, and unchanged existing
chapter IDs, revisions and raw content. Each body has a verified pre-update
SQLite snapshot and an attributed naming record; historical records retain
original names. Private configuration preimages and retired skills are retained
outside discovery. Already-running sessions may still expose the old tool alias.

The code and guidance update is [PR #3](https://github.com/AlterMundi/daimon-memory-kit/pull/3);
the shared package is [Skills #68](https://github.com/AlterMundi/Skills/pull/68).
Current Field cards and open issue descriptions were updated while original URLs,
comments, signed data and dated evidence remain intact. Current cross-repository
references use the maintained project; the old repository remains historical.

A separate capture fix, [PR #4](https://github.com/AlterMundi/daimon-memory-kit/pull/4),
is installed in the existing trusted capture hooks on all three bodies. It reads
the bounded session header before applying the full-source size limit. Selected
sources still require exact complete capture; oversized selected sources remain
visible failures. No source is truncated or admitted merely to clear an alert.

Twelve CompAII failures belonged to one old session outside the selected scope.
New matching receipts verified its exclusion under the unchanged binding; the
supported exclusion control reconciled the retained failures. Alerts confirmed
all twelve resolved at a higher revision, with `work_preserved: false`. This is
verified exclusion, not source capture. There were no new inbox observations or
revisions for this source, no worker invocation and no paid model calls. See the
[sanitized receipt](../evidence/dmk-naming-2026-10-15/capture-resolution.json).
This does not resolve unrelated unidentified historical capture attempts.

Validation: 75 focused naming/upgrade/MCP tests, bootstrap smoke, shared-skill
catalog/package checks, actual three-body MCP probes, and 19 capture-inbox tests
including oversized selected/excluded sources. These updates add no scheduler,
expand no capture scope and enable no native memory provider.


### Hot reload correction

The first hook adoption updated `hooks.json` and wrote trust hashes through
`config/value/write`. That saved configuration and `hooks/list` verified its
current contents, but did not reload already-loaded hook runtimes. Two later
Stop/SessionEnd attempts repeated the old size error on the same excluded source.
The original twelve resolutions remain valid; they did not prove runtime reload.

On the installed Codex 0.162.1, explicitly request `config/batchWrite` with
`{"edits": [], "reloadUserConfig": true}` after configuration/trust adoption.
The supported batch path reloads loaded threads and refreshes their hooks;
`config/value/write` alone does not. The three receiving daemons accepted the
reload with `status: ok`, with configuration bytes unchanged and no native model
turns, thread stops or worker invocations. Do not replace immutable release files
to compensate for a cached command.

The two additional retained failures were reconciled through fresh matching
exclusion receipts, preserving the original attempts and scope. Confirm the next
naturally occurring native hook separately: a successful reload RPC or direct
supervisor invocation is not itself observation of that hook. No global restart
or synthetic paid turn is required merely to obtain that observation.


## Forward coverage follow-up

The excluded source above was an active working conversation, not a disposable
test. Correct exclusion under the former binding did not establish intended
memory coverage. The explicit [forward-capture policy](forward-capture.md) permits
new selected turns in old sessions while preserving the prior exclusion history.
