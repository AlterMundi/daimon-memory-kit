#!/usr/bin/env python3
"""Build, install and verify DaimonMemoryKit releases cut from main tags.

A release is an immutable, versioned tag (vMAJOR.MINOR.PATCH[-PRE]) on the
default branch. 'build' turns the tagged commit into a reproducible archive,
a file manifest and SHA256SUMS. 'install' selects a tag, never a branch: it
downloads (or reads) those assets, verifies every checksum and file, and stages
the tree read-only under <root>/runtime/<tag>. 'verify' re-checks an installed
tree. 'select' points <root>/runtime/current at an installed tag: every
consumer names 'current', so one link is the selection for all of them.

Standard library only, so an installed runtime can install its successor.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

SCHEMA = "dmk.release/v1"
NAME = "daimon-memory-kit"
REPOSITORY = "AlterMundi/daimon-memory-kit"
DEFAULT_BASE_URL = f"https://github.com/{REPOSITORY}/releases/download"
DEFAULT_ROOT = Path("~/.local/share/daimon-memory-kit")
MANIFEST = "RELEASE.json"
SUMS = "SHA256SUMS"
INSTALLER = "dmk_release.py"
# Runtime payload: what a receiving body executes. Docs, tests, research,
# evidence and benchmark vectors stay in the source repository.
PAYLOAD = (
    "scripts",
    "schemas",
    "policies",
    "templates",
    ".env.template",
    "requirements.txt",
    "requirements-ingest.txt",
    "requirements-local-embeddings.txt",
    "requirements-mcp.txt",
    "LICENSE",
    "README.md",
    "CHANGELOG.md",
)
TAG_RE = re.compile(
    r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z][0-9A-Za-z.-]*)?$"
)
IGNORED_DIRS = {"__pycache__"}
WRITE_BITS = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH


class ReleaseError(Exception):
    pass


def check_tag(tag: str) -> str:
    if not TAG_RE.match(tag or ""):
        raise ReleaseError(
            f"{tag!r} is not a release tag; select a versioned tag such as v3.8.0 "
            "(branches and commit names are not installable)"
        )
    return tag


def asset_names(tag: str) -> dict[str, str]:
    stem = f"{NAME}-{tag}"
    return {
        "archive": f"{stem}.tar.gz",
        "manifest": f"{stem}.release.json",
        "installer": INSTALLER,
        "sums": SUMS,
    }


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True
    ).stdout


def _payload_entries(repo: Path, commit: str) -> list[tuple[str, int, str]]:
    raw = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, "--", *PAYLOAD)
    entries = []
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        mode, kind, obj = meta.decode().split()
        name = path.decode()
        if kind != "blob":
            raise ReleaseError(f"unsupported tree entry {name} ({kind})")
        if mode == "120000":
            raise ReleaseError(f"symlink {name} cannot be part of a release payload")
        entries.append((name, 0o755 if mode == "100755" else 0o644, obj))
    if not entries:
        raise ReleaseError("release payload is empty")
    return sorted(entries)


def build(repo: Path, ref: str, tag: str, out: Path) -> dict:
    """Build reproducible release assets for the commit that ref names."""
    check_tag(tag)
    commit = _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    commit_time = int(_git(repo, "show", "-s", "--format=%ct", commit).decode().strip())
    files = {}
    blobs = {}
    for name, mode, obj in _payload_entries(repo, commit):
        data = _git(repo, "cat-file", "blob", obj)
        blobs[name] = (mode, data)
        files[name] = {"sha256": sha256_bytes(data), "size": len(data), "mode": oct(mode)}
    installer = blobs.get(f"scripts/{INSTALLER}")
    if installer is None:
        raise ReleaseError(f"scripts/{INSTALLER} is missing from {commit}")
    manifest = {
        "schema": SCHEMA,
        "name": NAME,
        "repository": f"https://github.com/{REPOSITORY}",
        "tag": tag,
        "commit": commit,
        "commit_time": commit_time,
        "files": files,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    prefix = f"{NAME}-{tag}"

    def info(name: str, size: int, mode: int) -> tarfile.TarInfo:
        item = tarfile.TarInfo(f"{prefix}/{name}")
        item.size, item.mode, item.mtime = size, mode, commit_time
        item.uid = item.gid = 0
        item.uname = item.gname = ""
        return item

    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        tar.addfile(info(MANIFEST, len(manifest_bytes), 0o644), io.BytesIO(manifest_bytes))
        for name in sorted(blobs):
            mode, data = blobs[name]
            tar.addfile(info(name, len(data), mode), io.BytesIO(data))
    gz_buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buffer, mtime=0) as gz:
        gz.write(tar_buffer.getvalue())

    names = asset_names(tag)
    out.mkdir(parents=True, exist_ok=True)
    (out / names["archive"]).write_bytes(gz_buffer.getvalue())
    (out / names["manifest"]).write_bytes(manifest_bytes)
    (out / names["installer"]).write_bytes(installer[1])
    lines = sorted(
        f"{sha256_file(out / names[key])}  {names[key]}"
        for key in ("archive", "manifest", "installer")
    )
    (out / SUMS).write_text("\n".join(lines) + "\n")
    return {
        "tag": tag,
        "commit": commit,
        "files": len(files),
        "assets": sorted(names.values()),
        "archive_sha256": sha256_file(out / names["archive"]),
    }


def parse_sums(text: str) -> dict[str, str]:
    sums = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.match(r"^([0-9a-f]{64}) [ *](\S+)$", line.strip())
        if not match:
            raise ReleaseError(f"malformed {SUMS} line: {line!r}")
        sums[match.group(2)] = match.group(1)
    return sums


def _fetch(source: str, name: str, target: Path) -> None:
    if "://" in source:
        url = f"{source.rstrip('/')}/{name}"
        request = urllib.request.Request(url, headers={"User-Agent": "dmk-release"})
        with urllib.request.urlopen(request, timeout=120) as response, target.open("wb") as out:
            shutil.copyfileobj(response, out)
    else:
        shutil.copyfile(Path(source) / name, target)


def _check_manifest(manifest: dict, tag: str, expected_commit: str | None) -> None:
    if manifest.get("schema") != SCHEMA or manifest.get("name") != NAME:
        raise ReleaseError("release manifest has an unexpected schema or name")
    if manifest.get("tag") != tag:
        raise ReleaseError(f"release manifest is for {manifest.get('tag')!r}, not {tag!r}")
    commit = manifest.get("commit", "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ReleaseError("release manifest has no full commit id")
    if expected_commit and not commit.startswith(expected_commit.lower()):
        raise ReleaseError(f"release commit {commit} does not match {expected_commit}")


def tree_drift(tree: Path, manifest: dict) -> dict[str, list[str]]:
    expected = manifest["files"]
    found = set()
    changed = []
    for path in sorted(tree.rglob("*")):
        rel = path.relative_to(tree)
        name = rel.as_posix()
        if any(part in IGNORED_DIRS for part in rel.parts) or name == MANIFEST:
            continue
        if path.is_symlink():
            changed.append(name)
            continue
        if path.is_dir():
            continue
        found.add(name)
        meta = expected.get(name)
        if meta is not None and sha256_file(path) != meta["sha256"]:
            changed.append(name)
    return {
        "missing": sorted(set(expected) - found),
        "extra": sorted(found - set(expected)),
        "changed": changed,
    }


def _make_read_only(tree: Path) -> None:
    for path in sorted(tree.rglob("*"), reverse=True):
        path.chmod(path.stat().st_mode & ~WRITE_BITS)
    tree.chmod(tree.stat().st_mode & ~WRITE_BITS)


def _extract(archive: Path, tag: str, dest: Path) -> None:
    prefix = f"{NAME}-{tag}/"
    with tarfile.open(archive, mode="r:gz") as tar:
        for member in tar.getmembers():
            name = member.name
            if not name.startswith(prefix) or not member.isfile():
                raise ReleaseError(f"unexpected archive member {name!r}")
            rel = Path(name[len(prefix):])
            if rel.is_absolute() or ".." in rel.parts or not rel.parts:
                raise ReleaseError(f"unsafe archive member {name!r}")
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            with target.open("wb") as out:
                shutil.copyfileobj(source, out)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)


def install(tag: str, root: Path, source: str, expected_commit: str | None = None) -> dict:
    """Verify and stage a release tag read-only under root/runtime/tag."""
    check_tag(tag)
    names = asset_names(tag)
    runtime = root / "runtime"
    dest = runtime / tag
    runtime.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{tag}.", dir=runtime) as tmp:
        work = Path(tmp)
        downloads = work / "assets"
        downloads.mkdir()
        _fetch(source, SUMS, downloads / SUMS)
        sums = parse_sums((downloads / SUMS).read_text())
        for key in ("archive", "manifest"):
            name = names[key]
            if name not in sums:
                raise ReleaseError(f"{SUMS} does not list {name}")
            _fetch(source, name, downloads / name)
            if sha256_file(downloads / name) != sums[name]:
                raise ReleaseError(f"checksum mismatch for {name}")
        manifest_bytes = (downloads / names["manifest"]).read_bytes()
        manifest = json.loads(manifest_bytes)
        _check_manifest(manifest, tag, expected_commit)
        result = {"tag": tag, "commit": manifest["commit"], "path": str(dest),
                  "files": len(manifest["files"]),
                  "archive_sha256": sums[names["archive"]]}

        if dest.exists():
            if not (dest / MANIFEST).is_file() or (dest / MANIFEST).read_bytes() != manifest_bytes:
                raise ReleaseError(f"{dest} holds a different build of {tag}; not replacing it")
            verify_tree(dest, tag)
            return {**result, "state": "already_installed"}

        staged = work / "tree"
        staged.mkdir()
        _extract(downloads / names["archive"], tag, staged)
        if (staged / MANIFEST).read_bytes() != manifest_bytes:
            raise ReleaseError("embedded RELEASE.json differs from the published manifest")
        drift = tree_drift(staged, manifest)
        if any(drift.values()):
            raise ReleaseError(f"archive does not match its manifest: {json.dumps(drift)}")
        os.rename(staged, dest)
    # A directory cannot be renamed once it is read-only, so seal it in place.
    _make_read_only(dest)
    return {**result, "state": "installed"}


def verify_tree(dest: Path, tag: str) -> dict:
    """Compare an installed tree with the RELEASE.json it carries."""
    manifest_path = dest / MANIFEST
    if not manifest_path.is_file():
        raise ReleaseError(f"{dest} has no {MANIFEST}; it was not installed from a release")
    manifest = json.loads(manifest_path.read_text())
    _check_manifest(manifest, tag, None)
    drift = tree_drift(dest, manifest)
    if any(drift.values()):
        raise ReleaseError(f"{dest} differs from {tag}: {json.dumps(drift)}")
    return {"tag": tag, "commit": manifest["commit"], "path": str(dest),
            "files": len(manifest["files"]), "state": "verified"}


CURRENT = "current"
PREVIOUS = "previous"


def selected(root: Path, name: str = CURRENT) -> str | None:
    """The tag a selection link names, or None when there is no such link."""
    link = root / "runtime" / name
    if not link.is_symlink():
        return None
    target = os.readlink(link)
    if "/" in target or not TAG_RE.fullmatch(target):
        raise ReleaseError(f"{link} does not name an installed tag: {target}")
    return target


def _point(runtime: Path, name: str, tag: str) -> None:
    """Replace one selection link atomically."""
    staged = runtime / f".{name}.{os.getpid()}"
    if staged.is_symlink():
        staged.unlink()
    os.symlink(tag, staged)
    os.replace(staged, runtime / name)


# The user's service manager, asked over D-Bus for each unit's effective ExecStart (drop-ins
# applied, specifiers expanded) as exact argv lists in JSON: no unit file or command line is
# parsed here. Tests point this at a fixture.
BUSCTL = ("busctl", "--user", "--json=short")
SYSTEMD = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1")


def _systemd(*call: str):
    try:
        result = subprocess.run([*BUSCTL, *call], capture_output=True, text=True, timeout=60)
        if result.returncode == 0:
            return json.loads(result.stdout)["data"]
        reason = f"exit {result.returncode}"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        reason = type(error).__name__
    raise ReleaseError(f"could not ask the user's service manager which workers are configured ({reason}); "
                       "a worker that cannot be seen is not proof that none exists")


def _unit_path(name: str) -> str:
    return SYSTEMD[1] + "/unit/" + "".join(c if c.isascii() and c.isalnum() else f"_{ord(c):02x}" for c in name)


def _pinned(root: Path, script: str) -> bool:
    """Whether the path itself names an installed tag's own tree, with no link on the way from it."""
    for runtime in {root.absolute() / "runtime", root.resolve() / "runtime"}:
        try:
            tag = Path(script).relative_to(runtime).parts[0]
        except ValueError:
            continue
        if TAG_RE.fullmatch(tag):
            return os.path.realpath(script) == str(runtime.resolve() / os.path.relpath(script, runtime))
    return False


