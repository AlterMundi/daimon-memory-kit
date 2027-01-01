"""The hours of a being's person, by its harvest profile: `timezone`, where they usually live, and `stays`, the times that they
were somewhere else. Both are names of the IANA database.

Everything is kept in UTC. What a model reads or writes, and what a person reads, is in the hours of where the person was at
that moment: a day that was written in UTC is another day for who lived it in the evening. What is of a stay says its place.
Without `timezone` the hours are UTC, and say so.

Everywhere here `hours` is what `hours()` gives: the name of the one zone, or a `Life` if there are stays.
"""
import datetime as dt
import zoneinfo
from typing import NamedTuple

STAY = ('from', 'to', 'place', 'country', 'timezone')


class Life(NamedTuple):
    usual: str
    stays: tuple


def zone(name):
    if name is None:
        return dt.timezone.utc
    try:
        if not isinstance(name, str):
            raise ValueError(name)
        return zoneinfo.ZoneInfo(name)
    except (ValueError, OSError, zoneinfo.ZoneInfoNotFoundError):
        raise ValueError(f'timezone {name!r} is not a name of the IANA database, as America/Argentina/Cordoba') from None


def hours(kept):
    """What a profile, or what was kept with it, says of its person's hours."""
    name, stays = kept.get('timezone'), kept.get('stays')
    return Life(name, tuple(tuple(stay[key] for key in STAY) for stay in stays)) if stays else name


def check(profile):
    """Refuse a profile whose hours cannot be told: two stays in one day would give it two zones."""
    zone(profile.get('timezone'))
    stays = profile.get('stays')
    if stays is None:
        return
    if not profile.get('timezone'):
        raise ValueError('stays needs timezone, the zone of every other day')
    if not isinstance(stays, list) or not all(isinstance(stay, dict) and set(stay) == set(STAY) and all(
            isinstance(one, str) and one.strip() for one in stay.values()) for stay in stays):
        raise ValueError(f"stays is a list of objects with {', '.join(STAY)}, all of them text")
    last = None
    for stay in stays:
        zone(stay['timezone'])
        try:
            whole = all(dt.date.fromisoformat(stay[key]).isoformat() == stay[key] for key in ('from', 'to'))
        except ValueError:
            whole = False
        if not whole or stay['from'] > stay['to']:
            raise ValueError('the from and to of a stay are its first and last day, as 2026-06-10')
        if last and stay['from'] <= last:
            raise ValueError('stays go in order, and no day is of two')
        last = stay['to']


def _stays(hours):
    return [dict(zip(STAY, stay)) for stay in hours.stays] if isinstance(hours, Life) else []


def usual(hours):
    return hours.usual if isinstance(hours, Life) else hours


def _when(stay):
    """A stay as moments: from the first midnight of there to the one that ends its last day."""
    there, first, last = zone(stay['timezone']), dt.date.fromisoformat(stay['from']), dt.date.fromisoformat(stay['to'])
    ends = first, last + dt.timedelta(days=1)
    return tuple(dt.datetime.combine(day, dt.time(), there).astimezone(dt.timezone.utc) for day in ends)


def _in(at, hours):
    return [stay for stay in _stays(hours) for since, until in [_when(stay)] if since <= at < until]


def stay_at(at, hours):
    """The stay in which a moment was lived, by the days of there, or None. On the day of a trip to the east the last hours of
    one stay can be the first of the next: then nothing says in which of them it was, and it is of none."""
    there = _in(at, hours)
    return there[0] if len(there) == 1 else None


def lived(start, end, hours, low=None, high=None):
    """Where a person can have been from one hour to another that somebody names, with no zone: [(the stay, or None where they
    usually live, its first moment, the one that ends it)]. The same words are another moment in each place, so each is asked
    for itself: if the person was there then, and some of it is between `low` and `high`."""
    def part(name, since=None, until=None):
        first, last = (at.replace(tzinfo=zone(name)).astimezone(dt.timezone.utc) for at in (start, end))
        return max([at for at in (first, since, low) if at]), min([at for at in (last, until, high) if at])
    found = [(stay, *part(stay['timezone'], *_when(stay))) for stay in _stays(hours)]
    since, until = part(usual(hours))
    edges = sorted({since, until} | {at for stay in _stays(hours) for at in _when(stay) if since < at < until})
    home = [(a, b) for a, b in zip(edges, edges[1:]) if not _in(a, hours)] if since < until else []
    return [one for one in found if one[1] < one[2]] + ([(None, home[0][0], home[-1][1])] if home else [])


def minutes(at, there):
    """The real moments that a wall clock said `at`, of one minute each: two when the clocks went back, none when they skipped it."""
    found = {at.replace(tzinfo=there, fold=fold).astimezone(dt.timezone.utc) for fold in (0, 1)}
    return sorted(one for one in found if one.astimezone(there).replace(tzinfo=None) == at)


def lived_minute(at, hours, low=None, high=None):
    """As `lived`, of one minute that a clock said: [(the stay or None, the moment it began, the one that ended it)], one for
    each time that a clock said it where the person was then."""
    found = [(stay, one) for stay in [*_stays(hours), None] for one in minutes(at, zone(stay['timezone'] if stay else usual(hours)))
             if (stay in _in(one, hours) if stay else not _in(one, hours))]
    until = dt.timedelta(minutes=1)
    return [(stay, one, one + until) for stay, one in found if (not low or one + until > low) and (not high or one < high)]


def lived_days(first, last, hours, asked=None):
    """As `lived`, of whole days that somebody names with no hour; `asked` is the time that was asked about, (from or None, until).

    A place is written only if all the possible ones agree (`agreed`), and whoever knows less never decides more. By agreement, a
    day that is named whole is of the stay that has it in its `from` and `to`, also the day of the trip, because its person said so
    there; but never of one that the time that was asked about leaves out. Without that time (None) nobody knows if it does: the
    first and the last day of a stay can then have been at home too."""
    start, end = dt.datetime.combine(first, dt.time()), dt.datetime.combine(last, dt.time()) + dt.timedelta(days=1)
    could = lived(start, end, hours, *(asked or ()))
    of_it = [one for one in could if one[0] and one[0]['from'] <= first.isoformat() and last.isoformat() <= one[0]['to']]
    return of_it if asked and of_it else could


def agreed(wheres):
    """Whether all the possible places are one, home too."""
    return bool(wheres) and all(where == wheres[0] for where in wheres)


def month(date):
    """Its first and its last day."""
    return date.replace(day=1), (date.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)


def stays_between(first, last, hours):
    days = [(day(first, stay['timezone']), day(last, stay['timezone']), stay) for stay in _stays(hours)]
    return [stay for since, until, stay in days if stay['from'] <= until and since <= stay['to']]


def location(stay, place=None):
    """What a record says of where it happened: (`location_json`)."""
    return dict(place=place or stay['place'], country=stay['country'], timezone=stay['timezone'])


def zone_at(at, hours):
    """The zone in which a moment was lived."""
    return zone((stay_at(at, hours) or dict(timezone=usual(hours)))['timezone'])


def day(at, hours):
    return at.astimezone(zone_at(at, hours)).date().isoformat()


def stamp(at, hours):
    stay = stay_at(at, hours)
    return at.astimezone(zone_at(at, hours)).strftime('%Y-%m-%d %H:%M') + (
        f" ({stay['place']})" if stay else '' if usual(hours) else ' UTC')
