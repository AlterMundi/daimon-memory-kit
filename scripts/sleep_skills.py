#!/usr/bin/env python3
"""The skills in the sleep: once a day the first sleep looks what the being has that the repository of skills does not, and the
other way round; the being decides one by one, in a question of its own.

  sleep_skills.py show        --config sueno.json --day DAY                            what waited for a decision that day
  sleep_skills.py bring       --config sueno.json --day DAY --skill NAME --reason WHY  install the version of the repository
  sleep_skills.py keep        --config sueno.json --day DAY --skill NAME --reason WHY  stay with its own
  sleep_skills.py not-for-me  --config sueno.json --day DAY --skill NAME --reason WHY
  sleep_skills.py upload      --config sueno.json --day DAY --skill NAME --reason WHY  open a pull request with its own
  sleep_skills.py undo        --config sueno.json --skill NAME --reason WHY            go back from the last installation
  sleep_skills.py report      --config sueno.json [--day YYYY-MM-DD]

The comparison, the decisions and the installation are the ones of AlterMundi/Skills (`scripts/skills_update.py`), run from the
commit that INSTALLER names. DAY is the one of the comparison: a decision is for exactly the two contents that it showed. This
keeps what was done each day, asks, opens the pull request and says it.
Documented in docs/sleep-skills.md.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import day_close  # noqa: E402
import sueno_watch  # noqa: E402
from sueno_watch import absolute_path, now, read_json, write_json  # noqa: E402

REPOSITORY, BRANCH, KEPT_REF = 'AlterMundi/Skills', 'main', 'refs/dmk/sleep-skills'
SECONDS = 180          # for the whole comparison, within the 20 minutes of a run of the sleep
ACTION_SECONDS = 600   # for one decision with what it does
DAYS = 14              # that the record keeps
LISTS = ('mine', 'newer', 'absent')
DECISIONS = ('bring', 'keep', 'not-for-me', 'upload')
# The commit of AlterMundi/Skills whose skills_update.py is run, whatever is compared: the one that was reviewed with this.
INSTALLER = '8a00dda0136475c7d37387e70fde3a300ad3c1ae'
ORIGIN = re.compile(r'(?:https://github\.com/|(?:ssh://)?git@github\.com[:/])AlterMundi/Skills(?:\.git)?')
NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


class Refused(ValueError):
    """What cannot be done, said by a short code. It carries nothing of a skill, a path or a command's own output."""


class NotSeen(Refused):
    """The repository could not be read: not the same as no changes."""


def settings(cfg):
    """The `skills` block of sueno.json, or None: then nothing of this runs."""
    block = cfg.get('skills')
    if block is None:
        return None
    if not isinstance(block, dict) or not {'repository'} <= set(block) <= {'repository', 'root', 'state', 'installer'}:
        raise ValueError('skills takes repository and, if they are not the usual ones, root, state and installer')
    for key in set(block) - {'installer'}:
        absolute_path(block[key], f'config skills.{key}')
    if not re.fullmatch(r'[0-9a-f]{40}', str(block.get('installer', INSTALLER))):
        raise ValueError('skills.installer must be a whole commit')
    return block


# --- the record of the days

def record_file(cfg):
    return Path(cfg['watch']['state_dir']) / 'skills.json'


@contextlib.contextmanager
def locked(cfg, name):
    path = Path(cfg['watch']['state_dir']) / name
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def days(cfg):
    return read_json(record_file(cfg), {}).get('days', {})


def keep(cfg, day, change):
    """Change the record of a day and write it whole. `change` gets that day's part."""
    with locked(cfg, 'skills-record.lock'):
        every = days(cfg)
        part = every.setdefault(day, {})
        result = change(part)
        for old in sorted(every)[:-DAYS]:
            # What nobody knows whether it was done is not forgotten.
            if not any(act['state'] == 'begun' for act in every[old].get('acts', [])):
                del every[old]
        write_json(record_file(cfg), dict(days=every))
    return result


# --- commands with a limit