def _worker_profile(root: Path, argv: list[str]) -> Path | str | None:
    """The profile of a `<root>/.../memory_runtime.py run` command; a reason when it cannot be
    resolved; None only when the command is provably not a worker of this install."""
    roots = {root.absolute(), root.resolve()}
    for at, word in enumerate(argv):
        if Path(word).name != "memory_runtime.py":
            continue
        if "$" in word or not Path(word).is_absolute():
            return "its memory_runtime.py path is not an absolute path before the command runs"
        if not any(Path(p).is_relative_to(r) for p in (os.path.abspath(word), os.path.realpath(word)) for r in roots):
            continue  # a provably different install
        if _pinned(root, word):
            return None  # it runs that release whatever `current` names, so this switch never reaches it
        rest = argv[at + 1:]
        if "run" not in rest:
            return None
        values = [rest[i + 1] if w == "--profile" and i + 1 < len(rest) else w[len("--profile="):]
                  for i, w in enumerate(rest) if w == "--profile" or w.startswith("--profile=")]
        if len(values) != 1:
            return "no single --profile"
        value = values[0]
        if "$" in value or not Path(value).is_absolute():
            return "the profile is not an absolute path before the command runs"
        try:
            os.stat(value)
        except FileNotFoundError:
            return "the profile does not exist"
        except OSError as error:
            return f"the profile could not be read ({type(error).__name__})"
        return Path(value)
    return None


