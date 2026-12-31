"""The skills in the sleep (scripts/sleep_skills.py), in real Git checkouts of a repository made here.

`gh` is a stand-in, and so is the installer of AlterMundi/Skills: a small one with its commands, its codes and its answers.
DMK_SKILLS_TOOL runs all this on the real `skills_update.py`."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

import day_close
import harvest_sueno
import session_harvest as harvest
import sleep_skills
import sueno_watch
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    NOW, answering_turn, core_profile, core_store, harvest_original, profile, put_docs)
from tests.test_sueno import HOUR, build, human_turn, next_silence

REAL = os.environ.get('DMK_SKILLS_TOOL')
HOME = '100:9'  # the conversation of the skills
DAY = day_close.day_of(NOW)

TOOL = r'''
import argparse, hashlib, json, shutil, subprocess, sys, uuid
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument('action')
for x in 'repository commit skill decision reason here there out descriptor plan plan-sha256 pulls root state'.split():
    p.add_argument('--' + x)
p.add_argument('--all', action='store_true')
a = p.parse_args()


def fail(code, exit=2):
    print(json.dumps(dict(outcome='failed', code=code)), file=sys.stderr)
    sys.exit(exit)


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


if a.action == 'apply':
    plan = json.loads(Path(a.plan).read_text())
    a.root, a.state = plan['root'], plan['state']
if a.action == 'describe':
    Path(a.out).write_text(json.dumps(dict(commit=a.commit, name=a.skill)))
    sys.exit(print('{}'))
box = Path(a.state) / 'box.json'
kept = json.loads(box.read_text()) if box.exists() else dict(installed={}, decisions={})
if kept.get('cut') and a.action != 'recover':
    fail('pending_recovery')


def save():
    box.parent.mkdir(exist_ok=True, parents=True)
    box.write_text(json.dumps(kept))


def install(name, commit):
    receipt, one = box.parent / f'{name}.json', uuid.uuid4().hex
    before = json.loads(receipt.read_text()) if receipt.exists() else None
    (box.parent / f'transaction-{one}.json').write_text(json.dumps(dict(previous_records={name: before})))
    receipt.write_text(json.dumps(dict(transaction=one)))
    kept['installed'].setdefault(name, []).append(commit)


def take_back(name):
    receipt = box.parent / f'{name}.json'
    one = json.loads(receipt.read_text())['transaction']
    before = json.loads((box.parent / f'transaction-{one}.json').read_text())['previous_records'][name]
    receipt.write_text(json.dumps(before)) if before else receipt.unlink()
    kept['installed'][name].pop()


def compare(everything):
    found = dict(mine=[], newer=[], absent=[], uploading=[], to_do=[], commit=a.commit)
    pulls = json.loads(Path(a.pulls).read_text()) if a.pulls else []
    names = {f.name for f in Path(a.root).iterdir()} | {
        n.split('/')[1] for n in git('ls-tree', '--name-only', a.commit, 'skills/').decode().split()} | set(kept['installed'])
    for name in sorted(names):
        x, y, last = here(name), there(name, a.commit), kept['installed'].get(name, [None])[-1]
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


if a.action == 'recover':
    kept.pop('cut')
    save()
    print('{}')
elif a.action == 'compare':
    found = compare(a.all)
    print(json.dumps(found))
    sys.exit(3 if found['mine'] + found['newer'] + found['absent'] else 0)
elif a.action == 'decide':
    found = compare(True)
    item = next((i for i in found['mine'] + found['newer'] + found['absent'] if i['package'] == a.skill), None)
    if item is None or (item['here'], item['there']) != (a.here, a.there):
        fail('content_changed_since_compared')
    if a.decision == 'bring' and 'cannot_bring' in item:
        fail('cannot_bring_not_in_the_repository')
    kept['decisions'][a.skill] = [a.decision, a.here, a.there]
    save()
    print('{}')
elif a.action == 'prepare':
    d = json.loads(Path(a.descriptor).read_text())
    Path(a.out).write_text(json.dumps(dict(d, root=a.root, state=a.state)))
    print(json.dumps(dict(plan_sha256='x', conflicts=[])))
elif a.action == 'apply':
    put(plan['name'], there(plan['name'], plan['commit']))
    save()
    install(plan['name'], plan['commit'])
    save()
    print('{}')
elif a.action == 'undo':
    commits = kept['installed'].get(a.skill)
    if not commits:
        fail('nothing_to_undo')
    now = here(a.skill)
    take_back(a.skill)
    put(a.skill, there(a.skill, commits[-1]) if commits else {})
    kept['installed'] = {k: v for k, v in kept['installed'].items() if v}
    kept['decisions'][a.skill] = ['keep', digest(here(a.skill)), digest(now)]
    save()
    print('{}')
'''

GH = r'''#!{python}
import json, subprocess, sys, time
from pathlib import Path
here, args = Path(__file__).parent, sys.argv[1:]
control = json.loads((here / 'gh.json').read_text())
with open(here / 'gh-calls.jsonl', 'a') as calls:
    calls.write(json.dumps(args) + '\n')
time.sleep(control.get('sleep', 0))
if control.get('fails'):
    sys.exit(1)
value = lambda name: args[args.index(name) + 1] if name in args else None
pulls = control['pulls']
if args[:2] == ['pr', 'list']:
    print(json.dumps([p for p in pulls if value('--state') == 'all' or p['state'] == 'OPEN']))
else:
    files = subprocess.check_output(['git', '-C', '{origin}', 'diff', '--name-only', 'main...' + value('--head')], text=True)
    pulls.append(dict(url=f'https://pulls/{{len(pulls) + 1}}', state='OPEN', headRefName=value('--head'),
                      title=value('--title'), files=[dict(path=f) for f in files.split()]))
    (here / 'gh.json').write_text(json.dumps(control))
    if control.get('dies_after'):
        sys.exit(1)
    print(pulls[-1]['url'])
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
        tool.write_text(Path(REAL).read_text() if REAL else TOOL)
        for name in ('alpha', 'beta', 'gamma'):
            self.publish(name, 'one')
        sh('git', 'clone', '-q', str(self.origin), str(self.checkout))
        url = 'https://github.com/AlterMundi/Skills.git'
        sh('git', '-C', str(self.checkout), 'config', 'remote.origin.url', url)
        sh('git', '-C', str(self.checkout), 'config', f'url.{self.origin}.insteadOf', url)
        gh = self.bin / 'gh'
        gh.write_text(GH.format(python=sys.executable, origin=self.origin))
        gh.chmod(0o755)
        self.gh()
        self.block = dict(repository=str(self.checkout), conversation=HOME, root=str(self.root), state=str(self.tmp / 'state'))
        self.configure(self.block)
        self.cfg = sueno_watch.load(s.cfg)
        self.cfg['_config_path'] = s.cfg
        with_all = sleep_skills.look(self.block, time.monotonic() + 60)
        folder = self.tmp / 'first'
        folder.mkdir()
        for name in ('alpha', 'beta', 'gamma'):  # installed as the repository has them
            tool = sleep_skills.Tool(self.block, with_all['commit'], time.monotonic() + 60, folder)
            tool.bring(name)

    def configure(self, block):
        config = json.loads(Path(self.s.cfg).read_text())
        config['skills'] = block
        Path(self.s.cfg).write_text(json.dumps(config))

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
        return re.findall(r'^- (skills: .*)$', reports[-1].read_text() if reports else '', re.M)

    def act(self, action, name, reason='because', day=DAY):
        return sleep_skills.act(self.cfg, action, name, reason, day)

    def day(self, day=DAY):
        return sleep_skills.days(self.cfg)[day]

    def report(self, day=DAY):
        return '\n'.join(sleep_skills.report(self.cfg, day))

    def asked(self):
        return [e for e in self.s.journal() if e['dedup'].startswith('skills:')]

    def next_sleep(self, monkeypatch, days=1):
        """The person wrote and went, and that day's sleep. What its report says of the skills."""
        at = NOW + days * 24 * HOUR
        human_turn(self.s.gateway, at - 4 * HOUR)
        monkeypatch.setenv('SUENO_NOW', at.isoformat())
        self.s.wake()
        assert self.s.wake() == 'woke (silence)'
        return self.sleep()

    def commands(self, asked):
        """{action: the command that a question gives for it}, whole."""
        return dict((c.split('sleep_skills.py ')[1].split()[0], c) for c in re.findall(r'`(/[^`]* --skill NAME [^`]*)`',
                                                                                         asked['payload']['text']))

    def types(self, command, name, why='because'):
        return subprocess.run(command.replace('NAME', name).replace('...', why), shell=True, capture_output=True, text=True)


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