def run(command, until, *, data=None, env=None, codes=(0,)):
    """(exit code, stdout) of a command that ends before `until`, with all that it started."""
    left = until - time.monotonic()
    if left <= 0:
        raise Refused('out_of_time')
    where = dict(os.environ, GIT_TERMINAL_PROMPT='0', GH_PROMPT_DISABLED='1', **(env or {}))
    where['PATH'] = f"{where.get('PATH') or '/usr/local/bin:/usr/bin:/bin'}:{Path.home() / '.local/bin'}"
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=where,
                             start_new_session=True)
    try:
        out, err = child.communicate(data, timeout=left)
    except subprocess.TimeoutExpired:
        raise Refused('out_of_time') from None
    finally:
        if child.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
    if codes is not None and child.returncode not in codes:
        raise Refused(own_code(err) or f'{Path(command[0]).name}_failed')
    return child.returncode, out


def own_code(err):
    """The code that skills_update.py says when it refuses, or None."""
    try:
        code = json.loads(err.decode().strip().splitlines()[-1])['code']
        return code if re.fullmatch(r'[A-Za-z_]+', code) else None
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def git(block, until, *args, **how):
    return run(['git', '-C', block['repository'], *args], until, **how)[1].decode().strip()


def expected(block, until):
    try:
        origin = git(block, until, 'config', '--get', 'remote.origin.url')
    except Refused as error:
        raise error if str(error) == 'out_of_time' else NotSeen('repository_not_seen') from None
    if not ORIGIN.fullmatch(origin):
        raise Refused('another_repository')


def pulls(until, *more):
    """The pull requests of this being's own account."""
    return json.loads(run(['gh', 'pr', 'list', '--repo', REPOSITORY, '--author', '@me', '--limit', '200',
                           '--json', 'url,files,state,headRefName', *more], until)[1])


class Tool:
    """skills_update.py of the reviewed commit. What it does to a skill, it does in one step under its own lock, only over what
    it is told that the being saw, and the same call can be repeated."""

    def __init__(self, block, commit, until, folder):
        expected(block, until)  # before anything of it is run
        self.block, self.commit, self.until, self.folder = block, commit, until, Path(folder)
        self.file = self.folder / 'skills_update.py'
        self.file.write_bytes(run(['git', '-C', block['repository'], 'show',
                                   f"{block.get('installer', INSTALLER)}:scripts/skills_update.py"], until)[1])

    def __call__(self, action, *args, codes=(0,), place=True):
        where = [x for key in ('root', 'state') if place and key in self.block for x in (f'--{key}', self.block[key])]
        code, out = run([sys.executable, '-B', '-I', str(self.file), action, *args, *where], self.until, codes=codes)
        return code, json.loads(out) if out.strip() else None

    def of(self, action, *args, **how):
        return self(action, '--repository', self.block['repository'], '--commit', self.commit, *args, **how)


# --- the comparison

def fetched(block, until):
    """The commit that the repository has now. Nothing is written but a ref of its own in the checkout."""
    expected(block, until)
    try:
        git(block, until, 'fetch', '--no-tags', '--quiet', 'origin', f'+refs/heads/{BRANCH}:{KEPT_REF}')
        return git(block, until, 'rev-parse', f'{KEPT_REF}^{{commit}}')
    except Refused as error:
        raise error if str(error) == 'out_of_time' else NotSeen('repository_not_seen') from None


def look(block, until):
    """Compare with the repository as it is now."""
    commit = fetched(block, until)
    try:
        mine = pulls(until)
    except (Refused, ValueError) as error:
        if str(error) == 'out_of_time':
            raise
        mine = None  # it is said, and the rest is compared
    with tempfile.TemporaryDirectory(prefix='sleep-skills-') as folder:
        tool, given = Tool(block, commit, until, folder), []
        if mine is not None:
            path = Path(folder) / 'pulls.json'
            path.write_text(json.dumps(mine))
            path.chmod(0o600)
            given = ['--pulls', str(path)]
        code, found = tool.of('compare', *given, codes=(0, 3, 4))
        if code == 4:
            raise NotSeen('repository_not_seen')
        if found['to_do']:  # what was decided before is done for the contents that are seen now, and no others
            every = tool.of('compare', '--all', codes=(0, 3))[1]
            now_ = {item['package']: item for key in LISTS for item in every[key]}
            found['to_do'] = [dict(now_[one['package']], **one) for one in found['to_do'] if one['package'] in now_]
    ours = None if mine is None else sum(any(f['path'].startswith('skills/') for f in p['files']) for p in mine)
    return dict(commit=commit, pulls=ours, **{name: found[name] for name in (*LISTS, 'uploading', 'to_do')})


