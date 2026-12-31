"""The skills in the sleep (scripts/sleep_skills.py), in real Git checkouts of a repository made here.

`gh` is a stand-in, and so is the installer of AlterMundi/Skills: a small one with its commands, its codes and its answers.
DMK_SKILLS_TOOL runs all this on the real `skills_update.py`."""
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

import day_close
import harvest_sueno
import sleep_skills
import sueno_watch
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    NOW, core_profile, profile)
from tests.test_sueno import HOUR, build, human_turn

REAL = os.environ.get('DMK_SKILLS_TOOL')
DAY = day_close.day_of(NOW)

TOOL = r'''
import argparse, hashlib, json, os, shutil, subprocess, sys
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument('action')
for x in 'repository commit skill decision reason here there transaction since pulls root state'.split():
    p.add_argument('--' + x)
p.add_argument('--all', action='store_true')
a = p.parse_args()


def fail(code):
    print(json.dumps(dict(outcome='failed', code=code)), file=sys.stderr)
    sys.exit(2)


def git(*args):
    return subprocess.check_output(['git', '-C', a.repository, *args])


def digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def here(name):
    top = Path(a.root) / name
    return {str(f.relative_to(top)): f.read_text() for f in top.rglob('*') if f.is_file()} if top.exists() else {}


def there(name, commit):
    names = git('ls-tree', '-r', '--name-only', commit, f'skills/{name}/').decode().split()
    return {n.split('/', 2)[2]: git('show', f'{commit}:{n}').decode() for n in names}


def put(name, files):
    top = Path(a.root) / name
    shutil.rmtree(top, ignore_errors=True)
    for rel, text in files.items():
        (top / rel).parent.mkdir(parents=True, exist_ok=True)
        (top / rel).write_text(text)


box = Path(a.state) / 'box.json'
box.parent.mkdir(exist_ok=True, parents=True)
kept = json.loads(box.read_text()) if box.exists() else dict(installed={}, decisions={}, log=[])


def save(did, reason=a.reason, **more):
    kept['log'].append(dict(at=os.environ['SUENO_NOW'], package=a.skill, did=did, reason=reason, **more))
    box.write_text(json.dumps(kept))


def compare(everything):
    found = dict(mine=[], newer=[], absent=[], uploading=[], to_do=[], commit=a.commit)
    pulls = json.loads(Path(a.pulls).read_text()) if a.pulls else []
    names = {f.name for f in Path(a.root).iterdir()} | {
        n.split('/')[1] for n in git('ls-tree', '--name-only', a.commit, 'skills/').decode().split()} | set(kept['installed'])
    for name in sorted(names):
        x, y, last = here(name), there(name, a.commit), (kept['installed'].get(name) or [None])[-1]
        if x == y:
            continue
        base = there(name, last) if last else None
        state = (('only_there' if last is None else 'deleted_here') if not x else 'new_here' if not y else 'not_managed'
                 if last is None else 'newer_there' if x == base else 'edited_here' if y == base else 'both_changed')
        item = dict(package=name, here=digest(x), there=digest(y), state=state, installed=last)
        if not y:
            item['cannot_bring'] = dict(reason='not_in_the_repository')
        pull = next((q['url'] for q in pulls if any(f['path'].startswith(f'skills/{name}/') for f in q['files'])), None)
        choice = kept['decisions'].get(name)
        if not everything and choice and choice[1:] == [item['here'], item['there']]:
            if choice[0] == 'bring' or choice[0] == 'upload' and not pull:
                found['to_do'].append(dict(package=name, decision=choice[0]))
        elif pull and state in ('new_here', 'edited_here', 'not_managed'):
            found['uploading'].append(dict(package=name, pull=pull))
        else:
            found['newer' if state == 'newer_there' else 'absent' if not x else 'mine'].append(item)
    return found


if a.action == 'compare':
    if subprocess.call(['git', '-C', a.repository, 'cat-file', '-e', a.commit], stderr=subprocess.DEVNULL):
        print(json.dumps(dict(outcome='failed', code='repository_not_seen')), file=sys.stderr)
        sys.exit(4)
    found = compare(a.all)
    print(json.dumps(found))
    sys.exit(3 if found['mine'] + found['newer'] + found['absent'] else 0)
elif a.action == 'status':
    print(json.dumps(kept['installed'][a.skill]))
elif a.action == 'log':
    print(json.dumps(dict(entries=[one for one in kept['log'] if one['at'] >= a.since])))
elif a.action == 'undo':
    x = kept['installed'][a.skill].pop()
    put(a.skill, there(a.skill, kept['installed'][a.skill][-1]))
    save('undone', transaction=a.transaction)
    print('{}')
else:
    x, y = here(a.skill), there(a.skill, a.commit)
    if digest(y) != a.there:
        fail('repository_changed_since_compared')
    if digest(x) != a.here:
        fail('content_changed_since_compared')
    if a.action == 'bring':
        put(a.skill, y)
        kept['installed'].setdefault(a.skill, []).append(a.commit)
        save('brought', transaction=a.commit)
    else:
        kept['decisions'][a.skill] = [a.decision, a.here, a.there]
        save(a.decision)
    print(json.dumps(dict(transaction=a.commit)))
'''

