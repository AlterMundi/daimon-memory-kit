# Selected same-being native-memory exchange

What exports, recognizes and writes the memories that the bodies of one being exchange. It is a component: by itself it
starts nothing. In regular use [`we_exchange.py`](we-exchange.md) calls it once a day: each body brings what is new from the
others and writes it, and nobody is woken. It can also be run by hand for a chosen
selection, or through the Cluster same-being operator ([Matrix#376](https://github.com/AlterMundi/daimon-matrix/issues/376)),
which adds a signed proposal and its receipt.

`scripts/same_being_sync.py` uses the current initialized native API rather than
requiring an old Git checkout, a whole-database restore or stopped harnesses.
The receiving caller selects its existing owner/pool binding; peer text cannot
select another database, binding, policy or executable. Bindings and packets are
private inputs, not signed Matrix evidence or autobiographical authority.

A finite export reads a consistent SQLite page without changing source rows.
Native provenance, original fields and available revisions stay attributed.
Protected Matrix projections remain with their owning signed adapter. A packet
records the body/incarnation that observed export separately from the unknown
historical incarnation of an unsigned native record; a new observation never
re-authors old experience. Existing metadata attribution remains unchanged.

The native write API composes under one bounded SQLite transaction. Canonical
retrieval changes and the operation receipt commit together. An interrupted
transaction rolls back; an uncertain return reconciles the original operation.
The receiver must first have the supported native revision schema. Upgrade an
older receiver through its owning native migration, reusing the parent's verified
pre-write checkpoint; retain original rows and the pending operation. Exporting
an older pool successfully does not establish its readiness to receive writes.
A return to the original pool reuses its native record. Unrelated additions,
access counters and queries do not require stopping consumers or replaying work.
An untouched mirror accepts an explicitly linked source correction through the
native revision API; local edits remain variants rather than being overwritten.
The same holds for what a body corrects of a record that it was given: its correction names the origins that the record
was (`prior_origins`), and a body whose record is still exactly one of them goes on in it, also the body that wrote it
first. There the title and the source that it was received with are not taken, and a title or source that the other body
changed on purpose is. Changed here since, or held here by two records, both stay. A record stands for one version, the
last that it took: one that undid another left the same text and is not the version of before it, so what comes from that
one stays beside it. What arrives before the correction that it follows from is kept beside too, and is not joined later.
An origin that is already superseded when it arrives is kept, and its receipt says so (`superseded`): it was no effect.

A record that comes back to the pool where it was lived is recognized by history, not by its UID alone. The current
version is bound, and one the pool already went through is refused. After a restore, a version that follows from the
present one continues the same record, with its own number; any other is kept beside it. Both are decided by the exact
version in a history: its number, its content and its source. A same text with another number or source is another one.

Historical text is preserved exactly in both the receiving record and its
attributed original. The native `add_text` and `update_chapter` APIs offer explicit
`preserve_text=True` for this purpose, including empty explicit summaries,
whitespace and line endings. Ordinary calls retain their existing normalization.
The importer requests this capability only when necessary, refuses unsupported
APIs before writing, and verifies the received raw text and summary. The option
does not bypass projection ownership, content scanning, embedding restrictions,
revision history, FTS or the transaction. Existing packet hashes are unchanged.

Source revisions are retained once as content-addressed JSON. Packets carry exact
SHA-256/byte references and only missing selected content; closure is checked
before canonical effects or a new backup checkpoint. A missing or changed blob
retains the selection instead of importing incomplete history. The read-only
`inventory` command lists known origin/content hashes. These mean transport
knowledge, not current adoption: `status` still checks actual owned effects.

Original source versions are available through the ordinary native `history`
reader, labelled with their unsigned source provenance and original UID/revision.
They are never renumbered as receiving edits or signed Matrix events. Native
receiving revisions remain independently available. Source kinds that disable
embedding retain that restriction, including a source-kind-only correction;
existing vectors are removed when that policy becomes more restrictive.

Links wait for their exact endpoints, retain conflicts and use the native API.
A repeated receipt verifies current owned records and applied links; it refuses
changed effects instead of silently recreating them. Historical result counts
and current link reconciliation are separate. Original packets, accepted
variants and source history survive code rollback; rollback never rewinds the
whole memory database or current signed authority.

The apply CLI joins one existing `backupctl` checkpoint for the parent
integration (`--backup-config`, `--checkpoint-operation`), not a full new snapshot
per record or page. The parent completes it only after all selected effects,
preserved history and retrieval are verified. A status/read does not dispatch
recovery or complete the checkpoint. No models, providers, hooks, inbox attention,
service controls or automatic retries are installed by this script: when it runs is decided by whoever calls it.

## Existing unsigned native-sync imports

A caller may select its retained `compaii.private-native-sync/v1` provenance
sidecar through `--legacy-provenance` and `--legacy-provenance-sha256`. It must
be an owner-private regular file with the exact selected byte hash. This is a
read-only compatibility adapter, not a new shared authority or a peer-selected
local path. The old origin hash is verified using its original pool lineage,
chapter ID and complete original row.

If the canonical native owner's `pool_lineage` differs from the local receiving
namespace recorded by that sidecar, select the latter explicitly with
`--legacy-receiving-lineage` (or `Legacy`/`load`'s `receiving_lineage` keyword).
The selected namespace must exist in its retained receiving bindings. It only
chooses local historical lookups; canonical native ownership and original source
labels/hashes stay unchanged. Omission retains the existing behavior. Never
guess the local namespace from a sidecar containing several pools. A mismatch
can otherwise hide unchanged prior representations and create duplicate variants.

An unchanged old import exports its preserved original, not the generated
retrieval copy. The original pool lineage remains known; missing historical
body, embodiment and incarnation stay null. Original bytes use the same
content-addressed store. A receiving sidecar can reuse an unchanged old native
representation and restore its original summary/metadata through the current
native revision API, preserving receiving UID and history. A locally edited copy
remains a distinct variant, with the original retained through native `history`.
Ambiguous aliases never pick a winner by time. Missing provenance refuses a
generated-row export rather than inventing exporting-body authorship.

The command set is `export`, `serve`, `inventory`, `apply` and read-only `status`. `serve` is `export` for another body
that asks over a pipe: it reads `{"after", "known", "known_content"}` from its input and writes one packet to its output,
smaller when the page does not fit. It is read-only. A parent
operation supplies the receiving binding and stable page operation IDs. It may
pass the receiver inventory's `origins` and `content` arrays as `--known` and
`--known-content` JSON files on later exports. Packet and inventory files are
private, exclusively created outputs. CLI stdout contains summaries/receipts,
not raw memory. No command completes the parent's checkpoint implicitly.

## Bounds

Packets are bounded at sixteen MiB and at most128records per page. An oversized
selection is an explicit unresolved input, never an excuse to omit source
history or restore a whole database. Live package placement, selected bindings,
checkpoint lifecycle and receiving evidence belong to the owning private cockpit.
