"""The hour of a fact is the one of where its person was: another country has its own, and the record says where it was.
All of it is invented."""
import datetime as dt
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

import deep_recall
import harvest_dates
import local_time
import session_harvest as harvest
from tests.test_harvest_dates import CORDOBA, ITEM, answered, at, before, configured, dates, evening, records  # noqa: F401
from tests.test_harvest_recovery import mark, night, old  # noqa: F401 - fixtures
from tests.test_memoryctl_create_only_uid_update import _cli, mc  # noqa: F401 - fixture
from tests.test_session_harvest import NOW, core_profile, profile, real_pool, save_profile  # noqa: F401 - fixtures
from tests.test_sueno import nights  # noqa: F401 - fixture
from tests.test_sueno_writes import DAY, alone  # noqa: F401 - fixture

TOKYO = {'from': '2026-07-01', 'to': '2026-07-20', 'place': 'Kanazawa', 'country': 'Japan', 'timezone': 'Asia/Tokyo'}
LIMA = {'from': '2026-07-21', 'to': '2026-08-02', 'place': 'Lima', 'country': 'Peru', 'timezone': 'America/Lima'}
LIFE = dict(timezone=CORDOBA, stays=[TOKYO, LIMA])
HOURS = local_time.hours(LIFE)
THERE = dict(place='Kanazawa', country='Japan', timezone='Asia/Tokyo')


def moment(text):
    return dt.datetime.fromisoformat(text)


def asked(since='2026-07-02T00:00:00+00:00', through='2026-07-25T00:00:00+00:00'):
    return answered(since, through, stays=LIFE['stays'])


@pytest.mark.parametrize('when, said', [
    ('2026-06-30T14:59+00:00', '2026-06-30 11:59'),  # still the 30th there
    ('2026-06-30T15:00+00:00', '2026-07-01 00:00 (Kanazawa)'), ('2026-07-20T14:59+00:00', '2026-07-20 23:59 (Kanazawa)'),
    ('2026-07-20T15:00+00:00', '2026-07-20 12:00'), ('2026-07-21T05:00+00:00', '2026-07-21 00:00 (Lima)'),
    ('2026-08-03T04:59+00:00', '2026-08-02 23:59 (Lima)'), ('2026-08-03T05:00+00:00', '2026-08-03 02:00')])
def test_each_moment_is_of_where_its_person_was(when, said):
    assert local_time.stamp(moment(when), HOURS) == said and local_time.day(moment(when), HOURS) == said[:10]


def test_a_day_that_is_named_is_of_where_its_person_was():
    for day, offset in (('2026-06-30', '-03:00'), ('2026-07-01', '+09:00'), ('2026-07-20', '+09:00'), ('2026-07-21', '-05:00'),
                        ('2026-08-03', '-03:00')):
        long = answered('2026-06-01T00:00:00+00:00', '2026-09-01T00:00:00+00:00', stays=LIFE['stays'])
        found = harvest.happened(long, ITEM, f'{day} 08:00')  # an hour that on that day was of one place only
        assert found['ts'] == at(f'{day}T08:00{offset}')
    none = harvest.happened(long, ITEM, '2026-06-30 23:59')  # it was the 1st in Kanazawa already: no place had it
    assert none == dict(ts=at('2026-06-30T12:00-03:00'), precision='day', by='its conversation')


@pytest.mark.parametrize('change, says', [
    (dict(stays={}), 'list'), (dict(stays=[dict(TOKYO, timezone='Tokyo')]), 'IANA'), (dict(stays=[dict(TOKYO, to='2026-06-30')]), 'first and last'),
    (dict(stays=[dict(TOKYO, to='2026-7-20')]), 'first and last'), (dict(stays=[dict(TOKYO, to='20260720')]), 'first and last'),
    (dict(stays=[LIMA, TOKYO]), 'in order'), (dict(stays=[TOKYO, dict(LIMA, **{'from': '2026-07-20'})]), 'no day'),
    (dict(stays=[{k: v for k, v in TOKYO.items() if k != 'country'}]), 'objects'), (dict(stays=[dict(TOKYO, place=' ')]), 'text'),
    (dict(timezone=None), 'needs timezone')])
def test_stays_that_cannot_be_told_are_refused_when_the_profile_loads(core_profile, tmp_path, change, says):  # noqa: F811
    with pytest.raises(ValueError, match=says):
        harvest.load_profile(save_profile(dict(core_profile, **LIFE, **{}) | change, tmp_path))
    assert harvest.load_profile(save_profile(dict(core_profile, **LIFE), tmp_path))['stays'] == LIFE['stays']