GH = r'''#!{python}
import json, sys, time
from pathlib import Path
here, args = Path(__file__).parent, sys.argv[1:]
control = json.loads((here / 'gh.json').read_text())
with open(here / 'gh-calls.jsonl', 'a') as calls:
    calls.write(json.dumps(args) + '\n')
time.sleep(control.get('sleep', 0))
if control.get('fails'):
    sys.exit(1)
print(json.dumps(control['pulls']))
'''


def sh(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


class Skills:
    """A being with skills, a repository of them and its checkout."""

    def __init__(self, s, monkeypatch):
        self.s, self.tmp = s, s.tmp / 'skills'
        self.origin, self.checkout, self.root, self.bin = (self.tmp / x for x in ('origin', 'checkout', 'root', 'bin'))
        for folder in (self.origin, self.root, self.bin):
            folder.mkdir(parents=True, mode=0o700)
        for name, value in dict(GIT_AUTHOR_NAME='T', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='T',
                                GIT_COMMITTER_EMAIL='t@t', PATH=f'{self.bin}:/usr/bin:/bin').items():
            monkeypatch.setenv(name, value)
        sh('git', 'init', '-q', '-b', 'main', str(self.origin))
        tool = self.origin / 'scripts/skills_update.py'
        tool.parent.mkdir()
        tool.write_text(TOOL)
        if REAL:  # with the clock of the tests
            text, clock = Path(REAL).read_text(), 'datetime.datetime.now(datetime.timezone.utc)'
            assert text.count(clock) == 1
            tool.write_text(text.replace(clock, "datetime.datetime.fromisoformat(os.environ['SUENO_NOW'])"))
        for name in ('alpha', 'beta', 'gamma'):
            self.publish(name, 'one')
        sh('git', 'clone', '-q', str(self.origin), str(self.checkout))
        url = 'https://github.com/AlterMundi/Skills.git'
        sh('git', '-C', str(self.checkout), 'config', 'remote.origin.url', url)
        sh('git', '-C', str(self.checkout), 'config', f'url.{self.origin}.insteadOf', url)
        gh = self.bin / 'gh'
        gh.write_text(GH.format(python=sys.executable))
        gh.chmod(0o755)
        self.gh()
        self.block = dict(repository=str(self.checkout), root=str(self.root), state=str(self.tmp / 'state'),
                          installer=sh('git', '-C', str(self.origin), 'rev-parse', 'HEAD'))
        self.configure(self.block)
        self.cfg = sueno_watch.load(s.cfg)
        monkeypatch.setenv('SUENO_NOW', (NOW - 72 * HOUR).isoformat())
        found = sleep_skills.look(self.cfg, self.block, time.monotonic() + 60)
        for item in found['absent']:  # installed as the repository has them
            sleep_skills.installer(self.cfg, self.block, time.monotonic() + 60, 'bring', '--repository', str(self.checkout),
                                   '--commit', found['commit'], '--skill', item['package'], '--reason', 'the first time',
                                   '--here', item['here'], '--there', item['there'])
        monkeypatch.setenv('SUENO_NOW', NOW.isoformat())

    def configure(self, block):
        config = json.loads(Path(self.s.cfg).read_text())
        Path(self.s.cfg).write_text(json.dumps(dict(config, skills=block)))

    def gh(self, pulls=(), **control):
        (self.bin / 'gh.json').write_text(json.dumps(dict(control, pulls=list(pulls))))

    def pulls(self):
        return json.loads((self.bin / 'gh.json').read_text())['pulls']

    def publish(self, name, text):
        self.write(self.origin / 'skills', name, text)
        sh('git', '-C', str(self.origin), 'add', '.')
        sh('git', '-C', str(self.origin), 'commit', '-qm', f'{name} {text}')

    @staticmethod
    def write(root, name, text):
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: Test\n---\n{text}\n')
        (root / name / 'package.json').write_text(json.dumps(dict(
            schema='altermundi.skill-package/v1', name=name, version='1.0.0', auxiliary_skills=[])))

    def edit(self, name, text):
        self.write(self.root, name, text)

    def text(self, name, root=None):
        return ((root or self.root) / name / 'SKILL.md').read_text().splitlines()[-1]

    def sleep(self):
        """One sleep, with what its section of the report says of the skills."""
        self.s.sh('night')
        reports = sorted((Path(self.s.profile['state_dir']) / 'nights').glob('*/report.md'))
        return re.findall(r'^- (skills[:,] .*)$', reports[-1].read_text() if reports else '', re.M)

    def day(self, day=DAY):
        return sleep_skills.days(self.cfg)[day]

    def report(self, day=DAY):
        return sleep_skills.report(self.cfg, day)

    def next_sleep(self, monkeypatch, days=1):
        """The person wrote and went, and that day's sleep. What its report says of the skills."""
        at = NOW + days * 24 * HOUR
        human_turn(self.s.gateway, at - 4 * HOUR)
        monkeypatch.setenv('SUENO_NOW', at.isoformat())
        self.s.wake()
        assert self.s.wake() == 'woke (silence)'
        return self.sleep()

    def does(self, text, what, name, reason='because', transaction=None):
        """What the being would type, from the text of the report and nothing else."""
        [first] = re.findall(r'^`(git .*)`$', text, re.M)
        if what == 'status':
            [order] = re.findall(r'`(\S+ -B -I \S+ status [^`]*)`', text)
            return subprocess.run(order.replace('NAME', name), shell=True, capture_output=True, text=True)
        if what == 'undo':
            [order] = re.findall(r'`(\S+ -B -I \S+ undo [^`]*)`', text)
            order = order.replace('NAME', name).replace('TRANSACTION', transaction or '')
        else:
            [order] = re.findall(rf"^- .*`(.* {'bring' if what == 'bring' else 'decide'} .*)`$", text, re.M)
            [line] = re.findall(rf'^  `(--skill {name} .*)`$', text, re.M)
            order = order.replace('[the line of the skill]', line).replace('--decision keep', f'--decision {what}')
        return subprocess.run(f"{first} && {order.replace('...', reason)}", shell=True, capture_output=True, text=True)


@pytest.fixture
def skills(core_profile, tmp_path, monkeypatch):  # noqa: F811
    s = build(core_profile, tmp_path, monkeypatch, canary_once=False)
    box = Skills(s, monkeypatch)
    assert s.wake() == 'woke (silence)'
    return box


def differs(skills):
    """One to bring, one to keep and one to upload."""
    skills.publish('alpha', 'two')
    skills.edit('beta', 'personal')
    skills.edit('delta', 'made here')


def test_with_no_differences_there_is_nothing_to_decide(skills):
    assert skills.sleep() == ['skills: nothing to decide; 0 pull request(s) open']
    assert skills.sleep() == ['skills: nothing to decide; 0 pull request(s) open']
    assert skills.report() == '- nothing to decide; 0 pull request(s) open\n'


def test_without_the_block_nothing_of_it_runs(skills):
    differs(skills)
    skills.configure(None)
    assert skills.sleep() == [] and not sleep_skills.record_file(skills.cfg).exists()


def test_the_sleep_asks_nothing_about_the_skills(skills, monkeypatch):
    differs(skills)
    for days in range(3):
        skills.next_sleep(monkeypatch, days) if days else skills.sleep()
        assert all(e['dedup'].startswith('harvest:') for e in skills.s.journal())
    assert all(call[5].startswith('harvest:') for call in skills.s.calls('admit'))


def test_a_day_in_which_the_being_brings_one_keeps_one_and_shares_one(skills, monkeypatch):
    differs(skills)
    assert skills.sleep() == ['skills: 3 to decide; 0 pull request(s) open']
    assert skills.s.current_wake()['state'] == 'done' and len(skills.s.pending()) == 1  # the sleep went on
    file = Path(skills.cfg['watch']['state_dir']) / 'skills-report.md'
    assert day_close.skills(skills.cfg, DAY) == dict(skills=dict(state='compared'))
    text = file.read_text()
    for said in ('- not decided yet: beta, delta, alpha', '`alpha`: the repository has a newer one', '`beta`: you changed it',
                 '`delta`: only you have it'):
        assert said in text
    for what, name in (('bring', 'alpha'), ('keep', 'beta'), ('upload', 'delta')):
        done = skills.does(text, what, name, f'why {name}')
        assert done.returncode == 0, done.stderr
    assert skills.text('alpha') == 'two' and skills.text('beta') == 'personal' and skills.text('delta') == 'made here'
    report = skills.report()
    for line in ('alpha: brought. why alpha', 'beta: left as it is. why beta', 'delta: its own is to be shared. why delta'):
        assert f'- {line}\n' in report
    assert 'not decided yet' not in report and '--skill' not in report
    # The next night says it too, once. With the pull request open nothing is left to decide.
    skills.gh([dict(url='https://pulls/1', state='OPEN', headRefName='x', files=[dict(path='skills/delta/SKILL.md')])])
    said = skills.next_sleep(monkeypatch)
    assert said[0] == 'skills: nothing to decide; 1 pull request(s) open'
    assert 'skills, since the last time: alpha: brought. why alpha' in said and len(said) == 4
    assert all('why' not in line for line in skills.next_sleep(monkeypatch, 2))


def test_what_is_decided_leaves_the_orders_of_the_rest(skills):
    differs(skills)
    skills.sleep()
    assert skills.does(skills.report(), 'bring', 'alpha').returncode == 0
    report = skills.report()
    assert '- not decided yet: beta, delta\n' in report and '--skill beta' in report and '--skill alpha' not in report


@pytest.mark.parametrize('before', [HOUR / 2, HOUR * 0, -HOUR / 60])  # the last: while the comparison brings the repository
def test_what_was_decided_about_another_content_does_not_hide_a_newer_one(skills, monkeypatch, before):
    differs(skills)
    skills.sleep()
    text = skills.report()
    at = NOW + 24 * HOUR
    monkeypatch.setenv('SUENO_NOW', (at - before).isoformat())  # already the next day of DMK
    assert skills.does(text, 'keep', 'alpha', 'the second one').returncode == 0
    skills.publish('alpha', 'three')
    skills.next_sleep(monkeypatch)
    report = skills.report(later(1))
    assert '- alpha: left as it is. the second one\n' in report
    assert 'not decided yet: beta, delta, alpha' in report and '--skill alpha' in report
    assert skills.does(report, 'bring', 'alpha').returncode == 0 and skills.text('alpha') == 'three'
    assert 'not decided yet: beta, delta\n' in skills.report(later(1))


def test_going_back_from_one_that_was_brought(skills):
    differs(skills)
    skills.sleep()
    text = skills.report()
    transaction = json.loads(skills.does(text, 'bring', 'alpha').stdout)['transaction']
    seen = skills.does(text, 'status', 'alpha')
    assert seen.returncode == 0 and transaction in seen.stdout, seen.stderr
    done = skills.does(text, 'undo', 'alpha', 'it did not serve', transaction)
    assert done.returncode == 0, done.stderr
    assert skills.text('alpha') == 'one' and 'alpha: went back from it. it did not serve' in skills.report()


def test_what_was_decided_and_not_done_is_shown_again_with_its_contents(skills, monkeypatch):
    differs(skills)
    skills.sleep()
    assert skills.does(skills.report(), 'upload', 'delta').returncode == 0
    skills.next_sleep(monkeypatch)
    text = skills.report(later(1))
    assert '`delta`: you had decided upload and it is not done yet' in text
    skills.edit('delta', 'edited later')
    done = skills.does(text, 'keep', 'delta')
    assert done.returncode == 2 and 'content_changed_since_compared' in done.stderr


def test_an_order_is_only_for_what_the_report_showed(skills):
    differs(skills)
    skills.sleep()
    text = skills.report()
    skills.publish('alpha', 'three')
    done = skills.does(text, 'bring', 'alpha')
    assert done.returncode == 2 and 'repository_changed_since_compared' in done.stderr and skills.text('alpha') == 'one'
    skills.edit('beta', 'something else')
    done = skills.does(text, 'keep', 'beta')
    assert done.returncode == 2 and 'content_changed_since_compared' in done.stderr
    assert 'not decided yet: beta, delta, alpha' in skills.report()


def test_a_sleep_resumed_compares_nothing_twice(skills):
    differs(skills)
    skills.sleep()
    assert skills.does(skills.report(), 'bring', 'alpha').returncode == 0
    calls = (skills.bin / 'gh-calls.jsonl').read_text()
    wake = Path(json.loads((skills.s.tmp / 'watch/watch.json').read_text())['active'])
    wake.write_text(json.dumps(dict(json.loads(wake.read_text()), state='sleeping')))
    skills.sleep()
    assert (skills.bin / 'gh-calls.jsonl').read_text() == calls and skills.text('alpha') == 'two'


@pytest.mark.parametrize('goes_wrong, says', [
    ('fails', 'skills: the repository could not be seen, so nothing was compared'),
    ('stuck', 'skills: the comparison failed (out_of_time); nothing was compared'),
    ('breaks', 'skills: the comparison failed (TypeError); nothing was compared'),
    ('wrong_block', 'skills: they could not be compared (PathRejected)'),
    ('no_block', 'skills: they could not be compared (ValueError)')])
def test_a_comparison_that_fails_or_gets_stuck_and_the_sleep_does_the_same(skills, monkeypatch, goes_wrong, says):
    differs(skills)
    if goes_wrong == 'fails':
        skills.origin.rename(skills.tmp / 'elsewhere')
    elif goes_wrong == 'stuck':
        skills.gh(sleep=60)
        monkeypatch.setattr(sleep_skills, 'SECONDS', 2)
    elif goes_wrong == 'breaks':
        monkeypatch.setattr(sleep_skills, 'installer', None)
    else:
        skills.configure(dict(skills.block, repository='~/Skills') if goes_wrong == 'wrong_block' else ['x'])
    began = time.monotonic()
    said = skills.sleep()
    assert said[0] == says and time.monotonic() - began < 30
    # What was asked is collected and written by the next sleep as always.
    assert skills.s.current_wake()['state'] == 'done' and len(skills.s.pending()) == 1
    skills.s.owner_collects()
    assert len(skills.s.rows()) == 1


def test_a_commit_that_the_installer_cannot_see_is_told_as_such(skills, monkeypatch):
    differs(skills)
    monkeypatch.setattr(sleep_skills, 'fetched', lambda block, until: 'f' * 40)
    assert skills.sleep()[0] == 'skills: the repository could not be seen, so nothing was compared'


def test_all_that_is_done_before_the_sleep_collects_has_one_limit(skills, monkeypatch):
    differs(skills)
    skills.sleep()
    limits, real = [], sleep_skills.run

    def seen(command, until, **how):
        limits.append(until)
        return real(command, until, **how)
    monkeypatch.setattr(sleep_skills, 'run', seen)
    monkeypatch.setattr(sleep_skills, 'SECONDS', 2)
    skills.gh(sleep=60)
    said = skills.next_sleep(monkeypatch)
    assert said == ['skills: the comparison failed (out_of_time); nothing was compared',
                    'skills: what was done with them could not be read (out_of_time)']
    assert len(limits) > 2 and len(set(limits)) == 1


def test_nothing_of_this_step_waits_for_a_lock(skills, monkeypatch):
    """What waits without a limit would hold the sleep: only commands with the limit may wait."""
    differs(skills)
    monkeypatch.setattr(fcntl, 'flock', lambda *a: pytest.fail('it waits for a lock'))
    assert sleep_skills.compare_today(skills.cfg) == ['skills: 3 to decide; 0 pull request(s) open']
    assert day_close.skills(skills.cfg, DAY) == dict(skills=dict(state='compared'))


def test_pull_requests_that_cannot_be_seen_are_said_and_the_rest_is_compared(skills):
    differs(skills)
    skills.gh(fails=True)
    assert skills.sleep()[0] == 'skills: 3 to decide; the pull requests could not be seen'


def test_a_log_that_cannot_be_read_is_said(skills):
    differs(skills)
    skills.sleep()
    sleep_skills.installer_file(skills.cfg).write_text('raise SystemExit(1)')
    assert '- what was done with them could not be read' in skills.report()
    assert day_close.skills(skills.cfg, DAY) == dict(skills=dict(state='compared'))
    assert 'not decided yet: beta, delta, alpha' in skills.report()  # with its orders all the same


def later(days):
    return day_close.day_of(NOW + days * 24 * HOUR)


def test_a_checkout_of_another_repository_runs_nothing_of_it(skills):
    differs(skills)
    sh('git', '-C', str(skills.checkout), 'config', 'remote.origin.url', str(skills.origin))
    assert skills.sleep()[0] == 'skills: the comparison failed (another_repository); nothing was compared'


def test_the_close_of_the_day_says_that_nothing_was_compared(skills):
    assert day_close.skills(skills.cfg, DAY) == dict(skills=dict(state='not_compared'))
    assert 'nothing was compared: this day has had no sleep' in (
        Path(skills.cfg['watch']['state_dir']) / 'skills-report.md').read_text()
    skills.sleep()
    assert day_close.skills(skills.cfg, DAY) == dict(skills=dict(state='compared'))
    assert day_close.skills(dict(skills.cfg, skills=None), DAY) == {}


def test_pull_requests_that_go_up_two_nights_in_a_row_are_told(skills):
    counts = {'2026-01-01': 1, '2026-01-02': 2, '2026-01-03': 3, '2026-01-04': 3, '2026-01-06': 9}
    every = {day: dict(compared=dict(pulls=n)) for day, n in counts.items()}
    assert [day for day in counts if sleep_skills.rises(every, day)] == ['2026-01-03']


def test_the_record_does_not_grow(skills):
    for n in range(1, 25):
        sleep_skills.keep(skills.cfg, f'2021-01-{n:02}', compared={})
    assert len(sleep_skills.days(skills.cfg)) == sleep_skills.DAYS
