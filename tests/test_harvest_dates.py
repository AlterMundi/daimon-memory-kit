"""The time of what a sleep writes: when it happened, in the hours of who lived it, and never when it was harvested."""
import datetime as dt
import hashlib
import json
import sqlite3
import subprocess
from contextlib import closing
from types import SimpleNamespace

import pytest

import codex_projection
import harvest_dates
import harvest_recovery as recovery
import harvest_sueno
import local_time
import session_harvest as harvest
import source_selection
from tests.test_harvest_recovery import mark, night, old  # noqa: F401 - fixtures
from tests.test_session_harvest import NOW, core_profile, profile, real_pool, save_profile  # noqa: F401 - fixtures
from tests.test_sueno import nights  # noqa: F401 - fixture
from tests.test_sueno_writes import DAY, alone  # noqa: F401 - fixture

CORDOBA = 'America/Argentina/Cordoba'
ITEM = dict(kind='lesson', destination='dmk', text='One waits', why_durable='w')


def at(text):
    return int(dt.datetime.fromisoformat(text).timestamp())


def answered(since, through, zone=CORDOBA, **more):
    return dict(since=since, through_at=through, timezone=zone, **more)


@pytest.mark.parametrize('said, ts, precision', [
    ('2026-12-02', '2026-12-02T12:00-03:00', 'day'), ('2026-12-02 22:20', '2026-12-02T22:20-03:00', 'minute'),
    ('2026-12-03T01:00', '2026-12-03T01:00-03:00', 'minute')])
def test_what_a_conversation_says_is_of_the_hours_of_its_person(said, ts, precision):
    asked = answered('2026-12-02T10:00:00+00:00', '2026-12-03T05:00:00+00:00')
    assert harvest.happened(asked, ITEM, said) == dict(ts=at(ts), precision=precision, by='its conversation')


@pytest.mark.parametrize('said, why', [
    ('2026-11-30', 'not of the time'), ('2026-12-04', 'not of the time'), ('2026-12-03 03:00', 'not of the time'),
    ('2026-13-40', 'cannot be read'), ('yesterday', 'cannot be read'), (None, 'nothing says it')])
def test_what_is_not_known_is_said_and_is_not_the_time_of_the_harvest(said, why):
    found = harvest.happened(answered('2026-12-02T10:00:00+00:00', '2026-12-03T05:00:00+00:00'), ITEM, said)
    assert why in found['why'] and 'ts' not in found
    meta = harvest.dated(dict(evidence=['a', 'event-time:by another']), found)
    assert meta['date_precision'] == 'unknown' and meta['evidence'] == ['a', f"event-time:not known, {found['why']}"]


@pytest.mark.parametrize('said, taken', [
    ('2026-12-31 23:59', True), ('2027-01-01 00:00', False), ('2026-12-30 10:00', True), ('2026-12-30 09:59', False)])
def test_a_minute_is_taken_only_if_part_of_it_was_asked_about(said, taken):
    asked = answered('2026-12-30T10:00:30-03:00', '2026-12-31T23:59:59-03:00')
    assert ('ts' in harvest.happened(asked, ITEM, said)) is taken


@pytest.mark.parametrize('came', [None, dict(events=[]), dict(events=['e1'])])
def test_who_reads_a_text_does_not_say_when_it_happened(came):
    """Also when a mark that it cites has no hour."""
    asked = answered('2026-12-29T10:00:00+00:00', '2027-01-01T05:00:00+00:00', recovered=dict(title='T'))
    item = dict(ITEM, **(dict(came_from=came) if came else {}))
    assert 'ts' not in harvest.happened(asked, item, '2026-12-31 23:45')