def test_a_question_says_the_places_of_its_time_and_no_other():
    def text(since, through):
        return harvest.question('b', dict(since=since, through_at=through), HOURS)
    both = text('2026-07-15T00:00:00+00:00', '2026-07-25T00:00:00+00:00')
    assert 'since 2026-07-15 09:00 (Kanazawa) is worth' in both
    assert 'From 2026-07-01 to 2026-07-20 your person was in Kanazawa' in both and 'was in Lima' in both and '"told_later"' in both
    none = text('2026-09-15T00:00:00+00:00', '2026-09-25T00:00:00+00:00')
    assert 'Kanazawa' not in none and f'Every date and hour here is of {CORDOBA}' in none
    part = dict(person='Nic', title='T', n=1, of=1, since='2026-07-02T10:00:00+00:00', through='2026-07-03T05:00:00+00:00')
    for made in (part, dict(part, **LIFE)):
        given = harvest.file_question('b', made, text='x', hours=HOURS)
        assert 'Nic was in Kanazawa' in given and not any(f'"{key}"' in given for key in ('happened', 'told_later', 'place'))


@pytest.mark.parametrize('said, place, ts, precision, location', [
    ('2026-07-03', None, '2026-07-03T12:00+09:00', 'day', THERE), ('2026-07-03 22:00', None, '2026-07-03T22:00+09:00', 'minute', THERE),
    ('2026-07-03 22:00', 'Uozu, Japan', '2026-07-03T22:00+09:00', 'minute', dict(THERE, place='Uozu')),
    ('2026-07-03 22:00', 'Seoul, Korea', '2026-07-03T12:00-03:00', 'day', dict(place='Seoul, Korea')),  # its zone is not known
    ('2026-07-22', None, '2026-07-22T12:00-05:00', 'day', dict(THERE, place='Lima', country='Peru', timezone='America/Lima'))])
def test_what_a_conversation_says_has_the_hour_and_the_place_of_there(said, place, ts, precision, location):
    assert harvest.happened(asked(), ITEM, said, place=place) == dict(
        ts=at(ts), precision=precision, by='its conversation', location=location)


def test_what_was_told_later_is_of_when_and_where_it_happened():
    later = asked('2026-12-02T10:00:00+00:00', '2026-12-03T02:00:00+00:00')
    assert 'not of the time' in harvest.happened(later, ITEM, '2026-07-03')['why']
    told = harvest.happened(later, ITEM, '2026-07-03 08:30', later=True)
    assert told == dict(ts=at('2026-07-03T08:30+09:00'), precision='minute', by='its conversation, which told it later',
                        told=at('2026-12-03T02:00+00:00'), location=THERE)
    meta = harvest.dated(dict(reported_at=5), told)
    assert meta['reported_at'] == told['told'] and meta['evidence'] == ['event-time:by its conversation, which told it later']
    assert 'location' not in harvest.happened(later, ITEM, '2026-09-03', later=True)
    for never in ('2026-12-03', '2026-12-02 23:30', '2027-01-01'):  # after it was told, in the hours of its person
        assert 'why' in harvest.happened(later, ITEM, never, later=True)
    assert 'its day was not said' in harvest.happened(asked('2026-12-02T10:00:00+00:00', '2026-12-02T12:00:00+00:00'), ITEM, later=True)['why']


@pytest.mark.parametrize('said, place, day, location', [
    ('2026-07', None, '2026-07-15T12:00-03:00', None),  # of two stays: where is not known
    ('2026-07', 'Uozu, Japan', '2026-07-15T12:00+09:00', dict(THERE, place='Uozu')),
    ('2026-07', 'Cusco, Peru', '2026-07-21T12:00-05:00', dict(place='Cusco', country='Peru', timezone='America/Lima')),
    ('2026-07', 'Seoul, Korea', '2026-07-15T12:00-03:00', dict(place='Seoul, Korea')),
    ('2026-08', None, '2026-08-15T12:00-03:00', None), ('2026-12', None, '2026-12-01T12:00-03:00', None),
    ('2026-10', None, '2026-10-15T12:00-03:00', None)])
