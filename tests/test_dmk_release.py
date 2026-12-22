"""Release build, tag-only install and verification for DMK runtimes."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

import dmk_release

SCRIPT = Path(dmk_release.__file__).resolve()


@pytest.fixture(autouse=True)
def no_worker_units(systemd_units):
    """select asks the user's service manager for workers; here it has none."""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "src"
    (root / "scripts").mkdir(parents=True)
    (root / "schemas").mkdir()
    (root / "docs").mkdir()
    (root / "tests").mkdir()
    shutil.copyfile(SCRIPT, root / "scripts" / "dmk_release.py")
    runtime = root / "scripts" / "memory_runtime.py"
    runtime.write_text("print('fictional worker')\n")
    runtime.chmod(0o755)
    (root / "schemas" / "example.schema.json").write_text("{}\n")
    (root / "LICENSE").write_text("MIT\n")
    (root / "docs" / "notes.md").write_text("not shipped\n")
    (root / "tests" / "test_x.py").write_text("not shipped\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "commit", "-q", "-m", "fixture")
    return root


def built(repo: Path, tmp_path: Path, tag: str = "v1.2.3") -> Path:
    out = tmp_path / f"dist-{tag}"
    dmk_release.build(repo, "HEAD", tag, out)
    return out


@pytest.mark.parametrize("tag", ["v3.8.0", "v0.1.0", "v1.0.0-rc.1"])
def test_release_tags_are_versioned(tag):
    assert dmk_release.check_tag(tag) == tag


@pytest.mark.parametrize(
    "ref", ["main", "HEAD", "dmk-runtime-2026-11-30", "3.8.0", "v3.8", "v03.1.0", ""]
)
def test_branches_and_unversioned_refs_are_refused(ref):
    with pytest.raises(dmk_release.ReleaseError):
        dmk_release.check_tag(ref)


def test_build_is_reproducible_and_ships_only_the_runtime_payload(repo, tmp_path):
    first = built(repo, tmp_path)
    second = tmp_path / "again"
    dmk_release.build(repo, "HEAD", "v1.2.3", second)
    assert (first / "SHA256SUMS").read_text() == (second / "SHA256SUMS").read_text()
    manifest = json.loads((first / "daimon-memory-kit-v1.2.3.release.json").read_text())
    assert manifest["commit"] == git(repo, "rev-parse", "HEAD")
    assert set(manifest["files"]) == {
        "LICENSE", "schemas/example.schema.json",
        "scripts/dmk_release.py", "scripts/memory_runtime.py",
    }
    listed = {line.split()[1] for line in (first / "SHA256SUMS").read_text().splitlines()}
    assert listed == {
        "daimon-memory-kit-v1.2.3.tar.gz", "daimon-memory-kit-v1.2.3.release.json",
        "dmk_release.py",
    }


def test_symlinks_are_not_released(repo, tmp_path):
    os.symlink("LICENSE", repo / "scripts" / "link")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "commit", "-q", "-m", "link")
    with pytest.raises(dmk_release.ReleaseError, match="symlink"):
        built(repo, tmp_path)


def test_install_stages_a_verified_read_only_tree(repo, tmp_path):
    dist = built(repo, tmp_path)
    root = tmp_path / "body"
    result = dmk_release.install("v1.2.3", root, str(dist))
    dest = root / "runtime" / "v1.2.3"
    assert result["state"] == "installed"
    assert result["commit"] == git(repo, "rev-parse", "HEAD")
    assert (dest / "scripts" / "memory_runtime.py").stat().st_mode & stat.S_IXUSR
    assert not dest.stat().st_mode & stat.S_IWUSR
    assert not (dest / "scripts" / "memory_runtime.py").stat().st_mode & stat.S_IWUSR
    assert not (dest / "docs").exists()
    assert [p.name for p in (root / "runtime").iterdir()] == ["v1.2.3"]
    assert dmk_release.verify_tree(dest, "v1.2.3")["state"] == "verified"
    again = dmk_release.install("v1.2.3", root, str(dist))
    assert again["state"] == "already_installed"


def test_install_refuses_a_tampered_archive(repo, tmp_path):
    dist = built(repo, tmp_path)
    archive = dist / "daimon-memory-kit-v1.2.3.tar.gz"
    archive.write_bytes(archive.read_bytes()[:-8] + b"\0" * 8)
    with pytest.raises(dmk_release.ReleaseError, match="checksum mismatch"):
        dmk_release.install("v1.2.3", tmp_path / "body", str(dist))
    assert not (tmp_path / "body" / "runtime" / "v1.2.3").exists()


