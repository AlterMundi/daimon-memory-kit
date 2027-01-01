"""The hours of a being's person: `timezone` in its harvest profile, a name of the IANA database.

Everything is kept in UTC. What a model reads or writes, and what a person reads, is in this zone: a day that was written in
UTC is another day for who lived it in the evening. Without the key the hours are UTC, and say so.
"""
import datetime as dt
import zoneinfo


def zone(name):
    if name is None:
        return dt.timezone.utc
    try:
        if not isinstance(name, str):
            raise ValueError(name)
        return zoneinfo.ZoneInfo(name)
    except (ValueError, OSError, zoneinfo.ZoneInfoNotFoundError):
        raise ValueError(f'timezone {name!r} is not a name of the IANA database, as America/Argentina/Cordoba') from None


def day(at, name):
    return at.astimezone(zone(name)).date().isoformat()


def stamp(at, name):
    return at.astimezone(zone(name)).strftime('%Y-%m-%d %H:%M') + ('' if name else ' UTC')


def noon(date, name):
    """What is kept of a day with no hour: its noon there, which is of that same day almost everywhere."""
    return dt.datetime.combine(date, dt.time(12), zone(name))
