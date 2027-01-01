#!/usr/bin/env python3
"""The time of what the sleep wrote in memory without it, for one being.

  harvest_dates.py --config sueno.json            what it would do, and what it cannot know; writes nothing
  harvest_dates.py --config sueno.json --apply    give their time to the records that have none

Each record of the sleep names its answer and its item, and the answer that is kept names the events that the item comes from.
Their hours are in the stores of the being's conversations. Nothing here asks a model or reads what was said. A record gets its
time as a new revision of itself (memoryctl update, on the revision that was read): its text stays as it is, and so does what
it was. One that has a time already is never touched, so this can be run again. One whose time nothing says stays without it,
and is counted with why.

`look`, in what it prints, is for a person or the being itself: the records whose text names a day that is not one of their
events. In `utc` that day is the one that the same hours have in UTC, which is how an earlier version wrote them. In `other` it
can be right, when what is told is from before the conversation. Documented in docs/session-harvest.md.
"""
import argparse
import datetime as dt
import json
import re
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import harvest_recovery as recovery  # noqa: E402
import local_time  # noqa: E402
import session_harvest as harvest  # noqa: E402
import sueno_watch  # noqa: E402

MONTHS = {name: n for names in ('january february march april may june july august september october november december',
                                'enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre')
          for n, name in enumerate(names.split(), 1)} | {'setiembre': 9}
NAME = '|'.join(MONTHS)
DAYS = (re.compile(r'(?<![\d-])(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})(?![\d-])'),
        re.compile(r'(?<![\d/])(?P<d>\d{1,2})/(?P<m>\d{1,2})/(?P<y>\d{4})(?![\d/])'),
        re.compile(rf'\b(?P<d>\d{{1,2}})(?: de | )(?P<m>{NAME})\b(?:(?: de | del |,? )(?P<y>\d{{4}}))?', re.I),
        re.compile(rf'\b(?P<m>{NAME}) (?P<d>\d{{1,2}})(?!\d)(?:,? (?P<y>\d{{4}}))?', re.I))


def days_named(text, year):
    """The days that a text names, in any of the ways in which a sleep writes them. With no year, `year`."""
    found = set()
    for way in DAYS:
        for one in way.finditer(text):
            month = one['m'] if one['m'].isdigit() else MONTHS[one['m'].lower()]
            try:
                found.add(dt.date(int(one['y'] or year), int(month), int(one['d'])))
            except ValueError:
                pass
    return found


def records(database, being):
    """What the sleep of this being wrote, as it is now."""
    with closing(sueno_watch.open_ro(database)) as con:
        con.row_factory = sqlite3.Row
        for row in con.execute('SELECT record_uid, revision, title, raw, event_ts, source_metadata_json FROM chapters ORDER BY id'):
            try:
                meta = json.loads(row['source_metadata_json'] or '{}')
            except ValueError:
                continue
            if isinstance(meta, dict) and str(meta.get('source_uri')).startswith(f'session-harvest:{being}:'):
                yield dict(row, meta=meta)


def source_of(record, answers):
    """(the answer, the item) that a record comes from, or None: of another body, or one whose answer is not kept."""
    request, _, number = str(record['meta'].get('source_event_id')).partition('#')
    answer = answers.get(request)
    try:
        return (answer, answer['items'][int(number) - 1]) if answer and int(number) > 0 else None
    except (ValueError, IndexError):
        return None


def times(cfg, profile, found):
    """{event: when}, for every event of these items, each asked to the store that gave it."""
    asked, known = defaultdict(set), {}
    for answer, item in found:
        core = ((answer.get('recovered') or {}).get('core') or {}).get('entry')
        asked[core].update((item.get('came_from') or {}).get('events') or [])
    for core, events in asked.items():
        known.update({(core, event): at for event, at in recovery.event_times(cfg, profile, events, core).items()})
    return known