def waiting(compared, acts=()):
    """The names that wait for something of the being, of what a day's comparison found: what was done for other contents of a
    skill does not count."""
    ended = {(act['skill'], act.get('here'), act.get('there')) for act in acts if act['state'] == 'done'}
    return sorted({item['package'] for name in (*LISTS, 'to_do') for item in compared.get(name, [])
                   if (item['package'], item['here'], item['there']) not in ended})


def every_act(cfg):
    return [act for part in days(cfg).values() for act in part.get('acts', [])]


def compare_today(cfg):
    """The comparison of the day, once, whatever comes of it. Returns what the report of this sleep says, or None."""
    block, day = settings(cfg), day_close.day_of(now())
    if block is None:
        return None

    def begin(part):
        if 'compared' in part:
            return False
        part['compared'] = dict(state='begun', at=now().isoformat())
        return True

    if not keep(cfg, day, begin):
        return None
    try:
        found = dict(look(block, time.monotonic() + SECONDS), state='compared')
    except NotSeen:
        found = dict(state='not_seen')
    except Exception as error:  # noqa: BLE001 - said by its kind, and the sleep goes on
        found = dict(state='failed', reason=str(error) if isinstance(error, Refused) else type(error).__name__)
    keep(cfg, day, lambda part: part['compared'].update(found))
    write_part(cfg, day)
    return 'skills: ' + said_compared(days(cfg)[day])


# --- the question

def dedup(day):
    return f'skills:{day}'


def to_ask(cfg):
    """(the day, the text) of the question that today's comparison leaves, or None: then no model runs for the skills."""
    block, day = settings(cfg), day_close.day_of(now())
    part = days(cfg).get(day, {})
    if block is None or part.get('compared', {}).get('state') != 'compared' or \
            part.get('question', {}).get('state') == 'put':
        return None
    names = waiting(part['compared'], every_act(cfg))
    return (day, question(cfg, day, part['compared'], names)) if names else None


def note_question(cfg, day, state, reason=None):
    keep(cfg, day, lambda part: part.update(question=dict(state=state, at=now().isoformat(),
                                                          **({'reason': reason} if reason else {}))))
    write_part(cfg, day)


STATES = dict(
    new_here='only you have it', edited_here='you changed it since it was installed',
    both_changed='you changed it, and so did the repository', not_managed='different, and nobody knows which side changed it',
    not_comparable='it cannot be compared', newer_there='the repository has a newer one',
    removed_there='the repository does not have it any more', only_there='only the repository has it',
    deleted_here='it was installed and you took it away')


def line_of(item):
    if 'decision' in item:
        text = f"decided before ({item['decision']}), and not done yet"
    else:
        text = STATES.get(item['state'], item['state'])
    for side, whose in (('mine', 'yours'), ('theirs', 'theirs')):
        counts = [f'{len(files)} {what}' for what, files in item.get(side, {}).items() if files]
        text += f"; {whose}: {', '.join(counts)} file(s)" if counts else ''
    why = item.get('cannot_bring', {}).get('reason')
    why = None if why == 'not_in_the_repository' else why  # said already
    return f"- `{item['package']}`: {text}" + (f'; it cannot be brought ({why})' if why else '')


def command(cfg, action, day=None):
    # By the selected runtime, which is still there when the kit has a newer release by the time that it is read.
    return f"{sys.executable} -B -I {cfg['runtime']}/sleep_skills.py {action} --config {cfg['_config_path']}" + (
        f' --day {day}' if day else '')