def test_with_no_differences_nothing_is_asked(skills):
    assert skills.sleep() == ['skills: nothing to decide; 0 pull request(s) open']
    assert skills.asked() == [] and skills.s.current_wake()['state'] == 'done'


def test_without_the_block_nothing_of_it_runs(skills):
    differs(skills)
    skills.configure(None)
    assert skills.sleep() == [] and skills.asked() == [] and not sleep_skills.record_file(skills.cfg).exists()


def test_a_day_brings_one_keeps_one_and_uploads_one(skills, monkeypatch):
    differs(skills)
    assert skills.sleep() == ['skills: 3 to decide; 0 pull request(s) open',
                              'skills: the question was put; its answer is not waited for']
    [asked] = skills.asked()
    assert asked['conversation'] == HOME and asked['payload']['module'] == 'harvest'
    for said in ('`alpha`: the repository has a newer one', '`beta`: you changed it', '`delta`: only you have it'):
        assert said in asked['payload']['text']
    assert skills.s.current_wake()['state'] == 'done' and len(skills.s.pending()) == 1  # the sleep went on
    # The commands are the ones that the question gives, whole.
    for action, name in (('bring', 'alpha'), ('keep', 'beta'), ('upload', 'delta')):
        done = skills.types(skills.commands(asked)[action], name, f'why {name}')
        assert done.returncode == 0, done.stderr
    assert skills.text('alpha') == 'two' and skills.text('beta') == 'personal'
    [pull] = skills.pulls()
    assert {f['path'] for f in pull['files']} == {'skills/delta/SKILL.md', 'skills/delta/package.json'}
    report = (Path(skills.cfg['watch']['state_dir']) / 'skills-report.md').read_text()
    assert 'alpha: brought. why alpha' in report and 'beta: left as it is. why beta' in report
    assert f"delta: uploaded, {pull['url']}. why delta" in report and 'not decided yet' not in report
    # The next night: nothing is left to decide, and no model runs for it.
    assert skills.next_sleep(monkeypatch)[0] == 'skills: nothing to decide; 1 pull request(s) open' and len(skills.asked()) == 1