def worker_profiles(root: Path) -> dict[Path, str]:
    """The worker profiles configured for this install, each with the user service that runs it:
    every service whose effective ExecStart runs this root's `memory_runtime.py run` through a
    selection link. One pinned to a tag's own tree keeps its version, so it is not one. Refuses if
    the service manager cannot be asked, or a worker's script or profile cannot be resolved: only
    a proven absence counts as none."""
    if shutil.which(BUSCTL[0]) is None and shutil.which("systemctl") is None:
        return {}  # no systemd on this host, so no unit can run a worker
    paths = {}
    for unit in _systemd("call", *SYSTEMD, "org.freedesktop.systemd1.Manager",
                         "ListUnitsByPatterns", "asas", "0", "1", "*.service")[0]:
        paths.setdefault(unit[0], unit[6])
    for unit_file, _ in _systemd("call", *SYSTEMD, "org.freedesktop.systemd1.Manager",
                                 "ListUnitFilesByPatterns", "asas", "0", "1", "*.service")[0]:
        name = Path(unit_file).name
        if not name.endswith("@.service"):  # a template runs only as a loaded instance
            paths.setdefault(name, _unit_path(name))
    found = {}
    for name, path in sorted(paths.items()):
        for command in _systemd("get-property", SYSTEMD[0], path, "org.freedesktop.systemd1.Service", "ExecStart"):
            profile = _worker_profile(root, command[1])
            if isinstance(profile, str):
                raise ReleaseError(f"worker unit {name} runs a memory_runtime.py that cannot be resolved for this "
                                   f"install: {profile}; not switching")
            if profile is not None:
                found.setdefault(profile, name)
    return found


