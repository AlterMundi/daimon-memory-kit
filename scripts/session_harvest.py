#!/usr/bin/env python3
"""Sleep-window learning harvest across a being's own work sessions.

During the sleep window the harvest asks each owned session (Gateway topic) with
new activity since its last harvest one short, fixed questionnaire: what did you
learn that should become tribal knowledge? Answers are consolidated by
destination: DMK records through the supported 'memoryctl add-text' path,
shared-skill changes and new skills as pull-request proposals, role/AGENTS
context as proposals, and learning for selected experiments as log entries.

This module is model-free. It plans, records and routes; the questions are sent
by the being's own sleep conversation through the Gateway 'session_request'
operation (attributed to that conversation, held until the target is idle and
has capacity). It never reads another being's sessions: the inventory is the
profile owner's own Gateway store, opened read-only.

Commands (all take --profile PATH):

  plan         inventory deltas, apply budgets and write tonight's plan/report
  requests     print the controller calls for the planned requests (JSON lines)
  ingest       record one answer for a planned request and advance its cursor
  consolidate  route ingested answers; --apply performs the effects
  status       print cursors and the latest night summary
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path

from codex_coordinator import checkpoint

PROFILE_SCHEMA = 'dmk.session-harvest-profile/v1'
PLAN_SCHEMA = 'dmk.session-harvest-plan/v1'
ANSWER_SCHEMA = 'dmk.session-harvest-answer/v1'
CURSOR_SCHEMA = 'dmk.session-harvest-cursors/v1'
NAMESPACE = uuid.UUID('6f1d7c3e-4a52-5b8e-9a51-2c1e0e6d9b7a')
KINDS = ('practice', 'operational', 'people', 'mistake')
DESTINATIONS = ('dmk', 'skill_change', 'new_skill', 'context', 'experiment')
MAX_ITEMS = 24
MAX_ITEM_CHARS = 2000

QUESTIONNAIRE = """[{being} sleep harvest, low priority; answer when convenient, it never needs to interrupt work]
What did you learn in this conversation since {since} that should become tribal knowledge?
Answer only from what actually happened here; say "nothing new" if that is the case.
1. Practices that worked (how we do things well).
2. Operational knowledge and traps (commands, routes, states that misled).
3. People and context that are not yet in memory.
4. Mistakes and how they were fixed.
5. For each item, where it should live: dmk (durable memory), skill_change (name the shared skill),
   new_skill, context (role contract or AGENTS), or experiment (name it).
