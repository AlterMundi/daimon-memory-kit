"""The hour of a fact is the one of where its person was: another country has its own, and the record says where it was.
All of it is invented."""
import datetime as dt
import json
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
        assert local_time.noon(dt.date.fromisoformat(day), HOURS) == moment(f'{day}T12:00{offset}')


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
    ('2026-07-03 22:00', 'Seoul, Korea', '2026-07-03T12:00+09:00', 'day', dict(place='Seoul, Korea')),  # its zone is not known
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
    ('2026-07', None, '2026-07-15T12:00+09:00', None),  # of two stays: where is not known
    ('2026-07', 'Uozu, Japan', '2026-07-15T12:00+09:00', dict(THERE, place='Uozu')),
    ('2026-07', 'Cusco, Peru', '2026-07-21T12:00-05:00', dict(place='Cusco', country='Peru', timezone='America/Lima')),
    ('2026-07', 'Seoul, Korea', '2026-07-15T12:00+09:00', dict(place='Seoul, Korea')),
    ('2026-08', None, '2026-08-15T12:00-03:00', None), ('2026-12', None, '2026-12-02T12:00-03:00', None),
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


@pytest.mark.parametrize('precision, there', [(None, True), ('minute', True), ('hour', True), ('day', True), ('month', False),
                                              ('year', False), ('range', False)])
def test_a_record_gets_a_place_only_if_its_time_is_exact_enough(precision, there):
    ts = at('2026-07-15T12:00+09:00')
    assert bool(harvest_dates.lived_in(ts, precision, HOURS)) is there
    whole = local_time.hours(dict(timezone=CORDOBA, stays=[dict(TOKYO, to='2026-07-31')]))
    assert bool(harvest_dates.lived_in(ts, precision, whole)) is (there or precision == 'month')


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