def test_a_sleep_resumed_does_nothing_twice(skills):
    differs(skills)
    skills.sleep()
    calls = len((skills.bin / 'gh-calls.jsonl').read_text().splitlines())
    skills.act('bring', 'alpha')
    skills.act('upload', 'delta')
    wake = Path(json.loads((skills.s.tmp / 'watch/watch.json').read_text())['active'])
    wake.write_text(json.dumps(dict(json.loads(wake.read_text()), state='sleeping')))
    skills.sleep()
    assert len(skills.asked()) == 1 and len(skills.s.calls('admit')) == 3  # the harvest's own twice, as ever
    more = [json.loads(c)[1] for c in (skills.bin / 'gh-calls.jsonl').read_text().splitlines()[calls:]]
    assert more == ['list', 'create'] and len(skills.pulls()) == 1  # of the upload, and none of a comparison
    assert skills.act('bring', 'alpha')['outcome'] == 'already_the_same'
    assert skills.act('upload', 'delta')['outcome'] == 'already_in_a_pull' and len(skills.pulls()) == 1


@pytest.mark.parametrize('goes_wrong, says', [
    ('fails', 'skills: the repository could not be seen, so nothing was compared'),
    ('stuck', 'skills: the comparison failed (out_of_time); nothing was compared'),
    ('breaks', 'skills: the comparison failed (TypeError); nothing was compared'),
    ('wrong_block', 'skills: they could not be compared (PathRejected)')])
