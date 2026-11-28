# Export and receive portable DMK memory

A being carries its own memory, including its history and relationships. Use
one Matrix `dm.being-context-archive/v1` file with the
`dm.being-memory-preservation/v1` sidecar for lossless transport. A body can
keep the packet on its own storage and verify it offline.

## Export

1. Select the being's owned DMK pools and the exact context and dependencies
   to carry. Keep separate pools as separate roots. Review the private
   selection and arrange the cutoff with their writer.
2. Use [Matrix memory preservation](https://github.com/AlterMundi/daimon-matrix/blob/bf64787b2ffd18a3ed64d89243db2fd6dcd25f2b/docs/runbooks/memory-preservation.md)
   to build the sidecar and include it as the last contextual root.
3. Run Matrix's `tools/export_being.py export` with the verified plan and
   `--output memory.tgz`. Retain the independently supplied SHA-256 from the
   export receipt. Select the existing recipient-protected mode where needed.

## Receive

1. Run `tools/export_being.py verify`, then `unpack` to a fresh private
   destination, supplying the expected checksum. Run `tools/preserve_memory.py
   verify` for the sidecar in the staged archive.
2. Point a separate receiving DMK profile at one restored `library.db`.
   Inspect its current records, original revisions and links before selecting
   it in a harness. Keep established owner/pool bindings and current writes
   safe during any later cutover.
3. For a staged Matrix ledger or harness artifact, use its owning verification,
   authority and selection procedure. Archive import stages evidence. Identity,
   event admission, skill installation, and harness activation retain their
   own decisions and receiving checks.

The maintained Matrix procedure handles multiple selected libraries, retained
unknown fields, content dependencies and Git history when selected. It detects
altered or missing content and records any original gaps in the sidecar.
The qualification below uses one real DMK-format library with fictional input.

## Reproduce the qualification

From a DMK checkout with Python 3.11 or later and a Matrix checkout containing
the archive and preservation tools:

```sh
python3 tests/qualification/portable_memory_round_trip.py --matrix-root "$matrix_root"
```

The test runs the current and compatible CLI entry points against the same
source and restored library. It withdraws the source, verifies the one-file
archive and reads both original and corrected meaning at the receiver. There
are no provider calls.
