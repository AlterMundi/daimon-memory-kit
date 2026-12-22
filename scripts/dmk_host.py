#!/usr/bin/env python3
"""One selected runtime and one configuration source per consumer on a host.

A host keeps one closed document (schema dmk.host/v1) with its own values:
which units run DMK and with what command, and which other files name a DMK
runtime (MCP reader lists, the wrapper, harness hooks).

'render' writes each unit from that document. A unit names
<root>/runtime/current, never a tag, so `dmk_release.py select` is the only
selection and a unit never needs a drop-in.

'census' counts, without a model and without changing anything, which runtime
tree each consumer really resolves to and how many files define it. It is
healthy only when every consumer names runtime/current, no unit has a drop-in
and each rendered unit is the one installed. Its report is meant for the daily
signal; `--check` turns an unhealthy report into exit status 1.

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import dmk_release

SCHEMA = "dmk.host/v1"
CENSUS_SCHEMA = "dmk.census/v1"
RUNTIME = "{runtime}"
TOP_KEYS = {"schema", "root", "unit_dir", "units", "files"}
UNIT_KEYS = {
    "description", "command", "environment", "environment_file", "working_directory",
    "output", "memory_high", "credentials", "timeout", "nice", "calendar",
}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@:-]{0,63}$")
TREE_RE = re.compile(
    r"(?:daimon|hermes)-memory-kit/(runtime|releases|hotfix|staged)/([A-Za-z0-9][A-Za-z0-9._-]*)"
)


class HostError(Exception):
    """The host document or an installed unit cannot be used as given."""


def _path(value: object, what: str) -> Path:
    if not isinstance(value, str) or not value or "\n" in value:
        raise HostError(f"{what} must be a path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise HostError(f"{what} must be absolute or start with ~: {value}")
    return path


def _line(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
        raise HostError(f"{what} must be one line of text")
    return value


def load(path: Path) -> dict:
    """Read and validate a host document. Unknown keys are refused."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise HostError(f"{path}: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise HostError(f"{path} is not a {SCHEMA} document")
    if set(doc) - TOP_KEYS:
        raise HostError(f"unknown keys: {sorted(set(doc) - TOP_KEYS)}")
    host = {
        "root": _path(doc.get("root", str(dmk_release.DEFAULT_ROOT)), "root"),
        "unit_dir": _path(doc.get("unit_dir", "~/.config/systemd/user"), "unit_dir"),
        "units": {},
        "files": {},
    }
    units = doc.get("units", {})
    files = doc.get("files", {})
    if not isinstance(units, dict) or not isinstance(files, dict):
        raise HostError("units and files must be objects")
    for name, unit in units.items():
        if not NAME_RE.fullmatch(name) or not isinstance(unit, dict):
            raise HostError(f"unit {name!r} is not valid")
        if set(unit) - UNIT_KEYS:
            raise HostError(f"unit {name}: unknown keys {sorted(set(unit) - UNIT_KEYS)}")
        command = unit.get("command")
        if (not isinstance(command, list) or not command
                or not all(isinstance(a, str) and a and "\n" not in a for a in command)):
            raise HostError(f"unit {name}: command must be a list of words")
        if not command[0].startswith("/"):
            raise HostError(f"unit {name}: the program must be an absolute path")
        if not any(RUNTIME in word for word in command):
            raise HostError(f"unit {name}: command must name {RUNTIME}")
        fixed = unit.get("environment", {})
        if not isinstance(fixed, dict) or not all(
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) and isinstance(v, str)
                and "\n" not in v for k, v in fixed.items()):
            raise HostError(f"unit {name}: environment must map names to one-line text")
        credentials = unit.get("credentials", [])
        if not isinstance(credentials, list) or not all(
                isinstance(c, str) and re.fullmatch(r"[A-Za-z0-9_.-]+:/\S+", c)
                for c in credentials):
            raise HostError(f"unit {name}: credentials are 'name:/absolute/path'")
        nice = unit.get("nice")
        if nice is not None and (isinstance(nice, bool) or not isinstance(nice, int)):
            raise HostError(f"unit {name}: nice must be a whole number")
        for key in ("description", "memory_high", "timeout", "calendar"):
            if key in unit:
                _line(unit[key], f"unit {name}: {key}")
        for key in ("environment_file", "working_directory", "output"):
            if key in unit:
                _path(unit[key], f"unit {name}: {key}")
        # A unit's own words may not pin a tree: only {runtime} names one.
        words = command + list(fixed.values())
        if any(TREE_RE.search(word) for word in words):
            raise HostError(f"unit {name}: name the runtime as {RUNTIME}, not a tree")
        host["units"][name] = unit
    for name, target in files.items():
        if not NAME_RE.fullmatch(name):
            raise HostError(f"file consumer {name!r} is not valid")
        host["files"][name] = _path(target, f"file consumer {name}")
    return host