def test_a_comparison_that_fails_or_gets_stuck_and_the_sleep_does_the_same(skills, monkeypatch, goes_wrong, says):
    differs(skills)
    if goes_wrong == 'fails':
        skills.origin.rename(skills.tmp / 'elsewhere')
    elif goes_wrong == 'stuck':
        skills.gh(sleep=60)
        monkeypatch.setattr(sleep_skills, 'SECONDS', 2)
    elif goes_wrong == 'breaks':
        monkeypatch.setattr(sleep_skills, 'Tool', None)
    else:
        skills.configure(dict(skills.block, repository='~/Skills'))
    began = time.monotonic()
    said = skills.sleep()
    assert said[0] == says and skills.asked() == [] and time.monotonic() - began < 30
    # What was asked is collected and written by the next sleep as always.
    assert skills.s.current_wake()['state'] == 'done' and len(skills.s.pending()) == 1
    skills.s.owner_collects()
    assert len(skills.s.rows()) == 1


def test_pull_requests_that_cannot_be_seen_are_said_and_the_rest_is_compared(skills):
    differs(skills)
    skills.gh(fails=True)
    assert skills.sleep()[0] == 'skills: 3 to decide; the pull requests could not be seen'
    with pytest.raises(sleep_skills.Refused, match='gh_failed'):
        skills.act('upload', 'delta')
    assert 'delta: upload: not done (gh_failed). because' in skills.report()
    skills.gh()
    assert skills.act('upload', 'delta')['outcome'] == 'uploaded'


def test_an_upload_that_nobody_knows_how_it_ended_is_looked_up(skills, monkeypatch):
    differs(skills)
    skills.sleep()
    skills.gh(dies_after=True)
    with pytest.raises(sleep_skills.Refused):
        skills.act('upload', 'delta')
    assert len(skills.pulls()) == 1
    skills.gh(skills.pulls())
    assert skills.act('upload', 'delta')['pull'] == skills.pulls()[0]['url'] and len(skills.pulls()) == 1


def test_an_upload_joins_what_the_repository_changed_and_does_not_take_it_back(skills):
    (skills.origin / 'skills/beta/notes.md').write_text('theirs\n')
    skills.publish('beta', 'one')
    skills.edit('beta', 'mine')
    skills.sleep()
    assert skills.act('upload', 'beta')['outcome'] == 'uploaded'
    [pull] = skills.pulls()
    assert [f['path'] for f in pull['files']] == ['skills/beta/SKILL.md']
    sh('git', '-C', str(skills.checkout), 'fetch', '-q', 'origin')
    assert sh('git', '-C', str(skills.checkout), 'status', '--porcelain') == ''  # the checkout is as it was


def test_an_installation_that_was_cut_is_looked_up_and_ends(skills, monkeypatch):
    differs(skills)
    skills.sleep()
    real = sleep_skills.Tool.bring

    def brings_and_dies(tool, name):
        real(tool, name)
        raise KeyboardInterrupt
    monkeypatch.setattr(sleep_skills.Tool, 'bring', brings_and_dies)
    with pytest.raises(KeyboardInterrupt):
        skills.act('bring', 'alpha')
    assert 'it is not known how it ended' in skills.report()
    assert skills.act('bring', 'alpha')['outcome'] == 'already_the_same'
    assert [act['state'] for act in skills.day()['acts']] == ['looked_up', 'done'] and skills.text('alpha') == 'two'