@pytest.mark.parametrize('order', [(None, 5000), (5000, None), (5000, 5000)])
def test_an_event_that_is_in_two_cores_says_nothing_also_if_one_has_no_hour(tmp_path, monkeypatch, order):
    entries = []
    for n, hour in enumerate(order):
        folder = tmp_path / f'core{n}'
        folder.mkdir()
        with closing(sqlite3.connect(folder / 'core.sqlite')) as con, con:
            con.execute('CREATE TABLE docs(kind TEXT, id TEXT, body TEXT)')
            con.execute("INSERT INTO docs VALUES('turn', 't1', ?)", (json.dumps(dict(state=dict(at=hour) if hour else {})),))
        entries.append(folder / 'entry.json')
        entries[-1].write_text(json.dumps(dict(dir=str(folder))))
    monkeypatch.setattr(harvest, 'named_entries', lambda profile: [(None, one, None) for one in entries])
    monkeypatch.setattr(harvest, 'entry_file', lambda spec: spec)
    monkeypatch.setattr(harvest, 'open_core_readonly', sqlite3.connect)
    assert recovery.event_times({}, {}, ['t1']) == {}
    with_hour = entries[order.index(5000)]
    assert recovery.event_times({}, {}, ['t1'], str(with_hour)) == {'t1': dt.datetime.fromtimestamp(5, dt.timezone.utc)}


def test_a_time_that_is_all_of_one_day_gives_it():
    """Of one day there, and of two in UTC."""
    one = '2026-12-02T12:00:00+00:00', '2026-12-03T02:30:00+00:00'
    assert harvest.happened(answered(*one), ITEM) == dict(ts=at('2026-12-02T12:00-03:00'), precision='day', by='the one day asked about')
    assert 'why' in harvest.happened(answered(*one, zone=None), ITEM)


def test_a_zone_that_is_not_one_is_refused_when_the_profile_loads(core_profile, tmp_path):  # noqa: F811
    core_profile['timezone'] = 'Cordoba'
    with pytest.raises(ValueError, match='IANA'):
        harvest.load_profile(save_profile(core_profile, tmp_path))
    assert local_time.day(dt.datetime(2026, 12, 3, 1, tzinfo=dt.timezone.utc), CORDOBA) == '2026-12-02'


def test_a_question_says_its_hours_and_asks_when_it_happened():
    asked = dict(since='2026-12-03T01:20:00+00:00', through_at='2026-12-03T03:00:00+00:00', earlier=dict(count=2, until='2026-12-03T02:00:00+00:00'))
    text = harvest.question('b', asked, CORDOBA)
    assert 'since 2026-12-02 22:20 is worth' in text and 'the last one of 2026-12-02 23:00, were' in text
    assert f'Every date and hour here is of {CORDOBA}' in text and '"happened"' in text
    assert 'since 2026-12-03 01:20 UTC is worth' in harvest.question('b', asked)


def configured(s, zone):
    s.profile['timezone'] = zone
    s.profile_path.write_text(json.dumps(s.profile))


def records(s):
    with closing(sqlite3.connect(s.db)) as con:
        con.row_factory = sqlite3.Row
        return {row['raw'].split('\n\n')[0]: dict(row, meta=json.loads(row['source_metadata_json'])) for row in con.execute('SELECT * FROM chapters')}


EVENING = dt.datetime(2026, 11, 28, 1, 20, tzinfo=dt.timezone.utc)  # 22:20 of the 27th


def evening(s, *, says='Ada waited on 27 de noviembre'):
    s.old.message(7, 'the evening', EVENING, answer='the answer')

    def reader(text):
        s.read_text = text
        marks = [mark(text, 'the evening'), mark(text, 'the answer')]
        return f'<harvest>{json.dumps(dict(items=[dict(ITEM, text=says, **{"from": marks})]))}</harvest>'
    s.reader = reader


def test_what_is_recovered_has_the_hours_of_its_own_events(night):  # noqa: F811
    s = night
    configured(s, CORDOBA)
    evening(s)
    s.export()
    s.by_hand()
    assert '## 2026-11-27 22:20 · Nic · [' in s.read_text and f'Every date and hour here is of {CORDOBA}' in s.read_text
    assert '"happened"' not in s.read_text  # its events say it, and no model has to
    [record] = records(s).values()
    assert record['event_ts'] == EVENING.timestamp() and record['meta']['event_end_ts'] == EVENING.timestamp() + 60
    assert record['meta']['date_precision'] == 'minute' and 'event-time:by its events' in record['meta']['evidence']


