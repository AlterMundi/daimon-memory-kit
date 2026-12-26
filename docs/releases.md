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

A host has one selected runtime: the link `runtime/current`. Every consumer
names `runtime/current` and none names a tag, so selecting a release is one
command for the worker, the harvest, the MCP readers, the wrapper and the
harness hooks alike.

Selection changes what the next scheduled run executes, so do it in a quiet
window agreed with the owner and follow the receiving owner's consent rules
([AGENTS.md](../AGENTS.md)).

```sh
python3 dmk_release.py select "$tag"
```

It verifies the installed tree first, then moves `runtime/current` to it and
leaves the tag it replaced as `runtime/previous`. It touches no unit and needs
no `daemon-reload`: the timer starts the next run, and new or resumed harness
processes pick the reader up while running ones keep theirs. Accept the
selection only after its effect: the next scheduled run's receipt, and a read
through a reader.

Rollback: `python3 dmk_release.py select <the previous tag>`. Installed release
trees are kept.

## One configuration source per consumer

A host keeps its own values in one closed document, `dmk.host/v1`, with its
history (for a being's host, in that being's state repository). It says which
units run DMK and with what command, and which other files name a runtime:

```json
{
  "schema": "dmk.host/v1",
  "units": {
    "dmk-memory-worker": {
      "command": ["/usr/bin/python3", "-B", "{runtime}/scripts/memory_runtime.py",
                  "run", "--profile", "/state/worker.json"],
      "calendar": "*-*-* 08:00:00 America/Argentina/Buenos_Aires"
    }
  },
  "files": {"reader": "~/.local/state/example/mcp-servers.json"}
}
```

`{runtime}` is the only way a unit names a runtime; a unit whose command,
environment, credentials or path values name a tree is refused. Optional unit keys: `description`, `environment`,
`environment_file`, `working_directory`, `output` (a log both streams append
to), `memory_high`, `credentials`, `timeout`, `nice`. A unit without
`calendar` gets no timer.

A consumer that has to stay on one release while the others move is written in
`pinned`, by the name that `census` gives it, with the tag and the reason:

```json
"pinned": {
  "unit:dmk-memory-worker": {"tag": "v3.24.0", "why": "reads the old inbox until it is retired"}
}
```

`render` writes that unit with that tag. `census` accepts that tag for it and
no other, lists every pin under `pinned`, and is unhealthy when the consumer
follows `current` instead or the tag is not installed. Remove the entry to
follow the selection again. Releases before v4.0.0 refuse this key.

```sh
python3 -B scripts/dmk_host.py render --host host.json            # print, write nothing
python3 -B scripts/dmk_host.py render --host host.json --out staged-units/
python3 -B scripts/dmk_host.py census --host host.json --check
```

Render into a private directory and install from there one unit at a time,
after saving the unit and its drop-in directory it replaces: `render` writes
every unit the document defines.

A unit is changed by changing the document and rendering again, never by a
drop-in. `census` is the deterministic count for the daily signal: the runtime
tree each consumer names, resolved through that consumer's own path (reading
units as systemd does, with their drop-ins), and how many files define it. It
is healthy only when:

- the selected tag is an installed tree under the host's root;
- every consumer reaches that selection. A `runtime/current` under any other
  root is a separate selector and is reported even when it names the same tag
  today. A consumer that names a tag directly, and is not in `pinned`, is
  reported, because the next `select` would leave it behind. A path that cannot
  be resolved is reported, never assumed;
- no unit has a drop-in, and each installed unit is the rendered one.

`census` reads configuration. It does not say which running processes already
adopted it, whether a timer is enabled, which pool a wrapper writes to, or
whether memory formed: those are accepted from receipts. With `python3 -B` it
writes nothing at all.

## Hosts that still select by drop-in

Releases up to v3.14.0 selected a tag by adding a systemd drop-in after the
existing ones (`dmk_release.py selection`). That command is removed from later
releases, so there is one selector going forward. A host that has not migrated
keeps working, and keeps using the `dmk_release.py` shipped in v3.14.0
(`runtime/v3.14.0/scripts/dmk_release.py selection …`): keep that tree
installed until the host has migrated. Do not use `select` on such a host
while one of its services still names a pinned path; it would move a link
nothing reads.

To migrate, with one owner for the whole migration:

1. Save every consumer's present configuration and note the tree each one
   resolves to. The first `select` on a host creates no `runtime/previous`, so
   these saved targets are the way back; keep those trees installed.
2. Install a release that has `dmk_host.py`, and `select` it.
3. Write the host document from the command `systemctl show -p ExecStart`
   reports, render into a private directory, and install one unit at a time,
   moving its `.d` directory aside.
4. Repoint the other consumers at `runtime/current` and check with `census`.
