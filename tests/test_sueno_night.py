"""One whole cycle with nobody running a command, each step in its own process as the units start it:
the watcher sees the silence and starts the pipeline, which asks; the cores answer; the next silence
collects, writes and says it; and DMK's own reader reads each record back. One Claude Topic, one Codex.

The cores, their answers and the Gateway are played by the test; `systemctl` is a stand-in that runs
the pipeline unit's own command. DMK_NIGHT_SCRIPTS runs it on an installed release's scripts, and
DMK_NIGHT_FLAG with a real `daimon-engine-flag` (a new store in the scratch directory)."""
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import session_harvest as harvest
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    NOW, answering_turn, core_profile, core_store, harvest_original, harvest_rows, profile, put_docs, real_pool,
    save_profile)
from tests.test_sueno import FLAG_STUB, HOUR, HUMAN, human_turn, make_gateway

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(os.environ.get('DMK_NIGHT_SCRIPTS', ROOT / 'scripts'))
FLAG = os.environ.get('DMK_NIGHT_FLAG')
SESSIONS = {'100:1': ('coreclaude', '100:1~2'), '100:2': ('corecodex', '100:2~1')}
LIVED = {'100:1': 'Reading aloud together made the plan clear to everyone in the room',
         '100:2': 'A small rehearsal before the concert showed which instrument was missing'}


def exec_start(unit, config):
    """The command of a unit template, on the scripts and the configuration of this test."""
    [line] = re.findall(r'^ExecStart=(.*)$', (ROOT / 'templates' / 'systemd' / unit).read_text(), re.M)
    line = line.replace('%h/.local/share/daimon-memory-kit/runtime/current/scripts', str(SCRIPTS))
    argv = shlex.split(line.replace('%h/.config/daimon-memory-kit/sueno.json', str(config)))
    assert '%h' not in ' '.join(argv)
    return [sys.executable] + argv[1:]


def test_two_sleeps_ask_collect_write_and_read_back_with_nobody_at_the_keyboard(core_profile, tmp_path):
    db, _, _ = real_pool(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = str(SCRIPTS / 'memoryctl.py')
    core_profile['budget'].update(max_sessions_per_night=3, initial_lookback_days=30)
    gateway, bin_dir = make_gateway(tmp_path / 'gateway.sqlite'), tmp_path / 'bin'
    bin_dir.mkdir()
    flag, store = bin_dir / 'daimon-engine-flag', tmp_path / 'flags' / 'flag.sqlite'
    if FLAG:
        flag, store = Path(FLAG), tmp_path / 'real-flag.sqlite'
        for conversation in SESSIONS:
            subprocess.run([flag, store, 'assign', conversation, 'new'], check=True, capture_output=True)
        for source in core_profile['inventory']:  # the pairs' own store too
            for entry in source['entries']:
                path = harvest.entry_file(entry)
                path.write_text(json.dumps(dict(json.loads(path.read_text()), flag_store=str(store))))
    else:
        flag.write_text(FLAG_STUB.format(python=sys.executable, human=HUMAN))
        flag.chmod(0o755)
        (bin_dir / 'flag-control.json').write_text('{}')
    config = tmp_path / 'sueno.json'
    config.write_text(json.dumps(dict(
        runtime=str(SCRIPTS), profile=save_profile(core_profile, tmp_path), gateway_db=str(gateway),
        flag_store=str(store), flag_cli=str(flag), outbox=str(tmp_path / 'outbox'),
        max_requests_per_sleep=3, consolidate_in_sleep=True,
        watch=dict(human_id=HUMAN, silence_hours=2.5, state_dir=str(tmp_path / 'watch'),
                   entries=[str(harvest.entry_file(e)) for s in core_profile['inventory'] for e in s['entries']],
                   pipeline_unit='dmk-harvest-sueno.service'))))
    systemctl = bin_dir / 'systemctl'
    systemctl.write_text('#!/bin/sh\n[ "$*" = "--user start --no-block dmk-harvest-sueno.service" ] || exit 9\nexec '
                         + shlex.join(exec_start('dmk-harvest-sueno.service', config)) + '\n')
    systemctl.chmod(0o755)

    def timer(at):
        """What the timer does: only the watcher is started."""
        env = {'PATH': f'{bin_dir}:/usr/bin:/bin', 'HOME': str(tmp_path), 'SUENO_NOW': at.isoformat()}
        done = subprocess.run(exec_start('dmk-sueno-watch.service', config), env=env, capture_output=True,
                              text=True)
        assert done.returncode == 0, done.stderr
        return [json.loads(line)['state'] for line in done.stdout.splitlines()]

    human_turn(gateway, NOW)
    assert timer(NOW + HOUR) == ['awake: silence below threshold']
    assert timer(NOW + 3 * HOUR) == ['journaled', 'journaled', 'done', 'woke (silence)']
    asked = {}
    for conversation in SESSIONS:
        journal = subprocess.run([flag, store, 'journal', conversation], check=True, capture_output=True, text=True)
        [entry] = json.loads(journal.stdout)
        asked[conversation] = entry['dedup'].removeprefix('harvest:')
        core, session = SESSIONS[conversation]
        assert 'What from this conversation since' in json.dumps(entry)
        item = dict(kind='experience', text=LIVED[conversation], destination='dmk', why_durable='it was shared')
        raw = f'<harvest>{json.dumps(dict(items=[item]))}</harvest>'
        put_docs(core_store(core_profile, core), harvest_original(asked[conversation], conversation=conversation),
                 *answering_turn(f'o-{asked[conversation][:12]}', raw, session=session, conversation=conversation))
    assert timer(NOW + 4 * HOUR) == ['sleep ended'] and harvest_rows(db) == []
    human_turn(gateway, NOW + 5 * HOUR)
    assert timer(NOW + 6 * HOUR) == ['awake: silence below threshold']
    assert timer(NOW + 8 * HOUR) == ['done', 'woke (silence)']

    rows = {raw: (title, uid, json.loads(meta)) for title, _, uid, raw, meta in harvest_rows(db)}
    bodies = {'100:1': 'fixture.claude@host', '100:2': 'fixture.codex@host'}
    report = next((Path(core_profile['state_dir']) / 'nights').glob('*/report.md')).read_text()
    binding = core_profile['routing']['dmk']['binding']
    for conversation, body in bodies.items():
        title, uid, meta = rows.pop(LIVED[conversation])
        assert meta['source_instance'] == body and meta['source_event_id'] == f'{asked[conversation]}#1'
        assert f'"{title}": record {uid} [{asked[conversation]}#1]' in report and f'by {body}:' in report
        found = subprocess.run(
            [sys.executable, '-B', str(SCRIPTS / 'hmk_mcp.py'), '--binding', binding, '--request-stdin'],
            input=json.dumps(dict(action='read', pool='main', record_uid=uid)), check=True, capture_output=True,
            text=True, env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path)})
        assert LIVED[conversation] in found.stdout  # DMK's own reader, by its UID
    assert rows == {} and not (tmp_path / 'outbox').exists()
    assert timer(NOW + 8 * HOUR + dt.timedelta(minutes=5)) == ['sleep ended'] and len(harvest_rows(db)) == 2