def test_a_part_that_was_made_before_gets_its_hours_from_the_store(night, monkeypatch):  # noqa: F811
    s = night
    evening(s)
    s.export()
    path = recovery.folder(s.profile) / 'recovery.json'
    state = json.loads(path.read_text())
    for part in state['parts']:
        for one in part['marks'].values():
            del one['at']
    path.write_text(json.dumps(state))
    configured(s, CORDOBA)
    real = recovery.event_times
    monkeypatch.setattr(recovery, 'event_times', lambda cfg, *args: real(dict(cfg, gateway_db=str(s.old.path)), *args))
    s.by_hand()
    assert '## 2026-11-28 01:20 UTC · Nic' in s.read_text and 'The hours of its headings are UTC' in s.read_text
    [record] = records(s).values()
    assert record['event_ts'] == EVENING.timestamp()


def before(s):
    """The memory and the answers as an earlier version left them."""
    with closing(sqlite3.connect(s.db)) as con, con:
        for uid, meta in con.execute('SELECT record_uid, source_metadata_json FROM chapters').fetchall():
            meta = {k: v for k, v in json.loads(meta).items() if k not in ('date_precision', 'event_end_ts')}
            meta['evidence'] = [one for one in meta['evidence'] if not one.startswith('event-time:')]
            con.execute('UPDATE chapters SET event_ts=NULL, source_metadata_json=? WHERE record_uid=?', (json.dumps(meta), uid))
    for path, answer in harvest.saved_answers(s.profile):
        for item in answer['items']:
            item.pop('when', None)
            item.get('came_from', {}).pop('at', None)
        path.write_text(json.dumps(answer))


def dates(s, **how):
    cfg = dict(harvest_sueno.load(s.cfg)[0], gateway_db=str(s.old.path))
    return harvest_dates.run(cfg, harvest.load_profile(str(s.profile_path)), **how)


def test_what_was_written_before_gets_its_time_once_and_keeps_the_rest(night):  # noqa: F811
    s = night
    evening(s, says='Ada waited on 2026-11-28')
    s.export()
    s.by_hand()
    configured(s, CORDOBA)
    before(s)
    [(text, was)] = records(s).items()
    told = dates(s)
    assert told['by_minute'] == 1 and 'written' not in told and records(s)[text] == was  # only looked at
    [strange] = told['look']['utc']
    assert strange['text_says'] == ['2026-11-28'] and strange['events'] == ['2026-11-27']
    assert dates(s, apply=True)['written'] == 1
    now = records(s)[text]
    assert now['event_ts'] == EVENING.timestamp() and now['revision'] == was['revision'] + 1 and now['raw'] == was['raw']
    assert {k: v for k, v in now['meta'].items() if k in was['meta'] and k != 'evidence'} == {k: v for k, v in was['meta'].items() if k != 'evidence'}
    assert now['meta']['evidence'] == [*was['meta']['evidence'], 'event-time:by its events']
    again = dates(s, apply=True)
    assert again['had_it'] == 1 and 'written' not in again and records(s)[text] == now and again['look']['utc'] == [strange]


def test_one_that_was_revised_meanwhile_is_left_as_it_is(night):  # noqa: F811
    s = night
    evening(s)
    s.export()
    s.by_hand()
    before(s)

    def runner(argv, **how):
        with closing(sqlite3.connect(s.db)) as con, con:
            con.execute('UPDATE chapters SET revision=revision+1, event_ts=5')
        return subprocess.run(argv, **how)
    told = dates(s, apply=True, runner=runner)
    assert len(told['failed']) == 1 and [one['event_ts'] for one in records(s).values()] == [5]


def message(n, hour, text='x', **more):
    """A message as the capture kept it: its line, and how it is given to choose from."""
    line = json.dumps(dict({} if hour is None else dict(timestamp=hour), payload=dict(text=text))).encode() + b'\n'
    return line, dict(id=f't:forward:1:{n}:{hashlib.sha256(line).hexdigest()}', content=text, channel='human_message',
                      received_at='2026-12-01T00:00:00Z', originating_body='codex:x', **more)