def when(answer, item, known, timezone, text):
    """As `session_harvest.happened`, with the hours that the answer did not keep, and with the one day that its text names if
    that is of the time that was asked about. An answer that was accepted with its time, or with why it has none, was already
    decided: only the hours of its own events, found since, say more than that."""
    came = item.get('came_from') or {}
    core = ((answer.get('recovered') or {}).get('core') or {}).get('entry')
    at = [known.get((core, event)) for event in came.get('events') or []]
    if at and all(at):
        item = dict(item, came_from=dict(came, at=[min(at).isoformat(), max(at).isoformat()]))
    elif item.get('when'):
        return item['when']
    answer = dict(answer, timezone=timezone)
    time, said = harvest.happened(answer, item), None
    if 'ts' not in time and not answer.get('recovered') and answer.get('since'):
        named = days_named(text, harvest.local_day(answer, answer['through_at'])[:4])
        said = harvest.happened(answer, item, str(*named)) if len(named) == 1 else None
    return dict(said, by='the one day that its text names') if said and 'ts' in said else time


def look(record, found, timezone):
    """('utc' or 'other', the days of its text, the days of its events) when its text names a day that is not of them."""
    first, last = (dt.datetime.fromtimestamp(ts, dt.timezone.utc) for ts in (found['ts'], found.get('end', found['ts'])))
    here, there = ([dt.date.fromisoformat(local_time.day(at, zone)) for at in (first, last)] for zone in (timezone, None))
    named = days_named(f"{record['title']}\n{record['raw']}", here[0].year)
    strange = sorted(day for day in named if not here[0] <= day <= here[1])
    if not strange:
        return None
    utc = found['precision'] == 'minute' and any(there[0] <= day <= there[1] for day in strange)
    return 'utc' if utc else 'other', strange, here


def run(cfg, profile, *, apply=False, runner=subprocess.run):
    owner, damaged = harvest.pool_owner(profile), []
    answers = {answer['request_id']: answer for _, answer in harvest.saved_answers(profile, damaged)}
    mine = [(record, source_of(record, answers)) for record in records(owner['database'], profile['being'])]
    known = times(cfg, profile, [found for _, found in mine if found])
    timezone = profile.get('timezone')
    counts, unknown, looks, failed = Counter(records=len(mine)), Counter(), dict(utc=[], other=[]), []
    command, unbound = harvest.writer_command(profile.get('routing', {}).get('dmk', {}))
    if unbound:
        raise ValueError(unbound)
    for record, found in mine:
        had = record['event_ts'] is not None
        counts['had_it'] += had
        if not found:
            unknown['its answer is not kept here'] += not had
            continue
        time = when(*found, known, timezone, f"{record['title']}\n{record['raw']}")
        if 'ts' not in time:
            unknown[time['why']] += not had
            continue
        strange = look(record, time, timezone)
        if strange:
            looks[strange[0]].append(dict(
                record_uid=record['record_uid'], title=record['title'], text_says=[str(day) for day in strange[1]],
                events=sorted({str(day) for day in strange[2]})))
        if had:
            continue
        counts[f"by_{time['precision']}"] += 1
        if not apply:
            continue
        argv = command + ['update', f"--record-uid={record['record_uid']}", f"--if-revision={record['revision']}",
                          f"--event-ts={time['ts']}",
                          '--metadata-json=' + json.dumps(harvest.dated(record['meta'], time), sort_keys=True)]
        try:
            runner(argv, check=True, capture_output=True, text=True, env=harvest.pool_env(owner), timeout=harvest.WRITER_SECONDS)
            counts['written'] += 1
        except (subprocess.SubprocessError, OSError) as error:  # somebody revised it meanwhile, or the writer could not
            failed.append(dict(record_uid=record['record_uid'], why=harvest.failure(error)))
    return dict(timezone=timezone or 'UTC', applied=apply, **counts, unknown={why: n for why, n in unknown.items() if n},
                unread_answers=len(damaged), failed=failed, look=looks)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--config', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        cfg = sueno_watch.load(args.config)
        result = run(cfg, harvest.load_profile(cfg['profile']), apply=args.apply)
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        print(f'harvest_dates: {error}', file=sys.stderr)
        return 2
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return 1 if result['failed'] else 0


if __name__ == '__main__':
    sys.exit(main())