@contextlib.contextmanager
def writers_stopped(profiles: dict[Path, str | None]):
    """Hold each worker's writer locks, `<inbox>.worker.lock` and `<inbox>.producer.lock`: the
    locks its worker, capture and organization take. Refuses if one is held. Taking a lock may
    create its empty lock file; nothing else is written. Writers that do not take these locks
    (the session harvest, a person's own writes) are the operator's to stop."""
    with contextlib.ExitStack() as held:
        for profile, unit in profiles.items():
            try:
                inbox = json.loads(Path(profile).read_text())["inbox"]
            except FileNotFoundError:
                raise ReleaseError(f"not switching: configured worker profile {profile} is missing") from None
            except (OSError, ValueError, KeyError, TypeError):
                raise ReleaseError(f"not switching: worker profile {profile} cannot be read") from None
            for suffix in (".worker.lock", ".producer.lock"):
                try:
                    lock = held.enter_context(open(str(inbox) + suffix, "a+b"))
                except FileNotFoundError:
                    break  # no inbox directory: no writer of this profile can run
                except OSError as error:
                    raise ReleaseError(f"not switching: the writer lock of {profile} cannot be taken "
                                       f"({type(error).__name__})") from None
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    stop = f"systemctl --user stop {unit}" if unit else "stop it"
                    raise ReleaseError(f"not switching: a writer is running for {profile}: {stop} first "
                                       "(and its timer, if any), then select again") from None
        yield