Do not include secrets, tokens, private keys or credentials.
End with one block, exactly:
<harvest>{{"items":[{{"kind":"practice|operational|people|mistake","text":"...","destination":"dmk|skill_change|new_skill|context|experiment","target":"optional skill/file/experiment","corrects":"optional earlier belief this corrects"}}]}}</harvest>"""

SECRET_PATTERNS = [
    re.compile(p) for p in (
        r'-----BEGIN [A-Z ]*PRIVATE KEY-----',
        r'\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}',
        r'\bgh[pousr]_[A-Za-z0-9]{20,}',
        r'\bgithub_pat_[A-Za-z0-9_]{20,}',
        r'\bxox[abposr]-[A-Za-z0-9-]{10,}',
        r'\bAKIA[0-9A-Z]{16}\b',
        r'\bAIza[0-9A-Za-z_-]{30,}',
        r'(?i)\b(?:bearer|token|password|passwd|secret|api[_-]?key)\s*[:=]\s*\S{8,}',
        r'\b\d{8,10}:[A-Za-z0-9_-]{30,}\b',
    )
]


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def parse_time(value):
    """Gateway stores RFC3339 with nanoseconds; keep microseconds for Python."""
    value = value.strip().replace('Z', '+00:00')
    match = re.match(r'^(.*?\.\d{6})\d*(.*)$', value)
    if match:
        value = match.group(1) + match.group(2)
    parsed = dt.datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def load_profile(path):
    profile = json.loads(Path(path).read_text())
    if profile.get('schema') != PROFILE_SCHEMA:
        raise ValueError('unsupported harvest profile schema')
    for key in ('being', 'state_dir', 'inventory', 'budget', 'mode'):
        if key not in profile:
            raise ValueError(f'harvest profile requires {key}')
    if profile['mode'] not in {'dry-run', 'live'}:
        raise ValueError('mode must be dry-run or live')
    inventory = profile['inventory']
    if inventory.get('kind') != 'gateway-sqlite':
        raise ValueError('only the owner Gateway store inventory is supported')
    if inventory.get('owner') != profile['being']:
        raise ValueError("the inventory must be the profile owner's own Gateway store")
    return profile


def state_paths(profile):
    root = Path(profile['state_dir'])
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root, root / 'cursors.json', root / 'answers', root / 'nights'


def load_cursors(path):
    if not path.exists():
        return {'schema': CURSOR_SCHEMA, 'sessions': {}}
    value = json.loads(path.read_text())
    if value.get('schema') != CURSOR_SCHEMA:
        raise ValueError('unsupported cursor schema')
    return value


def request_id(being, session_id, through_turn):
    """Stable per delta: a re-plan of the same delta reuses the same Gateway request ID."""
    return str(uuid.uuid5(NAMESPACE, f'{being}:{session_id}:{through_turn}'))


def inventory(profile):
    cfg = profile['inventory']
    excluded_titles = set(cfg.get('exclude_titles', []))
    excluded_ids = set(cfg.get('exclude_session_ids', []))
    sleep_topic = cfg.get('sleep_topic')
    uri = 'file:' + str(Path(cfg['database'])) + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as con:
        rows = con.execute(
            """SELECT s.id, s.session_title, s.busy,
                      EXISTS(SELECT 1 FROM turns r WHERE r.session_id=s.id AND r.status='running')
                 FROM sessions s ORDER BY s.id""").fetchall()
        turns = {}
        for session_id, turn_id, completed_at in con.execute(
                """SELECT session_id, id, completed_at FROM turns
                    WHERE status='completed' AND completed_at IS NOT NULL ORDER BY id"""):
            turns.setdefault(session_id, []).append((turn_id, completed_at))
    sessions = []
    for session_id, title, busy, running in rows:
        sessions.append(dict(
            id=session_id, title=title or f'session {session_id}',
            busy=bool(busy) or bool(running),
            excluded=(title in excluded_titles or session_id in excluded_ids
                      or (sleep_topic is not None and title == sleep_topic)),
            turns=turns.get(session_id, [])))
    return sessions


def quota_state(profile):
    """Read an optional account-pool snapshot; unknown never blocks a dry run."""
    cfg = profile.get('quota') or {}
    path = cfg.get('status_file')
    if not path:
        return dict(state='unchecked', reason='no account-pool status configured; the Gateway capacity hold applies')
    try:
        snapshot = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return dict(state='unknown', reason='account-pool status unreadable')
    remaining = snapshot.get('remaining_fraction')
    minimum = cfg.get('min_remaining_fraction', 0.25)
    if not isinstance(remaining, (int, float)):
        return dict(state='unknown', reason='account-pool status has no remaining_fraction')
    if remaining < minimum:
        return dict(state='insufficient', remaining_fraction=remaining, minimum=minimum)
    return dict(state='sufficient', remaining_fraction=remaining, minimum=minimum)


def plan(profile, *, now=None):
    now = now or now_utc()
    _, cursor_path, _, nights = state_paths(profile)
    cursors = load_cursors(cursor_path)['sessions']
    budget = profile['budget']
    max_sessions = int(budget.get('max_sessions_per_night', 6))
    min_turns = int(budget.get('min_completed_turns', 2))
    # A session with no cursor yet is asked only about recent work, never its whole history.
    lookback = now - dt.timedelta(days=float(budget.get('initial_lookback_days', 7)))
    quota = quota_state(profile)
    candidates, skipped = [], []
    for session in inventory(profile):
        cursor = cursors.get(str(session['id']), {})
        since_turn = cursor.get('through_turn', 0)
        delta = [t for t in session['turns'] if t[0] > since_turn]
        if 'through_turn' not in cursor:
            delta = [t for t in delta if parse_time(t[1]) >= lookback]
        record = dict(session_id=session['id'], title=session['title'])
        if session['excluded']:
            if delta:
                skipped.append(dict(record, reason='excluded (sleep process, arbiter or configured)'))
            continue
        if not delta:
            continue
        if len(delta) < min_turns:
            skipped.append(dict(record, reason=f'only {len(delta)} new turn(s); waits for more'))
            continue
        pending = cursor.get('pending_request')
        if pending and pending.get('through_turn') == delta[-1][0]:
            skipped.append(dict(record, reason='already asked for this delta; waiting for its answer'))
            continue
        since = cursor.get('through_at') or lookback.replace(microsecond=0).isoformat()
        through_turn, through_at = delta[-1]
        candidates.append(dict(
            record, busy_now=session['busy'], new_turns=len(delta),
            since_turn=since_turn, since=since, through_turn=through_turn, through_at=through_at,
            request_id=request_id(profile['being'], session['id'], through_turn)))
    # Most new activity first; the per-night cap bounds model use and quota.
    candidates.sort(key=lambda c: (-c['new_turns'], c['session_id']))
    selected = candidates[:max_sessions]
    for extra in candidates[max_sessions:]:
        skipped.append(dict(session_id=extra['session_id'], title=extra['title'],
                            reason='over the per-night session budget; next night'))
    blocked = quota['state'] == 'insufficient'
    for item in selected:
        item['text'] = QUESTIONNAIRE.format(being=profile['being'], since=item['since'])
    result = dict(schema=PLAN_SCHEMA, being=profile['being'], mode=profile['mode'],
                  planned_at=now.isoformat(), quota=quota,
                  requests=[] if blocked else selected,
                  deferred_by_quota=selected if blocked else [],
                  skipped=skipped)
    night = nights / now.strftime('%Y-%m-%d')
    night.mkdir(parents=True, exist_ok=True, mode=0o700)
    checkpoint(night / 'plan.json', result)
    (night / 'report.md').write_text(night_report(result, profile))
    if profile['mode'] == 'live' and not blocked:
        state = load_cursors(cursor_path)
        for item in selected:
            entry = state['sessions'].setdefault(str(item['session_id']), {})
            entry['pending_request'] = dict(request_id=item['request_id'],
                                            through_turn=item['through_turn'],
                                            through_at=item['through_at'], planned_at=now.isoformat())
        checkpoint(cursor_path, state)
    return result


def controller_calls(profile, planned, *, parent_instruction, now=None):
    """Controller calls for the sleep conversation's own turn to send."""
    now = now or now_utc()
    window = profile.get('window', {})
    expires = now + dt.timedelta(hours=float(window.get('hold_hours', 6)))
    calls = []
    for item in planned['requests']:
        calls.append(dict(operation='session_request', arguments=dict(
            parent_instruction=parent_instruction, request_id=item['request_id'],
            selector=str(item.get('selector') or item['title']), text=item['text'],
            report_to_topic=False,
            hold=dict(start=dict(all=[{'idle': 'target'}, {'capacity': 'target'}]),
                      expires_at=expires.replace(microsecond=0).isoformat().replace('+00:00', 'Z')))))
    return calls


