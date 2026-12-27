"""The permission in force over what is recovered (harvest_recovery.py), and the one way to act on it.

What may be recovered can change at any moment: a chat is taken out of recovery `chats`, a conversation is written in
`not_harvested` while it moves, a core is no longer this being's, somebody writes STOP. A permission that was read before is
no permission now. So nothing here is kept: `through` reads it from sueno.json, and STOP last, and then does its one
effect. Every text, reader call, question record, sending and write of a recovered part goes through it: EFFECTS names
them all, and tests/test_harvest_permission.py fails for one that does not.
"""
import json
from pathlib import Path

import session_harvest as harvest
import sueno_watch

EFFECTS = {
    'read an original': 'the text of one message or answer, from the old store or from a core',
    'read a part': 'the file of a part',
    'write a part': 'the file of a part',
    'call the reader': 'the turn that reads a part, and again at the provider itself',
    'record a question': 'the pending request about a part',
    'send a question': 'its admission, the first one and each retry',
    'keep an answer': 'the answer of a reader or of a Topic, accepted',
    'write a memory': 'each item of an accepted answer, wherever it goes',
}
# STOP begins nothing new. What a turn that ended already gave is kept, and written when STOP is taken out.
ALSO_UNDER_STOP = {'keep an answer'}
OLD = ('update:', 'result:', 'turn:', 'input:')  # the events of the old store, by their ids; any other is of a core


class NotPermitted(ValueError):
    """It may not be done now. `stop`: for nobody. Otherwise only for this conversation, and nothing is held against it.
    `used`: a turn of the reader was spent before that."""

    def __init__(self, why, stop=False, used=False):
        super().__init__(why)
        self.stop, self.used = stop, used


def in_force(cfg):
    """sueno.json as it is now."""
    path = cfg.get('_config_path')
    now = json.loads(Path(path).read_text()) if path else cfg
    away, block = now.get('not_harvested') or {}, now.get('recovery') or {}
    if not isinstance(away, dict) or not isinstance(block, dict) or not isinstance(block.get('chats', []), list):
        raise ValueError('not_harvested is {"<chat>:<thread>": why}, and recovery chats is ["<chat>"]')
    return block, away


def excluded(cfg, conversation, old=True):
    """Why nothing of a conversation may be recovered now, or None. `old`: something of it is of the old store, which only the
    chats that recovery `chats` names give. A core is this being's own by itself (`core_lost`)."""
    block, away = in_force(cfg)
    if not block:
        return 'the recovery is off'
    if conversation in away:
        return str(away[conversation])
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


def refused(cfg, profile, part):
    """Why a part may not be used now, whole: also when only one of its sources is lost. STOP apart."""
    return part_excluded(cfg, part) or core_lost(profile, part)


def through(cfg, profile, effect, part, do):
    """Do one effect of EFFECTS, only if it is permitted now. `part`: its `conversation`, its `events` and its `core`."""
    if effect not in EFFECTS:
        raise KeyError(effect)
    why = refused(cfg, profile, part)
    if why:
        raise NotPermitted(why)
    if effect not in ALSO_UNDER_STOP and sueno_watch.stop_present(cfg):  # last: nothing is read between it and the effect
        raise NotPermitted('STOP is present', stop=True)
    return do()
