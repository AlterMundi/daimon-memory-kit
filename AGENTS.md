# DaimonMemoryKit

Read [NORTE.md](NORTE.md), this project's map, before planning, reviewing or ruling on work here.

## What it is

DMK keeps durable memory locally for a being across harnesses. It preserves
originals, revisions, links and provenance. Matrix retains authority over its
signed events and grants.

## What is live

See [the deployment runbook](docs/integrated-memory-plan.md) and the receiving
owner's current binding. On a systemd receiver, read its selected command with
`systemctl show dmk-memory-worker.service dmk-paired-sleep.service -p ExecStart`
(add `--user` for a user service). The selected profile and retained worker
receipt establish the actual source scope and operation.

## How to work

- Start with [installation](docs/install.md) and the selected DMK wrapper.
- Check changes with `PYTHONPATH=scripts python3 -m pytest -q` in the existing
  development environment with pytest and PyYAML installed.
- Check the tracked checkpoint with `python3 scripts/project_state.py --check`.
- Ship to bodies through [versioned releases from main](docs/releases.md).
- Follow the [receiving update and recovery guide](docs/memory-worker.md).
  Qualify configuration and actual behavior on the selected owner path.

## Where everything is

- `scripts/` holds the CLI, memory worker and integration adapters.
- `schemas/` holds versioned preservation and data contracts.
- `templates/` holds bootstrap and harness integration files.
- `tests/` holds regressions and fictional qualification drivers.
- [Research archive](docs/research-archive.md) holds the route to original evidence.
- [DMK naming](docs/dmk-naming.md) says which former names are still read, and how v3 is updated.
- [Resource lifecycle](docs/resource-lifecycle.md) covers costs, storage and retention.

## What not to touch

- Preserve each being's separate authority, original data, pending dispatches and
  shared work. Keep private memory, source dialogue and credentials out of GitHub.
- Nicolás requires fresh explicit consent for each global Stop (2026-10-13).
  Keep the old Source host powered on and preserve its state (2026-10-31).
- Preserve holds, source scopes and current provider bindings. Paid work and
  repairs resume from retained operations.
- Use the receiving [periodic protection policy](docs/periodic-backups.md).
  Use `backupctl begin --critical` for consequential changes and retain verified
  rollback points and pending work. Keep ordinary writes on periodic protection.

## What comes next

See [STATE.md](STATE.md) and the [active milestone](https://github.com/AlterMundi/daimon-memory-kit/issues/1).
Update the project log with durable decisions and the next exact action.