def test_going_back_is_done_once(skills, monkeypatch):
    differs(skills)
    skills.sleep()
    skills.act('bring', 'alpha')
    cut_undo(skills, monkeypatch)
    assert skills.act('undo', 'alpha', 'it did not serve')['outcome'] == 'undone' and skills.text('alpha') == 'one'
    assert 'alpha: went back from it. it did not serve' in skills.report()


def test_what_changed_since_it_was_shown_is_not_decided(skills):
    differs(skills)
    skills.sleep()
    skills.edit('beta', 'something else')
    with pytest.raises(sleep_skills.Refused, match='content_changed_since_compared'):
        skills.act('keep', 'beta')
    with pytest.raises(sleep_skills.Refused, match='nothing_to_decide_of_that_skill'):
        skills.act('keep', 'gamma')
    with pytest.raises(sleep_skills.Refused, match='nothing_to_upload'):
        skills.act('upload', 'alpha')


def test_a_question_that_nobody_can_say_is_over_is_not_put_again(skills, monkeypatch):
    differs(skills)
    skills.sleep()
    later = day_close.day_of(NOW + 24 * HOUR)
    # No entry names its conversation, so nobody can say whether its core still has the one of the day before.
    (skills.s.tmp / 'flagcli/flag-journal.json').write_text('[]')
    assert skills.next_sleep(monkeypatch)[-1].startswith('skills: the question was not put (nobody could tell')
    assert skills.asked() == [] and 'the question was not put' in skills.report(later)


THERE = '100:2'  # a conversation that the harvest asks as well


@pytest.fixture
def shared(skills):
    skills.configure(dict(skills.block, conversation=THERE))
    differs(skills)
    skills.there = lambda: [e['dedup'] for e in skills.s.journal() if e['conversation'] == THERE]
    skills.core = lambda dedup, phase: put_docs(core_store(skills.s.profile), ('original', dict(
        harvest_original('x', oid=f'o-{dedup}')[1], dedup=dedup, phase=dict(phase=phase))))
    return skills


def test_its_conversation_may_be_one_that_the_harvest_asks(shared, monkeypatch):
    """Two questions in the queue would share a turn, and the harvest's answer would be held."""
    shared.sleep()
    assert shared.there() == [f'skills:{DAY}']
    shared.core(f'skills:{DAY}', 'waiting')
    shared.next_sleep(monkeypatch)
    assert shared.there() == [f'skills:{DAY}']
    assert 'the one before it still waits' in shared.report(day_close.day_of(NOW + 24 * HOUR))
    shared.core(f'skills:{DAY}', 'answered')
    shared.next_sleep(monkeypatch, 2)
    assert shared.there() == [f'skills:{DAY}', f'skills:{day_close.day_of(NOW + 48 * HOUR)}']


def test_a_harvest_question_that_the_sleep_expires_and_its_core_still_has_leaves_no_place(shared, monkeypatch):
    config = json.loads(Path(shared.s.cfg).read_text())
    shared.configure(None)
    shared.sleep()
    days = 0
    while not shared.there():  # until one of the sleeps asks there
        days += 1
        assert days < 5
        shared.next_sleep(monkeypatch, days)
    [asked] = shared.there()
    shared.core(asked, 'waiting')
    Path(shared.s.cfg).write_text(json.dumps(config))
    for more in range(1, 5):
        shared.next_sleep(monkeypatch, days + more)
        assert shared.there() == [asked]
    assert harvest.expired_requests(shared.s.profile)


