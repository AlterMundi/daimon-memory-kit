#!/usr/bin/env python3
"""The one report of a being's day: what its sleeps, its skills, its other bodies, the tribe and the backup did, in one message.

  daily_report.py show   --config sueno.json [--day D]   the report as it would be now; it sends and keeps nothing
  daily_report.py status --config sueno.json             what was sent, and how it went

Only the silence watcher sends it (`send_due`), once a day, when the day of DMK closes or when nothing more is waited for. It has
no model. It wakes a turn of the being only when there is something to judge. Documented in docs/daily-report.md.
"""
import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import day_close  # noqa: E402
import local_time  # noqa: E402
import sueno_watch  # noqa: E402
from sueno_watch import iso_time, now, read_json, write_json  # noqa: E402

MODULE = 'daily_report'  # the name that the being's core knows it by
CUT = dt.timedelta(hours=27)  # 03:00 UTC of the next date: what is known then is sent, and nothing more is waited for
DAYS = 14    # that the record and the texts are kept
MARGIN = dt.timedelta(days=1)  # what is kept with the hour of before is still found
TITLES = 3   # of what was learned, for each Topic: the rest is counted, and is whole in the report of the night
OTHERS = 12  # lines of a sleep that are not of what it learned
LINE = 300   # characters of each

WORDS = dict(
    en=dict(
        date='%Y-%m-%d', title='Report of the day, {day}', closed='The day closed at {at}.', open='The day did not close.',
        tried='The try {when} did not close it: {why}.', when=dict(sleep='after the sleep', latest='of the latest hour',
                                                                   by_hand='by hand'),
        why=dict(not_started='it could not be started', unknown='nobody knows whether it started', cut='it was cut',
                 going='it goes on, and what it does is told tomorrow'),
        no_try='No try to close it could begin.', late='Of {day}, whose report was sent before this ended:',
        stop='The sleeps are stopped (STOP), until somebody takes it away.',
        before='The report of {day} was not received for certain ({why}). It was not sent again.',
        sending=dict(unknown='it is not known whether it arrived', refused='the conversation did not take it'),
        sleep='**Sleep.**', slept='One ended at {at}.', none='There was none.',
        going='One is still in progress: it is told tomorrow.',
        ended=dict(interrupted='One was interrupted at {at}, because you came back.', stopped='One was stopped at {at}.'),
        unread='Its report could not be read ({why}).', half='Its report was not written whole: something may be missing.',
        learned='New in the memory: {n}.', nothing='Nothing new in the memory.',
        kept='Kept apart from the memory (project notes and proposals): {n}.', more='and {n} more',
        not_asked='Topics with something that was not asked yet: {n}.', not_applied='Not written yet: {n}.',
        old_parts='Parts of old conversations still to be read: {n}.',
        others='And {n} more lines.',
        aside='Set aside for another one that tells the same, until one of the two changed: {n}. Searches give both again, '
              'until you read them once more: {titles}.',
        aside_unread='It could not be read which of the records set aside wait to be read again ({why}).',
        skills='**Skills.**', skill_states=dict(
            compared='Compared.', not_compared='Not compared this day.', begun='The comparison was cut.',
            not_seen='The repository could not be seen.', failed='The comparison failed.', unknown='It could not be read.'),
        left='To decide: {names}.', perhaps='It could not be checked whether these are decided: {names}.',
        nothing_left='Nothing to decide.',
        we='**The other bodies (/we).**', we_states=dict(
            whole='The exchange was whole.', not_whole='It was not whole. Missing: {missing}.', failed='The exchange failed.',
            not_run='The exchange did not run.', unknown='What the exchange did could not be read.',
            no_other_bodies='There are no others.', none='It was not reached.', going='It has not ended: it is told tomorrow.',
            unsure='It is not known whether it ran.'),
        tribe='**The tribe.**', tribe_states=dict(
            whole='What others share was read.', not_whole='Not all that others share could be read.',
            no_automatic_step='What others share is not read: it is not turned on for this being.',
            unknown='What others share could not be read.', none='It was not reached.',
            going='The close has not ended: what comes now is told tomorrow.',
            unsure='It is not known whether it was read.'),
        no_news='Nothing new.', came='{who}: {n} new, in the quarantine of Matrix until they are judged.',
        withdrawn='{who} withdrew {n}.', not_offered='{who} no longer offers {n}.', times='({n} of {of} days)',
        of_days='{who} ({n} days)', bad_rows='{n} rows of the ledger cannot be read: nobody is asked until it is repaired.',
        tribe_wrong='What others share is not read: its configuration is wrong ({why}).',
        refused='{who}: {n} could not be taken.', not_read='{who}: not read ({why}).', in_part='{who}: read in part ({why}).',
        unknown_reading='{who}: what came of the reading is not known ({why}).',
        withheld='Of what we share, {n} sources are not offered ({why}).', not_served='What we share is not offered ({why}).',
        backup='**Backup.**', verified='Verified, of {at} ({size} GB).', copies=dict(
            none='None was verified for this day.', going='It has not ended: it is told tomorrow.',
            unsure='It is not known whether one was made.')),
    es=dict(
        date='%d/%m/%Y', title='Informe del día, {day}', closed='El día cerró a las {at}.', open='El día no cerró.',
        tried='El intento {when} no lo cerró: {why}.', when=dict(sleep='después del sueño', latest='de la última hora',
                                                                 by_hand='a mano'),
        why=dict(not_started='no se pudo empezar', unknown='no se sabe si empezó', cut='se cortó',
                 going='sigue, y lo que haga se cuenta mañana'),
        no_try='No pudo empezar ningún intento de cerrarlo.', late='Del {day}, cuyo informe salió antes de que esto terminara:',
        stop='Los sueños están frenados (STOP), hasta que alguien lo quite.',
        before='El informe del {day} no se recibió con certeza ({why}). No se mandó de nuevo.',
        sending=dict(unknown='no se sabe si llegó', refused='la conversación no lo tomó'),
        sleep='**Sueño.**', slept='Uno terminó a las {at}.', none='No hubo.', going='Uno sigue en curso: se cuenta mañana.',
        ended=dict(interrupted='Uno se interrumpió a las {at}, porque volviste.', stopped='Uno se frenó a las {at}.'),
        unread='Su informe no se pudo leer ({why}).', half='Su informe no quedó escrito entero: puede faltar algo.',
        learned='Nuevo en la memoria: {n}.', nothing='Nada nuevo en la memoria.',
        kept='Guardado aparte de la memoria (notas de proyecto y propuestas): {n}.', more='y {n} más',
        not_asked='Topics con algo que todavía no se preguntó: {n}.', not_applied='Sin escribir todavía: {n}.',
        old_parts='Partes de conversaciones viejas que faltan leer: {n}.',
        others='Y {n} líneas más.',
        aside='Apartados por otro que cuenta lo mismo, hasta que uno de los dos cambió: {n}. Las búsquedas vuelven a dar los dos, '
              'hasta que los leas de nuevo: {titles}.',
        aside_unread='No se pudo leer qué recuerdos apartados esperan otra lectura ({why}).',
        skills='**Skills.**', skill_states=dict(
            compared='Comparados.', not_compared='Sin comparar este día.', begun='La comparación se cortó.',
            not_seen='No se pudo ver el repositorio.', failed='La comparación falló.', unknown='No se pudo leer.'),
        left='Por decidir: {names}.', perhaps='No se pudo comprobar si están decididos: {names}.',
        nothing_left='Nada por decidir.',
        we='**Los otros cuerpos (/we).**', we_states=dict(
            whole='El intercambio fue completo.', not_whole='No fue completo. Falta: {missing}.', failed='El intercambio falló.',
            not_run='El intercambio no corrió.', unknown='No se pudo leer qué hizo el intercambio.',
            no_other_bodies='No hay otros.', none='No se llegó a ese paso.', going='No terminó: se cuenta mañana.',
            unsure='No se sabe si corrió.'),
        tribe='**La tribu.**', tribe_states=dict(
            whole='Se leyó lo que comparten otros.', not_whole='No se pudo leer todo lo que comparten otros.',
            no_automatic_step='No se lee lo que comparten otros: no está encendido para este ser.',
            unknown='No se pudo leer lo que comparten otros.', none='No se llegó a ese paso.',
            going='El cierre no terminó: lo que llegue ahora se cuenta mañana.', unsure='No se sabe si se leyó.'),
        no_news='Nada nuevo.', came='{who}: {n} para decidir, en la cuarentena de Matrix hasta entonces.',
        withdrawn='{who} retiró {n}.', not_offered='{who} ya no ofrece {n}.', times='({n} de {of} días)',
        of_days='{who} ({n} días)', bad_rows='{n} filas del registro no se pueden leer: no se pregunta a nadie hasta repararlo.',
        tribe_wrong='No se lee lo que comparten otros: su configuración está mal ({why}).',
        refused='{who}: {n} no se pudieron tomar.', not_read='{who}: sin leer ({why}).', in_part='{who}: leído en parte ({why}).',
        unknown_reading='{who}: no se sabe qué dejó la lectura ({why}).',
        withheld='De lo que compartimos, {n} fuentes no se ofrecen ({why}).',
        not_served='Lo que compartimos no se ofrece ({why}).',
        backup='**Backup.**', verified='Verificado, de las {at} ({size} GB).', copies=dict(
            none='No quedó ninguno verificado de este día.', going='No terminó: se cuenta mañana.',
            unsure='No se sabe si se hizo uno.')))

