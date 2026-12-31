"""The one queue of questions to the being's own conversation for the sleep (`conversation` in sueno.json).

Whatever the cycle has to ask the being about itself goes through `put`: one question at a time, by one function. While one may
still wait for its turn no other is sent, nor the same again: two in the queue of a conversation would share a turn. The harvest
does not ask in that conversation. Without it nothing is asked, and whoever wanted to ask says so.
Documented in docs/sueno.md.
"""
import json
from contextlib import closing
from pathlib import Path

import sueno_watch
from sueno_watch import now, read_json, write_json

OPEN = ('sending', 'put')  # it may still wait for its turn


class Held(Exception):
    """Nothing was sent: STOP or the human's return was there at the moment of sending."""


def file(cfg):
    return Path(cfg['watch']['state_dir']) / 'question.json'


def not_for_the_harvest(cfg):
    """The conversations that no harvest question goes to: the sleep's own, and where the last question of here went if it may
    still wait there."""
    own, last = cfg.get('conversation'), read_json(file(cfg), {})
    return {to for to in (own, last.get('to') if last.get('state') in OPEN else None) if isinstance(to, str) and to}


def put(cfg, harvest, profile, dedup, text, flag, guard):
    """Send this question, once. Returns ('put', None), also if it was sent before; ('unknown', why) when it may have arrived;
    or ('not_put', why): then it can be tried again by a later run. `flag` and `guard` are the ones of the sleep."""
    where = cfg.get('conversation')
    if where is None:
        return 'not_put', 'the sleep has no conversation of its own'
    if not isinstance(where, str) or not where:
        return 'not_put', 'conversation in sueno.json is not the key of one'
    if any(spec.get('conversation') == where for _, spec, _ in harvest.named_entries(profile)):
        return 'not_put', 'the harvest asks in its conversation, and it has to be only of the sleep'
    last = read_json(file(cfg), {})
    if last.get('state') in OPEN:
        found = state_of(cfg, harvest, last['to'], last['dedup'], flag)
        if found in ('over', 'absent'):
            last['state'] = found
            write_json(file(cfg), last)
        elif last['dedup'] == dedup:
            return ('put', None) if found == 'holds' or last['state'] == 'put' else (
                'unknown', 'nobody could tell whether it arrived')
        else:
            return 'not_put', 'the one before it still waits for its turn' if found == 'holds' else \
                'nobody could tell whether the one before it is over'
    if last.get('dedup') == dedup and last.get('state') == 'over':
        return 'put', None
    if entry_of(cfg, where) is None:
        return 'not_put', 'no entry of the watcher says where its conversation is kept'
    code, owner, _ = flag(cfg, 'owner', where)
    if code != 0 or not isinstance(owner, dict) or owner.get('engine') != 'new':
        return 'not_put', 'its conversation is not of the new core'
    write_json(file(cfg), dict(dedup=dedup, to=where, state='sending', at=now().isoformat()))

    def send(do):  # the last thing before the effect: what is written first can take a while
        held = guard(cfg, 'question to itself')
        if held:
            raise Held(held)
        return do()
    try:
        code, said, _ = flag(cfg, 'admit', where, 'old', 'owner_socket', 'return', dedup, json.dumps(
            dict(module=harvest.HARVEST_MODULE, dedup=dedup, text=text), ensure_ascii=False), send=send)
    except Held as held:
        write_json(file(cfg), dict(dedup=dedup, to=where, state='not_put', at=now().isoformat()))
        return 'not_put', str(held)
    if code == 0 and isinstance(said, dict) and said.get('admission') == 'journaled' and said.get('owner') == 'new':
        write_json(file(cfg), dict(dedup=dedup, to=where, state='put', at=now().isoformat()))
        return 'put', None
    return 'unknown', 'nobody acknowledged it'  # it may be in the journal all the same


def entry_of(cfg, conversation):
    for path in cfg['watch']['entries']:
        entry = json.loads(Path(path).read_text())
        if entry['conversation']['id'] == conversation:
            return entry
    return None


def state_of(cfg, harvest, conversation, dedup, flag):
    """'holds' while it waits for a turn or has one, 'over', 'absent' if it is nowhere, or None when it cannot be told. The
    journal is read first: what it hands over meanwhile is then seen in the core."""
    try:
        code, entries, _ = flag(cfg, 'journal', conversation)
        if code:
            return None
        journaled = dedup in {one['dedup'] for one in entries}
        entry = entry_of(cfg, conversation)
        if entry is None:
            return 'holds' if journaled else None
        with closing(harvest.open_core_readonly(Path(entry['dir']) / 'core.sqlite')) as con:
            state = harvest.core_holds([json.loads(body) for (body,) in con.execute(
                "SELECT body FROM docs WHERE kind='original' AND json_extract(body, '$.dedup') = ?", (dedup,))])
        return 'holds' if state == 'absent' and journaled else state
    except Exception:  # noqa: BLE001 - nobody could say: never taken as over
        return None