def test_of_a_month_only_what_is_known_is_kept(said, place, day, location):
    later = asked('2026-12-02T10:00:00+00:00', '2026-12-03T02:00:00+00:00')
    told = harvest.happened(later, ITEM, said, later=True, place=place)
    assert told == dict(ts=at(day), precision='month', by='its conversation, which told it later', told=at('2026-12-03T02:00+00:00'),
                        **(dict(location=location) if location else {}))
    for never in ('2027-01', '2026-13'):
        assert 'why' in harvest.happened(later, ITEM, never, later=True, place=place)


def test_a_month_that_is_all_of_a_stay_or_of_the_time_asked_about_is_there():
    long = dict(TOKYO, **{'from': '2026-06-10', 'to': '2026-08-19'})
    answer = dict(answered('2026-12-02T10:00:00+00:00', '2026-12-03T02:00:00+00:00'), stays=[long])
    assert harvest.happened(answer, ITEM, '2026-07', later=True)['location'] == THERE
    assert 'location' not in harvest.happened(answer, ITEM, '2026-06', later=True)
    within = harvest.happened(asked('2026-07-02T10:00:00+00:00', '2026-07-09T10:00:00+00:00'), ITEM, '2026-07')
    assert within == dict(ts=at('2026-07-09T12:00+09:00'), precision='month', by='its conversation', location=THERE)
    assert 'not of the time' in harvest.happened(asked(), ITEM, '2026-06')['why']
    assert 'no beginning' in harvest.happened(dict(asked(), since=None), ITEM, '2026-07')['why']


@pytest.mark.parametrize('precision, there', [(None, True), ('minute', True), ('hour', True), ('day', False), ('month', False),
                                              ('year', False), ('range', False)])
def test_a_record_gets_a_place_only_if_its_time_is_exact_enough(precision, there):
    ts = at('2026-07-15T12:00+09:00')
    assert bool(harvest_dates.lived_in(ts, precision, HOURS)[0]) is there


def test_nothing_is_said_of_a_place_at_home_nor_after_a_return_that_is_not_known():
    home = asked('2026-08-01T00:00:00+00:00', '2026-08-20T00:00:00+00:00')
    assert harvest.happened(home, ITEM, '2026-08-03') == dict(ts=at('2026-08-03T12:00-03:00'), precision='day', by='its conversation')


def block(**item):
    return '<harvest>' + json.dumps(dict(items=[dict(ITEM, title='T', **item)], project_updates='nothing to update')) + '</harvest>'


@pytest.mark.parametrize('said, later', [('yes', True), (True, True), ('no', None), (False, None), (None, None)])
def test_an_answer_says_that_it_was_told_later(said, later):
    [item] = harvest.parse_answer(block(told_later=said, place='Uozu, Japan'))
    assert item.get('told_later') is later and item['place'] == 'Uozu, Japan'


def test_the_record_of_a_stay_says_its_place_and_goes_to_the_memory_with_it(night):  # noqa: F811
    s = night
    stay = {'from': '2026-11-20', 'to': '2026-11-30', 'place': 'Kanazawa', 'country': 'Japan', 'timezone': 'Asia/Tokyo'}
    s.profile['stays'] = [stay]
    configured(s, CORDOBA)
    evening(s)
    s.export()
    s.by_hand()
    assert '## 2026-11-28 10:20 (Kanazawa) · Nic · [' in s.read_text
    [(text, record)] = records(s).items()
    assert json.loads(record['location_json']) == THERE and record['meta']['date_precision'] == 'minute'
    assert deep_recall.event_time(dict(record, origin=dict(source=record['meta'])), CORDOBA) == dict(
        at='2026-11-28 10:20 (Kanazawa)'.removesuffix(' (Kanazawa)'), until='2026-11-28 10:21', timezone='Asia/Tokyo', place='Kanazawa')


def test_what_was_written_before_gets_its_place_and_one_that_is_there_stays(night):  # noqa: F811
    s = night
    evening(s)
    s.export()
    s.by_hand()
    configured(s, CORDOBA)
    before(s)
    assert dates(s, apply=True)['written'] == 1  # its time, before there were stays
    s.profile['stays'] = [dict(TOKYO, **{'from': '2026-11-20', 'to': '2026-11-30'})]
    configured(s, CORDOBA)
    [(text, was)] = records(s).items()
    assert was['location_json'] is None and dates(s)['placed'] == 1
    assert dates(s, apply=True)['written'] == 1
    now = records(s)[text]
    assert json.loads(now['location_json']) == THERE and (now['event_ts'], now['meta']) == (was['event_ts'], was['meta'])
    s.profile['stays'][0]['place'] = 'Another'
    configured(s, CORDOBA)
    told = dates(s, apply=True)
    assert 'written' not in told and records(s)[text] == now