JUDGE = '''---
This is the report of your day, and there is something in it for you to judge. Nobody waits for an answer to it. What you answer
here is what your person reads in this conversation: tell them the day in their language, in a few lines, with what failed, and
then what you decided and why. What needs their word, ask it plainly. The rest of what each sleep did is in `{nights}`.

{orders}'''


# --- the settings and the record

def settings(cfg):
    """The `report` block of sueno.json, or None: then nothing of this runs."""
    block = cfg.get('report')
    if block is None:
        return None
    if not isinstance(block, dict) or not {'conversation'} <= set(block) <= {'conversation', 'language'}:
        raise ValueError('report takes conversation and, if it is not en, language')
    if not re.fullmatch(r'-?[0-9]+:[0-9]+', str(block['conversation'])):
        raise ValueError('report.conversation must be CHAT:THREAD')
    if block.get('language', 'en') not in WORDS:
        raise ValueError(f"report.language must be one of {', '.join(sorted(WORDS))}")
    if day_close.settings(cfg) is None:
        raise ValueError('report needs the day block')
    return block


def harvest_of(cfg):
    """(the planner, its profile). The report goes only where the harvest does not ask: there, the turn that it wakes could be
    taken for the answer to a question."""
    import session_harvest
    profile = session_harvest.load_profile(cfg['profile'])
    where = settings(cfg)['conversation']
    why = (cfg.get('not_harvested') or {}).get(where)
    if not (isinstance(why, str) and why.strip()):
        raise ValueError('report.conversation is not in not_harvested with its reason')
    if where in {spec.get('conversation') for _, spec, _ in session_harvest.named_entries(profile)}:
        raise ValueError('report.conversation is one that the harvest asks')
    return session_harvest, profile