ONE, TWO = message(1, '2026-10-17T01:10:00.500Z'), message(2, '2026-10-17T01:12:00Z')
OTHER = message(3, '2026-10-20T01:12:00Z', 'of another record')
MENTIONS = message(4, '2026-10-17T01:12:00Z', f"it says {OTHER[1]['id']} and source {OTHER[1]['id']}; received")


def captured(s, *chosen, kept=(ONE, TWO, OTHER, MENTIONS), memory=None, reuse=False, event_ts=None, raw=None):
    """A record of the capture of before the sleep, made by what made them, with the artifact that keeps its messages."""
    canon = [dict(id=7, revision=1, raw=memory)] if memory else []
    refs = [one['id'] for _, one in chosen or (ONE, TWO)] + ['memory:7'] * bool(memory)
    choice = source_selection.source_decision(dict(records=[dict(title='x', source_ids=refs)]), [one for _, one in chosen or (ONE, TWO)],
                                              canon, reuse_source_envelopes=reuse)
    bundle = codex_projection.learning_bundle(
        {'proposal.json': b'{}', 'sources/c.jsonl': b''.join(line for line, _ in kept)}, source_instance='i', subject='s', source_event_id='e')
    meta = dict(source_event_id='portable-batch:' + 'a' * 64, evidence=['artifact:sha256:' + bundle['artifact_id']])
    with closing(sqlite3.connect(s.db)) as con, con:
        con.execute('CREATE TABLE IF NOT EXISTS native_learning_artifacts(artifact_id TEXT PRIMARY KEY, envelope_json TEXT)')
        con.execute('INSERT INTO native_learning_artifacts VALUES(?,?)', (bundle['artifact_id'], json.dumps(bundle)))
    owner = harvest.pool_owner(s.profile)
    command, _ = harvest.writer_command(s.profile['routing']['dmk'])
    subprocess.run([*command, 'add-text', '--shelf', 'library', '--title', 'x', '--raw', raw or choice['records'][0]['raw'],
                    '--metadata-json', json.dumps(meta), *([f'--event-ts={event_ts}'] if event_ts else [])],
                   check=True, capture_output=True, env=harvest.pool_env(owner))
    return choice['records'][0]['raw']


def the_captured(s):
    [one] = [one for one in records(s).values() if one['meta'].get('source_event_id', '').startswith('portable-batch')]
    return one


@pytest.mark.parametrize('chosen', [(ONE, TWO), (TWO, ONE)])
def test_a_record_of_the_capture_gets_the_hours_of_the_messages_that_it_quotes(night, chosen):  # noqa: F811
    s = night
    captured(s, *chosen)
    assert dates(s)['by_minute'] == 1 and the_captured(s)['event_ts'] is None
    told = dates(s, apply=True)
    assert told.get('written') == 1, told['failed']
    now = the_captured(s)
    assert (now['event_ts'], now['meta']['event_end_ts']) == (at('2026-10-17T01:10:00+00:00'), at('2026-10-17T01:12:00+00:00'))
    assert now['meta']['date_precision'] == 'minute' and now['meta']['evidence'][-1] == 'event-time:by the messages that it quotes'
    assert dates(s, apply=True)['had_it'] == 1


def test_a_message_that_another_mentions_is_not_quoted(night):  # noqa: F811
    captured(night, MENTIONS)
    assert dates(night, apply=True)['written'] == 1
    now = the_captured(night)
    assert now['event_ts'] == at('2026-10-17T01:12:00+00:00') and 'event_end_ts' not in now['meta']


NONE, SOME = 'its messages are not kept with their hours', 'only some of its messages are kept with their hours'


@pytest.mark.parametrize('chosen, kept, why', [
    ((ONE, TWO), (), NONE), ((ONE, TWO), (TWO,), SOME),
    *(((one,), (one,), NONE) for one in (message(1, None), message(1, '2027-01-01'), message(1, '2027-01-01T10:00'), message(1, 5))),
    ((message(1, '2027-01-01'), TWO), (message(1, '2027-01-01'), TWO), SOME)])