def ran(mc, *argv):  # noqa: F811
    out, err = (done := _cli(mc, *argv)).communicate()
    return SimpleNamespace(code=done.returncode, out=json.loads(out) if out.strip().startswith('{') else None, err=err)


@pytest.mark.parametrize('mode', [[], ['--create-only'], ['--once', '--metadata-json={"source_event_id": "e"}']])
def test_the_writer_takes_a_place_keeps_it_and_clears_it_only_when_told(mc, mode):  # noqa: F811
    done = ran(mc, 'add-text', '--shelf=library', '--title=T', '--raw=x', '--event-ts=5', '--location-json=' + json.dumps(THERE), *mode)
    assert done.code == 0, done.err

    def place():
        with mc.connect() as con:
            [(uid, kept)] = con.execute('SELECT record_uid, location_json FROM chapters').fetchall()
        return uid, kept and json.loads(kept)
    uid, kept = place()
    assert kept == THERE
    assert ran(mc, 'update', f'--record-uid={uid}', '--raw=y').code == 0 and place()[1] == THERE
    other = dict(THERE, place='Uozu')
    assert ran(mc, 'update', f'--record-uid={uid}', '--location-json=' + json.dumps(other)).code == 0 and place()[1] == other
    for wrong in ('[]', '{}', '{"place": ""}', '{"place": "x", "timezone": "Tokyo"}', '{"place": "x", "near": "y"}', '{"place": 5}', '{'):
        assert ran(mc, 'update', f'--record-uid={uid}', f'--location-json={wrong}').code == 2 and place()[1] == other
    assert ran(mc, 'update', f'--record-uid={uid}', '--clear-location').code == 0 and place()[1] is None


def test_a_recall_says_when_it_was_as_who_lived_it():
    when = at('2026-12-03T01:20:00+00:00')
    record = dict(event_ts=when, location_json=None, origin=dict(source=dict(date_precision='minute', event_end_ts=when + 60)))
    assert deep_recall.event_time(record) == dict(at='2026-12-03 01:20 UTC', until='2026-12-03 01:21 UTC', timezone='UTC')
    assert deep_recall.event_time(record, CORDOBA) == dict(at='2026-12-02 22:20', until='2026-12-02 22:21', timezone=CORDOBA)
    day = dict(record, origin=dict(source=dict(date_precision='day')), location_json=json.dumps(THERE))
    assert deep_recall.event_time(day, CORDOBA) == dict(at='2026-12-03', timezone='Asia/Tokyo', place='Kanazawa')
    for precision, says in (('month', '2026-12'), ('year', '2026')):
        assert deep_recall.event_time(dict(record, origin=dict(source=dict(date_precision=precision))), CORDOBA)['at'] == says
    assert deep_recall.event_time(dict(record, event_ts=None)) is None
    assert deep_recall.event_time(dict(record, location_json='{"timezone": "nowhere"}')) is None


@pytest.mark.parametrize('precision, said', [('day', '2026-07-03'), ('month', '2026-07'), ('year', '2026'), ('unknown', '2026-07-03'),
                                             ('hour', '2026-07-03 12h'), ('minute', '2026-07-03 12:00'), (None, '2026-07-03 12:00')])
def test_an_earlier_revision_is_as_exact_as_its_own_metadata(precision, said):
    """It has them as they were kept, and no origin."""
    meta = dict(date_precision=precision, event_end_ts=at('2026-07-03T13:00-03:00'))
    old = dict(event_ts=at('2026-07-03T12:00-03:00'), location_json=None, source_metadata_json=json.dumps(meta))
    now = dict(event_ts=old['event_ts'], location_json=None, origin=dict(source=meta))
    assert deep_recall.event_time(old, CORDOBA) == deep_recall.event_time(now, CORDOBA)
    assert deep_recall.event_time(old, CORDOBA)['at'] == said and 'until' in deep_recall.event_time(old, CORDOBA)


EDGE = ('2026-07-20T15:01:00+00:00', '2026-07-20T17:00:00+00:00')  # their last day in Kanazawa is over, and it is 12:01 at home