def record_file(cfg):
    return Path(cfg['watch']['state_dir']) / 'daily-report.json'


def texts(cfg):
    return Path(cfg['watch']['state_dir']) / 'daily-reports'


def start_of(day):
    return dt.datetime.combine(dt.date.fromisoformat(day), dt.time(), dt.timezone.utc) + day_close.DAY_STARTS


def back(day, days=1):
    return (dt.date.fromisoformat(day) - dt.timedelta(days=days)).isoformat()


# --- when

def ready(cfg, day, at):
    """Whether nothing more of this day is waited for: it closed, the try of the latest hour is over, or the cut came."""
    if day_close.closed(day_close.settings(cfg)) == day or at >= start_of(day) - day_close.DAY_STARTS + CUT:
        return True
    return 'latest' in day_close.asked(cfg, day) and not day_close.reserved(cfg)


def due(cfg, kept, at):
    """The day whose report has to be sent now, or None. The one before goes first: nobody was awake at its cut."""
    today = day_close.day_of(at)
    for day in (back(today), today):
        if day >= kept['from'] and day not in kept['days'] and ready(cfg, day, at):
            return day
    return None


# --- what

def clock(say, at):
    return local_time.stamp(at, say['zone'])[11:]


def dated(say, at, known):
    """The hour, with its date when it is not `known` by where it is said."""
    return clock(say, at) + ('' if known else f" ({date(say, local_time.day(at, say['zone']))})")


def date(say, day):
    return dt.date.fromisoformat(day).strftime(say['date'])


