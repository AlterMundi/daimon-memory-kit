# Releases and receiving installation

DMK runs on receiving bodies from **versioned release tags cut from `main`**.
A release is an annotated tag `vMAJOR.MINOR.PATCH` (optionally `-pre`) on a
commit of `main`, with a GitHub release holding built artifacts and checksums.
Bodies install and select a tag, never a branch, a commit name or a mutable
checkout.

Earlier `v3.x` tags, `dmk-runtime-*` tags and the commit- or feature-named
directories under `releases/` remain valid history and rollback targets. They
are not the default path for new selections.

## Cutting a release

1. Merge the change to `main` with CI green. Move the `[Unreleased]` entries of
   [CHANGELOG.md](../CHANGELOG.md) under the new version heading.
2. Run the **Release** workflow from `main` with the version (for example
   `3.8.0`). It tags the current `main` head as `v3.8.0`. Alternatively push an
   annotated `v3.8.0` tag that points at a commit already on `main`.
3. The workflow refuses tags that are not versioned or not on `main`, runs the
   full test suite on that exact commit, builds the assets, verifies an install
   round trip and publishes the release.

The build is reproducible: the same commit and tag produce the same bytes.

| Asset | Content |
| --- | --- |
| `daimon-memory-kit-<tag>.tar.gz` | Runtime payload: `scripts/`, `schemas/`, `policies/`, `templates/`, requirements files, license, README, changelog and an embedded `RELEASE.json` |
| `daimon-memory-kit-<tag>.release.json` | Manifest: tag, full commit, and SHA-256, size and mode of every payload file |
| `dmk_release.py` | The installer from the same commit (standard library only) |
| `SHA256SUMS` | Checksums of the three files above |

Documentation, tests, benchmark vectors and research stay in the repository.

## Installing a tag on a body

Installation only stages files. It does not touch memory, profiles, units,
timers or running processes.

```sh
tag=v3.8.0
base=https://github.com/AlterMundi/daimon-memory-kit/releases/download/$tag
curl -fsSL -O "$base/dmk_release.py" -O "$base/SHA256SUMS"
sha256sum --ignore-missing -c SHA256SUMS
python3 dmk_release.py install "$tag" --expected-commit <commit from the release notes>
```

The installer downloads the archive and manifest, checks them against
`SHA256SUMS`, checks the manifest's tag and commit, extracts into a private
staging directory, compares every file with the manifest and only then moves
the tree to `~/.local/share/daimon-memory-kit/runtime/<tag>` (override with
`--root`) and removes its write permissions. An existing directory for the
same tag is never replaced: an identical install reports `already_installed`,
a different one is refused.

A body without GitHub access installs from copied assets with
`--artifact-dir <directory>`. A body that already runs a release can use the
`scripts/dmk_release.py` of that release to install its successor.

`python3 dmk_release.py verify <tag>` re-checks an installed tree against its
`RELEASE.json` and reports missing, extra or changed files.

## Selecting a tag

Selection changes what the next scheduled run executes, so do it in a quiet
window agreed with the owner, keep the previous selection for rollback, and
follow the receiving owner's consent rules ([AGENTS.md](../AGENTS.md)).

1. Read the current command: `systemctl show hmk-memory-worker.service -p ExecStart`
   (or `dmk-paired-sleep.service`; add `--user` for a user unit).
2. Print the drop-in that points the same command, profile and interpreter at
   the installed tag:

   ```sh
   python3 dmk_release.py selection "$tag" --execstart '<argv[] from step 1>'
   ```

   It verifies the installed tree first and writes nothing.
3. Save it as a new drop-in that sorts after the existing ones, run
   `systemctl daemon-reload` and confirm `systemctl show -p ExecStart`. The timer
   starts the next run; no service restart is needed for the finite worker.
4. Accept the selection only after the next scheduled run's receipt.

Rollback: remove the new drop-in and `systemctl daemon-reload`; the previous
drop-in is selected again. Installed release trees are kept.

MCP readers select a tag the same way: point the existing server's
`dmk_mcp.py` argument at `runtime/<tag>/scripts/dmk_mcp.py` with the same
binding. New or resumed harness processes pick it up; running ones keep theirs.