def test_without_the_hour_of_every_message_it_stays_without_its_time(night, chosen, kept, why):  # noqa: F811
    captured(night, *chosen, kept=kept)
    for _ in range(2):
        told = dates(night, apply=True)
        assert told['unknown'] == {why: 1} and 'written' not in told and the_captured(night)['event_ts'] is None


@pytest.mark.parametrize('reuse', [False, True])
@pytest.mark.parametrize('here', [False, True])
def test_the_messages_of_a_memory_that_it_took_in_count_too(night, reuse, here):  # noqa: F811
    before = source_selection.source_decision(dict(records=[dict(title='x', source_ids=[ONE[1]['id']])]), [ONE[1]], [])['records'][0]['raw']
    captured(night, TWO, kept=(ONE, TWO) if here else (TWO,), memory=before, reuse=reuse)
    told = dates(night, apply=True)
    assert the_captured(night)['event_ts'] == (at('2026-10-17T01:10:00+00:00') if here else None)
    assert here or told['unknown'] == {SOME: 1}


def test_what_is_not_only_quotes_stays_without_its_time(night):  # noqa: F811
    captured(night, ONE, memory='a note of before, by hand')
    assert dates(night, apply=True)['unknown'] == {'not all of it is messages that it quotes': 1}


@pytest.mark.parametrize('text, days', [
    ('Nic (22/12/2026): the river is theirs', ['2026-12-22']), ('We meet on 2026-12-17, he said on 2026-12-09', ['2026-12-09', '2026-12-17']),
    ('the river, on 22/12', None), ('the river', None)])
def test_the_date_that_its_text_names_is_listed_and_never_taken(night, monkeypatch, text, days):  # noqa: F811
    evening(night, says=text)
    night.export()
    night.by_hand()
    configured(night, CORDOBA)
    before(night)
    monkeypatch.setattr(recovery, 'event_times', lambda *_: {})
    [record], why = records(night).values(), 'the hours of its events are not kept'
    for _ in range(2):
        told = dates(night, apply=True)
        assert told['unknown'] == {why: 1} and 'written' not in told and list(records(night).values()) == [record]
        assert told['look']['unknown'] == (
            [dict(record_uid=record['record_uid'], title=record['title'], why=why, text_says=days)] if days else [])


def test_the_date_of_one_without_its_answer_or_with_half_of_its_messages_is_listed_too(night):  # noqa: F811
    evening(night, says='the river, on 2026-10-17')
    night.export()
    night.by_hand()
    configured(night, CORDOBA)
    before(night)
    for path, _ in harvest.saved_answers(night.profile):
        path.unlink()
    captured(night, kept=(), memory='the bridge, on 2026-10-18')
    told = dates(night, apply=True)
    assert 'written' not in told and sum(told['unknown'].values()) == 2
    days = [one['text_says'] for one in told['look']['unknown']]  # when its messages were captured is no date of its text
    assert days == [['2026-10-17'], ['2026-10-18']]


def test_an_hour_of_no_zone_and_an_artifact_that_is_nothing_say_nothing(night):  # noqa: F811
    assert harvest_dates.HOUR.fullmatch('2026-10-17T01:10:00-03:59') and not harvest_dates.HOUR.fullmatch('2026-10-17T01:10:00-03:60')
    captured(night)
    with closing(sqlite3.connect(night.db)) as con, con:
        con.execute("UPDATE native_learning_artifacts SET envelope_json='null'")
    assert dates(night, apply=True)['unknown'] == {'its messages are not kept with their hours': 1}


def test_an_artifact_that_was_changed_says_nothing(night):  # noqa: F811
    captured(night)
    with closing(sqlite3.connect(night.db)) as con, con:
        con.execute("UPDATE native_learning_artifacts SET envelope_json=replace(envelope_json, '\"subject\": \"s\"', '\"subject\": \"z\"')")
    assert dates(night, apply=True)['unknown'] == {NONE: 1}


