"""DMK's scope: the one statement of what durable memory keeps, and the one admission check.

Every path that writes DMK by itself uses this module, never a copy:
- the session harvest (`session_harvest.py`): its questionnaire states SCOPE and `route` holds an
  item with `hold`;
- every write through the capture ledger (`capturectl.CaptureLedger.assess`): the worker's capture
  proposer (`portable_producer` with `portable_capture.BLOCK_POLICY`), the worker's organization
  (`account_reconciliation` through `consolidationctl.apply`), dream consolidation, the sleep
  review (`sleep_memory_review`) and Codex projection. The ledger admits each record with
  `admit_record` and reports, never writes, what it holds.
The owner's decision is quoted in docs/session-harvest.md, "What goes to DMK".
"""
from __future__ import annotations

import re

DMK_KINDS = ('milestone', 'first_idea', 'people', 'lesson', 'experience')
KINDS = DMK_KINDS + ('project',)
# Answers to questions asked before the boundary: operational knowledge is project-specific.
LEGACY_KINDS = {'practice': 'lesson', 'mistake': 'lesson', 'operational': 'project'}
SCOPE_FIELDS = ('kind', 'why_durable', 'context', 'corrects', 'already_in')

SCOPE = """Durable memory (DMK) keeps only what shapes the being's experience as a whole, across projects:
- milestone: an important project milestone or achievement worth celebrating;
- first_idea: an idea appearing for the first time, with its full context (where it appeared, who was
  there, what it connects to) in "context";
- people: people and relationships linked to the work, present or absent when they matter;
- lesson: a lesson that generalizes beyond the project;
- experience: a lived experience or a place that matters.
Test each item: does this shape the being's experience as a whole, or is it a milestone or first idea
worth remembering across projects? If not, it is not DMK. Say in "why_durable", in one line, why it
lasts.
Check memory first. If memory already holds it, leave it out. If the item adds to a record, name that
record's UID in "already_in". If it corrects an earlier belief, say what it corrects (and the record's
UID when there is one) in "corrects"; a correction is always kept.
An existing record is changed only to correct it or to add a genuinely new interpretation of the same
thing: an update says what it corrects in "corrects" and passes the same test as a new record.
Project decisions, state, commands, routes, paths, traps, indexing, deployment, CI and status are never
DMK: give them kind "project". They belong to the project's own record and are reported, never written
to DMK."""

# The deterministic guards (docs/session-harvest.md, "What goes to DMK").
TECHNICAL_RATIO = 0.3     # held from DMK when at least this share of the words are technical...
TECHNICAL_MIN = 2         # ...and at least this many (a single path or PR number never holds a lesson)
WRITTEN_FIELDS = ('text', 'context', 'corrects', 'why_durable')  # free text a record stores
RECORD_UID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')  # already_in: a UID only

TECHNICAL = re.compile(
    r"""^(?:[~.]?/\S*/\S*|/\S+|\S+/\S+/\S*        # paths with two segments, or absolute
        |https?://\S+                              # URLs
        |\#\d+|(?:PR|pr|issue)\#?\d+              # PR and issue numbers
        |[0-9a-f]{7,40}                             # hashes (checked below to mix digits and letters)
        |--?[a-z][\w-]*(?:=\S*)?                    # command flags
        |\w+=\S+                                    # assignments
        |[\w.-]+\.(?:py|rs|sh|js|ts|json|toml|ya?ml|md|sqlite|db|service|timer|conf)  # file names
        |`[^`]+`)$""", re.X)


def technical_words(text):
    """(technical words, words): paths, URLs, PR/issue numbers, hashes, flags, assignments, file
    names and code spans, counted per whitespace-separated word (punctuation trimmed)."""
    words = [w.strip('.,;:()[]{}"\'') for w in re.findall(r'`[^`]+`|\S+', text)]
    words = [w for w in words if w]
    count = 0
    for word in words:
        if TECHNICAL.match(word) and not (re.fullmatch(r'[0-9a-f]{7,40}', word)
                                           and not (re.search(r'\d', word) and re.search(r'[a-f]', word))):
            count += 1
    return count, len(words)


