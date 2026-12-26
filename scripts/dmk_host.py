#!/usr/bin/env python3
"""One selected runtime and one configuration source per consumer on a host.

A host keeps one closed document (schema dmk.host/v1) with its own values:
which units run DMK and with what command, and which other files name a DMK
runtime (MCP reader lists, the wrapper, harness hooks).

'render' writes each unit from that document. A unit names
<root>/runtime/current, never a tag, so `dmk_release.py select` is the only
selection and a unit never needs a drop-in. A consumer that has to stay on
another tag for a while is written in 'pinned', with the tag and the reason:
its unit is rendered with that tag, and census accepts that tag and no other.

'census' counts, without a model and without changing anything, which runtime
tree each consumer really resolves to and how many files define it. It is
healthy only when the selected tag is installed, every consumer reaches that
selection through its own path, no unit has a drop-in and each rendered unit
is the one installed. It reads configuration, not effects: what a run produced
is accepted from its receipt. Its report is meant for the daily signal;
`--check` turns an unhealthy report into exit status 1. Run it with
`python3 -B` so that it writes nothing at all, not even bytecode.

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
TOP_KEYS = {"schema", "root", "unit_dir", "units", "files", "pinned"}
PIN_KEYS = {"tag", "why"}
UNIT_KEYS = {
    "description", "command", "environment", "environment_file", "working_directory",
    "output", "memory_high", "credentials", "timeout", "nice", "calendar",
}
# DaimonApp's Gateway recognises a session by the exact command that it was
# recorded with. This list of earlier commands is history: nobody runs it, and
# a changed word would leave those sessions behind.
HISTORY = "dmkResumeCommands"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@:-]{0,63}$")
# A runtime tree as a consumer names it: the consumer's own path to the kit,
# then the kind of tree and its name.
TREE_RE = re.compile(
    r"""([^\s"'=,;:]*?)((?:daimon|hermes)-memory-kit)/(runtime|releases|hotfix|staged)/"""
    r"""([A-Za-z0-9][A-Za-z0-9._-]*)"""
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
        "pinned": {},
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
        words = command + list(fixed.values()) + credentials + [
            unit[key] for key in ("environment_file", "working_directory", "output")
            if key in unit]
        if any(TREE_RE.search(word) for word in words):
            raise HostError(f"unit {name}: name the runtime as {RUNTIME}, not a tree")
        host["units"][name] = unit
    for name, target in files.items():
        if not NAME_RE.fullmatch(name):
            raise HostError(f"file consumer {name!r} is not valid")
        host["files"][name] = _path(target, f"file consumer {name}")
    pinned = doc.get("pinned", {})
    if not isinstance(pinned, dict):
        raise HostError("pinned must be an object")
    for name, pin in pinned.items():
        kind, _, consumer = name.partition(":")
        if consumer not in {"unit": host["units"], "file": host["files"]}.get(kind, {}):
            raise HostError(f"pinned {name!r} is no unit:NAME or file:NAME of this document")
        if not isinstance(pin, dict) or set(pin) != PIN_KEYS:
            raise HostError(f"pinned {name}: needs exactly {sorted(PIN_KEYS)}")
        if (not isinstance(pin["tag"], str) or not NAME_RE.fullmatch(pin["tag"])
                or pin["tag"] in (dmk_release.CURRENT, "previous")):
            raise HostError(f"pinned {name}: tag must be an installed release's name")
        _line(pin["why"], f"pinned {name}: why")
        host["pinned"][name] = pin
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
    out: dict[str, str] = {}
    for name, unit in sorted(host["units"].items()):
        pin = host["pinned"].get(f"unit:{name}")
        runtime = str(host["root"] / "runtime" / (pin["tag"] if pin else dmk_release.CURRENT))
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
                "Environment=" + _quote(f"{key}={value.replace(RUNTIME, runtime)}", False))
        for credential in unit.get("credentials", []):
            service.append(f"LoadCredential={credential}")
        if "working_directory" in unit:
            service.append(
                f"WorkingDirectory={_path(unit['working_directory'], 'working_directory')}")
        if "output" in unit:
            log = _path(unit["output"], "output")
            service += [f"StandardOutput=append:{log}", f"StandardError=append:{log}"]
        words = [word.replace(RUNTIME, runtime) for word in unit["command"]]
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

    An empty assignment discards what the setting had before it, as in
    systemd, so a command or an environment a later file replaced is not
    counted. This reads configuration only: it does not say which processes
    already adopted it, whether a timer is enabled, or what a run produced.
    """
    settings: dict[str, list[str]] = {}
    for source in sources:
        for raw in source.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", ";", "[")):
                continue
            key, _, value = line.partition("=")
            if value.strip():
                settings.setdefault(key.strip(), []).append(value)
            else:
                settings.pop(key.strip(), None)
    return "\n".join(value for values in settings.values() for value in values)


def in_use(value: object) -> object:
    """A JSON value without the history that nobody runs."""
    if isinstance(value, dict):
        return {key: in_use(item) for key, item in value.items() if key != HISTORY}
    return [in_use(item) for item in value] if isinstance(value, list) else value


def _file_words(target: Path) -> str:
    text = target.read_text(errors="replace")
    if HISTORY not in text:
        return text
    try:
        return json.dumps(in_use(json.loads(text)), ensure_ascii=False)
    except ValueError:
        return text


def _same(a: Path, b: Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def _selection(root: Path) -> tuple[str | None, str | None]:
    """The host's selected tag, and why it cannot be used when it cannot."""
    try:
        tag = dmk_release.selected(root)
    except dmk_release.ReleaseError as exc:
        return None, str(exc)
    if tag is None:
        return None, "no runtime is selected: runtime/current is missing"
    tree = root / "runtime" / tag
    if tree.is_symlink() or not tree.is_dir():
        return tag, f"runtime/current names {tag}, which is not installed under {root}"
    return tag, None


def _trees(text: str, root: Path) -> tuple[list[str], list[str]]:
    """The trees a text names, and why any of them is not the host's selection.

    Each reference is resolved through the consumer's own path to the kit. A
    path that reaches the host's root (directly or through links) uses the
    host's selection. `runtime/current` under any other root is a separate
    selector and is reported even when it names the same tag today.
    """
    tag, problem = _selection(root)
    trees: set[str] = set()
    reasons: set[str] = set()
    for prefix, kit_name, kind, name in TREE_RE.findall(text):
        named = f"{prefix}{kit_name}/{kind}/{name}"
        if prefix.startswith("~/"):
            prefix = str(Path(prefix).expanduser()) + "/"
        if not prefix.startswith("/"):
            trees.add(f"unresolved: {named}")
            reasons.add(f"cannot resolve {named}")
            continue
        kit = Path(prefix + kit_name)
        ours = _same(kit, root)
        if kind == "runtime" and name == dmk_release.CURRENT:
            if ours:
                if problem:
                    trees.add(f"runtime/{tag} (not installed)" if tag
                              else "runtime/current (not selected)")
                else:
                    trees.add(f"runtime/{tag}")
                continue
            link = kit / "runtime" / dmk_release.CURRENT
            target = os.readlink(link) if link.is_symlink() else "(missing)"
            trees.add(f"{kit}/runtime/{target}")
            reasons.add(f"separate selector {link}")
        elif ours:
            trees.add(f"{kind}/{name}")
            reasons.add(f"pins {kind}/{name}")
        else:
            trees.add(f"{kit}/{kind}/{name}")
            reasons.add(f"pins {kit}/{kind}/{name}")
    return sorted(trees), sorted(reasons)


def census(host: dict) -> dict:
    """Count the runtime each consumer resolves to and the files that define it."""
    root, unit_dir = host["root"], host["unit_dir"]
    current, problem = _selection(root)
    rendered = render(host)
    consumers: dict[str, dict] = {}
    reasons: list[str] = [problem] if problem else []

    def record(name: str, text: str | None, sources: int, dropins: int, extra: list[str]):
        why = list(extra)
        trees: list[str] = []
        if text is None:
            why.append("missing")
        else:
            trees, found = _trees(text, root)
            if not trees:
                why.append("names no runtime")
            if pin := host["pinned"].get(name):
                tree = f"runtime/{pin['tag']}"
                if trees != [tree] or found != [f"pins {tree}"]:
                    why.append(f"is pinned to {tree} and names {', '.join(trees) or 'no runtime'}")
                elif not (root / tree).is_dir():
                    why.append(f"is pinned to {tree}, which is not installed")
            else:
                why += found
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
        text = _file_words(target) if target.is_file() else None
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
        "pinned": host["pinned"],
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