def test_at_the_edge_of_a_stay_an_hour_is_of_where_its_person_was_then():
    after = harvest.happened(asked(*EDGE), ITEM, '2026-07-20 13:10')
    assert after == dict(ts=at('2026-07-20T13:10-03:00'), precision='minute', by='its conversation')
    for said in (None, '2026-07-20', '2026-07'):  # and with no hour, nobody was in Kanazawa in the time that was asked about
        assert 'location' not in harvest.happened(asked(*EDGE), ITEM, said) and 'ts' in harvest.happened(asked(*EDGE), ITEM, said)
    day = asked('2026-07-20T00:00:00+00:00', '2026-07-20T23:00:00+00:00')  # the two 13:10 of that day are of it
    assert harvest.happened(day, ITEM, '2026-07-20 13:10') == dict(
        ts=at('2026-07-20T12:00-03:00'), precision='day', by='its conversation')
    there = harvest.happened(day, ITEM, '2026-07-20 13:10', place='Kanazawa, Japan')
    assert there == dict(ts=at('2026-07-20T13:10+09:00'), precision='minute', by='its conversation', location=THERE)


def test_the_hours_that_two_stays_share_are_of_the_one_that_is_named():
    stays = [dict(LIMA, **{'from': '2026-06-20', 'to': '2026-06-30'}), TOKYO]
    answer = answered('2026-06-30T12:00:00+00:00', '2026-06-30T20:00:00+00:00', stays=stays)
    same = moment('2026-06-30T16:00+00:00')  # 11:00 of the 30th in Lima, 01:00 of the 1st in Kanazawa
    assert local_time.stay_at(same, local_time.hours(answer)) is None
    for through in ('2026-06-30T20:00:00+00:00', '2026-07-01T20:00:00+00:00'):
        assert harvest.happened(dict(answer, through_at=through), ITEM, '2026-07-01 01:00') == dict(
            ts=int(same.timestamp()), precision='minute', by='its conversation', location=THERE)
    assert harvest.happened(answer, ITEM, '2026-06-30 11:00')['location']['place'] == 'Lima'
    both = dict(ITEM, came_from=dict(events=['e'], at=[same.isoformat()] * 2))  # its events say when, and not where
    assert harvest.happened(answer, both) == dict(ts=int(same.timestamp()), precision='minute', by='its events')


def test_an_hour_of_a_place_with_no_known_zone_is_only_its_day():
    answer = asked('2026-07-02T00:00:00+00:00', '2026-07-02T03:00:00+00:00')
    for said in ('2026-07-02 13:00', '2026-07-02'):
        found = harvest.happened(answer, ITEM, said, place='Cusco, Peru')
        assert (found['precision'], found['location']) == ('day', dict(place='Cusco, Peru'))
        assert deep_recall.event_time(dict(event_ts=found['ts'], location_json=json.dumps(found['location']),
                                           origin=dict(source=dict(date_precision='day'))), CORDOBA)['at'] == '2026-07-02'
    assert 'why' in harvest.happened(answer, ITEM, '2026-07-04 13:00', place='Cusco, Peru')


def test_what_was_told_later_was_before_and_never_after_it_was_told():
    answer = answered('2026-12-02T10:00:00+00:00', '2026-12-02T11:00:00+00:00')  # from 07:00 to 08:00
    for inside in ('2026-12-02 07:20', '2026-12-02 08:01', '2026-12-02 07:00'):
        assert 'not before' in harvest.happened(answer, ITEM, inside, later=True)['why']
    assert harvest.happened(answer, ITEM, '2026-12-02 06:59', later=True)['precision'] == 'minute'
    for said, precision in (('2026-12-02', 'day'), ('2026-12', 'month')):
        found = harvest.happened(answer, ITEM, said, later=True)
        assert found['precision'] == precision and found['ts'] < at('2026-12-02T10:00+00:00') < found['told']
        assert harvest.local_day(answer, dt.datetime.fromtimestamp(found['ts'], dt.timezone.utc).isoformat()).startswith(said)
    first = answered('2026-12-01T04:00:00+00:00', '2026-12-01T05:00:00+00:00')  # at 01:00 of the 1st
    found = harvest.happened(first, ITEM, '2026-12', later=True)
    assert at('2026-12-01T00:00-03:00') <= found['ts'] < at('2026-12-01T01:00-03:00')
    assert harvest.happened(first, ITEM)['ts'] < at('2026-12-01T05:00+00:00')  # nor is the one day asked about


