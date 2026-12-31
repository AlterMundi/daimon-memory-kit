#!/usr/bin/env python3
"""The skills in the sleep: once a day the first sleep looks what the being has that the repository of skills does not, and the
other way round, asks the being, and reports what it did.

  sleep_skills.py show    --config sueno.json [--day YYYY-MM-DD]   what that day's comparison found, whole
  sleep_skills.py report  --config sueno.json [--day YYYY-MM-DD]

It only compares, asks and reports. What the being decides, the being does, in its own conversation and with the installer of
AlterMundi/Skills (`scripts/skills_update.py`), by the exact order that the question gives; the report reads what the installer
kept. Nothing here installs, uploads, goes back or repeats any of it.
Documented in docs/sleep-skills.md.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import day_close  # noqa: E402
import sueno_watch  # noqa: E402
from sueno_watch import absolute_path, now, read_json, write_json  # noqa: E402

REPOSITORY, BRANCH, KEPT_REF = 'AlterMundi/Skills', 'main', 'refs/dmk/sleep-skills'
SECONDS = 180          # for all that is done before the sleep collects, within the 20 minutes of a run of the sleep
LOG_SECONDS = 30       # to read what the installer kept
DAYS = 14              # that the record keeps
LISTS = ('mine', 'newer', 'absent')
# The commit of AlterMundi/Skills whose skills_update.py is run, whatever is compared: the one that was reviewed with this.
INSTALLER = '4940e1025cc7b98e594ebefc3ad1fae3d448db58'
ORIGIN = re.compile(r'(?:https://github\.com/|(?:ssh://)?git@github\.com[:/])AlterMundi/Skills(?:\.git)?')


class Refused(ValueError):
    """What cannot be done, said by a short code. It carries nothing of a skill, a path or a command's own output."""


class NotSeen(Refused):
    """The repository could not be read: not the same as no changes."""


def error_code(error):
    return str(error) if isinstance(error, Refused) else type(error).__name__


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


def installer_file(cfg):
    """Where the installer is for the being to run it: the reviewed one, written again by each comparison."""
    return Path(cfg['watch']['state_dir']) / 'skills_update.py'


def places(block):
    return [x for key in ('root', 'state') if key in block for x in (f'--{key}', block[key])]


def installer(cfg, block, until, action, *args, codes=(0,)):
    code, out = run([sys.executable, '-B', '-I', str(installer_file(cfg)), action, *args, *places(block)], until, codes=codes)
    return code, json.loads(out)


# --- the comparison

def fetched(block, until):
    """The commit that the repository has now. Nothing is written but a ref of its own in the checkout."""
    expected(block, until)
    try:
        git(block, until, 'fetch', '--no-tags', '--quiet', 'origin', f'+refs/heads/{BRANCH}:{KEPT_REF}')
        return git(block, until, 'rev-parse', f'{KEPT_REF}^{{commit}}')
    except Refused as error:
        raise error if str(error) == 'out_of_time' else NotSeen('repository_not_seen') from None


def look(cfg, block, until):
    """Compare with the repository as it is now."""
    commit = fetched(block, until)
    path = installer_file(cfg)
    code = run(['git', '-C', block['repository'], 'show',
                f"{block.get('installer', INSTALLER)}:scripts/skills_update.py"], until)[1]
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.with_suffix('.new').write_bytes(code)
    path.with_suffix('.new').replace(path)
    try:
        mine = pulls(until)
    except (Refused, ValueError) as error:
        if str(error) == 'out_of_time':
            raise
        mine = None  # it is said, and the rest is compared
    against = ('compare', '--repository', block['repository'], '--commit', commit)
    with tempfile.NamedTemporaryFile('w', prefix='sleep-skills-', suffix='.json') as given:
        json.dump(mine, given)
        given.flush()
        code, found = installer(cfg, block, until, *against, *(['--pulls', given.name] if mine is not None else []),
                                codes=(0, 3, 4))
    if code == 4:
        raise NotSeen('repository_not_seen')
    if found['to_do']:  # with the contents that it was decided for, which are the ones that are seen now
        every = installer(cfg, block, until, *against, '--all', codes=(0, 3))[1]
        now_ = {item['package']: item for key in LISTS for item in every[key]}
        found['to_do'] = [dict(now_[one['package']], **one) for one in found['to_do'] if one['package'] in now_]
    ours = None if mine is None else sum(any(f['path'].startswith('skills/') for f in p['files']) for p in mine)
    return dict(commit=commit, pulls=ours, **{name: found[name] for name in (*LISTS, 'uploading', 'to_do')})


