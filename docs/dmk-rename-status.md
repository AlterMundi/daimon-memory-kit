# DMK rename status and Oliva reconciliation

Read-only observation on 2026-12-03. Nothing on any body was changed to
produce this record. It complements [dmk-naming.md](dmk-naming.md), which
holds the naming decision and the compatibility identifiers.

## Definition of closed

The rename is closed when every receiving body runs a DMK release in which
`dmk` is the primary entry point and `hmk` only forwards to it, from a
versioned tag cut from `main` ([releases.md](releases.md)). Compatibility
identifiers stay deliberately: `hmk`, `HMK_*`, `hmk-memory`, `hmk_recall`,
versioned `hmk.*` schemas, existing unit names such as `hmk-memory-worker`,
state directories and immutable release paths. They are kept through the first
public preview and at least its next two releases. Renaming them needs a
compatible implementation, not text substitution.

## Status

| Item | State |
| --- | --- |
| Repository, skill, docs, CLI | Done. `AlterMundi/daimon-memory-kit`, shared skill `daimon-memory-kit`, `scripts/dmk` primary and `scripts/hmk` forwarding (#3, #108). |
| Research split | Done. Private archive recorded (#106, #109). |
| Worker runtime from tags | Seven of eight bodies select `dmk-runtime-*` tags (2026-11-30 receipt in #1). Re-observed on 2026-12-03 for CompAII (`dmk-runtime-2026-11-30-r2`) and Emma (`dmk-runtime-2026-11-30`). Eko, Pixin, Calipso, C-137 and Noodles are reported by that receipt and were not re-observed here. The `dmk-runtime-*` tags are not versioned releases with artifacts. Every body moves again to the first `vX.Y.Z` release. |
| MCP readers from tags | Open. The observed readers (CompAII, Oliva) run `dmk_mcp.py` from older named release directories, not from a tag. The others were not observed. |
| Oliva | Open. See below. |
| Legacy repository | Open decision. `nicoechaniz/hermes-memory-kit` is public and not archived. Archiving it, or adding a pointer, is the owner's decision. |
| Compatibility identifiers | Kept on purpose (see above). Not a blocker for closing. |

## Oliva: observed state

- **Worker selection.** Oliva's `hmk-memory-worker` selects a local
  `legacy-compatible` variant built from `b92a0da` (#105). That commit is
  before #106–#111, so the variant has neither `dmk` as primary entry point nor
  the batch recovery from #110/#111. The tree has 61 scripts. The tagged runtimes
  have 75.
- **Staged, not selected.** `dmk-runtime-2026-11-29` is installed on the body
  (75 scripts) but no unit selects it.
- **Daily failure.** Every scheduled run from 2026-11-27 to 2026-12-03 exited
  with status 2. The latest worker status shows the capture phase `pending`
  with `phase_failed` / `ValueError`. Backup, index, organization and sleep
  triage report healthy or caught up. Hypothesis, not verified: the retained
  batch 18 navigation dispatch causes the capture failure, as in the case #110
  describes. The worker status does not record the error message.
- **Batch 18.** The batch is `prepared` with navigation history and has two
  dispatches. The first was refused by native admission before any provider
  reservation and is already superseded with a recorded reason. The second
  holds a provider reservation and failed (`BoundedTurnFailure`) with no
  recorded usage or output. Its remote effect is unknown.
- **CLI.** The `dmk` command on the body is a symlink to a local `hmk`
  wrapper. That wrapper runs an onboarding-era store script, not a DMK release.
- **MCP reader.** Codex registers the reader as server `hmk`. It runs
  `dmk_mcp.py` from a commit-named release directory, with an interpreter from
  a legacy-named virtual environment.
- **Unit drop-ins.** 21 accumulated drop-ins. The last one in sort order wins.

## Oliva: what remains, in order

1. **Consent.** Oliva and her paired human consent to resolve batch 18. Any
   resolution may make a new paid provider attempt with unknown remote effect
   for the reserved one. This is the hold recorded in the roadmap. No step
   below runs before that consent.
2. **Install, staging only.** Install the first `vX.Y.Z` release with
   `dmk_release.py install <tag> --expected-commit <commit>` (from copied
   assets if the body has no GitHub access). Then run `verify`. This adds files
   only.
3. **Compatibility check without dispatch.** Confirm that the selected worker
   profile and the retained model policy load under the release. #111 fixed this
   for the integrated receivers. Do it without a provider call, for example
   with the fictional terminal-retry tests and a profile parse.
4. **Batch 18 decision.** Oliva resolves batch 18 through the explicit recovery
   control and the release's receipt-bound superseding attempt
   (`terminal_retries`). The original reservation and both dispatch receipts
   are kept. Nothing is replayed outside that control.
5. **Select in a quiet window.** Generate the drop-in with
   `dmk_release.py selection` from the current `ExecStart` (same profile and
   interpreter). Add it as the last drop-in and reload. Keep the
   `legacy-compatible` drop-in for rollback.
6. **Entry points.** Point `dmk` at the release's `scripts/dmk` and let `hmk`
   forward, or leave the onboarding wrapper as a documented compatibility
   alias if the owner prefers. Repoint the MCP reader's `dmk_mcp.py` argument
   at the release with the same binding. New harness processes pick it up.
7. **Acceptance.** The next scheduled run exits 0. Capture is no longer
   `phase_failed`. Batch 18 is committed or superseded with receipts. The
   related alert resolves through its producer. Record the receipt in #1.

Rollback at any step after 5: remove the new drop-in and reload.

When Oliva and the MCP readers run tagged releases and the owner has decided
on the legacy repository, the rename is closed.