@pytest.mark.parametrize('expired', [False, True])
def test_a_question_is_answered_in_the_hours_that_it_was_written_in(core_profile, expired):  # noqa: F811
    """Also when a stay is added to the profile before the answer comes, or the question had expired."""
    core_profile['timezone'] = CORDOBA
    asked_then = harvest.plan(core_profile, now=NOW)['requests'][0]
    day = dt.datetime.fromisoformat(asked_then['through_at']).astimezone(dt.timezone.utc) - dt.timedelta(minutes=5)
    core_profile['stays'] = [dict(TOKYO, **{'from': '2026-01-01', 'to': '2027-12-30'})]
    path = harvest.state_paths(core_profile)[1]
    state = harvest.load_cursors(path)
    [entry] = [one for one in state['sessions'].values() if one.get('pending_request', {}).get('request_id') == asked_then['request_id']]
    assert entry['pending_request']['hours'] == dict(timezone=CORDOBA)  # also that there was no stay
    if expired:
        entry['expired_requests'] = [dict(entry.pop('pending_request'), expired_at=NOW.isoformat())]
        path.write_text(json.dumps(state))
    local = day.astimezone(local_time.zone(CORDOBA)).strftime('%Y-%m-%d %H:%M')
    record = harvest.ingest(core_profile, asked_then['request_id'], block(happened=local), now=NOW)
    assert 'stays' not in record and record['items'][0]['when'] == dict(
        ts=int(day.replace(second=0, microsecond=0).timestamp()), precision='minute', by='its conversation')


def test_a_question_of_an_earlier_version_takes_the_hours_of_the_profile():
    assert harvest.asked_hours(dict(LIFE, being='x'), {}) == LIFE and harvest.asked_hours(LIFE, dict(hours={})) == {}


@pytest.mark.parametrize('ts, precision, perhaps', [
    ('2026-07-15T12:00-03:00', 'day', True), ('2026-07-21T12:00-03:00', 'day', True), ('2026-09-01T12:00-03:00', 'day', False),
    ('2026-07-15T12:00-03:00', 'month', True), ('2026-09-15T12:00-03:00', 'month', False)])
def test_a_day_or_a_month_of_a_stay_is_told_and_gets_no_place(ts, precision, perhaps):
    assert harvest_dates.lived_in(at(ts), precision, HOURS) == (None, perhaps)


@pytest.mark.parametrize('stay, since, through, said, later', [
    (LIMA, '2026-12-02T10:00:00+00:00', '2026-12-02T11:00:00+00:00', '2026-07-21 01:10', True),  # at home, or two hours later in Lima
    (dict(TOKYO, place='London', country='England', timezone='Europe/London'),
     '2026-07-20T23:05:00+00:00', '2026-07-20T23:50:00+00:00', None, False)])  # they had just left
def test_what_was_accepted_with_no_place_gets_none_afterwards(stay, since, through, said, later):
    """What a record keeps is its day, and not the time that was asked about, which is what said that the place is not known."""
    answer = answered(since, through, stays=[stay])
    found = harvest.happened(answer, ITEM, said, later=later)
    assert found['precision'] == 'day' and 'location' not in found
    assert harvest_dates.lived_in(found['ts'], 'day', local_time.hours(answer)) == (None, True)


LONDON = dict(TOKYO, place='London', country='England', timezone='Europe/London')
MONTEVIDEO = dict(TOKYO, place='Montevideo', country='Uruguay', timezone='America/Montevideo')  # the same hours as at home


def test_the_command_gives_no_place_to_a_day_and_lists_it_each_time(night):  # noqa: F811
    """Of the first day, of the last and of one between them, whatever side of the world the trip was to."""
    s = night
    evening(s)
    s.export()
    s.by_hand()
    configured(s, CORDOBA)
    before(s)
    dates(s, apply=True)
    [(text, was)] = records(s).items()

    def becomes(ts, precision):
        with closing(sqlite3.connect(s.db)) as con, con:
            con.execute('UPDATE chapters SET event_ts=?, source_metadata_json=?', (
                at(ts), json.dumps(dict(was['meta'], date_precision=precision))))
    for stay in (LIMA, LONDON, MONTEVIDEO):
        s.profile['stays'] = [stay]
        configured(s, CORDOBA)
        inside = '2026-07-26' if stay is LIMA else '2026-07-06'
        for date, precision in ((stay['from'], 'day'), (inside, 'day'), (stay['to'], 'day'), ('2026-07-10', 'month')):
            becomes(f'{date}T12:00-03:00', precision)
            for _ in range(2):
                told = dates(s, apply=True)
                assert 'written' not in told and [one['precision'] for one in told['look']['place']] == [precision]
                assert records(s)[text]['location_json'] is None
    becomes('2026-07-10T12:00-03:00', 'minute')  # a moment of then was there
    assert dates(s, apply=True)['written'] == 1
    there = records(s)[text]
    assert json.loads(there['location_json'])['place'] == 'Montevideo'
    becomes('2026-07-10T12:00-03:00', 'day')  # and a place that it has stays, and is not listed
    told = dates(s, apply=True)
    assert 'written' not in told and not told['look']['place'] and records(s)[text]['location_json'] == there['location_json']