def question(cfg, day, compared, names):
    items = [item for name in (*LISTS, 'to_do') for item in compared[name] if item['package'] in names]
    where = settings(cfg)
    return '\n'.join([
        f"Your skills and the repository of skills ({REPOSITORY}) are not the same in {len(names)}. Decide one by one, with your "
        'own judgement: take what serves you, keep what is personal, and bring nothing only to be up to date. What you do not '
        'decide now waits for the next sleep. Nobody waits for this answer and it goes to no person; do not ask anybody.', '',
        *map(line_of, items), '',
        'Look at the two before you decide. Yours is in '
        f"`{where.get('root', '~/.agents/skills')}`. The other: `git -C {where['repository']} show "
        f"{compared['commit']}:skills/NAME/SKILL.md`. Which files differ: `{command(cfg, 'show', day)}`.", '',
        'Then, for each one, one of these, with the reason in a few words (the report of the night says it):',
        *(f"- `{command(cfg, action, day)} --skill NAME --reason '...'`: {what}" for action, what in (
            ('bring', 'install the one of the repository.'),
            ('keep', 'stay with yours.'),
            ('not-for-me', 'you do not need it.'),
            ('upload', 'open a pull request with yours. Not what is personal, of one machine, or has a key or somebody\'s data. '
                       'The reason goes in it. Look afterwards that its checks pass, and complete what they ask for.'))), '',
        f"If one that you brought does not serve: `{command(cfg, 'undo')} --skill NAME --reason '...'`. What is refused says why; "
        'do not go around it. Files that only you have are taken to their place first; a `__pycache__` is just deleted.', '',
        'End with one line that says what you decided.'])


# --- what the being decides

def shown(cfg, day, name):
    """What that day's comparison showed of a skill. Never a later one: the being decided on what it saw."""
    compared = days(cfg).get(day, {}).get('compared', {})
    if compared.get('state') != 'compared':
        raise Refused('no_comparison_of_that_day')
    for item in (item for key in (*LISTS, 'to_do') for item in compared[key]):
        if item['package'] == name:
            return item
    raise Refused('nothing_to_decide_of_that_skill')


def act(cfg, action, name, reason, day=None):
    """One decision with what it does. Its one intent is in the record before it is done, with all that the call needs. One that
    nobody knows how it ended is the same intent and the same call again: the installer says if it was done."""
    block = settings(cfg)
    if block is None:
        raise Refused('no_skills_block')
    if not reason.strip():
        raise Refused('reason_required')
    if not NAME.fullmatch(name):
        raise Refused('no_such_skill')
    until, reason = time.monotonic() + ACTION_SECONDS, ' '.join(reason.split())
    seen = {} if action == 'undo' else {key: shown(cfg, day, name)[key] for key in ('here', 'there')}
    with tempfile.TemporaryDirectory(prefix='sleep-skills-') as folder:
        tool = Tool(block, fetched(block, until), until, folder)
        known, intent = next(((known, one) for known, part in days(cfg).items() for one in part.get('acts', [])
                              if (one['skill'], one['action'], one['state']) == (name, action, 'begun')
                              and all(one[key] == seen[key] for key in seen)), (None, None))
        if intent is None:
            if action == 'undo':
                seen['transaction'] = tool('status', '--skill', name)[1]['packages'][0]['transaction']
                if seen['transaction'] is None:
                    raise Refused('nothing_to_undo')
            known = day_close.day_of(now())
            intent = dict(seen, id=uuid.uuid4().hex, skill=name, action=action, reason=reason, state='begun',
                          at=now().isoformat())
            keep(cfg, known, lambda part: part.setdefault('acts', []).append(intent))

        def note(**fields):
            keep(cfg, known, lambda part: next(one for one in part['acts'] if one['id'] == intent['id']).update(fields))
        try:
            result = done(block, tool, intent)
            note(state='done', **result)
        except Refused as error:
            code = str(error)
            # Refused by its code, the installer did nothing. Any other end of an installation is not known.
            unknown = code == 'out_of_time' or action in ('bring', 'undo') and code.endswith('_failed')
            note(why=code, **({} if unknown else dict(state='failed')))
            raise
        finally:
            write_part(cfg, known)
    return dict(intent, state='done', **result)


def done(block, tool, intent):
    """Do what the intent says, and return what the record keeps of it."""
    def installer(*args):
        try:
            return tool(*args)[1]
        except Refused as error:
            if str(error) != 'pending_recovery':
                raise
        tool('recover')  # one that was cut is taken back whole, and then it is as if it had not begun
        return tool(*args)[1]
    name, action = intent['skill'], intent['action']
    what = ('--repository', block['repository'], '--skill', name, '--reason', intent['reason'])
    if action == 'undo':
        installer('undo', *what, '--transaction', intent['transaction'])
        return dict(outcome='undone')
    over = (*what, '--commit', tool.commit, '--here', intent['here'], '--there', intent['there'])
    if action == 'bring':
        said = installer('bring', *over, '--operation', intent['id'])
        return dict(transaction=said['transaction'], outcome='already_the_same' if said['transaction'] is None else
                    'brought_and_undone' if said.get('undone_by') else 'brought')
    installer('decide', '--decision', action, *over)
    return upload(block, tool, intent) if action == 'upload' else dict(outcome='kept')


