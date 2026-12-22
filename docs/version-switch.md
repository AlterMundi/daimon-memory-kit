# Switching DMK versions with unfinished worker work

A DMK version resumes only the capture and organization work that it began itself. A capture
job carries its producer code hash, and an organization job carries its writer. Work that
another version began is not carried forward. The worker does not start, and it prints the way
out. Every refused state has a way out that the daimon can run alone.

## The check

```
python3 runtime/<tag>/scripts/memory_runtime.py pending --profile <worker profile>
```

It prints a JSON report and exits 0 when clear, or 3 when refused. The refusal message also goes
to stderr. The check only reads: the database is opened read-only, and canonical memory and
recall are not touched.

The same check runs in three places:

- **Worker start.** `memory_runtime.py run` refuses with exit 3, the report and the message.
  The journal line says `outcome=refused_unfinished_work_of_another_version`. Nothing else runs,
  and recall keeps working.
- **Switching.** `dmk_release.py select <tag> --worker-profile <profile>` runs the check before
  it points `runtime/current` at the tag. It uses the target's check, or the outgoing version's
  check with `--leaving` when the target predates the check (a switch back to v3.18.1). The
  option is repeatable, for each worker on the install.
- **By hand**, with `pending`. Add `--leaving` before switching away from this version.

## States and their way out

The check looks at the next capture batch and the next organization job of the worker's state
directory, and at their ledger events:

| State | Meaning | Finish with the beginning version | Settle with this version |
|---|---|---|---|
| prepared | job saved, nothing answered | capture, organization | closed as abandoned |
| dispatch_unresolved | a request's outcome is unknown | none: that version stops for a human | closed as abandoned; it may have been billed |
| answered | the model answered, nothing staged | capture, organization | closed as abandoned; the answer is not reused |
| staged | ledger event staged or failed | capture only (v3.18.1 cannot retry a failed organization event) | event closed as omitted; nothing written |
| committed_not_advanced | the ledger committed, the local cursor did not move | capture, organization | local bookkeeping only; nothing written again |

**Finish** runs the beginning version's ordinary worker once:
`runtime/previous/scripts/memory_runtime.py run --profile …` after a switch, or this version's own
`run` when leaving it. Run the check again afterwards. A worker run may begin new work, which the
check then reports again.

**Settle** runs `runtime/<this tag>/scripts/memory_runtime.py settle --profile … --reason …`
(`--leaving` before a switch back):

- Uncommitted work is closed as abandoned. The job and its dispatch records are moved under
  `<state dir>/settled/<time>/`, with `receipt.json`.
- A staged event is closed as omitted. The capture source keeps its cursor, so it is evaluated
  again by this version under a new ledger identity (`supersedes`). An organization account
  stays in the reconciliation plan.
- Settle never writes a chapter. Its receipt says `second_paid_request_possible` when the closed
  work had sent requests: a new evaluation sends new ones. It lists any request whose outcome is
  unknown, which may already have been billed.

The printed commands are complete and quoted. A daimon runs one of them as printed, then the
check again.

## Switching back

Work begun on this version is not resumed by v3.18.1. Run directly, v3.18.1 refuses it in its
own binding check (producer code hash, organization policy). The phase reports `phase_failed`,
nothing is written, and the job is kept. `dmk_release.py select v3.18.1 --worker-profile …`
refuses the switch with this version's way out:

- finish: this version's `run`;
- settle: this version's `settle --leaving`.

A staged capture batch can only be finished this way. Settling it would close a ledger identity
that v3.18.1 would rebuild and stop on.

## What the tests cover

tests/test_version_switch.py covers each refused state of both writers end to end:

1. v3.18.1 release code leaves the state.
2. This version refuses it.
3. The printed command is run as printed.
4. The check passes.
5. This version works, with one copy of the memory and no loss.

It also covers the install check and the switch back in both directions. Provider transports are
a fixture, so no network request is possible. tests/test_interruption_points.py covers every
interruption point for work begun on this version.