def switch_check(root: Path, tag: str, profiles: list[Path]) -> None:
    """Versions change only at rest: refuse while a worker has unfinished writer work.

    The check is the newer side's read-only `memory_runtime.py pending`
    (scripts/version_switch.py): the target's when it has one, else the outgoing version's,
    so a switch back to a version without the check is checked too. The refusal says what is
    pending, which version finishes it, and that version's ordinary run.
    """
    runtime = root / "runtime"
    before = selected(root)
    sides = [runtime / tag / "scripts", *([runtime / before / "scripts"] if before else [])]
    scripts = next((s for s in sides if (s / "version_switch.py").is_file()), None)
    if scripts is None:
        return  # neither version has the check (both predate it)
    for profile in profiles:
        if not Path(profile).is_file():
            raise ReleaseError(f"not switching to {tag}: configured worker profile {profile} is missing")
        result = subprocess.run([sys.executable, str(scripts / "memory_runtime.py"), "pending",
                                 "--profile", str(Path(profile).resolve())],
                                capture_output=True, text=True)
        if result.returncode != 0:
            report = result.stderr.strip() or result.stdout.strip()
            raise ReleaseError(f"not switching to {tag}: {report}")


def select(tag: str, root: Path, worker_profiles_: list[Path] | None = None, check_only: bool = False) -> dict:
    """Point runtime/current at a verified installed tag.

    The tag it replaces stays reachable as runtime/previous, so going back is
    one more select. Nothing else is written, and no unit is touched. Every
    configured worker (worker_profiles, plus any given) must be at rest: its writer
    locks are held through discovery, the check and the switch of the link.
    """
    check_tag(tag)
    runtime = root / "runtime"
    verified = verify_tree(runtime / tag, tag)
    before = selected(root)
    if before == tag and not check_only:
        return {**verified, "state": "already_selected", "previous": selected(root, PREVIOUS)}
    profiles = {**{Path(p): None for p in worker_profiles_ or []}, **worker_profiles(root)}
    with writers_stopped(profiles):
        if set(worker_profiles(root)) - set(profiles):
            raise ReleaseError("not switching: a worker was configured during the check; select again")
        if before != tag:
            switch_check(root, tag, list(profiles))
        if check_only:
            return {**verified, "state": "switch_allowed", "current": before,
                    "worker_profiles": [str(p) for p in profiles]}
        if before is not None:
            _point(runtime, PREVIOUS, before)
        _point(runtime, CURRENT, tag)
    return {**verified, "state": "selected", "previous": before}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check-tag", help="validate a release tag name")
    p.add_argument("tag")

    p = sub.add_parser("build", help="build release assets from a commit")
    p.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--ref", required=True, help="commit or tag to build")
    p.add_argument("--tag", required=True)
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("install", help="verify and stage a release tag")
    p.add_argument("tag")
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--artifact-dir", type=Path,
                       help="read assets from a local directory (offline bodies)")
    group.add_argument("--base-url", default=DEFAULT_BASE_URL,
                       help="release download base URL (default: GitHub releases)")
    p.add_argument("--expected-commit", help="refuse unless the release commit matches")

    p = sub.add_parser("verify", help="verify an installed tag")
    p.add_argument("tag")
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)

    p = sub.add_parser("select", help="point runtime/current at an installed tag")
    p.add_argument("tag")
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--worker-profile", type=Path, action="append", default=[],
                   help="also check this worker profile (configured units are found automatically)")
    p.add_argument("--check", action="store_true", help="only run the at-rest check; do not switch")

    args = parser.parse_args(argv)
    try:
        if args.command == "check-tag":
            result: object = {"tag": check_tag(args.tag), "valid": True}
        elif args.command == "build":
            result = build(args.repo, args.ref, args.tag, args.out)
        elif args.command == "install":
            check_tag(args.tag)
            source = (str(args.artifact_dir) if args.artifact_dir
                      else f"{args.base_url.rstrip('/')}/{args.tag}")
            result = install(args.tag, args.root.expanduser(), source, args.expected_commit)
        elif args.command == "verify":
            result = verify_tree(args.root.expanduser() / "runtime" / args.tag, args.tag)
        else:
            result = select(args.tag, args.root.expanduser(), args.worker_profile, args.check)
    except (ReleaseError, OSError, subprocess.CalledProcessError, tarfile.TarError,
            json.JSONDecodeError) as exc:
        print(f"dmk_release: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
