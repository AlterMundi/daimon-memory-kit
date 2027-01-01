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


def stay_at(at, hours):
    """The stay in which a moment was lived, by the days of there, or None."""
    return next((stay for stay in _stays(hours)
                 if stay['from'] <= at.astimezone(zone(stay['timezone'])).date().isoformat() <= stay['to']), None)


def stay_of(first, last, hours):
    """The stay that has all the days between two dates, or None: part of them in it does not say that it was there."""
    return next((stay for stay in _stays(hours) if stay['from'] <= first.isoformat() and last.isoformat() <= stay['to']), None)


def stays_on(first, last, hours):
    """The stays with any of the days between two dates."""
    return [stay for stay in _stays(hours) if stay['from'] <= last.isoformat() and first.isoformat() <= stay['to']]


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


def zone_on(date, hours):
    """The zone of a day that somebody names."""
    return zone(next((stay['timezone'] for stay in _stays(hours) if stay['from'] <= date.isoformat() <= stay['to']), usual(hours)))


def day(at, hours):
    return at.astimezone(zone_at(at, hours)).date().isoformat()


def stamp(at, hours):
    stay = stay_at(at, hours)
    return at.astimezone(zone_at(at, hours)).strftime('%Y-%m-%d %H:%M') + (
        f" ({stay['place']})" if stay else '' if usual(hours) else ' UTC')


def moment(date, time, hours):
    """When an hour of a day was, in the hours of where its person was that day."""
    return dt.datetime.combine(date, time, zone_on(date, hours))


def noon(date, hours):
    """What is kept of a day with no hour: its noon there, which is of that same day almost everywhere."""
    return moment(date, dt.time(12), hours)
