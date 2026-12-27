import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from check_manual_embedding_receivers import CHECK, READ_SECONDS, RECEIVER_SECONDS, inspect


def test_checks_local_bindings_and_retains_failed_body():
    seen = []
    def run(command, **options):
        seen.append(command[2])
        assert options['timeout'] == RECEIVER_SECONDS
        assert command[-2:] == [CHECK, str(READ_SECONDS)]
        if command[2] == 'dm-birch':
            raise subprocess.TimeoutExpired(command, RECEIVER_SECONDS)
        return subprocess.CompletedProcess(command, 0, json.dumps(dict(state='healthy', repaired=2)), '')
    config = {'targets': [dict(id='host', instance=None), dict(id='elm', instance='dm-elm'),
                          dict(id='birch', instance='dm-birch')]}
    assert inspect(config, run=run) == {'elm': dict(state='healthy', repaired=2),
                                      'birch': dict(state='unavailable')}
    assert seen == ['dm-elm', 'dm-birch']


def test_slow_reads_fit_inside_the_receiver_deadline(tmp_path):
    # Every read may use its whole deadline and the receiver still answers.
    assert RECEIVER_SECONDS > 4 * READ_SECONDS
    launcher = tmp_path / '.local/bin/dmk'
    launcher.parent.mkdir(parents=True)
    launcher.write_text('''#!/bin/sh
case "$2" in
  embed-config) echo '{"default_provider":"model2vec","default_model":"m","providers":{"model2vec":{"configured":true}}}';;
  embed-backfill) echo '{"processed":1}';;
  *) sleep "${SLOW:-0}"; echo '[{"id":1}]';;
esac
''')
    launcher.chmod(0o755)
    def check(slow, seconds):
        result = subprocess.run([sys.executable, '-I', '-B', '-c', CHECK, str(seconds)],
                                env={'HOME': str(tmp_path), 'PATH': '/usr/bin:/bin', 'SLOW': slow},
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)
    assert check('0', READ_SECONDS) == {'state': 'healthy', 'repaired': 1}
    assert check('5', 1) == {'state': 'unavailable'}
