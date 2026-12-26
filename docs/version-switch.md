# Changing DMK versions only at rest

Work is finished by the version that began it, and versions change only at rest.

## The check

`dmk_release.py select <tag>` checks every configured worker before it points `runtime/current`
at the tag, in both directions. `--check` checks without switching.

Worker profiles are found by asking the user's service manager (`busctl --user`, systemd's own
D-Bus interface) for every service's effective `ExecStart`: drop-ins applied, specifiers such as
`%h` expanded, as exact argument lists. No unit file or command line is parsed. A service whose
command runs this root's `memory_runtime.py run` is a worker; its profile is the value of
`--profile <path>` or `--profile=<path>`. Only a `memory_runtime.py` provably under another root
is ignored. If the service manager cannot be asked, or a worker's script or profile cannot be
resolved (relative, an unexpanded `${VAR}`, missing, unreadable), select refuses and says so: a worker that cannot be seen is not proof that none exists. Hosts without
systemd have no units to ask. `--worker-profile` adds profiles; it never replaces discovery. The check is the newer
side's `memory_runtime.py pending --profile <path>` (scripts/version_switch.py), so a switch back
to a version without the check is checked too.

**Exclusion.** Select takes each worker's writer locks, `<inbox>.worker.lock` and
`<inbox>.producer.lock` (the locks its worker, capture and organization take, in this version and
in v3.18), and holds them from discovery through the check and the switch of the link. If one is
held, select refuses: a writer is running, stop it first, with the unit to stop. Taking a lock
may create its empty lock file; databases, jobs and cursors are never written. Writers that do
not take these locks (the session harvest and its Sueño watch, a person's own writes, the capture
hooks) are not excluded: stopping them is the operator's step before select (install order,
step 1). The check does not promise to detect their changes. Nor do the locks stop a worker
already launched between its own start check and its run.

A worker whose command names an installed tag's own tree (`runtime/v3.24.0/…`), and not `current`,
keeps its version: the switch does not reach it, so select does not check it or take its locks.

**It changes no database content, job or cursor, and only a proven absence counts as nothing.**
Database and inbox are opened by URI built from the path, so `#`, `?`, `%` and spaces stay part
of the name, as ordinary read-only connections (`mode=ro`, `query_only`), with both streams read
in one read transaction. They read through the WAL, so content committed there and not yet
checkpointed is seen. SQLite's own `-wal` and `-shm` may appear or be updated, as with any reader;
an empty `-wal` left by a reader, or a reader holding the pool open, is not a writer and does not
refuse. A file that is present but cannot be read refuses as unreadable. Cursors are validated by
the writers' own cursor readers (`portable_producer.capture_cursor`,
`account_reconciliation.organization_cursor`), so the check and the writers cannot drift; a
present but invalid cursor is never replaced by a default. Recall keeps working.

`memory_runtime.py pending` run by itself takes no locks: it is the check select runs under its
locks. The worker runs the same check at start under its own locks, waiting up to 60 seconds
for them (a health probe holds the producer lock for a few seconds; #152). select never waits.

Select refuses when:

- a capture batch or organization job is unfinished (begun, staged, or committed with its local
  cursor not moved);
- pending work has an unknown shape: a job file holding anything but a recognized job (including
  JSON `null`), or that cannot be read;
- a cursor is malformed, a job lies beyond the next sequence (for example `batch-2.json` with no
  cursor), or a job at or before the cursor is neither complete nor committed in the pool;
- the inbox, the cursors and the pool do not match each other;
- a configured profile is missing, or a writer of a configured worker is running.

The refusal gives counts and states, never content. It says where the work comes from, when that
is known, and the ordinary run of a compatible installed version, `<python>
runtime/<tag>/scripts/memory_runtime.py run --profile <profile>`. Run it, then check again before
selecting: that run may also begin new work from waiting input, and its whole-worker exit can be 2
even when the job finished. If nothing installed is known to finish the work, or that run cannot,
the current version keeps working and stays selected.

Completed history (jobs at or before the cursor, complete or committed), retained evidence
(`-superseded-`, `-title-repair-`, `-dispatch-` and similar names) and frozen source windows
(`source-group-after-N.json`) are not pending work.

At start, the worker runs the same check. It refuses, with exit 3 and the same message, work that
another version began.

## Recognized versions

The check recognizes:

- this version's jobs, by producer code hash and organization writer;
- v3.18.0 and v3.18.1 capture jobs, which share the producer code hash;
- legacy organization jobs: those without a recorded writer. Their origin is not recorded (a
  v3.17.0 job has the same shape), so the check does not name it. v3.18.1, or v3.18.0, is a
  compatible finisher if the job's policy matches; if it does not, that version keeps the job and
  the switch stays refused, though its ordinary run still captures waiting input. Prefer the
  originating installation when it is known.

**Anything else is refused as incompatible with this version**, without a claim about its origin
version; this includes capture work of versions before v3.18.0.

A pending capture batch begun by another version can also be set aside with this version, from
whatever state it is in: the refusal names `memory_runtime.py set-aside --profile ... --sequence N
--reason ...`, and the batch then counts as this version's work ([when capture
stops](capture-maintenance.md#when-capture-stops)). While a batch set aside on request is not yet
decided, the switch refuses and says to let this version's worker finish it: an older version does
not know the mark and could apply the batch. Other work no version can finish has no repair
yet (#150): the switch stays refused.

## Install order

1. Stop the automatic writers, and confirm zero pending at that moment
   (`select <new> --check`, using the new release's `dmk_release.py`; an older one has no check).
2. Switch: `select <new>`.
3. Make one test write and verify the write itself, not the run's status: one worker run on the
   new version, then its applied receipt in the pool, the record or revision that receipt names
   and its attribution, then `memory_runtime.py pending` clear. The run can end with capture
   `idle` after writing correctly (a later phase status overwrites it) and with exit 2, and a
   completed batch can be omitted; an omitted batch is not the test write.
4. Check that the way back still passes: `select <previous> --check`.
5. Resume the writers.

Steps 3 and 4 catch a defective new version that would leave its own work half done and block the
way back, while the writers are still stopped.

If step 2 refuses, run the printed command and check again, or stay on the previous version. If
step 3 or 4 fails, keep the writers stopped.

Daimons that update by themselves get the check of steps 1 and 2 from `select`; stopping the
writers stays an operator step, never a side effect of `select`. Each body counts its own
pending work. If its provider is unavailable, the switch is refused and the daimon stays on its
working version.
