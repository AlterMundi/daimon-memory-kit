#!/usr/bin/env python3
"""Convert what an installation still has under the project's former name, once, at its v4 update.

  lists FILE...              add DMK_* beside HMK_* in MCP lists, env files and wrappers. Programs of
                             before ignore the added names, so this goes first and cuts nobody.
  lists --drop FILE...       remove HMK_*, and the old recall tool, when nothing reads them any more.
  bindings FILE...           the memory binding's schema. Do it in the same act that selects v4.
  projections --database DB --preimage FILE
                             give Daimon projections their v2 identifiers, in the same act too.
  projections --undo ...     put back the identifiers that the pre-image kept.
  restore FILE...            put back the copy that `lists` or `bindings` kept (FILE.before-dmk*).

Nothing is changed without --apply. The capture store is not converted: its binding is part of the
identity of every stream it already wrote. Let the former worker finish what it has, then v4 starts
an empty store with its own activation baseline (docs/dmk-naming.md).

This module and legacy_names are the only ones that know the old name. It is deleted when the last
installation has updated.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile

OLD, NEW = 'HMK_', 'DMK_'
BINDING = ('hmk.deep-recall.binding/v1', 'dmk.deep-recall.binding/v1')
TOOL = ('hmk_recall', 'dmk_recall')
ASSIGNMENT = re.compile(r'^(\s*(?:export\s+)?)HMK_([A-Z0-9_]+=.*)$', re.S)
ANY_ASSIGNMENT = re.compile(r'\b(HMK|DMK)_([A-Z0-9_]+)\s*=')
# DaimonApp's Gateway recognises a session by the exact command that it was recorded with. This list of
# earlier commands is history: nobody runs it, and a changed word would leave those sessions behind.
HISTORY = 'dmkResumeCommands'
OLD_NAMESPACE = 'hmk:daimon-namespace:v1:'
SUFFIX = '.before-dmk'


def added(value):
    """The same document with a DMK_ twin after every HMK_ variable that has none."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out[key] = item if key == HISTORY else added(item)
            twin = NEW + key[len(OLD):] if key.startswith(OLD) else None
            if twin and twin not in value:
                out[twin] = added(item)
        return out
    if isinstance(value, list):
        out = []
        have = {item.split('=', 1)[0] for item in value if isinstance(item, str) and '=' in item}
        for item in value:
            out.append(added(item))
            match = ASSIGNMENT.match(item) if isinstance(item, str) else None
            if match and NEW + match[2].split('=', 1)[0] not in have:
                out.append(f'{match[1]}{NEW}{match[2]}')
        return out
    return value


def dropped(value):
    """The same document with DMK_ names only. A HMK_ variable that has no equal twin is refused."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key.startswith(OLD) and value.get(NEW + key[len(OLD):]) != item:
                raise ValueError(f'{key} has no equal {NEW}{key[len(OLD):]}')
        return {key: item if key == HISTORY else dropped(item) for key, item in value.items() if not key.startswith(OLD)}
    if isinstance(value, list):
        out = []
        for item in value:
            match = ASSIGNMENT.match(item) if isinstance(item, str) else None
            if match:
                if f'{match[1]}{NEW}{match[2]}' not in value:
                    raise ValueError(f"{OLD}{match[2].split('=', 1)[0]} has no equal {NEW} twin")
                continue
            item = TOOL[1] if item == TOOL[0] else dropped(item)
            if item == TOOL[1] and item in out:
                continue
            out.append(item)
        return out
    return value


def in_use(value):
    if isinstance(value, dict):
        return {key: in_use(item) for key, item in value.items() if key != HISTORY}
    return [in_use(item) for item in value] if isinstance(value, list) else value


def document(text, change):
    """`change` over a JSON document, or over the lines of anything else (an env file, a wrapper)."""
    try:
        value = json.loads(text)
    except ValueError:
        out = read = '\n'.join(change(text.split('\n')))
    else:
        changed = change(value)
        out = text if changed == value else json.dumps(changed, indent=2, ensure_ascii=False) + '\n'
        read = json.dumps(in_use(changed), ensure_ascii=False)
    # A form that `change` does not know (TOML, `Environment=` of a unit, a line of shell) is said, not passed over.
    names = {prefix: {name for found, name in ANY_ASSIGNMENT.findall(read) if found == prefix} for prefix in ('HMK', 'DMK')}
    if left := names['HMK'] - (names['DMK'] if change is added else set()):
        raise ValueError(f"not converted: {', '.join(sorted(OLD + name for name in left))}; change this file by hand")
    return out


def binding(text):
    value = json.loads(text)
    if not isinstance(value, dict) or value.get('schema') not in BINDING:
        raise ValueError('not a memory binding')
    if value['schema'] == BINDING[1]:
        return text
    return json.dumps(dict(value, schema=BINDING[1]), indent=2, ensure_ascii=False) + '\n'


def private(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError(f'{path} is not a regular file that only its owner writes')
    return path, info


def replace(path, info, data):
    """`path` with `data`, whole or not at all, with the mode it had."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.')
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(name, stat.S_IMODE(info.st_mode))
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def convert(paths, change, *, suffix, apply):
    """Every file is read and converted before the first one is written, and its copy kept."""
    work = []
    for name in paths:
        path, info = private(name)
        before = path.read_bytes()
        try:
            after = change(before.decode()).encode()
        except ValueError as error:
            raise ValueError(f'{path}: {error}') from error
        work.append((path, info, before, after))
    if apply:
        for path, info, before, after in work:
            copy = path.with_name(path.name + suffix)
            if before == after:
                continue
            if copy.exists() and copy.read_bytes() != before:
                raise ValueError(f'{copy} exists and is another copy; nothing more was changed')
            replace(copy, info, before)
            replace(path, info, after)
    return [dict(file=str(path), changed=before != after, old_name_left=len(re.findall(b'hmk', after, re.I)))
            for path, _, before, after in work]