def frozen(block, tool, item):
    """A copy of the skill that nobody edits, with the content that was shown."""
    name, root = item['package'], tool.folder / 'frozen'
    root.mkdir(mode=0o700)
    shutil.copytree(Path(block.get('root') or Path.home() / '.agents/skills') / name, root / name, symlinks=True,
                    ignore=shutil.ignore_patterns('__pycache__'))
    _, found = tool.of('compare', '--all', '--root', str(root), '--state', str(tool.folder / 'no-state'), codes=(0, 3),
                       place=False)
    if not any(one['package'] == name and one['here'] == item['here'] for key in LISTS for one in found[key]):
        raise Refused('content_changed_since_compared')
    return root / name


def upload(block, tool, intent):
    """A pull request with what the being saw, or the one that there is. Its branch is named after the skill and its content, so
    that a second try finds the first."""
    name, until, reason, at = intent['skill'], tool.until, intent['reason'], intent['at']
    _, found = tool.of('compare', '--all', codes=(0, 3))
    item = next((one for key in LISTS for one in found[key] if one['package'] == name), None)
    if item is None or item['here'] != intent['here']:
        raise Refused('content_changed_since_compared')
    if item['state'] not in ('new_here', 'edited_here', 'both_changed'):
        raise Refused('join_the_two_by_hand' if item['state'] == 'not_managed' else 'nothing_to_upload')
    branch = f"skill/{name}-{item['here'][:12]}"
    for pull in pulls(until, '--state', 'all'):
        if pull['headRefName'] == branch or pull['state'] == 'OPEN' and any(
                f['path'].startswith(f'skills/{name}/') for f in pull['files']):
            return dict(outcome='already_in_a_pull', pull=pull['url'], pull_state=pull['state'].lower())
    if not git(block, until, 'ls-remote', '--heads', 'origin', f'refs/heads/{branch}'):
        # On the version that it was changed from, so that what the repository changed since then is joined and not taken back.
        base = item.get('installed') or tool.commit
        root = frozen(block, tool, item)
        index = dict(GIT_INDEX_FILE=str(tool.folder / 'index'))
        git(block, until, 'read-tree', base, env=index)
        there = git(block, until, 'ls-tree', '-r', '-z', '--name-only', base, f'skills/{name}/').split('\0')
        rows = [f"0 {'0' * 40}\t{path}\0" for path in there if path]
        for path in sorted(p for p in root.rglob('*') if p.is_file()):
            blob = git(block, until, 'hash-object', '-w', '--no-filters', str(path))
            mode = '100755' if path.stat().st_mode & 0o100 else '100644'
            rows.append(f'{mode} {blob}\tskills/{name}/{path.relative_to(root).as_posix()}\0')
        git(block, until, 'update-index', '-z', '--index-info', data=''.join(rows).encode(), env=index)
        tree = git(block, until, 'write-tree', env=index)
        sent = git(block, until, 'commit-tree', tree, '-p', base, data=f'{name}: {reason}\n'.encode(),
                   env=dict(GIT_AUTHOR_DATE=at, GIT_COMMITTER_DATE=at))
        git(block, until, 'push', '--quiet', 'origin', f'{sent}:refs/heads/{branch}')
    title = f'{name}: {reason}'
    _, out = run(['gh', 'pr', 'create', '--repo', REPOSITORY, '--base', BRANCH, '--head', branch,
                  '--title', title if len(title) <= 100 else title[:99] + '…',
                  '--body', f'{reason}\n\nUploaded by a being from its own skills, in its sleep.'], until)
    return dict(outcome='uploaded', pull=out.decode().strip().splitlines()[-1])


# --- its own part of the report

DONE = dict(brought='brought', brought_and_undone='brought, and undone since', uploaded='uploaded',
            undone='went back from it', kept='left as it is')