def test_an_admission_whose_acknowledgement_was_lost_is_not_followed_by_another(shared, monkeypatch):
    real = harvest_sueno.flag

    def loses_it(cfg, *args, **how):
        result = real(cfg, *args, **how)
        return (1, None, '') if args[0] == 'admit' and 'skills:' in args[5] else result
    monkeypatch.setattr(harvest_sueno, 'flag', loses_it)
    assert shared.sleep()[-1] == 'skills: it is not known whether the question was put; the next sleep looks'
    monkeypatch.setattr(harvest_sueno, 'flag', real)
    # Its conversation may be another one by then: the question is looked for where it went.
    shared.configure(dict(shared.block, conversation=HOME))
    shared.next_sleep(monkeypatch)
    assert shared.there() == [f'skills:{DAY}'] == [e['dedup'] for e in shared.asked()]
    # One that never arrived, by its journal and its core, does not hold the next.
    (shared.s.tmp / 'flagcli/flag-journal.json').write_text('[]')
    shared.next_sleep(monkeypatch, 2)
    assert [e['conversation'] for e in shared.asked()] == [HOME]


@pytest.mark.parametrize('comes', ['STOP', 'the person'])
def test_stop_or_the_person_right_before_the_sending_leave_nothing_sent(skills, monkeypatch, comes):
    differs(skills)
    real = sleep_skills.note_question

    def then(cfg, day, state, *args, **how):
        real(cfg, day, state, *args, **how)
        if state == 'sending' and comes == 'STOP':
            skills.s.outbox.mkdir(exist_ok=True)
            skills.s.stop.write_text('{}')
        elif state == 'sending':
            human_turn(skills.s.gateway, NOW - HOUR / 60)
    monkeypatch.setattr(sleep_skills, 'note_question', then)
    skills.sleep()
    assert skills.asked() == [] and skills.s.journal() == [] and skills.day()['question']['state'] == 'not_put'
    monkeypatch.setattr(sleep_skills, 'note_question', real)
    if comes == 'STOP':
        skills.s.stop.unlink()
        skills.sleep()
    else:
        skills.s.wake()
        next_silence(skills.s, monkeypatch)
        skills.sleep()
    [asked] = skills.asked()  # another run of the same day puts it, and it has nothing but what the comparison says
    day = skills.day()
    assert asked['payload']['text'] == sleep_skills.question(skills.cfg, DAY, day['compared'], ['alpha', 'beta', 'delta'])


def test_a_decision_is_for_what_its_question_showed(skills, monkeypatch):
    differs(skills)
    skills.sleep()
    [asked] = skills.asked()
    skills.publish('alpha', 'three')
    skills.next_sleep(monkeypatch)
    assert skills.types(skills.commands(asked)['bring'], 'alpha').returncode == 0 and skills.text('alpha') == 'two'
    assert 'alpha' in sleep_skills.waiting(skills.day(day_close.day_of(NOW + 24 * HOUR))['compared'],
                                           sleep_skills.every_act(skills.cfg))  # the third one is still to decide


def test_what_was_decided_and_not_done_is_done_only_for_what_was_shown(skills, monkeypatch):
    differs(skills)
    skills.sleep()
    skills.gh(fails=True)
    with pytest.raises(sleep_skills.Refused):
        skills.act('upload', 'delta')
    skills.gh()
    skills.next_sleep(monkeypatch)
    later = day_close.day_of(NOW + 24 * HOUR)
    assert [one['package'] for one in skills.day(later)['compared']['to_do']] == ['delta']
    skills.edit('delta', 'edited later')
    for day in (DAY, later):
        with pytest.raises(sleep_skills.Refused, match='content_changed_since_compared'):
            skills.act('upload', 'delta', day=day)
    assert skills.pulls() == [] and 'skill/' not in sh('git', '-C', str(skills.origin), 'branch')
    skills.edit('delta', 'made here')
    # Edited while it is uploaded: what goes is a copy with what was shown, or nothing.
    real = sleep_skills.shutil.copytree

    def edited_first(source, *args, **how):
        skills.edit('delta', 'edited meanwhile')
        return real(source, *args, **how)
    monkeypatch.setattr(sleep_skills.shutil, 'copytree', edited_first)
    with pytest.raises(sleep_skills.Refused, match='content_changed_since_compared'):
        skills.act('upload', 'delta', day=later)
    monkeypatch.setattr(sleep_skills.shutil, 'copytree', real)
    skills.edit('delta', 'made here')
    assert skills.act('upload', 'delta', day=later)['outcome'] == 'uploaded'