def restore(paths, *, suffix, apply):
    work = []
    for name in paths:
        path, info = private(name)
        copy, _ = private(path.with_name(path.name + suffix))
        work.append((path, info, copy.read_bytes()))
    if apply:
        for path, info, data in work:
            replace(path, info, data)
    return [dict(file=str(path), restored=apply) for path, _, _ in work]


def projections(database, preimage, *, apply):
    """Rebuild the projections under the v2 domain in one transaction, in place: the chapter, its
    record UID and its text stay. Each namespace is checked against its own manifest first, so
    only what the former version would have verified is renamed. Past receipts stay as they are."""
    import daimon_projection as projection
    path = Path(database).resolve(strict=True)
    con = sqlite3.connect(path.as_uri() + ('?mode=rw' if apply else '?mode=ro'), uri=True, timeout=30,
                          isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='daimon_projection_namespaces'").fetchone():
            return dict(namespaces=0, projections=0, applied=False)
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
        con.execute('PRAGMA defer_foreign_keys=ON')
        spaces = [dict(r) for r in con.execute('SELECT * FROM daimon_projection_namespaces')
                  if r['namespace_id'].startswith(OLD_NAMESPACE)]
        changes, saved = [], []
        for space in spaces:
            rows = [dict(r) for r in con.execute(
                'SELECT * FROM daimon_projections WHERE namespace_id=? ORDER BY memory_id', (space['namespace_id'],))]
            _, manifest = projection.ProjectionAPI._current_manifest(con, space['namespace_id'])
            if manifest != space['current_manifest_hash']:
                raise ValueError('a projection namespace does not match its own manifest; nothing was changed')
            for row in rows:
                if row['active']:
                    projection.ProjectionAPI._verified_text(con, row)
            identity = {key: space[key] for key in
                        ('source_instance', 'subject_me_id', 'projector_id', 'projector_version')}
            changes.append((space, rows, projection.namespace_id(identity)))
            saved.append(dict(namespace=space, projections=rows))
        count = dict(namespaces=len(spaces), projections=sum(len(rows) for _, rows, _ in changes))
        if not apply or not spaces:
            con.execute('ROLLBACK')
            return dict(count, applied=False)
        with open(preimage, 'x', opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
            json.dump(dict(database=str(path), namespaces=saved), out, indent=2)
            out.flush()
            os.fsync(out.fileno())
        for space, rows, renamed in changes:
            con.execute('UPDATE daimon_projection_namespaces SET namespace_id=? WHERE namespace_id=?',
                        (renamed, space['namespace_id']))
            for row in rows:
                identifier = projection.projection_id(renamed, row['memory_id'])
                con.execute('UPDATE daimon_projections SET projection_id=?, namespace_id=? WHERE projection_id=?',
                            (identifier, renamed, row['projection_id']))
                con.execute("UPDATE books SET slug=? WHERE source_kind='daimon-projection' AND id="
                            '(SELECT book_id FROM chapters WHERE id=?)',
                            ('daimon-' + identifier.rsplit(':', 1)[-1].lower(), row['chapter_id']))
            _, manifest = projection.ProjectionAPI._current_manifest(con, renamed)
            con.execute('UPDATE daimon_projection_namespaces SET current_manifest_hash=? WHERE namespace_id=?',
                        (manifest, renamed))
        con.execute('COMMIT')
        return dict(count, applied=True)
    except BaseException:
        if con.in_transaction:
            con.execute('ROLLBACK')
        raise
    finally:
        con.close()


def projections_back(database, preimage, *, apply):
    """The identifiers of before, for the way back to v3. Only over the rows that the conversion left: if
    v4 projected in between, nothing is changed. v3 recalls v2 rows either way; it cannot verify or renew them."""
    import daimon_projection as projection
    path = Path(database).resolve(strict=True)
    kept = json.loads(private(preimage)[0].read_text())
    if kept['database'] != str(path):
        raise ValueError('this pre-image is of another database')
    con = sqlite3.connect(path.as_uri() + ('?mode=rw' if apply else '?mode=ro'), uri=True, timeout=30,
                          isolation_level=None)
    con.row_factory = sqlite3.Row
    ids = ('projection_id', 'namespace_id', 'current_manifest_hash')

    def same(row, before):
        return {k: v for k, v in dict(row).items() if k not in ids} == {k: v for k, v in before.items() if k not in ids}
    try:
        con.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
        con.execute('PRAGMA defer_foreign_keys=ON')
        count = 0
        for item in kept['namespaces']:
            old, rows = item['namespace'], item['projections']
            renamed = projection.namespace_id({key: old[key] for key in (
                'source_instance', 'subject_me_id', 'projector_id', 'projector_version')})
            find = 'SELECT * FROM daimon_projection_namespaces WHERE namespace_id=?'
            space, before = (con.execute(find, (name,)).fetchone() for name in (renamed, old['namespace_id']))
            if before is not None and space is None:
                continue  # it is already back
            now = con.execute('SELECT * FROM daimon_projections WHERE namespace_id=? ORDER BY memory_id', (renamed,)).fetchall()
            if (before is not None or space is None or not same(space, old) or len(now) != len(rows)
                    or not all(same(a, b) for a, b in zip(now, rows))):
                raise ValueError('a projection changed after the conversion; nothing was changed. v3 still recalls it')
            count += 1
            if not apply:
                continue
            for row, was in zip(now, rows):
                con.execute('UPDATE daimon_projections SET projection_id=?, namespace_id=? WHERE projection_id=?',
                            (was['projection_id'], old['namespace_id'], row['projection_id']))
                con.execute("UPDATE books SET slug=? WHERE source_kind='daimon-projection' AND id="
                            '(SELECT book_id FROM chapters WHERE id=?)',
                            ('daimon-' + was['projection_id'].rsplit(':', 1)[-1].lower(), was['chapter_id']))
            con.execute('UPDATE daimon_projection_namespaces SET namespace_id=?, current_manifest_hash=? WHERE namespace_id=?',
                        (old['namespace_id'], old['current_manifest_hash'], renamed))
        con.execute('COMMIT' if apply else 'ROLLBACK')
        return dict(namespaces=count, applied=bool(apply and count))
    except BaseException:
        if con.in_transaction:
            con.execute('ROLLBACK')
        raise
    finally:
        con.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('lists', 'bindings', 'restore'):
        command = commands.add_parser(name)
        command.add_argument('files', nargs='+')
        command.add_argument('--apply', action='store_true')
        if name != 'bindings':
            command.add_argument('--drop', action='store_true',
                                 help='remove the old names' if name == 'lists' else 'undo `lists --drop`')
    command = commands.add_parser('projections')
    command.add_argument('--database', required=True)
    command.add_argument('--preimage', required=True, help='new private file for the rows as they were')
    command.add_argument('--undo', action='store_true', help='put them back from that file')
    command.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    suffix = SUFFIX + ('-drop' if getattr(args, 'drop', False) else '')
    try:
        if args.command == 'projections':
            result = (projections_back if args.undo else projections)(args.database, args.preimage, apply=args.apply)
        elif args.command == 'restore':
            result = restore(args.files, suffix=suffix, apply=args.apply)
        elif args.command == 'bindings':
            result = convert(args.files, binding, suffix=suffix, apply=args.apply)
        else:
            change = dropped if args.drop else added
            result = convert(args.files, lambda text: document(text, change), suffix=suffix, apply=args.apply)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f'legacy_convert: {error}', file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