@pytest.mark.parametrize('zone, listed', [(CORDOBA, ['2026-10-17']), ('Asia/Tokyo', []), (None, [])])
def test_the_midnight_of_utc_is_listed_where_it_is_another_day(night, zone, listed):  # noqa: F811
    captured(night, event_ts=at('2026-10-17T00:00:00+00:00'))
    configured(night, zone)
    told = dates(night, apply=True)
    assert [one['day_in_utc'] for one in told['look']['midnight']] == listed
    assert the_captured(night)['event_ts'] == at('2026-10-17T00:00:00+00:00')


@pytest.mark.parametrize('text, days', [
    ('el 3 de diciembre de 2026 y el 4 de enero', ['2026-01-04', '2026-12-03']), ('16/12/2026', ['2026-12-16']),
    ('On December 3, 2026, and 5 may', ['2026-05-05', '2026-12-03']), ('2026-12-05', ['2026-12-05']),
    ('version 3.4, 31 de febrero, 12026-12-051', [])])
def test_the_days_that_a_text_names(text, days):
    assert sorted(map(str, harvest_dates.days_named(text, 2026))) == days


def test_the_one_day_of_a_text_is_taken_only_inside_what_was_asked():
    asked = answered('2026-12-14T10:00:00+00:00', '2026-12-18T05:00:00+00:00')

    def when(text):
        return harvest_dates.when(asked, ITEM, {}, dict(timezone=CORDOBA), text, CORDOBA)
    assert when('el 16/12/2026') == dict(ts=at('2026-12-16T12:00-03:00'), precision='day', by='the one day that its text names')
    assert all('why' in when(text) for text in ('el 16/12/2026 y el 17/12/2026', 'el 3 de agosto de 2011', 'nada'))


def test_an_answer_that_was_accepted_without_its_time_keeps_why():
    """Its text names one day of what was asked about, and it is of something that was going to happen."""
    asked = answered('2026-12-28T10:00:00+00:00', '2027-01-02T05:00:00+00:00')
    why = harvest.happened(asked, ITEM, '2028-01-05')
    item, text = dict(ITEM, when=why), 'the appointment of 2026-12-31'
    assert harvest_dates.when(asked, item, {}, dict(timezone=CORDOBA), text, CORDOBA) == why
    assert 'ts' in harvest_dates.when(asked, ITEM, {}, dict(timezone=CORDOBA), text, CORDOBA)  # an answer of before kept nothing
    item['came_from'] = dict(events=['t1'])
    hour = dt.datetime.fromtimestamp(5, dt.timezone.utc)
    assert harvest_dates.when(asked, item, {(None, 't1'): hour}, dict(timezone=CORDOBA), text, CORDOBA)['ts'] == 5  # its own event says it now


def test_a_text_says_the_zone_that_it_was_written_in():
    part = dict(person='Nic', title='T', n=1, of=1, since='2026-12-02T10:00:00+00:00', through='2026-12-03T05:00:00+00:00')
    for there, here, said in ((CORDOBA, 'Asia/Tokyo', f'headings are {CORDOBA}'), (CORDOBA, None, f'Its hours are {CORDOBA}.'),
                              (None, CORDOBA, 'headings are UTC'), (None, None, 'Its hours are UTC.')):
        text = harvest.file_question('b', dict(part, timezone=there) if there else part, text='x', hours=here)
        assert said in text


def test_the_same_story_told_again_in_other_words_is_a_possible_duplicate():
    """The one that an earlier share of 0.6 let in: 27 words of 64."""
    mine, theirs = (' '.join(f'word{n}' for n in range(*those)) for those in ((0, 37), (10, 64)))

    def runner(argv, **how):
        assert not any(part.startswith('--shelf') for part in argv)  # it was on another one
        return SimpleNamespace(stdout=json.dumps([dict(record_uid='u', raw=theirs, source_metadata_json='{}')]))
    effect = dict(text=mine, command=[], shelf='library', event_id='e', database='/nowhere/library.db')
    assert harvest.possible_duplicate(effect, runner) == 'u'
    assert harvest.possible_duplicate(dict(effect, text=' '.join(f'word{n}' for n in range(0, 30))), runner) is None