def scrub(text):
    found = False
    for pattern in SECRET_PATTERNS:
        text, count = pattern.subn('[withheld secret]', text)
        found = found or count > 0
    return text, found


def parse_answer(raw):
    """Extract the closed harvest block; anything else in the answer stays retained only."""
    match = re.search(r'<harvest>(.*?)</harvest>', raw, re.S)
    if not match:
        if re.search(r'(?i)\bnothing new\b|\bnada nuevo\b', raw):
            return []
        raise ValueError('answer has no <harvest> block')
    value = json.loads(match.group(1))
    items = value.get('items')
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError(f'harvest needs 0..{MAX_ITEMS} items')
    clean = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('harvest item must be an object')
        kind, destination, text = item.get('kind'), item.get('destination'), item.get('text')
        if kind not in KINDS or destination not in DESTINATIONS:
            raise ValueError('harvest item has an unsupported kind or destination')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('harvest item needs text')
        entry = dict(kind=kind, destination=destination, text=text.strip()[:MAX_ITEM_CHARS])
        for optional in ('target', 'corrects'):
            if isinstance(item.get(optional), str) and item[optional].strip():
                entry[optional] = item[optional].strip()[:MAX_ITEM_CHARS]
        if destination in {'skill_change', 'experiment'} and 'target' not in entry:
            raise ValueError(f'{destination} item needs a target')
        flagged = False
        for field in ('text', 'target', 'corrects'):
            if field in entry:
                entry[field], hit = scrub(entry[field])
                flagged = flagged or hit
        if flagged:
            entry['secret_withheld'] = True
        clean.append(entry)
    return clean