def wakes(cfg, after):
    """(the sleeps that ended after the one named `after`, whether one is in progress). One ends before its report is written:
    until its run says that it is, and while a run has the turn, it is in progress."""
    ended = []
    for path in sorted((Path(cfg['watch']['state_dir']) / 'wakes').glob('w-*.json')):
        if path.stem <= after:
            continue
        wake = read_json(path, {})
        written = wake.get('report') == 'written'
        if wake.get('state') == 'sleeping' or not written and sueno_watch.whose_turn(cfg) == sueno_watch.SLEEP:
            return ended, True  # one after another: nothing after it has ended
        if not written:
            wake = read_json(path, {})  # its run may have ended between the two
        ended.append(wake)
    return ended, False


def told_by(nights, wake):
    """What the reports of the nights say of a sleep: its lines, each with those that hang from it."""
    first, last = iso_time(wake['at']).date(), iso_time(wake.get('ended_at') or wake['at']).date()
    lines = []
    for night in (first + dt.timedelta(days=n) for n in range((last - first).days + 2)):
        path = nights / night.isoformat() / 'report.md'
        text = path.read_text() if path.exists() else ''
        for part in re.findall(rf"^## Sleep {re.escape(wake['id'])}\n(.*?)(?=^## |\Z)", text, re.M | re.S):
            for line in part.splitlines():
                if line.startswith('- '):
                    lines.append((line[2:], []))
                elif line.startswith('  - ') and lines:
                    lines[-1][1].append(line[4:])
    return lines


# Of the mechanism of the sleep, or with a place of its own here.
QUIET = re.compile(r'request |planned|written: |notices: |skills[:,]|recovery: asked ')
SECOND = re.compile(r'second answer: (\d+) item\(s\)')
UNREAD = re.compile(r'recovery: (\d+) part\(s\) not read yet$')


def named(titles, say):
    rest = len(titles) - TITLES
    return ', '.join(f'"{title}"' for title in titles[:TITLES]) + (f", {say['more'].format(n=rest)}" if rest > 0 else '')


def aside_lines(harvest, profile, say):
    """Of the records that were set aside, those whose mark no longer holds. Nobody judges them again but who reads both."""
    import set_aside
    if not (profile.get('routing') or {}).get('dmk'):
        return []
    with closing(sueno_watch.open_ro(harvest.pool_owner(profile)['database'])) as con:
        con.row_factory = sqlite3.Row
        titles = set_aside.waiting(con)
    return [say['aside'].format(n=len(titles), titles=named(titles, say))] if titles else []


def sleep_lines(lines, say, whole=True):
    topics, apart, waiting, unwritten, unread, others = {}, 0, 0, 0, 0, []
    for line, items in lines:
        if line.startswith('learned '):
            name = re.sub(r'^learned (?:in |from )?', '', line).split(', between ')[0].rstrip(':')
            for item in items:
                found = re.match(r'"(.*)": (.*)', item)
                if found and found[2].startswith('record '):
                    topics.setdefault(name, []).append(found[1])
                else:
                    apart += 1
        elif line.startswith('not asked: ') and 'They begin to leave' not in line:
            waiting += 1
        elif line.startswith('not applied: '):
            unwritten += 1
        elif found := SECOND.match(line):
            unwritten += int(found[1])
        elif found := UNREAD.match(line):
            unread = int(found[1])
        elif not QUIET.match(line):
            others.append(line if len(line) <= LINE else line[:LINE] + '…')
    count = sum(map(len, topics.values()))
    out = [say['learned'].format(n=count)] if count else [say['nothing']] if whole else []
    out += [f'- {name}: {named(titles, say)}' for name, titles in topics.items()]
    out += [say[key].format(n=n) for key, n in (('kept', apart), ('not_asked', waiting), ('not_applied', unwritten),
                                                ('old_parts', unread)) if n]
    out += [f'- {line}' for line in others[:OTHERS]]
    return out + ([say['others'].format(n=len(others) - OTHERS)] if len(others) > OTHERS else [])