def waiting(compared):
    """What waits for something of the being, of what a day's comparison found."""
    return [item for key in (*LISTS, 'to_do') for item in compared.get(key, [])]


def compare_today(cfg):
    """The comparison of the day, once, whatever comes of it. Returns what the report of this sleep says: what was found, and
    what the being did since the comparison before. All of it has one limit, or the sleep would wait more than that."""
    block, day = settings(cfg), day_close.day_of(now())
    if block is None:
        return []
    last = max((part['compared']['at'] for part in days(cfg).values() if 'compared' in part), default=None)

    def begin(part):
        if 'compared' in part:
            return False
        part['compared'] = dict(state='begun', at=now().isoformat())
        return True

    if not keep(cfg, day, begin):
        return []
    until = time.monotonic() + SECONDS
    try:
        found = dict(look(cfg, block, until), state='compared')
    except NotSeen:
        found = dict(state='not_seen')
    except Exception as error:  # noqa: BLE001 - said by its kind, and the sleep goes on
        found = dict(state='failed', reason=error_code(error))
    keep(cfg, day, lambda part: part['compared'].update(found))
    lines = ['skills: ' + said_compared(days(cfg)[day])]
    try:
        return lines + [f'skills, since the last time: {line}' for line in (
            lines_of(log(cfg, sueno_watch.iso_time(last), now(), until)) if last else [])]
    except Exception as error:  # noqa: BLE001
        return [*lines, f'skills: what was done with them could not be read ({error_code(error)})']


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
    return (day, question(cfg, day, part['compared'])) if waiting(part['compared']) else None


def note_question(cfg, day, state, reason=None):
    keep(cfg, day, lambda part: part.update(question=dict(state=state, at=now().isoformat(),
                                                          **({'reason': reason} if reason else {}))))


STATES = dict(
    new_here='only you have it', edited_here='you changed it since it was installed',
    both_changed='you changed it, and so did the repository', not_managed='different, and nobody knows which side changed it',
    not_comparable='it cannot be compared', newer_there='the repository has a newer one',
    removed_there='the repository does not have it any more', only_there='only the repository has it',
    deleted_here='it was installed and you took it away')


def line_of(item):
    if 'decision' in item:
        text = f"you had decided {item['decision']} and it is not done yet; look whether it still holds"
    else:
        text = STATES.get(item['state'], item['state'])
    for side, whose in (('mine', 'yours'), ('theirs', 'theirs')):
        counts = [f'{len(files)} {what}' for what, files in item.get(side, {}).items() if files]
        text += f"; {whose}: {', '.join(counts)} file(s)" if counts else ''
    why = item.get('cannot_bring', {}).get('reason')
    why = None if why == 'not_in_the_repository' else why  # said already
    return f"- `{item['package']}`: {text}" + (f'; it cannot be brought ({why})' if why else '') + (
        f"\n  `--skill {item['package']} --here {item['here']} --there {item['there']}`")


def order(cfg, action, *args):
    block = settings(cfg)
    return ' '.join(map(shlex.quote, [sys.executable, '-B', '-I', str(installer_file(cfg)), action, *args, *places(block)]))


