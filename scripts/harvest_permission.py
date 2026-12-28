"""The permission in force over what is recovered (harvest_recovery.py), and the one way to act on it.

What may be recovered can change at any moment: a chat is taken out of recovery `chats`, a conversation is written in
`not_harvested` while it moves, a core is no longer this being's, somebody writes STOP. So the permission is asked once
for each effect, beside it, and nothing here is kept. There are two effects, EFFECTS: giving text to a reader, and writing
a memory. `through` asks whose the core is, then what sueno.json says now, then STOP, and then does its one effect: a
single call, with everything prepared before. Preparing needs no permission, because it takes nothing out: what was
prepared and may not go is kept, and goes on later. tests/test_harvest_permission.py fails for an effect outside it.

`excluded` also says which conversations there is work to do about, which is why nothing opens the file of one that is
excluded. That choice permits nothing: only `through` does.
"""
import json
from pathlib import Path

import session_harvest as harvest
import sueno_watch
from bounded_native_turn import NotSent

EFFECTS = {
    'give text to a reader': 'the one attempt of the isolated turn at its provider; or the question to a Topic, which names the file',
    'write a memory': 'each item of an accepted answer, wherever it goes',
}
OLD = ('update:', 'result:', 'turn:', 'input:')  # the events of the old store, by their ids; any other is of a core


class NotPermitted(NotSent):
    """It may not be done now, and it was not. `stop`: for nobody. Otherwise only for this conversation, and nothing is held
    against it. `used`: a turn of the reader was spent before that."""

    def __init__(self, why, stop=False, used=False):
        super().__init__(why)
        self.stop, self.used = stop, used


def in_force(cfg):
    """(the `recovery` block, `not_harvested`) of sueno.json as it is now."""
    path = cfg.get('_config_path')
    now = json.loads(Path(path).read_text()) if path else cfg
    away, block = now.get('not_harvested') or {}, now.get('recovery') or {}
    if not isinstance(away, dict) or not isinstance(block, dict) or not isinstance(block.get('chats', []), list):
        raise ValueError('not_harvested is {"<chat>:<thread>": why}, and recovery chats is ["<chat>"]')
    return block, away


def has_reason(why):
    return isinstance(why, str) and bool(why.strip())


def unexplained(cfg):
    """The conversations that are excluded and nobody wrote why. The reason is for people: it never decides."""
    return sorted(key for key, why in in_force(cfg)[1].items() if not has_reason(why))


def excluded(cfg, conversation, old=True):
    """Why nothing of a conversation may be recovered now, or None. `old`: something of it is of the old store, which only the
    chats that recovery `chats` names give. A core is this being's own by itself (`core_lost`)."""
    block, away = in_force(cfg)
    if not block:
        return 'the recovery is off'
    if conversation in away:
        return away[conversation] if has_reason(away[conversation]) else 'it is in not_harvested, with no reason written'
    if old and conversation.rpartition(':')[0] not in block.get('chats', []):
        return 'recovery `chats` does not name its chat'
    return None


def is_old(part):
    return any(event.startswith(OLD) for event in part['events'])


def part_excluded(cfg, part):
    return excluded(cfg, part['conversation'], is_old(part))


def core_lost(profile, part):
    """Why the core that gave a part is not this being's own of that conversation now, or None."""
    if all(event.startswith(OLD) for event in part['events']):
        return None
    if not part.get('core'):
        return 'nobody kept which core gave it'
    return harvest.not_owned(dict(part['core'], conversation=part['conversation']), profile['being'])


def reader_lost(profile, reader):
    """Why who reads is not, now, what was proved to be a body of this being, or None: the entry that it was taken from is still
    its own, and still says exactly the same."""
    if reader is None:
        return None
    why = harvest.decide(reader['spec'], profile['being'], json.loads(reader['entry']))
    if why:
        return f'the entry of its reader is not its own now: {why}'
    return None if harvest.entry_file(reader['spec']).read_text() == reader['entry'] else 'the entry of its reader changed'


def through(cfg, profile, effect, part, do, reader=None):
    """Do one effect of EFFECTS, only if it is permitted now. `part`: its `conversation`, its `events` and its `core`.
    `reader`: who gets its text, when that is a body that an entry configures. The slow questions go first; between the last one and the effect there is nothing."""
    if effect not in EFFECTS:
        raise KeyError(effect)
    try:
        why = core_lost(profile, part) or reader_lost(profile, reader) or part_excluded(cfg, part)
        stop = not why and sueno_watch.stop_present(cfg)
    except Exception as error:  # noqa: BLE001 - who cannot tell does not permit
        raise NotPermitted(f'its permission cannot be read ({type(error).__name__}: {error})') from None
    if why:
        raise NotPermitted(why)
    if stop:
        raise NotPermitted('STOP is present', stop=True)
    return do()
