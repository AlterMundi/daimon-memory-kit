"""One selected runtime and one configuration source per consumer."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import dmk_host


def body(tmp_path: Path, selected: str | None = "v1.2.4") -> tuple[Path, Path, Path]:
    root = tmp_path / "share" / "daimon-memory-kit"
    for tag in ("v1.2.3", "v1.2.4"):
        (root / "runtime" / tag / "scripts").mkdir(parents=True)
    if selected:
        os.symlink(selected, root / "runtime" / "current")
    units = tmp_path / "units"
    units.mkdir()
    return root, units, tmp_path / "host.json"


def document(root: Path, unit_dir: Path, path: Path, **extra) -> Path:
    doc = {
        "schema": "dmk.host/v1",
        "root": str(root),
        "unit_dir": str(unit_dir),
        "units": {
            "dmk-memory-worker": {
                "description": "Finite DMK worker",
                "command": ["/usr/bin/python3", "-B", "{runtime}/scripts/memory_runtime.py",
                            "run", "--profile", "/state/worker.json"],
                "environment": {"PYTHONPATH": "{runtime}/scripts"},
                "environment_file": "/state/provider.env",
                "working_directory": "/state",
                "output": "/state/logs/worker.log",
                "memory_high": "8G",
                "credentials": ["decisions:/state/key"],
                "timeout": "30min",
                "nice": 10,
                "calendar": "*-*-* 08:00:00 America/Argentina/Buenos_Aires",
            },
        },
        "files": {},
    }
    doc.update(extra)
    path.write_text(json.dumps(doc))
    return path


def healthy_host(tmp_path: Path) -> tuple[dict, Path, Path]:
    root, units, path = body(tmp_path)
    reader = tmp_path / "mcp-servers.json"
    reader.write_text(json.dumps(
        {"dmk": {"args": [f"{root}/runtime/current/scripts/dmk_mcp.py"]}}))
    host = dmk_host.load(document(root, units, path, files={"reader": str(reader)}))
    dmk_host.write(host, units)
    return host, root, units


def test_a_rendered_unit_names_current_and_never_a_tag(tmp_path):
    root, units, path = body(tmp_path)
    host = dmk_host.load(document(root, units, path))
    rendered = dmk_host.render(host)
    assert sorted(rendered) == ["dmk-memory-worker.service", "dmk-memory-worker.timer"]
    service = rendered["dmk-memory-worker.service"]
    assert service.count("ExecStart=") == 1
    assert (f'ExecStart="/usr/bin/python3" "-B" "{root}/runtime/current/scripts/'
            'memory_runtime.py" "run" "--profile" "/state/worker.json"') in service
    assert f'Environment="PYTHONPATH={root}/runtime/current/scripts"' in service
    assert "v1.2" not in service
    for line in ("MemoryHigh=8G", "LoadCredential=decisions:/state/key", "Nice=10",
                 "StandardOutput=append:/state/logs/worker.log",
                 "StandardError=append:/state/logs/worker.log",
                 "EnvironmentFile=/state/provider.env"):
        assert line in service.splitlines()
    assert ("OnCalendar=*-*-* 08:00:00 America/Argentina/Buenos_Aires"
            in rendered["dmk-memory-worker.timer"].splitlines())


def test_a_unit_without_a_calendar_has_no_timer_and_words_reach_the_program_as_written(tmp_path):
    root, units, path = body(tmp_path)
    doc = json.loads(document(root, units, path).read_text())
    doc["units"] = {"harvest": {"command": ["/bin/x", "{runtime}/a", "50% of $HOME", 'say "hi"']}}
    path.write_text(json.dumps(doc))
    rendered = dmk_host.render(dmk_host.load(path))
    assert list(rendered) == ["harvest.service"]
    assert '"50%% of $$HOME" "say \\"hi\\""' in rendered["harvest.service"]


@pytest.mark.parametrize("change, message", [
    ({"extra": 1}, "unknown keys"),
    ({"units": {"w": {"command": ["/bin/x", "plain"]}}}, "must name"),
    ({"units": {"w": {"command": ["python3", "{runtime}/a"]}}}, "absolute"),
    ({"units": {"w": {"command": ["/bin/x", "{runtime}/a"], "surprise": 1}}}, "unknown keys"),
    ({"units": {"w": {"command": [
        "/bin/x", "{runtime}/a", "/h/daimon-memory-kit/runtime/v1.2.3/scripts/b"]}}},
     "not a tree"),
    ({"units": {"w": {"command": ["/bin/x", "{runtime}/a"],
                      "environment": {"P": "/h/daimon-memory-kit/releases/old/scripts"}}}},
     "not a tree"),
    ({"units": {"w": {"command": ["/bin/x", "{runtime}/a"], "calendar": "a\nExecStart=/bin/y"}}},
     "one line"),
    ({"units": {"w": {"command": ["/bin/x", "{runtime}/a"], "credentials": ["k:relative"]}}},
     "credentials"),
    ({"units": {"w": {"command": ["/bin/x", "{runtime}/a"],
                      "working_directory": "/h/daimon-memory-kit/runtime/v1.2.3"}}},
     "not a tree"),
    ({"units": {"w": {"command": ["/bin/x", "{runtime}/a"],
                      "output": "/h/daimon-memory-kit/staged/x/log"}}}, "not a tree"),
    ({"units": {"w": {"command": ["/bin/x", "{runtime}/a"],
                      "credentials": ["k:/h/daimon-memory-kit/hotfix/x/key"]}}}, "not a tree"),
    ({"files": {"reader": "relative/path"}}, "absolute"),
    ({"schema": "dmk.host/v2"}, "not a dmk.host/v1"),
])
def test_a_document_that_could_pin_a_tree_or_carry_unknown_words_is_refused(
        tmp_path, change, message):
    root, units, path = body(tmp_path)
    document(root, units, path, **change)
    with pytest.raises(dmk_host.HostError, match=message):
        dmk_host.load(path)


def test_one_runtime_and_one_source_per_consumer_is_healthy(tmp_path):
    host, _root, _units = healthy_host(tmp_path)
    report = dmk_host.census(host)
    assert report["healthy"] and report["reasons"] == []
    assert report["versions"] == ["runtime/v1.2.4"]
    assert (report["version_count"], report["dropin_count"]) == (1, 0)
    assert report["consumers"]["unit:dmk-memory-worker"] == {
        "trees": ["runtime/v1.2.4"], "sources": 1, "dropins": 0, "reasons": []}
    assert report["installed"] == ["v1.2.3", "v1.2.4"]


def test_moving_current_moves_every_consumer_at_once(tmp_path):
    host, root, _units = healthy_host(tmp_path)
    os.remove(root / "runtime" / "current")
    os.symlink("v1.2.3", root / "runtime" / "current")
    report = dmk_host.census(host)
    assert report["healthy"]
    assert report["versions"] == ["runtime/v1.2.3"]
    assert {tuple(c["trees"]) for c in report["consumers"].values()} == {("runtime/v1.2.3",)}


def test_a_drop_in_is_counted_and_its_command_is_the_one_that_runs(tmp_path):
    host, root, units = healthy_host(tmp_path)
    extra = units / "dmk-memory-worker.service.d"
    extra.mkdir()
    (extra / "10-old.conf").write_text(
        "[Service]\nExecStart=\nExecStart=/usr/bin/python3 "
        f"{root.parent}/daimon-memory-kit/releases/old-abc/scripts/memory_runtime.py run\n")
    (extra / "zz-new.conf").write_text(
        "[Service]\nExecStart=\nExecStart=/usr/bin/python3 "
        f"{root}/runtime/v1.2.3/scripts/memory_runtime.py run\n")
    (extra / "notes.txt").write_text("not a drop-in\n")
    report = dmk_host.census(host)
    worker = report["consumers"]["unit:dmk-memory-worker"]
    # The replaced commands are not counted; the PYTHONPATH line still is.
    assert worker["trees"] == ["runtime/v1.2.3", "runtime/v1.2.4"]
    assert (worker["sources"], worker["dropins"]) == (3, 2)
    assert "2 drop-in(s)" in worker["reasons"] and "pins runtime/v1.2.3" in worker["reasons"]
    assert not report["healthy"]
    assert (report["version_count"], report["dropin_count"]) == (2, 2)


def test_a_timer_drop_in_and_a_hand_edited_unit_are_reported(tmp_path):
    host, _root, units = healthy_host(tmp_path)
    extra = units / "dmk-memory-worker.timer.d"
    extra.mkdir()
    (extra / "override.conf").write_text("[Timer]\nOnCalendar=\nOnCalendar=hourly\n")
    with (units / "dmk-memory-worker.service").open("a") as handle:
        handle.write("Nice=5\n")
    reasons = dmk_host.census(host)["consumers"]["unit:dmk-memory-worker"]["reasons"]
    assert "1 drop-in(s)" in reasons
    assert "installed unit differs from the rendered one" in reasons
    os.remove(units / "dmk-memory-worker.timer")
    reasons = dmk_host.census(host)["consumers"]["unit:dmk-memory-worker"]["reasons"]
    assert "timer missing" in reasons


def test_a_file_that_pins_a_tag_or_names_nothing_or_is_gone_is_reported(tmp_path):
    root, units, path = body(tmp_path)
    pinned = tmp_path / "wrapper"
    pinned.write_text(f"target='{root}/runtime/v1.2.4/scripts/'\n")
    legacy = tmp_path / "hooks.json"
    legacy.write_text('{"command": "/h/.local/share/hermes-memory-kit/releases/3957d2/x.py"}')
    silent = tmp_path / "silent.json"
    silent.write_text("{}")
    host = dmk_host.load(document(root, units, path, files={
        "wrapper": str(pinned), "hooks": str(legacy), "silent": str(silent),
        "gone": str(tmp_path / "nowhere.json")}))
    dmk_host.write(host, units)
    report = dmk_host.census(host)
    consumers = report["consumers"]
    # The same version as current, but named by tag: it would stay behind.
    assert consumers["file:wrapper"]["reasons"] == ["pins runtime/v1.2.4"]
    assert consumers["file:hooks"]["trees"] == [
        "/h/.local/share/hermes-memory-kit/releases/3957d2"]
    assert consumers["file:silent"]["reasons"] == ["names no runtime"]
    assert consumers["file:gone"] == {"trees": [], "sources": 0, "dropins": 0,
                                      "reasons": ["missing"]}
    assert report["versions"] == [
        "/h/.local/share/hermes-memory-kit/releases/3957d2", "runtime/v1.2.4"]
    assert not report["healthy"]


def test_nothing_selected_is_not_healthy(tmp_path):
    root, units, path = body(tmp_path, selected=None)
    host = dmk_host.load(document(root, units, path))
    dmk_host.write(host, units)
    report = dmk_host.census(host)
    assert report["selected"] is None and not report["healthy"]
    assert report["reasons"][0].startswith("no runtime is selected")
    assert report["versions"] == ["runtime/current (not selected)"]


def test_a_pin_that_the_document_states_is_rendered_and_healthy_and_no_other_is(tmp_path):
    root, units, path = body(tmp_path)
    reader = tmp_path / "observer.json"
    old = f"{root}/runtime/v1.2.3"
    reader.write_text(json.dumps({"a": f"{old}/scripts", "b": f"{old}/scripts/x.py"}))
    pins = {name: {"tag": "v1.2.3", "why": "reads the old inbox"}
            for name in ("unit:dmk-memory-worker", "file:observer")}

    def census(pinned):
        host = dmk_host.load(document(
            root, units, path, files={"observer": str(reader)}, pinned=pinned))
        return host, dmk_host.census(host)

    host, _ = census(pins)
    dmk_host.write(host, units)
    service = (units / "dmk-memory-worker.service").read_text()
    assert service.count(old) == 2 and "runtime/current" not in service
    report = census(pins)[1]
    assert report["healthy"], report["reasons"]
    assert report["pinned"] == pins and report["selected"] == "v1.2.4"

    # Nobody has to remember: without the statement both are reported.
    reasons = census({})[1]["reasons"]
    assert "unit:dmk-memory-worker: pins runtime/v1.2.3" in reasons
    assert "unit:dmk-memory-worker: installed unit differs from the rendered one" in reasons
    assert "file:observer: pins runtime/v1.2.3" in reasons

    # The pin holds for its tag only, whole, and also when `current` is that tag today.
    for text in (f"{root}/runtime/v1.2.4/x", f"{old}/x {root}/runtime/v1.2.4/x",
                 f"{old}/x {root}/runtime/current/x", f"{root}/runtime/current/x", "none"):
        reader.write_text(text)
        assert not census(pins)[1]["healthy"], text
    os.remove(root / "runtime/current")
    os.symlink("v1.2.3", root / "runtime/current")
    reader.write_text(f"{root}/runtime/current/x")
    assert not census(pins)[1]["healthy"]
    reader.write_text(f"{old}/x")
    (root / "runtime/v1.2.3").rename(root / "runtime/gone")
    assert "file:observer: is pinned to runtime/v1.2.3, which is not installed" in census(pins)[1]["reasons"]


def test_the_commands_that_sessions_were_recorded_with_are_not_consumers(tmp_path):
    root, units, path = body(tmp_path)
    profile = tmp_path / "profile.json"
    earlier = [["python3", f"{root}/runtime/v1.2.3/scripts/dmk_mcp.py"]]
    host = dmk_host.load(document(root, units, path, files={"gateway": str(profile)}))
    dmk_host.write(host, units)
    for tag, healthy in (("current", True), ("v1.2.3", False)):
        profile.write_text(json.dumps({"dmkResumeCommands": earlier, "sharedDmk": {
            "command": ["python3", f"{root}/runtime/{tag}/scripts/dmk_mcp.py"]}}))
        assert dmk_host.census(host)["healthy"] is healthy


@pytest.mark.parametrize("pinned", [
    [], {"dmk-memory-worker": {"tag": "v1.2.3", "why": "x"}},
    {"unit:other": {"tag": "v1.2.3", "why": "x"}}, {"file:other": {"tag": "v1.2.3", "why": "x"}},
    {"unit:dmk-memory-worker": {"tag": "v1.2.3"}}, {"unit:dmk-memory-worker": {"tag": "v1.2.3", "why": " "}},
    {"unit:dmk-memory-worker": {"tag": "current", "why": "x"}},
    {"unit:dmk-memory-worker": {"tag": "../v1", "why": "x"}},
    {"unit:dmk-memory-worker": {"tag": "v1.2.3", "why": "x", "until": "later"}},
])
def test_a_pin_without_a_consumer_a_tag_or_a_reason_is_refused(tmp_path, pinned):
    root, units, path = body(tmp_path)
    with pytest.raises(dmk_host.HostError):
        dmk_host.load(document(root, units, path, pinned=pinned))


def test_render_writes_only_what_changed_and_the_cli_reports_health(tmp_path, capsys):
    root, units, path = body(tmp_path)
    document(root, units, path)
    assert dmk_host.main(["render", "--host", str(path)]) == 0
    assert list(units.iterdir()) == []
    assert dmk_host.main(["census", "--host", str(path), "--check"]) == 1
    capsys.readouterr()
    assert dmk_host.main(["render", "--host", str(path), "--out", str(units)]) == 0
    assert len(json.loads(capsys.readouterr().out)["written"]) == 2
    assert dmk_host.main(["render", "--host", str(path), "--out", str(units)]) == 0
    assert json.loads(capsys.readouterr().out)["written"] == []
    assert sorted(p.name for p in units.iterdir()) == [
        "dmk-memory-worker.service", "dmk-memory-worker.timer"]
    assert dmk_host.main(["census", "--host", str(path), "--check"]) == 0
    assert dmk_host.main(["census", "--host", str(tmp_path / "absent.json")]) == 2


def test_a_selection_that_is_not_installed_is_never_healthy(tmp_path, capsys):
    host, root, _units = healthy_host(tmp_path)
    os.remove(root / "runtime" / "current")
    os.symlink("v9.9.9", root / "runtime" / "current")
    report = dmk_host.census(host)
    assert not report["healthy"]
    assert "which is not installed" in report["reasons"][0]
    assert report["versions"] == ["runtime/v9.9.9 (not installed)"]
    assert "v9.9.9" not in report["installed"]
    assert dmk_host.main(["census", "--host", str(tmp_path / "host.json"), "--check"]) == 1
    capsys.readouterr()
    # A link to another link is not an installed tree either.
    os.symlink("v1.2.4", root / "runtime" / "v9.9.9")
    assert not dmk_host.census(host)["healthy"]


def test_a_reader_on_another_root_is_a_separate_selector_even_on_the_same_tag(
        tmp_path, capsys):
    host, root, _units = healthy_host(tmp_path)
    other = tmp_path / "elsewhere" / "daimon-memory-kit"
    (other / "runtime" / "v1.2.4" / "scripts").mkdir(parents=True)
    os.symlink("v1.2.4", other / "runtime" / "current")
    reader = tmp_path / "mcp-servers.json"
    reader.write_text(json.dumps(
        {"dmk": {"args": [f"{other}/runtime/current/scripts/dmk_mcp.py"]}}))
    report = dmk_host.census(host)
    assert report["consumers"]["file:reader"] == {
        "trees": [f"{other}/runtime/v1.2.4"], "sources": 1, "dropins": 0,
        "reasons": [f"separate selector {other}/runtime/current"]}
    assert report["version_count"] == 2 and not report["healthy"]
    assert dmk_host.main(["census", "--host", str(tmp_path / "host.json"), "--check"]) == 1
    capsys.readouterr()
    # The same holds when that other selector names an older tree.
    (other / "runtime" / "v1.2.0").mkdir()
    os.remove(other / "runtime" / "current")
    os.symlink("v1.2.0", other / "runtime" / "current")
    assert dmk_host.census(host)["consumers"]["file:reader"]["trees"] == [
        f"{other}/runtime/v1.2.0"]


def test_another_path_to_the_same_root_is_the_same_selection(tmp_path):
    host, root, _units = healthy_host(tmp_path)
    alias = tmp_path / "alias"
    alias.mkdir()
    os.symlink(root, alias / "daimon-memory-kit")
    reader = tmp_path / "mcp-servers.json"
    reader.write_text(json.dumps(
        {"dmk": {"args": [f"{alias}/daimon-memory-kit/runtime/current/scripts/dmk_mcp.py"]}}))
    report = dmk_host.census(host)
    assert report["healthy"] and report["versions"] == ["runtime/v1.2.4"]


def test_a_reference_that_cannot_be_resolved_is_not_counted_as_current(tmp_path):
    host, _root, _units = healthy_host(tmp_path)
    reader = tmp_path / "mcp-servers.json"
    reader.write_text('{"args": ["daimon-memory-kit/runtime/current/scripts/dmk_mcp.py"]}')
    report = dmk_host.census(host)
    consumer = report["consumers"]["file:reader"]
    assert consumer["trees"] == ["unresolved: daimon-memory-kit/runtime/current"]
    assert consumer["reasons"] == ["cannot resolve daimon-memory-kit/runtime/current"]
    assert not report["healthy"]


def test_an_emptied_setting_in_a_later_file_is_not_counted(tmp_path):
    host, root, units = healthy_host(tmp_path)
    extra = units / "dmk-memory-worker.service.d"
    extra.mkdir()
    (extra / "10-old.conf").write_text(
        f"[Service]\nEnvironment=PYTHONPATH={root}/staged/old\n")
    (extra / "20-reset.conf").write_text(
        f"[Service]\nEnvironment=\nEnvironment=PYTHONPATH={root}/runtime/current/scripts\n")
    worker = dmk_host.census(host)["consumers"]["unit:dmk-memory-worker"]
    assert worker["trees"] == ["runtime/v1.2.4"]
    assert worker["reasons"] == ["2 drop-in(s)"]