def test_a_going_back_that_was_cut_takes_back_one_installation(skills, monkeypatch):
    """What the repository has meanwhile says nothing of which installation is here."""
    first = skills.text('alpha')
    differs(skills)
    skills.sleep()
    skills.act('bring', 'alpha')
    cut_undo(skills, monkeypatch)
    skills.publish('alpha', first)  # the repository goes back too: the two are the same again
    skills.next_sleep(monkeypatch)
    assert skills.act('undo', 'alpha')['outcome'] == 'undone' and skills.text('alpha') == first
    # And with another installation since then, that one is not taken for it.
    cut_undo(skills, monkeypatch, 'before')
    skills.publish('alpha', 'four')
    skills.next_sleep(monkeypatch, 2)
    later = day_close.day_of(NOW + 48 * HOUR)
    skills.act('bring', 'alpha', day=later)
    with pytest.raises(sleep_skills.Refused, match='installed_again_since_the_last_try'):
        skills.act('undo', 'alpha')
    assert skills.text('alpha') == 'four'
    assert skills.act('undo', 'alpha')['outcome'] == 'undone' and skills.text('alpha') == first


def cut_undo(skills, monkeypatch, when='after'):
    real = sleep_skills.Tool.__call__

    def cut(tool, action, *args, **how):
        if action == 'undo' and when == 'before':
            raise KeyboardInterrupt
        result = real(tool, action, *args, **how)
        if action == 'undo':
            raise KeyboardInterrupt
        return result
    monkeypatch.setattr(sleep_skills.Tool, '__call__', cut)
    with pytest.raises(KeyboardInterrupt):
        skills.act('undo', 'alpha', 'it did not serve')
    monkeypatch.setattr(sleep_skills.Tool, '__call__', real)


def test_a_checkout_of_another_repository_runs_nothing_of_it(skills):
    differs(skills)
    sh('git', '-C', str(skills.checkout), 'config', 'remote.origin.url', str(skills.origin))
    assert skills.sleep()[0] == 'skills: the comparison failed (another_repository); nothing was compared'


def test_the_human_who_comes_back_stops_the_question_and_another_sleep_of_the_day_puts_it(skills, monkeypatch):
    differs(skills)
    real = harvest_sueno.compare_skills

    def then_the_human(cfg, log):
        real(cfg, log)
        human_turn(skills.s.gateway, NOW - HOUR / 60)
    monkeypatch.setattr(harvest_sueno, 'compare_skills', then_the_human)
    skills.sleep()
    assert skills.asked() == [] and skills.s.current_wake()['state'] == 'interrupted'
    monkeypatch.setattr(harvest_sueno, 'compare_skills', real)
    skills.s.wake()
    next_silence(skills.s, monkeypatch)
    skills.sleep()
    assert len(skills.asked()) == 1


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


def test_the_record_does_not_grow_and_forgets_nothing_uncertain(skills):
    sleep_skills.keep(skills.cfg, '2020-01-01', lambda part: part.update(acts=[dict(state='begun')]))
    sleep_skills.note_question(skills.cfg, '2020-01-02', 'sending', to=HOME)
    for n in range(1, 25):
        sleep_skills.keep(skills.cfg, f'2021-01-{n:02}', lambda part: None)
    assert len(sleep_skills.days(skills.cfg)) == sleep_skills.DAYS + 2 and '2020-01-01' in sleep_skills.days(skills.cfg)
