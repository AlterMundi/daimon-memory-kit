#!/usr/bin/env python3
"""The time of what the sleep wrote in memory without it, for one being.

  harvest_dates.py --config sueno.json            what it would do, and what it cannot know; writes nothing
  harvest_dates.py --config sueno.json --apply    give their time to the records that have none

Each record of the sleep names its answer and its item, and the answer that is kept names the events that the item comes from.
Their hours are in the stores of the being's conversations. A record of the capture of before the sleep (`portable-batch`) quotes
its messages by their hash, and the artifact that it was written with keeps them with their hours: with those of all of them
it gets its time, and not with those of some. Nothing here asks a model or
judges what was said. A record gets its time as a new revision of itself (memoryctl update, on the revision that was read): its
text stays as it is, and so does what it was. A time that is there already is never changed, nor a place: a record that has its
time and no place gets only the place, if that time was in a stay. So this can be run again. One whose
time nothing says stays without it, and is counted with why.

`look`, in what it prints, is for a person or the being itself: the records whose text names a day that is not one of their
events. In `utc` that day is the one that the same hours have in UTC, which is how an earlier version wrote them. In `other` it
can be right, when what is told is from before the conversation. In `midnight`, whoever wrote the record: those that have as
their time the midnight of a day in UTC and do not say that it is to the minute, which for who lives west of it is the day before.
In `place`, those that have only a day or a month as their time, and no place, when part of it was in a stay or in the hours of
there it would be another date: where they were is for who knows it. And those that stay without their time because their day had
not begun where they are read when it was told. Documented in docs/session-harvest.md.
"""
import argparse
import datetime as dt
import functools
import json
import re
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import assertion_review  # noqa: E402
import codex_projection  # noqa: E402
import harvest_recovery as recovery  # noqa: E402
import local_time  # noqa: E402
import session_harvest as harvest  # noqa: E402
import sueno_watch  # noqa: E402

MONTHS = {name: n for names in ('january february march april may june july august september october november december',
                                'enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre')
          for n, name in enumerate(names.split(), 1)} | {'setiembre': 9}
NAME = '|'.join(MONTHS)
HOUR = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:[0-5]\d)')  # of a message, with its zone
RECEIVED = re.compile(r'; received \d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:\d\d)(?= through )')  # of a quoted message: when it was captured, not what it says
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


def records(database):
    """Every record with its source metadata, as it is now."""
    with closing(sueno_watch.open_ro(database)) as con:
        con.row_factory = sqlite3.Row
        for row in con.execute('SELECT record_uid, revision, title, raw, event_ts, location_json, source_metadata_json '
                               'FROM chapters ORDER BY id'):
            try:
                meta = json.loads(row['source_metadata_json'] or '{}')
            except ValueError:
                continue
            if isinstance(meta, dict):
                yield dict(row, meta=meta)


@functools.lru_cache(maxsize=32)
def kept_hours(envelope):
    """{sha256 of a message: when it was}, of those that an artifact keeps with a whole hour: a day alone is none."""
    hours, bundle = {}, json.loads(envelope)
    if not isinstance(bundle, dict):
        raise ValueError('it is no artifact')
    for name, content in codex_projection.restore_learning(bundle).items():
        for line in content.splitlines(keepends=True) if name.startswith('sources/') else ():
            try:
                said = json.loads(line)['timestamp']
                if HOUR.fullmatch(said):
                    hours[codex_projection.sha(line)] = int(harvest.parse_time(said).timestamp())
            except (ValueError, KeyError, TypeError):  # a line without its hour
                pass
    return hours


def quoted(con, record):
    """When what a record of the capture tells happened: from the first to the last of the messages that it quotes. Those are the
    sources of its envelopes, also of a memory that it took in; a hash that one of them only mentions is not. With the hour of
    only some of them it is not known when it began or ended, and it stays without its time."""
    text, hours = record['raw'], {}
    sources = [block.get('source') for block in assertion_review.source_blocks(text)]
    if not assertion_review.complete_source_envelopes(text) or not all(sources):
        return dict(why='not all of it is messages that it quotes')
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='native_learning_artifacts'").fetchone():
        for name in record['meta'].get('evidence') or []:
            kept = con.execute('SELECT envelope_json FROM native_learning_artifacts WHERE artifact_id=?',
                               (name.removeprefix('artifact:sha256:'),)).fetchone()
            try:
                hours.update(kept_hours(kept[0]) if kept else {})
            except (ValueError, KeyError, TypeError):  # it is not as it was kept
                pass
    at = [hours.get(source.rpartition(':')[2]) for source in sources]
    if None in at:
        return dict(why='only some of its messages are kept with their hours' if any(at) else 'its messages are not kept with their hours')
    return dict(ts=min(at), precision='minute', by='the messages that it quotes', **(dict(end=max(at)) if max(at) > min(at) else {}))