def hold(item):
    """Why an item is outside DMK's scope, or None. Deterministic and conservative: a kind outside
    DMK_KINDS (`project` included), no why_durable, a first_idea without context, an already_in
    that is not a record UID (or is the nil UUID), or any written field (WRITTEN_FIELDS) dominated
    by technical words (at least TECHNICAL_MIN and TECHNICAL_RATIO of that field's words)."""
    kind = LEGACY_KINDS.get(item.get('kind'), item.get('kind'))
    if kind not in DMK_KINDS:
        return f'kind {kind} is project-specific' if kind in KINDS else f'no DMK kind declared ({kind!r})'
    if not (item.get('why_durable') or '').strip():
        return 'no why_durable: nothing says why it lasts beyond this project'
    if kind == 'first_idea' and not (item.get('context') or '').strip():
        return 'a first_idea needs its context (where it appeared, who was there, what it connects to)'
    if item.get('already_in') and (not RECORD_UID.fullmatch(item['already_in'])
                                   or not item['already_in'].strip('0-')):  # the nil UUID names no record
        return 'already_in must be a record UID'
    for field in WRITTEN_FIELDS:
        held = technical_hold(field, item.get(field))
        if held:
            return held
    return None


def technical_hold(field, value):
    """Why one written field is dominated by technical words, or None."""
    technical, words = technical_words(value or '')
    if technical >= TECHNICAL_MIN and technical >= TECHNICAL_RATIO * words:
        return f'{field} is dominated by paths, commands, references or hashes ({technical} of {words} words)'
    return None


CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def title_hold(title):
    """Why a written title cannot stand, or None: the one title rule for every writer (the capture
    worker's selection, the ledger and the harvest). The author names the knowledge in its own
    words; provenance rests on source_ids and evidence, never on the title being a quotation."""
    if not isinstance(title, str) or not title.strip():
        return 'a title must name the knowledge in a few words'
    if CONTROL.search(title):
        return 'title contains control characters'
    return technical_hold('title', title)


SOURCE_EXCERPT = 'source_excerpt'  # raw_origin set only by the writer that quotes source blocks


def hold_update(item):
    """An update is judged as the record it leaves: the same check as a new record, and it must
    say what it corrects (an existing record changes only to correct it or to add a genuinely
    new interpretation of the same thing)."""
    held = hold(item)
    if held:
        return held
    if not (item.get('corrects') or '').strip():
        return 'an update must say what it corrects ("corrects")'
    return None


def admit_record(record, current=None):
    """Why a ledger record (`capturectl` decision schema) may not be written, or None.

    The record carries its declaration in `scope` (SCOPE_FIELDS), judged by `hold` (an update by
    `hold_update`). Each written field is then checked on its own, as the record will be left:
    the effective title (an update keeps `current`'s when it gives none), the summary and the
    author-selected `raw`. Only a raw the writer established as a verbatim quotation of source
    blocks (`raw_origin` SOURCE_EXCERPT, set by source_selection.source_decision) is exempt: a
    real lesson is not dropped because the dialogue it quotes contains commands; whether the
    quotation is project detail is judged through the declared kind. A record with no
    declaration is held."""
    scope = record.get('scope')
    if not isinstance(scope, dict) or set(scope) - set(SCOPE_FIELDS) \
            or any(not isinstance(v, str) for v in scope.values()):
        return 'no DMK scope declared (kind, why_durable): nothing says it is transversal'
    held = hold_update(dict(scope)) if record.get('operation') == 'update' else hold(dict(scope))
    if held:
        return held
    current = current or {}
    # The title an update leaves is its own or the current one; a summary not given is derived
    # from raw by the writer, so it is judged with raw.
    fields = dict(title=record.get('title') or current.get('title'), summary=record.get('summary'))
    if record.get('raw_origin') != SOURCE_EXCERPT:
        fields['raw'] = record.get('raw')
    for field, value in fields.items():
        held = title_hold(value) if field == 'title' else technical_hold(field, value)
        if held:
            return held
    return None


def scope_schema():
    """The JSON schema of a record's `scope` declaration, for proposers."""
    return {'type': 'object', 'additionalProperties': False, 'required': ['kind', 'why_durable'],
            'properties': {'kind': {'enum': list(KINDS)}, 'why_durable': {'type': 'string'},
                           'context': {'type': 'string'}, 'corrects': {'type': 'string'},
                           'already_in': {'type': 'string'}}}