def ingest(profile, request, raw_answer, *, now=None):
    now = now or now_utc()
    _, cursor_path, answers, _ = state_paths(profile)
    state = load_cursors(cursor_path)
    owner = next(((key, entry) for key, entry in state['sessions'].items()
                  if entry.get('pending_request', {}).get('request_id') == request), None)
    if owner is None:
        raise ValueError('unknown or already answered harvest request')
    key, entry = owner
    items = parse_answer(raw_answer)
    pending = entry['pending_request']
    record = dict(schema=ANSWER_SCHEMA, being=profile['being'], session_id=int(key),
                  request_id=request, since_turn=entry.get('through_turn', 0),
                  through_turn=pending['through_turn'], through_at=pending['through_at'],
                  answered_at=now.isoformat(), items=items,
                  answer_sha256=hashlib.sha256(raw_answer.encode()).hexdigest(),
                  consolidated=[])
    answers.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = answers / f'{request}.json'
    if target.exists():
        raise ValueError('answer already recorded')
    checkpoint(target, record)
    entry.update(through_turn=pending['through_turn'], through_at=pending['through_at'],
                 last_request=request, last_answered_at=now.isoformat())
    entry.pop('pending_request')
    checkpoint(cursor_path, state)
    return record


def route(profile, answer, item, index):
    """One effect description per item; nothing here performs the effect."""
    routing = profile.get('routing', {})
    stamp = answer['answered_at'][:10]
    provenance = dict(source='session-harvest', being=answer['being'], session_id=answer['session_id'],
                      request_id=answer['request_id'], through_at=answer['through_at'],
                      harvested_on=stamp, kind=item['kind'])
    if item.get('corrects'):
        provenance['corrects'] = item['corrects']
    destination = item['destination']
    if item.get('secret_withheld'):
        return dict(destination=destination, action='hold',
                    reason='a secret-like value was withheld; the owner reviews this item')
    if destination == 'dmk':
        dmk = routing.get('dmk', {})
        title = f"{item['kind'].capitalize()} from session {answer['session_id']} ({stamp}) #{index + 1}"
        raw = item['text'] + (f"\n\nCorrects: {item['corrects']}" if item.get('corrects') else '')
        tags = ['session-harvest', item['kind']] + (['correction'] if item.get('corrects') else [])
        argv = list(dmk.get('command', ['dmk', 'memoryctl.py'])) + [
            'add-text', '--shelf', dmk.get('shelf', 'library'), '--title', title, '--raw', raw,
            '--tags', ','.join(tags),
            '--type', 'procedural' if item['kind'] in {'practice', 'operational'} else 'semantic',
            '--metadata-json', json.dumps(provenance, sort_keys=True)]
        return dict(destination='dmk', action='add-text', argv=argv)
    if destination in {'skill_change', 'new_skill'}:
        skills = routing.get('skills', {})
        name = item.get('target') or 'new-skill'
        outbox = skills.get('outbox')
        return dict(destination=destination, action='skill-proposal', repo=skills.get('repo', 'AlterMundi/Skills'),
                    file=str(Path(outbox) / f"{stamp}-{answer['request_id'][:8]}-{index + 1}-{slug(name)}.md") if outbox else None,
                    skill=name, body=proposal_body(item, provenance))
    if destination == 'context':
        outbox = routing.get('context', {}).get('outbox')
        return dict(destination='context', action='context-proposal',
                    file=str(Path(outbox) / f"{stamp}-{answer['request_id'][:8]}-{index + 1}.md") if outbox else None,
                    body=proposal_body(item, provenance))
    experiments = {e['name']: e for e in routing.get('experiments', [])}
    selected = experiments.get(item['target'])
    if selected is None:
        return dict(destination='experiment', action='hold',
                    reason=f"no configured experiment log named {item['target']!r}")
    return dict(destination='experiment', action='append-log', log=selected['log'],
                entry=f"- {stamp} · session {answer['session_id']} · {item['kind']}: {item['text']}"
                      f" (harvest {answer['request_id'][:8]})\n")