def closing_lines(tries, say, day=None):
    """(how the day closed, with each try that did not close it; the line of /we; the one of the backup), from how each asking
    went. `day`: the one that is told, whose own date the hours do not repeat; without it, one that was told before, and
    only what these say."""
    done = next((one for one in tries.values() if one['how'] == 'closed'), None)
    hows = {one['how'] for one in tries.values()}
    lines = [say['tried'].format(when=say['when'][when], why=say['why'].get(one['how']) or one.get('reason') or one['how'])
             for when, one in tries.items() if one['how'] != 'closed']
    if done:
        at = iso_time(done['closed_at'])
        lines.append(say['closed'].format(at=dated(say, at, local_time.day(at, say['zone']) == day)))
    elif day:
        lines = [say['open'], *(lines or [say['no_try']])]
    not_seen = 'going' if 'going' in hows else 'unsure' if hows & {'cut', 'unknown'} else 'none'
    we = (done or next((one for one in reversed(tries.values()) if 'we' in one), {})).get('we')
    if we is None:  # one that began and kept nothing of it is of an earlier version
        began = any('began_at' in one for one in tries.values())
        we = dict(state='unsure' if not_seen == 'none' and began else not_seen)
    copy = done and done['backup']
    made = copy and iso_time(copy['created_at'])
    copy = say['verified'].format(at=dated(say, made, local_time.day(made, say['zone']) == day),
                                  size=round(copy['bytes'] / 1e9, 2)) if copy else say['copies'][not_seen]
    return lines, [f"{say['we']} " + say['we_states'][we['state']].format(missing=', '.join(we.get('missing', [])))], \
        [f"{say['backup']} {copy}"]


def tribe_lines(cfg, day, tries, say, told):
    """(what the others shared, the ids of the rows of the ledger that are told by now). Each row is told once, whichever try or
    day read it; one that is not told now, for whatever reason, is when it can be."""
    configured = day_close.settings(cfg)
    if 'tribe' not in configured:
        return f"{say['tribe']} {say['tribe_states']['no_automatic_step']}", told
    import tribe_reading
    kept = told
    hows = {one['how'] for one in tries.values()}
    went = next((one['tribe'] for one in reversed(tries.values()) if 'tribe' in one), None)  # also when its ledger could not
    try:
        block, wrong = day_close.tribe_block(configured)
        closes = sueno_watch.whose_turn(cfg) == sueno_watch.CLOSE  # asked before and after: a row can be of one that began now
        book = tribe_reading.ledger(cfg['watch']['state_dir'])
        closes = closes or sueno_watch.whose_turn(cfg) == sueno_watch.CLOSE
        sound = [row for row in book['rows'] if tribe_reading.good(row)]
        rows = [row for row in sound if row['id'] not in told and not (  # one that may be being read now waits
            closes and tribe_reading.CUT in row['troubles'].get('unknown', {}).get('reasons', []))]
        lines = [line for of_one in tribe_reading.by_being(rows).values()
                 for line in member_lines(tribe_reading.added(of_one), say)]
        if sound and len(sound) == len(book['rows']):  # only then is it known which ones are not there any more
            told = [one for one in told if one in {row['id'] for row in sound}]
        told = [*told, *(row['id'] for row in rows)]
        if len(sound) < len(book['rows']):
            lines.append(say['bad_rows'].format(n=len(book['rows']) - len(sound)))
        wrong = wrong or (went or {}).get('state') == 'wrong' and went['reason']
        if wrong:
            return '\n- '.join([f"{say['tribe']} {say['tribe_wrong'].format(why=wrong)}", *lines]), told
        if 'going' in hows:
            went = dict(state='going')
        elif went is None:
            here = any(row['day'] == day for row in sound)
            went = tribe_reading.summary(block, dict(rows=sound), day) if here else dict(
                state='unsure' if hows & {'cut', 'unknown'} else 'none')
        quiet = f" {say['no_news']}" if went['state'] == 'whole' and not lines else ''
        return '\n- '.join([f"{say['tribe']} {say['tribe_states'].get(went['state'], went['state'])}{quiet}", *lines]), told
    except Exception as error:  # noqa: BLE001 - said, and the rest of the report stands
        return f"{say['tribe']} {say['tribe_states']['unknown']} ({type(error).__name__})", kept


def member_lines(row, say):
    """What is told of one being: a line for each kind, with how many, and one for each way in which it was not read."""
    who = row['name'] if row['readings'] == 1 else say['of_days'].format(who=row['name'], n=row['readings'])
    lines = [say[kind].format(who=who, n=n) for kind, n in row['counts'].items()]
    for state, one in row['troubles'].items():
        lines.append(say['unknown_reading' if state == 'unknown' else state].format(
            who=row['name'], n=row['withheld'], why=', '.join(one['reasons'])) + (
            f" {say['times'].format(n=one['times'], of=row['readings'])}" if row['readings'] > 1 else ''))
    return lines