def said_compared(part):
    compared = part.get('compared')
    if compared is None:
        return 'nothing was compared: this day has had no sleep'
    state = compared['state']
    if state == 'begun':
        return 'nothing is known of the comparison: it was cut'
    if state == 'not_seen':
        return 'the repository could not be seen, so nothing was compared'
    if state == 'failed':
        return f"the comparison failed ({compared.get('reason')}); nothing was compared"
    count = len(waiting(compared))
    return (f'{count} to decide' if count else 'nothing to decide') + (
        '; the pull requests could not be seen' if compared['pulls'] is None else
        f"; {compared['pulls']} pull request(s) open")


def rises(every, day):
    """Whether the open pull requests are more than the night before, and those more than the one before it."""
    at = dt.date.fromisoformat(day)
    counts = [every.get((at - dt.timedelta(days=back)).isoformat(), {}).get('compared', {}).get('pulls') for back in (2, 1, 0)]
    return None not in counts and counts[0] < counts[1] < counts[2]


def report(cfg, day):
    """What the day did with the skills, in lines."""
    every = days(cfg)
    part = every.get(day, {})
    lines = [said_compared(part)]
    if rises(every, day):
        lines.append('the open pull requests went up two nights in a row: some wait to be read')
    asked = part.get('question')
    if asked and asked['state'] != 'put':
        lines.append(f"{'it is not known whether the question was put' if asked['state'] == 'unknown' else 'the question was not put'}"
                     f" ({asked['reason']}); the next sleep looks at it again")
    acts, last = part.get('acts', []), {}
    for one in acts:
        last[one['skill']] = one
    for name, one in sorted(last.items()):
        what = DONE.get(one.get('outcome'), str(one.get('outcome')).replace('_', ' '))
        if one['state'] == 'begun':
            what = f"{one['action']}: it is not known how it ended; it is looked up at the next try"
        elif one['state'] == 'failed':
            what = f"{one['action']}: not done ({one['why']})"
        lines.append(f"{name}: {what}{', ' + one['pull'] if one.get('pull') else ''}. {one['reason']}")
    left = [name for name in waiting(part.get('compared', {}), every_act(cfg)) if name not in last]
    if left:
        lines.append(f"not decided yet: {', '.join(left)}")
    return lines


def write_part(cfg, day):
    """This step's own part of the report, beside its record. It is written again each time that something changes."""
    path = Path(cfg['watch']['state_dir']) / 'skills-report.md'
    text = f'# Skills · {day}\n\n' + ''.join(f'- {line}\n' for line in report(cfg, day))
    path.write_text(text)
    path.chmod(0o600)


def at_close(cfg, day):
    """For the close of the day: what it says of the skills, or None without the block. Nothing that goes wrong here is of it."""
    if cfg.get('skills') is None:
        return None
    try:
        settings(cfg)
        part = days(cfg).get(day, {})
        if 'compared' not in part:
            write_part(cfg, day)  # which says that nothing was compared
        return dict(state=part.get('compared', {}).get('state', 'not_compared'))
    except Exception as error:  # noqa: BLE001
        return dict(state='unknown', reason=type(error).__name__)


def show(cfg, day):
    """What waited for a decision in that day's comparison, whole."""
    compared = days(cfg).get(day, {}).get('compared', {})
    if compared.get('state') != 'compared':
        raise Refused('no_comparison_of_that_day')
    names = waiting(compared, every_act(cfg))
    return dict(day=day, commit=compared['commit'], uploading=compared['uploading'], waiting=[
        item for key in (*LISTS, 'to_do') for item in compared[key] if item['package'] in names])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('show', *DECISIONS, 'undo', 'report'))
    p.add_argument('--config', required=True)
    p.add_argument('--skill')
    p.add_argument('--reason')
    p.add_argument('--day')
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        cfg = sueno_watch.load(a.config)
        cfg['_config_path'] = a.config
        if a.action == 'show':
            print(json.dumps(show(cfg, a.day or day_close.day_of(now())), ensure_ascii=False, indent=1))
        elif a.action == 'report':
            print('\n'.join(report(cfg, a.day or day_close.day_of(now()))))
        elif not a.skill or not a.reason:
            p.error('--skill and --reason are required')
        elif a.action != 'undo' and not a.day:
            p.error('--day is required: the one of the comparison that was seen')
        else:
            print(json.dumps(act(cfg, a.action, a.skill, a.reason, a.day), ensure_ascii=False))
        return 0
    except Refused as error:
        print(f'sleep_skills: not done: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