def at_midnight(record, hours):
    """Whether its time is the midnight in UTC of a day, which is another day for its person."""
    ts = record['event_ts']
    return (type(ts) is int and ts % 86400 == 0 and record['meta'].get('date_precision') != 'minute'
            and local_time.day(dt.datetime.fromtimestamp(ts, dt.timezone.utc), hours)
            != local_time.day(dt.datetime.fromtimestamp(ts, dt.timezone.utc), None))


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


DATES = 'day', 'month'  # what is known with no hour: of these the command gives no place by itself


def when(answer, item, known, profile, text, zone):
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
    answer = dict(answer, timezone=profile.get('timezone'), stays=profile.get('stays'))
    time, said = harvest.happened(answer, item), None
    if 'ts' not in time and not answer.get('recovered') and answer.get('since'):
        named = days_named(text, harvest.local_day(answer, answer['through_at'])[:4])
        said = harvest.happened(answer, item, str(*named)) if len(named) == 1 else None
    found = dict(said, by='the one day that its text names') if said and 'ts' in said else time
    if found.get('precision') in DATES:  # made again here, and not accepted with its answer: `lived_in`
        return unplaced(found, harvest.parse_time(answer['through_at']), zone, profile.get('timezone'))
    return found


def read_in(record, hours):
    """The zone in which a record is read (`deep_recall.event_time`): the one of its own place, or of where its person lives."""
    try:
        own = json.loads(record['location_json'] or '{}').get('timezone')
        local_time.zone(own)
    except (AttributeError, ValueError):  # not as a place is kept: its reader gives no time for it
        own = None
    return own or local_time.usual(hours)


def unplaced(found, through, zone, home):
    """A day that the command made again, without its place, in the zone in which its record is read: it is the same date there,
    and not the same moment. One that had not begun there when it was told cannot be kept so: it gets no time, and is listed for
    who knows where it was."""
    where = found.pop('location', None) or {}
    there = where.get('timezone') or home
    if there == zone:
        return found
    date = dt.datetime.fromtimestamp(found['ts'], local_time.zone(there)).date()
    ts = harvest.middle(date, date, local_time.zone(zone), through + dt.timedelta(microseconds=1))
    if ts is None:
        return dict(why=f'its day had not begun in {zone} when it was told, and nothing says that it was in a stay',
                    undecided=found['precision'])
    return dict(found, ts=int(ts))


def look(record, found, hours, read):
    """('utc' or 'other', the days of its text, the days of its events) when its text names a day that is not of them."""
    first, last = (dt.datetime.fromtimestamp(ts, dt.timezone.utc) for ts in (found['ts'], found.get('end', found['ts'])))
    if found['precision'] == 'month':
        return None
    if found['precision'] == 'day':  # it is read in one zone, also where a moment of then would be of a stay
        hours = read
    here, there = ([dt.date.fromisoformat(local_time.day(at, zone)) for at in (first, last)] for zone in (hours, None))
    named = days_named(f"{record['title']}\n{record['raw']}", here[0].year)
    strange = sorted(day for day in named if not here[0] <= day <= here[1])
    if not strange:
        return None
    utc = found['precision'] == 'minute' and any(there[0] <= day <= there[1] for day in strange)
    return 'utc' if utc else 'other', strange, here


def lived_in(ts, precision, hours):
    """Where a record that says no place was: (its stay or None, whether it can have been in one that it is not given). A moment
    was where its person was then. Of a day or of a month with no more, the time that was asked about could say it when its answer
    was accepted, and no record keeps it: it is given no place, and who knows where it was is told of it."""
    at = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    if precision in (None, 'minute', 'hour'):
        return local_time.stay_at(at, hours), False
    if precision not in DATES:
        return None, False
    first = last = at.astimezone(local_time.zone(local_time.usual(hours))).date()
    if precision == 'month':
        first, last = local_time.month(first)
    start, end = (dt.datetime.combine(day, dt.time()) for day in (first, last + dt.timedelta(days=1)))
    return None, any(stay for stay, *_ in local_time.lived(start, end, hours))