def skill_lines(cfg, day, say, before):
    """(the lines, the orders for what is left to decide, what is told by now of what was done with them). What was done after
    a report was sent is in the next one. Without the block there are none."""
    if cfg.get('skills') is None:
        return [], None, before
    import sleep_skills
    at = now()
    try:
        part = sleep_skills.days(cfg).get(day, {}).get('compared', {})
        said, left, checked, done = sleep_skills.facts(
            cfg, day, iso_time(before['since']), at + dt.timedelta(seconds=1), before['told'])
        state = say['skill_states'][part.get('state', 'not_compared')]
        rest = say['left' if checked else 'perhaps'].format(names=', '.join(item['package'] for item in left)) if left else (
            say['nothing_left'] if checked and part.get('state') == 'compared' else '')
        orders = sleep_skills.orders(cfg, day, part['commit'], left) if left and checked else None
        lines = [f'{state} {rest}'.strip(), *(f'- {line}' for line in said[1:])]
    except Exception as error:  # noqa: BLE001 - said, and the rest of the report stands
        return [f"{say['skill_states']['unknown']} ({type(error).__name__})"], None, before
    if done is None:
        return lines, orders, before  # not read: the next report looks from the same moment
    # Of a whole second, as the installer writes them and as it is asked: what is found from there is what is kept as told.
    since = max(iso_time(before['since']), (at - MARGIN).replace(microsecond=0))
    return lines, orders, dict(since=since.isoformat(), told=[one for one in done if iso_time(one['at']) >= since])


def late_lines(cfg, kept, say):
    """(what of the closing of earlier days ended after their reports, one line for each day; how each asking of those days is
    told by now)."""
    lines, told = [], {}
    for day, one in kept['days'].items():
        if 'closed' in one['closing'].values():
            continue
        news = {when: x for when, x in day_close.outcomes(cfg, day).items()
                if x['how'] != 'going' and x['how'] != one['closing'].get(when)}
        if news:
            what, we, copy = closing_lines(news, say)
            lines.append(' '.join([say['late'].format(day=date(say, day)), *what, *we, *copy]))
            told[day] = dict(one['closing'], **{when: x['how'] for when, x in news.items()})
    return lines, told


def compose(cfg, kept, day):
    """The text, whether there is something to judge (`wake`), and what it tells, for the next one not to tell it again."""
    harvest, profile = harvest_of(cfg)
    say = dict(WORDS[settings(cfg).get('language', 'en')], zone=local_time.hours(profile))
    nights = harvest.state_paths(profile)[3]
    tries = day_close.outcomes(cfg, day)
    lines, we, copy = closing_lines(tries, say, day)
    late, closing = late_lines(cfg, kept, say)
    out = [f"**{say['title'].format(day=date(say, day))}**", ' '.join(lines)]
    warned = [old for old, one in kept['days'].items() if one['result'] in say['sending'] and not one.get('said_in')]
    out += [say['before'].format(day=date(say, old), why=say['sending'][kept['days'][old]['result']]) for old in warned]
    out += late
    if sueno_watch.stop_present(cfg):
        out.append(say['stop'])
    ended, going = wakes(cfg, kept['told'])
    block = [say['sleep']]
    for wake in ended:
        at = iso_time(wake.get('ended_at') or wake['at'])
        block.append(say['ended'].get(wake['state'], say['slept']).format(at=dated(say, at, local_time.day(at, say['zone']) == day)))
        try:
            lines = told_by(nights, wake)
            whole = wake.get('report') == 'written' or bool(lines) and wake.get('report') is None  # one of an earlier version
            block += sleep_lines(lines, say, whole) + ([] if whole else [say['half']])
        except Exception as error:  # noqa: BLE001 - said, and the rest of the report stands
            block.append(say['unread'].format(why=type(error).__name__))
    block += [] if ended or going else [say['none']]
    block += [say['going']] if going else []
    try:
        block += aside_lines(harvest, profile, say)
    except Exception as error:  # noqa: BLE001 - said, and the rest of the report stands
        block.append(say['aside_unread'].format(why=type(error).__name__))
    out.append('\n'.join(block))
    skills, orders, receipts = skill_lines(cfg, day, say, kept['skills'])
    out += ['\n'.join([say['skills'], *skills])] if skills else []
    shared, tribe = tribe_lines(cfg, day, tries, say, kept.get('tribe', []))
    out += [*we, shared, *copy]
    if orders:
        out.append(JUDGE.format(nights=nights, orders=orders))
    closing[day] = {when: one['how'] for when, one in tries.items()}
    return SimpleNamespace(text='\n\n'.join(out) + '\n', wake=bool(orders), warned=warned, closing=closing, skills=receipts,
                           tribe=tribe, told=ended[-1]['id'] if ended else kept['told'])