def _quote(word: str, command: bool = True) -> str:
    """One systemd word, with nothing left for systemd to expand.

    Specifiers (%) are expanded everywhere; variables ($) only in a command.
    """
    escaped = word.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if command:
        escaped = escaped.replace("$", "$$")
    return f'"{escaped}"'


def render(host: dict) -> dict[str, str]:
    """Every unit file the document defines, by file name."""
    current = str(host["root"] / "runtime" / dmk_release.CURRENT)
    out: dict[str, str] = {}
    for name, unit in sorted(host["units"].items()):
        description = unit.get("description", f"DaimonMemoryKit {name}")
        service = [
            "# Rendered by dmk_host.py from the host's dmk.host/v1 document.",
            "# Change that document and render again; do not add drop-ins.",
            "[Unit]",
            f"Description={description}",
            "",
            "[Service]",
            "Type=oneshot",
            "UMask=0077",
            "Restart=no",
            "KillMode=control-group",
            f"SyslogIdentifier={name}",
        ]
        if "nice" in unit:
            service.append(f"Nice={unit['nice']}")
        if "timeout" in unit:
            service.append(f"TimeoutStartSec={unit['timeout']}")
        if "memory_high" in unit:
            service.append(f"MemoryHigh={unit['memory_high']}")
        if "environment_file" in unit:
            service.append(f"EnvironmentFile={_path(unit['environment_file'], 'environment_file')}")
        for key, value in sorted(unit.get("environment", {}).items()):
            service.append(
                "Environment=" + _quote(f"{key}={value.replace(RUNTIME, current)}", False))
        for credential in unit.get("credentials", []):
            service.append(f"LoadCredential={credential}")
        if "working_directory" in unit:
            service.append(
                f"WorkingDirectory={_path(unit['working_directory'], 'working_directory')}")
        if "output" in unit:
            log = _path(unit["output"], "output")
            service += [f"StandardOutput=append:{log}", f"StandardError=append:{log}"]
        words = [word.replace(RUNTIME, current) for word in unit["command"]]
        service.append("ExecStart=" + " ".join(_quote(word) for word in words))
        out[f"{name}.service"] = "\n".join(service) + "\n"
        if "calendar" in unit:
            out[f"{name}.timer"] = "\n".join([
                "# Rendered by dmk_host.py from the host's dmk.host/v1 document.",
                "[Unit]",
                f"Description={description} (timer)",
                "",
                "[Timer]",
                f"OnCalendar={unit['calendar']}",
                "Persistent=true",
                f"Unit={name}.service",
                "",
                "[Install]",
                "WantedBy=timers.target",
                "",
            ])
    return out


def write(host: dict, out: Path) -> dict:
    """Write the rendered units into a directory, each one atomically."""
    out.mkdir(parents=True, exist_ok=True)
    written, unchanged = [], []
    for name, text in render(host).items():
        target = out / name
        if target.is_file() and not target.is_symlink() and target.read_text() == text:
            unchanged.append(name)
            continue
        staged = out / f".{name}.{os.getpid()}"
        staged.write_text(text)
        os.replace(staged, target)
        written.append(name)
    return {"directory": str(out), "written": written, "unchanged": unchanged}


def _dropins(unit_dir: Path, file_name: str) -> list[Path]:
    folder = unit_dir / f"{file_name}.d"
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.name.endswith(".conf"))


