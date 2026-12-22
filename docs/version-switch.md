# Changing DMK versions only at rest

Work is finished by the version that began it, and versions change only at rest.

## The check

`dmk_release.py select <tag>` checks every configured worker before it points `runtime/current`
at the tag, in both directions. `--check` checks without switching.

Worker profiles are found in the user's systemd units: any `ExecStart` that runs this root's
`memory_runtime.py run --profile <path>`. `--worker-profile` adds more. The check is the newer
side's `memory_runtime.py pending --profile <path>` (scripts/version_switch.py), so a switch back
to a version without the check is checked too.

It only reads. Database and inbox are opened read-only, nothing is changed, and recall keeps
working.

Select refuses when:

- a capture batch or organization job is unfinished (begun, staged, or committed with its local
  cursor not moved);
- pending work has an unknown shape;
- the inbox, the cursors and the pool do not match each other;
- a configured profile is missing.

The refusal gives counts and states, never content. It names the version that began the work and
that version's ordinary run, `<python> runtime/<tag>/scripts/memory_runtime.py run --profile
<profile>`. Run it, then select again. If nothing installed can finish the work, or that run
cannot, the current version keeps working and stays selected.

An unfinished source window is cursor state that both versions read, not pending work.

At start, the worker runs the same check. It refuses, with exit 3 and the same message, work that
another version began.

## Recognized versions

The check recognizes:

- this version's jobs, by producer code hash and organization writer;
- v3.18.0 and v3.18.1 jobs, which share the producer code hash and the organization job shape.

**Anything else is refused as unknown**, including capture work of versions before v3.18.0.
Earlier organization jobs have v3.18's shape and are attributed to it. If v3.18.1's run cannot
finish them, it refuses them itself and changes nothing.

Work no version can finish has no repair yet (#150): the switch stays refused.

## Install order

1. Stop the automatic writers, and confirm zero pending at that moment
   (`select <new> --check`, using the new release's `dmk_release.py`; an older one has no check).
2. Switch: `select <new>`.
3. Make one complete test write: one worker run on the new version, with its capture phase
   `complete`, then `memory_runtime.py pending` clear.
4. Check that the way back still passes: `select <previous> --check`.
5. Resume the writers.

Steps 3 and 4 catch a defective new version that would leave its own work half done and block the
way back, while the writers are still stopped.

If step 2 refuses, run the printed command and select again, or stay on the previous version. If
step 3 or 4 fails, keep the writers stopped.

Daimons that update by themselves get steps 1 and 2 from `select`. Each body counts its own
pending work. If its provider is unavailable, the switch is refused and the daimon stays on its
working version.