def as_read(record):
    return deep_recall.event_time(dict(event_ts=record['event_ts'], location_json=record['location_json'],
                                       source_metadata_json=json.dumps(record['meta'])), CORDOBA)['at']


def undated_answer(s, since, through, stays, accepted=None):
    for path, answer in harvest.saved_answers(s.profile):  # of an ordinary question, as it was kept before
        answer.pop('recovered')
        answer.update(since=since + ':00+00:00', through_at=through + ':00+00:00')
        for item in answer['items']:
            item.pop('came_from')
            if accepted:
                item['when'] = harvest.happened(dict(answer, timezone=CORDOBA, stays=stays), item, accepted)
        path.write_text(json.dumps(answer))


@pytest.mark.parametrize('zone, since, through, kept, has', [
    ('Pacific/Auckland', '2026-06-28T15:00', '2026-07-03T12:00', True, None),  # the day that its text names
    ('Europe/London', '2026-06-30T23:05', '2026-07-01T10:00', True, None),  # the one day asked about, with no noon at home yet
    ('Europe/London', '2026-06-30T23:05', '2026-07-01T02:00', False, None),  # it was still June at home
    ('Asia/Tokyo', '2026-06-30T15:05', '2026-06-30T20:00', False, None),
    ('Pacific/Auckland', '2026-06-28T15:00', '2026-07-03T12:00', True, 'Pacific/Auckland'),  # its record says where it was
    ('Asia/Tokyo', '2026-06-30T15:05', '2026-06-30T20:00', True, 'Asia/Tokyo'),
    ('Asia/Tokyo', '2026-06-28T15:00', '2026-07-03T12:00', True, 'Pacific/Auckland'),  # also if it is not the one of the stay
    ('Asia/Tokyo', '2026-06-30T15:05', '2026-06-30T20:00', False, 'Europe/London'),
    (None, '2026-06-28T15:00', '2026-07-03T12:00', True, 'Pacific/Auckland'),  # or there is no stay
    ('Pacific/Auckland', '2026-06-28T15:00', '2026-07-03T12:00', True, '')])  # a place with no zone is read at home
def test_a_day_that_the_command_finds_is_read_as_the_same_day(night, zone, since, through, kept, has):  # noqa: F811
    s = night
    evening(s, says='Ada waited on 2026-07-01')
    s.export()
    s.by_hand()
    configured(s, CORDOBA)
    before(s)
    s.profile['stays'] = [{'from': '2026-07-01', 'to': '2026-07-20', 'place': 'Away', 'country': 'Far', 'timezone': zone}] if zone else []
    configured(s, CORDOBA)
    undated_answer(s, since, through, s.profile['stays'])
    place = None if has is None else json.dumps(dict(place='There', **(dict(timezone=has) if has else {})))
    with closing(sqlite3.connect(s.db)) as con, con:
        con.execute('UPDATE chapters SET location_json=?', (place,))
    told = [dates(s, apply=True) for _ in range(2)]
    [record] = records(s).values()
    assert record['location_json'] == place and [one.get('written') for one in told] == [1 if kept else None, None]
    assert [[one['precision'] for one in run['look']['place']] for run in told] == [['day'] if not kept or place is None else []] * 2
    assert not told[0]['look']['other'] and not told[1]['look']['other']
    if kept:
        assert as_read(record) == '2026-07-01' and record['event_ts'] <= at(through + '+00:00')
    else:
        assert record['event_ts'] is None and [list(run['unknown'].values()) for run in told] == [[1], [1]]


@pytest.mark.parametrize('since, through, accepted, by, place', [
    ('2026-07-19T12:00', '2026-07-23T12:00', None, 'event-time:by the one day that its text names', None),
    ('2026-07-21T10:00', '2026-07-21T20:00', None, 'event-time:by the one day asked about', None),
    ('2026-07-21T10:00', '2026-07-21T20:00', '2026-07-21', 'event-time:by its conversation', 'Lima')])  # its answer said it then