def question(cfg, day, compared):
    items, repository = waiting(compared), settings(cfg)['repository']
    this = f"{sys.executable} -B -I {cfg['runtime']}/sleep_skills.py show --config {cfg['_config_path']} --day {day}"
    of, tail = ('--repository', repository), "--commit $C --reason '...' [the line of the skill]"
    return '\n'.join([
        f"Your skills and the repository of skills ({REPOSITORY}) are not the same in {len(items)}. Decide one by one, with your "
        'own judgement: take what serves you, keep what is personal, and bring nothing only to be up to date. What you do not '
        'decide now waits for the next day. Nobody waits for this answer and it goes to no person; do not ask anybody.', '',
        *map(line_of, items), '',
        f"Look at the two before you decide. Yours is in `{settings(cfg).get('root', '~/.agents/skills')}`. The other: "
        f"`git -C {repository} show {compared['commit']}:skills/NAME/SKILL.md`. Which files differ: `{this}`.", '',
        'Then run the order yourself, with the reason in a few words (the report of the night says it). First, once:',
        f"`git -C {repository} fetch -q origin {BRANCH} && C=$(git -C {repository} rev-parse FETCH_HEAD)`",
        f"- Install the one of the repository: `{order(cfg, 'bring', *of)} {tail}`",
        f"- Stay with yours: `{order(cfg, 'decide', *of, '--decision', 'keep')} {tail}`",
        '- You do not need it: the same with `--decision not-for-me`.',
        '- Share yours: the same with `--decision upload`, and then open the pull request as you always do, unless there is one. '
        'Not what is personal, of one machine, or has a key or somebody\'s data.', '',
        'It is done only over the two contents that this shows: if one changed since, it is refused and it is shown again '
        'another day. What is refused says why; do not go around it. If you do not know how one ended, do not repeat it: look '
        f"with `{order(cfg, 'log', '--since', now().isoformat(timespec='seconds'))}`, and what is installed now with "
        f"`{order(cfg, 'status')} --skill NAME`. "
        'Files that only you have are taken to their place first; a `__pycache__` is just deleted.', '',
        f"If one that you brought does not serve: `{order(cfg, 'undo', *of)} --skill NAME --reason '...' --transaction "
        'TRANSACTION`, with the one that `bring` or `log` said.', '',
        'End with one line that says what you decided.'])


# --- its own part of the report

DONE = {'brought': 'brought', 'undone': 'went back from it', 'keep': 'left as it is', 'not-for-me': 'not for it',
        'upload': 'its own is to be shared', 'cut': 'an installation was cut; `recover` of the installer takes it back',
        'bring': 'to be brought'}


def log(cfg, start, end, until=None):
    """What the installer kept between two moments, in whole seconds as it writes them. Raises Refused when it cannot be read."""
    if not installer_file(cfg).exists():
        return []  # nothing has been compared, so nothing was asked
    entries = installer(cfg, settings(cfg), until or time.monotonic() + LOG_SECONDS, 'log', '--since',
                        start.isoformat(timespec='seconds'))[1]['entries']
    return [one for one in entries if sueno_watch.iso_time(one['at']) < end]


def lines_of(entries):
    return [f"{one['package']}: {DONE.get(one['did'], one['did'])}. {one['reason'] or 'No reason was given'}"
            for one in entries]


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
        what = 'it is not known whether the question was put' if asked['state'] == 'unknown' else 'the question was not put'
        lines.append(f"{what} ({asked['reason']}); the next sleep looks at it again")
    start = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(), dt.timezone.utc) + day_close.DAY_STARTS
    try:
        entries = log(cfg, start, start + dt.timedelta(days=1))
    except Exception as error:  # noqa: BLE001 - said; the rest of the report stands
        return [*lines, f'what was done with them could not be read ({error_code(error)})']
    decided = {one['package'] for one in entries}
    left = [item['package'] for item in waiting(part.get('compared', {})) if item['package'] not in decided]
    return lines + lines_of(entries) + ([f"not decided yet: {', '.join(left)}"] if left else [])


def write_part(cfg, day):
    """This step's own part of the report, beside its record. The close writes it; the sleep does not
    wait for the installer again."""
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
        write_part(cfg, day)  # with what was decided until now, or that nothing was compared
        return dict(state=part.get('compared', {}).get('state', 'not_compared'))
    except Exception as error:  # noqa: BLE001
        return dict(state='unknown', reason=type(error).__name__)


def show(cfg, day):
    """What that day's comparison found, whole."""
    compared = days(cfg).get(day, {}).get('compared', {})
    if compared.get('state') != 'compared':
        raise Refused('no_comparison_of_that_day')
    return compared


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('show', 'report'))
    p.add_argument('--config', required=True)
    p.add_argument('--day')
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        cfg = sueno_watch.load(a.config)
        day = a.day or day_close.day_of(now())
        print(json.dumps(show(cfg, day), ensure_ascii=False, indent=1) if a.action == 'show' else '\n'.join(report(cfg, day)))
        return 0
    except Refused as error:
        print(f'sleep_skills: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