def _effective(sources: list[Path]) -> str:
    """The words of a unit that can name a runtime, as systemd would read them.

    An empty `ExecStart=` discards the commands before it, as in systemd, so a
    command a later file replaced is not counted. Every other line counts.
    """
    commands: list[str] = []
    rest: list[str] = []
    for source in sources:
        for raw in source.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", ";", "[")):
                continue
            key, _, value = line.partition("=")
            if key.strip() == "ExecStart":
                if value.strip():
                    commands.append(value)
                else:
                    commands.clear()
            else:
                rest.append(value)
    return "\n".join(commands + rest)


def _trees(text: str, root: Path) -> tuple[list[str], list[str]]:
    """Resolved trees a text names, and those it names other than through current."""
    resolved: set[str] = set()
    pinned: set[str] = set()
    for kind, name in TREE_RE.findall(text):
        if kind == "runtime" and name == dmk_release.CURRENT:
            tag = dmk_release.selected(root)
            resolved.add(f"runtime/{tag}" if tag else "runtime/current (not selected)")
        else:
            resolved.add(f"{kind}/{name}")
            pinned.add(f"{kind}/{name}")
    return sorted(resolved), sorted(pinned)


def census(host: dict) -> dict:
    """Count the runtime each consumer resolves to and the files that define it."""
    root, unit_dir = host["root"], host["unit_dir"]
    try:
        current = dmk_release.selected(root)
    except dmk_release.ReleaseError as exc:
        current = None
        broken = str(exc)
    else:
        broken = None
    rendered = render(host)
    consumers: dict[str, dict] = {}
    reasons: list[str] = []
    if broken:
        reasons.append(broken)
    elif current is None:
        reasons.append("no runtime is selected: runtime/current is missing")

    def record(name: str, text: str | None, sources: int, dropins: int, extra: list[str]):
        why = list(extra)
        trees: list[str] = []
        if text is None:
            why.append("missing")
        else:
            try:
                trees, pinned = _trees(text, root)
            except dmk_release.ReleaseError:
                trees, pinned = ["runtime/current (invalid)"], []
            if not trees:
                why.append("names no runtime")
            why += [f"pins {tree}" for tree in pinned]
        if dropins:
            why.append(f"{dropins} drop-in(s)")
        consumers[name] = {"trees": trees, "sources": sources, "dropins": dropins,
                           "reasons": why}
        reasons.extend(f"{name}: {r}" for r in why)

    for name in sorted(host["units"]):
        file_name = f"{name}.service"
        base = unit_dir / file_name
        extras = _dropins(unit_dir, file_name)
        extra: list[str] = []
        if base.is_file():
            if base.read_text() != rendered[file_name]:
                extra.append("installed unit differs from the rendered one")
            text: str | None = _effective([base] + extras)
        else:
            text = None
        timer = f"{name}.timer"
        timer_extras = _dropins(unit_dir, timer)
        if timer in rendered:
            installed = unit_dir / timer
            if not installed.is_file():
                extra.append("timer missing")
            elif installed.read_text() != rendered[timer]:
                extra.append("installed timer differs from the rendered one")
        record(f"unit:{name}", text, (1 if base.is_file() else 0) + len(extras)
               + len(timer_extras), len(extras) + len(timer_extras), extra)
    for name, target in sorted(host["files"].items()):
        text = target.read_text(errors="replace") if target.is_file() else None
        record(f"file:{name}", text, 1 if text is not None else 0, 0, [])

    versions = sorted({tree for c in consumers.values() for tree in c["trees"]})
    installed = sorted(
        p.name for p in (root / "runtime").iterdir()
        if p.is_dir() and not p.is_symlink()) if (root / "runtime").is_dir() else []
    return {
        "schema": CENSUS_SCHEMA,
        "selected": current,
        "versions": versions,
        "version_count": len(versions),
        "dropin_count": sum(c["dropins"] for c in consumers.values()),
        "installed": installed,
        "consumers": consumers,
        "healthy": not reasons,
        "reasons": reasons,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("render", help="write or print the units the host document defines")
    p.add_argument("--host", type=Path, required=True)
    p.add_argument("--out", type=Path,
                   help="directory to write into (default: print, write nothing)")
    p = sub.add_parser("census", help="count runtimes and configuration sources")
    p.add_argument("--host", type=Path, required=True)
    p.add_argument("--check", action="store_true", help="exit 1 when not healthy")
    args = parser.parse_args(argv)
    try:
        host = load(args.host)
        if args.command == "render":
            result: object = write(host, args.out.expanduser()) if args.out else render(host)
        else:
            result = census(host)
    except (HostError, dmk_release.ReleaseError, OSError) as exc:
        print(f"dmk_host: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    if args.command == "census" and args.check and not result["healthy"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