def run(cfg, profile, *, apply=False, runner=subprocess.run):
    owner, damaged = harvest.pool_owner(profile), []
    answers = {answer['request_id']: answer for _, answer in harvest.saved_answers(profile, damaged)}
    hours, mine, midnight = local_time.hours(profile), [], []
    with closing(sueno_watch.open_ro(owner['database'])) as con:
        for record in records(owner['database']):
            if at_midnight(record, hours):
                midnight.append(dict(record_uid=record['record_uid'], title=record['title'], day_in_utc=local_time.day(
                    dt.datetime.fromtimestamp(record['event_ts'], dt.timezone.utc), None)))
            if str(record['meta'].get('source_uri')).startswith(f"session-harvest:{profile['being']}:"):
                mine.append((record, source_of(record, answers), None))
            elif str(record['meta'].get('source_event_id')).startswith('portable-batch:'):
                mine.append((record, None, quoted(con, record) if record['event_ts'] is None else None))
    known = times(cfg, profile, [found for _, found, _ in mine if found])
    counts, unknown, failed = Counter(records=len(mine)), Counter(), []
    looks = dict(utc=[], other=[], unknown=[], place=[], midnight=midnight)
    command, unbound = harvest.writer_command(profile.get('routing', {}).get('dmk', {}))
    if unbound:
        raise ValueError(unbound)
    for record, found, time in mine:
        had, zone = record['event_ts'] is not None, read_in(record, hours)
        counts['had_it'] += had
        quotes, time = bool(time), time or (when(*found, known, profile, f"{record['title']}\n{record['raw']}", zone) if found else
                                            dict(why='its answer is not kept here'))
        where = None
        if record['location_json'] is None and (had or 'ts' in time):
            ts, precision = (record['event_ts'], record['meta'].get('date_precision')) if had else (time['ts'], time['precision'])
            stay, perhaps = lived_in(ts, precision, hours)
            # What its answer says of the place is of the time of its answer: of a record with another one since, only its own.
            said = time.get('location') if ts == time.get('ts') else None
            if stay or not had:  # a record with its time was written with the place that was said, and somebody may have taken it out
                where = said or (stay and local_time.location(stay))
            if perhaps and not where:
                looks['place'].append(dict(record_uid=record['record_uid'], title=record['title'], precision=precision))
        give = ['--location-json=' + json.dumps(where, ensure_ascii=False)] if where else []
        if 'ts' not in time:
            if time.get('undecided') and not had:
                looks['place'].append(dict(record_uid=record['record_uid'], title=record['title'], precision=time['undecided']))
            unknown[time['why']] += not had
            text = RECEIVED.sub('', f"{record['title']}\n{record['raw']}")
            named = () if had else days_named(text, 0)  # with their year: no other is known
            if named:
                looks['unknown'].append(dict(record_uid=record['record_uid'], title=record['title'], why=time['why'],
                                             text_says=[str(day) for day in sorted(named)]))
            if not give:
                continue
        # Those that quote say the messages themselves.
        strange = None if quotes or 'ts' not in time else look(record, time, hours, (where or {}).get('timezone') or zone)
        if strange:
            looks[strange[0]].append(dict(
                record_uid=record['record_uid'], title=record['title'], text_says=[str(day) for day in strange[1]],
                events=sorted({str(day) for day in strange[2]})))
        if had and not give:
            continue
        counts['placed'] += bool(give)
        if not had:
            counts[f"by_{time['precision']}"] += 1
            give += [f"--event-ts={time['ts']}", '--metadata-json=' + json.dumps(harvest.dated(record['meta'], time), sort_keys=True)]
        if not apply:
            continue
        argv = command + ['update', f"--record-uid={record['record_uid']}", f"--if-revision={record['revision']}", *give]
        try:
            runner(argv, check=True, capture_output=True, text=True, env=harvest.pool_env(owner), timeout=harvest.WRITER_SECONDS)
            counts['written'] += 1
        except (subprocess.SubprocessError, OSError) as error:  # somebody revised it meanwhile, or the writer could not
            failed.append(dict(record_uid=record['record_uid'], why=harvest.failure(error)))
    return dict(timezone=local_time.usual(hours) or 'UTC', applied=apply, **counts, unknown={why: n for why, n in unknown.items() if n},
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