def slug(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')[:40] or 'item'


def proposal_body(item, provenance):
    lines = [f"# {item['destination'].replace('_', ' ').title()}: {item.get('target', 'proposal')}", '',
             item['text'], '']
    if item.get('corrects'):
        lines += [f"Corrects: {item['corrects']}", '']
    lines += ['Provenance: ' + json.dumps(provenance, sort_keys=True), '',
              'Proposal only. Review before any pull request or merge.']
    return '\n'.join(lines) + '\n'


def consolidate(profile, *, apply=False, runner=subprocess.run):
    _, _, answers, _ = state_paths(profile)
    effects = []
    if not answers.exists():
        return effects
    live = apply and profile['mode'] == 'live'
    for path in sorted(answers.glob('*.json')):
        answer = json.loads(path.read_text())
        done = set(answer.get('consolidated', []))
        for index, item in enumerate(answer['items']):
            if index in done:
                continue
            effect = route(profile, answer, item, index)
            effect['request_id'], effect['item'] = answer['request_id'], index
            if live and effect['action'] != 'hold':
                perform(effect, runner)
                answer.setdefault('consolidated', []).append(index)
                checkpoint(path, answer)
                effect['performed'] = True
            effects.append(effect)
    return effects


def perform(effect, runner):
    action = effect['action']
    if action == 'add-text':
        runner(effect['argv'], check=True, capture_output=True, text=True)
    elif action in {'skill-proposal', 'context-proposal'}:
        if not effect.get('file'):
            raise ValueError(f'{action} needs a configured outbox')
        target = Path(effect['file'])
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise ValueError('proposal file already exists; nothing is overwritten')
        target.write_text(effect['body'])
    elif action == 'append-log':
        with open(effect['log'], 'a', encoding='utf-8') as handle:
            handle.write(effect['entry'])
    else:
        raise ValueError(f'unsupported effect {action}')


def night_report(result, profile):
    budget = profile['budget']
    lines = [f"# Sleep harvest · {result['being']} · {result['planned_at'][:10]}", '',
             f"Mode: **{result['mode']}**" + (' (nothing was sent)' if result['mode'] == 'dry-run' else ''),
             '',
             f"Quota: {result['quota']['state']}" + (f" ({result['quota']['reason']})" if result['quota'].get('reason') else ''),
             '',
             f"Budget: at most {budget.get('max_sessions_per_night', 6)} sessions per night; "
             f"a session needs {budget.get('min_completed_turns', 2)} or more new completed turns.", '']
    if result['requests']:
        lines += ['## Would ask' if result['mode'] == 'dry-run' else '## Asked', '',
                  '| Session | New turns | Since | Through | Busy now | Request |', '|---|---|---|---|---|---|']
        for item in result['requests']:
            lines.append(f"| {item['title']} | {item['new_turns']} | {item['since'][:16].replace('T', ' ')} | "
                         f"{item['through_at'][:16].replace('T', ' ')} | "
                         f"{'yes (held until idle)' if item['busy_now'] else 'no'} | {item['request_id'][:8]} |")
        lines.append('')
    if result['deferred_by_quota']:
        lines += ['## Deferred by quota', ''] + [f"- {i['title']}" for i in result['deferred_by_quota']] + ['']
    if result['skipped']:
        lines += ['## Not asked tonight', ''] + [f"- {s['title']}: {s['reason']}" for s in result['skipped']] + ['']
    lines += ['## Questionnaire', '', '~~~text',
              QUESTIONNAIRE.format(being=result['being'], since='<last harvest>'), '~~~', '']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('plan', 'requests', 'ingest', 'consolidate', 'status'):
        p = sub.add_parser(name)
        p.add_argument('--profile', required=True)
        if name == 'requests':
            p.add_argument('--parent-instruction', required=True)
            p.add_argument('--night', help='YYYY-MM-DD; defaults to the latest plan')
        if name == 'ingest':
            p.add_argument('--request-id', required=True)
            p.add_argument('--answer-file', required=True)
        if name == 'consolidate':
            p.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    profile = load_profile(args.profile)
    if args.command == 'plan':
        result = plan(profile)
        print(json.dumps(dict(requests=len(result['requests']), skipped=len(result['skipped']),
                              quota=result['quota']['state'], mode=result['mode'])))
    elif args.command == 'requests':
        nights = state_paths(profile)[3]
        night = nights / args.night if args.night else max(nights.iterdir())
        planned = json.loads((night / 'plan.json').read_text())
        for call in controller_calls(profile, planned, parent_instruction=args.parent_instruction):
            print(json.dumps(call, ensure_ascii=False))
    elif args.command == 'ingest':
        record = ingest(profile, args.request_id, Path(args.answer_file).read_text())
        print(json.dumps(dict(request_id=record['request_id'], items=len(record['items']))))
    elif args.command == 'consolidate':
        for effect in consolidate(profile, apply=args.apply):
            effect.pop('body', None)
            print(json.dumps(effect, ensure_ascii=False))
    else:
        _, cursor_path, _, nights = state_paths(profile)
        latest = max(nights.iterdir(), default=None) if nights.exists() else None
        print(json.dumps(dict(cursors=load_cursors(cursor_path)['sessions'],
                              latest_night=latest.name if latest else None)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