def test_install_refuses_assets_published_under_another_tag(repo, tmp_path):
    dist = built(repo, tmp_path, "v1.2.3")
    for path in dist.iterdir():
        if "v1.2.3" in path.name:
            path.rename(dist / path.name.replace("v1.2.3", "v9.9.9"))
    sums = (dist / "SHA256SUMS").read_text().replace("v1.2.3", "v9.9.9")
    (dist / "SHA256SUMS").write_text(sums)
    with pytest.raises(dmk_release.ReleaseError, match="not 'v9.9.9'"):
        dmk_release.install("v9.9.9", tmp_path / "body", str(dist))


def test_install_checks_the_expected_commit(repo, tmp_path):
    dist = built(repo, tmp_path)
    with pytest.raises(dmk_release.ReleaseError, match="does not match"):
        dmk_release.install("v1.2.3", tmp_path / "body", str(dist), expected_commit="0" * 40)


def test_install_never_replaces_an_existing_different_tree(repo, tmp_path):
    dist = built(repo, tmp_path)
    existing = tmp_path / "body" / "runtime" / "v1.2.3"
    (existing / "scripts").mkdir(parents=True)
    (existing / "scripts" / "memory_runtime.py").write_text("hand-copied\n")
    with pytest.raises(dmk_release.ReleaseError, match="not replacing"):
        dmk_release.install("v1.2.3", tmp_path / "body", str(dist))
    assert (existing / "scripts" / "memory_runtime.py").read_text() == "hand-copied\n"


def test_verify_reports_drift(repo, tmp_path):
    dist = built(repo, tmp_path)
    root = tmp_path / "body"
    dmk_release.install("v1.2.3", root, str(dist))
    target = root / "runtime" / "v1.2.3" / "scripts" / "memory_runtime.py"
    target.parent.chmod(0o755)
    target.chmod(0o644)
    target.write_text("edited in place\n")
    with pytest.raises(dmk_release.ReleaseError, match="memory_runtime.py"):
        dmk_release.verify_tree(root / "runtime" / "v1.2.3", "v1.2.3")


def test_select_moves_one_link_and_keeps_the_way_back(repo, tmp_path):
    root = tmp_path / "body"
    dmk_release.install("v1.2.3", root, str(built(repo, tmp_path)))
    dmk_release.install("v1.2.4", root, str(built(repo, tmp_path, "v1.2.4")))
    assert dmk_release.selected(root) is None

    first = dmk_release.select("v1.2.3", root)
    assert (first["state"], first["previous"]) == ("selected", None)
    assert os.readlink(root / "runtime" / "current") == "v1.2.3"
    assert not (root / "runtime" / "previous").exists()

    second = dmk_release.select("v1.2.4", root)
    assert (second["state"], second["previous"]) == ("selected", "v1.2.3")
    assert (root / "runtime" / "current" / "scripts" / "memory_runtime.py").is_file()
    assert dmk_release.selected(root) == "v1.2.4"
    assert dmk_release.selected(root, "previous") == "v1.2.3"

    again = dmk_release.select("v1.2.4", root)
    assert (again["state"], again["previous"]) == ("already_selected", "v1.2.3")
    # Going back is the same command.
    dmk_release.select("v1.2.3", root)
    assert dmk_release.selected(root) == "v1.2.3"
    assert dmk_release.selected(root, "previous") == "v1.2.4"
    assert sorted(p.name for p in (root / "runtime").iterdir()) == [
        "current", "previous", "v1.2.3", "v1.2.4"]


def test_select_refuses_a_missing_or_changed_tree_and_leaves_the_link(repo, tmp_path):
    root = tmp_path / "body"
    dmk_release.install("v1.2.3", root, str(built(repo, tmp_path)))
    dmk_release.select("v1.2.3", root)
    with pytest.raises(dmk_release.ReleaseError):
        dmk_release.select("v9.9.9", root)
    dmk_release.install("v1.2.4", root, str(built(repo, tmp_path, "v1.2.4")))
    target = root / "runtime" / "v1.2.4" / "scripts" / "memory_runtime.py"
    target.parent.chmod(0o755)
    target.chmod(0o644)
    target.write_text("edited in place\n")
    with pytest.raises(dmk_release.ReleaseError, match="memory_runtime.py"):
        dmk_release.select("v1.2.4", root)
    assert dmk_release.selected(root) == "v1.2.3"
    assert dmk_release.selected(root, "previous") is None


def test_a_link_that_names_no_tag_is_refused(repo, tmp_path):
    root = tmp_path / "body"
    dmk_release.install("v1.2.3", root, str(built(repo, tmp_path)))
    os.symlink("../../elsewhere", root / "runtime" / "current")
    with pytest.raises(dmk_release.ReleaseError, match="does not name"):
        dmk_release.selected(root)


def test_cli_refuses_a_branch_before_any_download(tmp_path, capsys):
    code = dmk_release.main(["install", "main", "--root", str(tmp_path),
                             "--base-url", "http://127.0.0.1:9/unreachable"])
    assert code == 1
    assert "not a release tag" in capsys.readouterr().err
    assert not (tmp_path / "runtime").exists()