def test_a_day_that_the_command_finds_brings_no_place_with_it(night, since, through, accepted, by, place):  # noqa: F811
    s = night
    evening(s, says='Ada waited on 2026-07-21')
    s.export()
    s.by_hand()
    configured(s, CORDOBA)
    before(s)
    s.profile['stays'] = [LIMA]
    configured(s, CORDOBA)
    undated_answer(s, since, through, [LIMA], accepted)
    told = [dates(s, apply=True) for _ in range(2)]
    [record] = records(s).values()
    assert [one.get('written') for one in told] == [1, None] and record['meta']['date_precision'] == 'day'
    assert by in record['meta']['evidence'] and as_read(record) == '2026-07-21'
    assert (json.loads(record['location_json'])['place'] if record['location_json'] else None) == place
    assert [[one['precision'] for one in run['look']['place']] for run in told] == [[] if place else ['day']] * 2


NEW_YORK = {'from': '2026-03-01', 'to': '2026-11-10', 'place': 'New York', 'country': 'United States', 'timezone': 'America/New_York'}


@pytest.mark.parametrize('since, through, said, expected', [
    ('2026-03-08T06:00', '2026-03-08T09:00', '2026-03-08 02:15', ('day', None)),  # the clocks skipped it
    ('2026-03-08T06:00', '2026-03-08T09:00', '2026-03-08 03:15', ('minute', '2026-03-08T07:15+00:00')),
    ('2026-11-01T06:10', '2026-11-01T06:20', '2026-11-01 01:15', ('minute', '2026-11-01T06:15+00:00')),  # the second one
    ('2026-11-01T05:10', '2026-11-01T05:20', '2026-11-01 01:15', ('minute', '2026-11-01T05:15+00:00')),
    ('2026-11-01T06:10', '2026-11-01T06:20', '2026-11-01 01:59', None),  # neither of them is of that time
    ('2026-11-01T05:00', '2026-11-01T07:00', '2026-11-01 01:15', ('day', None))])  # any of the two
def test_a_minute_is_one_that_the_clock_had_in_the_time_that_was_asked_about(since, through, said, expected):
    answer = answered(since + ':00+00:00', through + ':00+00:00', stays=[NEW_YORK])
    found = harvest.happened(answer, ITEM, said)
    if expected is None:
        assert 'not of the time' in found['why']
        return
    precision, when = expected
    assert found['precision'] == precision and found['location']['place'] == 'New York'
    assert local_time.stamp(dt.datetime.fromtimestamp(found['ts'], dt.timezone.utc), local_time.hours(answer)).startswith(said[:10])
    assert when is None or found['ts'] == at(when)


def test_a_day_of_a_place_that_had_not_begun_there_is_not_taken():
    answer = answered('2026-07-21T04:00:00+00:00', '2026-07-21T04:20:00+00:00', stays=[LIMA])  # in Lima it began at 05:00
    for later in (False, True):
        assert 'why' in harvest.happened(answer, ITEM, '2026-07-21', later=later, place='Lima, Peru')


@pytest.mark.parametrize('said', ['9999-12', '9999-12-31', '0001-01-01', '0001-01'])
def test_a_date_at_the_end_of_the_calendar_cannot_be_read(said):
    assert 'cannot be read' in harvest.happened(asked(), ITEM, said, later=True)['why']


def test_a_record_that_was_corrected_gets_the_place_of_its_own_time(night):  # noqa: F811
    s = night
    evening(s)
    s.export()
    s.by_hand()
    configured(s, CORDOBA)
    before(s)
    dates(s, apply=True)
    with closing(sqlite3.connect(s.db)) as con, con:  # it was of December, and its answer says November
        con.execute('UPDATE chapters SET event_ts=?', (at('2026-12-03T12:00-05:00'),))
    s.profile['stays'] = [dict(TOKYO, **{'from': '2026-11-20', 'to': '2026-11-30'}),
                          dict(LIMA, **{'from': '2026-12-01', 'to': '2026-12-09'})]
    configured(s, CORDOBA)
    assert dates(s, apply=True)['written'] == 1
    [record] = records(s).values()
    assert json.loads(record['location_json'])['place'] == 'Lima' and record['event_ts'] == at('2026-12-03T12:00-05:00')