# --- the sending

def load(cfg, at):
    """The record. It begins with the day in which this was turned on, and with the sleeps of that day."""
    today = day_close.day_of(at)
    start = start_of(today)
    return read_json(record_file(cfg), None) or dict(
        {'from': today}, told='w-' + (start - dt.timedelta(seconds=1)).strftime('%Y%m%dT%H%M%SZ'),  # one of 06:00:00 is after it
        skills=dict(since=start.isoformat(), told=[]), days={})


def admit(cfg, day, key, text, wake):
    """Leave it in the being's own core, once by its key. What came of it: sent, refused or unknown."""
    from harvest_sueno import flag
    payload = dict(module=MODULE, dedup=key, wake=wake, text=text)
    try:
        code, said, _ = flag(cfg, 'admit', settings(cfg)['conversation'], 'old', 'owner_socket', 'return', key,
                             json.dumps(payload, ensure_ascii=False))
    except subprocess.TimeoutExpired:
        return dict(result='unknown')
    except OSError as error:  # the program did not begin
        return dict(result='refused', reason=type(error).__name__)
    if code == 0 and isinstance(said, dict) and said.get('admission') == 'journaled' and said.get('owner') == 'new':
        return dict(result='sent', receipt={k: said[k] for k in ('seq', 'duplicate') if k in said}, sent_at=now().isoformat())
    return dict(result='refused', reason=f'the engine flag answered {code}')


def send_due(cfg, dry_run=False):
    """What the watcher does at the end of each check: send the report that is due, if one is. It is kept before it is sent,
    with what it tells; whatever comes of it, that day is not sent again, and the next report says so."""
    block = settings(cfg)
    if block is None:
        return None
    at = now()
    kept = load(cfg, at)
    if not dry_run and not record_file(cfg).exists():
        write_json(record_file(cfg), kept)
    day = due(cfg, kept, at)
    if day is None:
        return None
    if dry_run:
        return dict(day=day, dry_run=True)
    made = compose(cfg, kept, day)
    from harvest_sueno import flag
    owner = flag(cfg, 'owner', block['conversation'])[1]
    if not isinstance(owner, dict) or owner.get('engine') != 'new':
        raise ValueError('the conversation of the report is not of the new core')  # nothing was sent: the next check looks again
    path = texts(cfg) / f'{day}.md'
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(made.text)
    key = f"{MODULE}:{json.loads(Path(cfg['profile']).read_text())['being']}:{day}"
    kept.update(told=made.told, skills=made.skills, tribe=made.tribe)
    kept['days'][day] = dict(key=key, conversation=block['conversation'], wake=made.wake, at=at.isoformat(), result='unknown')
    for of, how in made.closing.items():
        kept['days'][of]['closing'] = how
    for old in sorted(kept['days'])[:-DAYS]:
        del kept['days'][old]
        (texts(cfg) / f'{old}.md').unlink(missing_ok=True)
    write_json(record_file(cfg), kept)
    kept['days'][day].update(admit(cfg, day, key, made.text, made.wake))
    if kept['days'][day]['result'] == 'sent':  # only then has what it warns of been said
        for old in made.warned:
            if old in kept['days']:
                kept['days'][old]['said_in'] = day
    write_json(record_file(cfg), kept)
    return dict(day=day, wake=made.wake, result=kept['days'][day]['result'])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('show', 'status'))
    p.add_argument('--config', required=True)
    p.add_argument('--day')
    a = p.parse_args(argv)
    os.umask(0o077)
    cfg = sueno_watch.load(a.config)
    kept = load(cfg, now())
    if a.action == 'status':
        print(json.dumps(kept, ensure_ascii=False, indent=1))
    else:
        print(compose(cfg, kept, a.day or day_close.day_of(now())).text, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
