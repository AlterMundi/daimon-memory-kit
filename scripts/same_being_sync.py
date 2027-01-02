"""Finite unsigned native-memory exchange through the current DMK write API.

Packets are private migration input, never signed Matrix autobiography or
execution instructions. The caller supplies the receiving owner's existing
binding and pre-write backup lifecycle. No models, embedding, service control,
credentials, startup attention or whole-database replacement.
"""

from __future__ import annotations

from contextlib import closing
import functools
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

SCHEMA = "dmk.same-being-native/v1"
MAX_BYTES = 16 * 1024 * 1024
TOO_LARGE = "exceeds_packet_budget"
SIGNED = "signed_projection_uses_matrix_adapter"
MAX_RECORDS = 128
BINDING_FIELDS = {
    "being_ref",
    "body_ref",
    "embodiment_id",
    "incarnation_id",
    "pool_lineage",
}
VOLATILE = {"last_access", "access_count"}
PREFIX = "dmk:same-being:"
NOT_JSON = "it has a value that JSON cannot carry"
SUPERSEDED = "superseded"  # for `applied_hash`, which no digest is
RECEIVED = re.compile("^(Sync [0-9a-f]{16} )+")  # before the title of a record that came from another body


def wire(value):
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    except (ValueError, TypeError):  # as an infinite number: what it says of it can quote it
        raise ValueError(NOT_JSON) from None


def digest(value):
    return hashlib.sha256(wire(value)).hexdigest()


def binding(value):
    if (
        not isinstance(value, dict)
        or set(value) != BINDING_FIELDS
        or any(not isinstance(v, str) or not 1 <= len(v) <= 256 for v in value.values())
    ):
        raise ValueError("explicit receiving owner/pool binding required")
    return dict(value)


def source_binding(value):
    if (
        not isinstance(value, dict)
        or set(value) != BINDING_FIELDS
        or any(
            not isinstance(value.get(k), str) or not 1 <= len(value[k]) <= 256
            for k in ("being_ref", "pool_lineage")
        )
        or any(
            value.get(k) is not None
            and (not isinstance(value[k], str) or not 1 <= len(value[k]) <= 256)
            for k in ("body_ref", "embodiment_id", "incarnation_id")
        )
    ):
        raise ValueError("attributed native source binding required")
    return dict(value)


def database(path):
    path = Path(path).absolute()
    if any(p.is_symlink() for p in [path, *path.parents]):
        raise ValueError("native database alias requires local reconciliation")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("existing owner native database required")
    return path


def table(con, name):
    return (
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def record(con, chapter_id):
    row = con.execute(
        "SELECT c.*,b.title AS book_title,b.slug AS book_slug,"
        "b.source_path AS book_source_path,b.source_kind AS book_source_kind,"
        "s.name AS shelf_name FROM chapters c JOIN books b ON b.id=c.book_id "
        "JOIN shelves s ON s.id=b.shelf_id WHERE c.id=?",
        (chapter_id,),
    ).fetchone()
    return {k: v for k, v in dict(row).items() if k not in VOLATILE} if row else None


def protected(con, chapter_id):
    return (
        table(con, "daimon_projections")
        and con.execute(
            "SELECT 1 FROM daimon_projections WHERE chapter_id=?", (chapter_id,)
        ).fetchone()
        is not None
    )


def uid(row):
    return row.get("record_uid") or "legacy-row:" + str(row["id"])


def logical_key(owner, row):
    return digest(
        dict(
            being_ref=owner["being_ref"],
            pool_lineage=owner["pool_lineage"],
            record_uid=uid(row),
        )
    )


def content_ref(value):
    return dict(sha256=digest(value), bytes=len(wire(value)))


def _reference(reference):
    if (
        not isinstance(reference, dict)
        or set(reference) != {"sha256", "bytes"}
        or not re.fullmatch("[0-9a-f]{64}", reference["sha256"])
        or type(reference["bytes"]) is not int
        or not 1 <= reference["bytes"] <= MAX_BYTES
    ):
        raise ValueError("exact native revision reference required")
    return reference


def _content(con, reference, provided=None):
    _reference(reference)
    value = (provided or {}).get(reference["sha256"])
    if value is None and con is not None and table(con, "dmk_sync_content"):
        saved = con.execute(
            "SELECT value FROM dmk_sync_content WHERE sha256=?", (reference["sha256"],)
        ).fetchone()
        if saved:
            value = json.loads(saved[0])
    if value is None or content_ref(value) != reference:
        raise ValueError(
            "native revision content unavailable or changed; retain selection"
        )
    return value


def _history_rows(con, doc, provided=None):
    return [_content(con, ref, provided) for ref in doc["history"]]


def _references(doc):
    return [*doc["history"], *(v["record_ref"] for v in doc["legacy_sources"])]


def _represented(saved, row):
    """Which of its bound origins a record is now, or None if it was changed here since."""
    exact = [item for item in saved if item["applied_hash"] == digest(row)]
    # One same version can have been reached by two histories; any other coincidence is not decided here.
    if len({_version(json.loads(item["document"])["record"]) for item in exact}) > 1:
        raise ValueError("ambiguous native origin representation; preserve variants")
    return max(exact, key=lambda item: item["origin_hash"]) if exact else None


def _document(con, chapter_id, owner, contents, legacy=None):
    row = record(con, chapter_id)
    if (
        row is None
        or protected(con, chapter_id)
        or row["book_source_kind"] == "daimon-projection"
    ):
        return None
    prior, legacy_sources = [], []
    if table(con, "dmk_sync_bindings") and row.get("record_uid"):
        saved = con.execute(
            "SELECT b.origin_hash,b.applied_hash,o.document FROM dmk_sync_bindings b "
            "JOIN dmk_sync_origins o ON o.origin_hash=b.origin_hash WHERE b.target_uid=?",
            (row["record_uid"],),
        ).fetchall()
        exact = _represented(saved, row)
        if exact:
            doc = json.loads(exact["document"])
            for ref in _references(doc):
                contents[ref["sha256"]] = _content(con, ref)
            return doc
        predecessors = {
            old
            for item in saved
            for old in json.loads(item["document"])["prior_origins"]
        }
        prior = sorted(
            item["origin_hash"]
            for item in saved
            if item["origin_hash"] not in predecessors
        )
        for item in saved:
            for source in json.loads(item["document"])["legacy_sources"]:
                legacy_sources.append(source)
                ref = source["record_ref"]
                contents[ref["sha256"]] = _content(con, ref)
    managed = (row.get("book_source_path") or "").startswith(
        ("hmk-native-sync:v1:", "hmk-snapshot:")
    )
    if managed and legacy is None:
        raise ValueError(
            "legacy native provenance needs the existing selected sidecar adapter"
        )
    if legacy is not None:
        old = legacy.inspect(row, owner["pool_lineage"])
        if managed and not old["sources"]:
            raise ValueError("legacy native provenance missing; preserve generated row")
        for source in old["sources"]:
            ref = content_ref(source["original"])
            contents[ref["sha256"]] = source["original"]
            legacy_sources.append(
                dict(
                    origin_hash=source["origin_hash"],
                    pool_lineage=source["pool_lineage"],
                    record_ref=ref,
                )
            )
        if old["unchanged"] and not prior:
            original = old["sources"][0]
            row = {k: v for k, v in original["original"].items() if k not in VOLATILE}
            # Retained pool lineage does not prove a historical body/incarnation.
            owner = dict(
                owner,
                pool_lineage=original["pool_lineage"],
                body_ref=None,
                embodiment_id=None,
                incarnation_id=None,
            )
    legacy_sources = sorted(
        {digest(v): v for v in legacy_sources}.values(), key=lambda v: v["origin_hash"]
    )
    history = []
    if row.get("record_uid") and table(con, "chapter_revisions"):
        for revision in con.execute(
            "SELECT * FROM chapter_revisions WHERE record_uid=? ORDER BY revision,id",
            (row["record_uid"],),
        ):
            value = dict(revision)
            ref = content_ref(value)
            contents[ref["sha256"]] = value
            history.append(ref)
    source_owner = dict(owner, incarnation_id=None)
    return dict(
        source_binding=source_owner,
        logical_key=logical_key(owner, row),
        record=row,
        history=history,
        prior_origins=prior,
        legacy_sources=legacy_sources,
        provenance="unsigned-native-record"
        if row.get("record_uid")
        else "unsigned-legacy-pool-lineage",
    )


class PacketTooLarge(ValueError):
    """The selected page does not fit in one packet; a smaller one may."""


def export(
    database_path, owner, *, after=0, limit=64, known=(), known_content=(), legacy=None,
    omit_refused=False,
):
    """One consistent bounded page, without mutating even an older source pool.

    A record that cannot be given stops the page, or with `omit_refused` is named as omitted with its reason. Its links
    wait with it: one that went without it would be kept there as a link to nothing.
    """
    owner = binding(owner)
    path = database(database_path)
    if (
        type(after) is not int
        or after < 0
        or type(limit) is not int
        or not 1 <= limit <= MAX_RECORDS
    ):
        raise ValueError("bounded native page required")
    if not isinstance(known, (list, tuple, set)) or any(
        not re.fullmatch("[0-9a-f]{64}", k) for k in known
    ):
        raise ValueError("exact known native origin hashes required")
    if not isinstance(known_content, (list, tuple, set)) or any(
        not re.fullmatch("[0-9a-f]{64}", k) for k in known_content
    ):
        raise ValueError("exact known native revision hashes required")
    known, known_content = set(known), set(known_content)
    contents = {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as con:
        con.row_factory = sqlite3.Row
        con.execute("BEGIN")
        candidates = con.execute(
            "SELECT id FROM chapters WHERE id>? ORDER BY id LIMIT ?", (after, limit + 1)
        ).fetchall()
        selected = candidates[:limit]
        documents, by_id, omissions, refused = [], {}, [], {}

        def document(chapter_id):
            try:
                doc = _document(con, chapter_id, owner, contents, legacy)
                return doc and (digest(doc), doc)
            except (ValueError, KeyError, TypeError) as error:
                if not omit_refused:
                    raise
                # Only what this program says: another error could quote what the record has.
                refused[chapter_id] = str(error) if type(error) is ValueError else type(error).__name__

        for item in selected:
            given = document(item["id"])
            if given is None:
                omissions.append(
                    dict(chapter_id=item["id"], reason=refused.get(item["id"], SIGNED))
                )
                continue
            key, doc = given
            by_id[item["id"]] = key
            if key not in known:
                documents.append(dict(origin_hash=key, document=doc))
        edges = []
        if selected and table(con, "chapter_links"):
            ids = [r["id"] for r in selected]
            placeholders = ",".join("?" for _ in ids)
            for edge in con.execute(
                f"SELECT * FROM chapter_links WHERE src_chapter_id IN ({placeholders}) "
                f"OR dst_chapter_id IN ({placeholders}) ORDER BY id",
                (*ids, *ids),
            ):
                row = dict(edge)
                endpoints = []
                for endpoint in ("src_chapter_id", "dst_chapter_id"):
                    if row[endpoint] not in by_id:
                        given = None if row[endpoint] in refused else document(row[endpoint])
                        by_id[row[endpoint]] = given[0] if given else None
                    endpoints.append(by_id[row[endpoint]])
                if row["src_chapter_id"] in refused or row["dst_chapter_id"] in refused:
                    continue
                if omit_refused:
                    try:
                        wire(row)
                    except ValueError as error:
                        if row["src_chapter_id"] in ids:  # said once, also if its other end is on another page
                            omissions.append(dict(chapter_id=row["src_chapter_id"], reason=f"a link of it: {error}"))
                        continue
                edges.append(
                    dict(
                        source_origin=endpoints[0],
                        target_origin=endpoints[1],
                        original=row,
                    )
                )
    needed = {
        ref["sha256"] for entry in documents for ref in _references(entry["document"])
    }
    packet = dict(
        schema=SCHEMA,
        being_ref=owner["being_ref"],
        exporter=owner,
        content=[
            dict(content_ref(contents[k]), value=contents[k])
            for k in sorted(needed - known_content)
        ],
        records=documents,
        links=edges,
        omissions=omissions,
        cursor=selected[-1]["id"] if selected else after,
        more=len(candidates) > limit,
    )
    if len(wire(packet)) > MAX_BYTES:
        raise PacketTooLarge(
            "native packet exceeds budget; select a smaller page, preserve originals"
        )
    return packet


def _validate_packet(packet, owner, *, con=None, require_closure=True):
    owner = binding(owner)
    if (
        not isinstance(packet, dict)
        or set(packet)
        != {
            "schema",
            "being_ref",
            "exporter",
            "records",
            "content",
            "links",
            "omissions",
            "cursor",
            "more",
        }
        or packet["schema"] != SCHEMA
        or packet["being_ref"] != owner["being_ref"]
        or binding(packet["exporter"])["being_ref"] != owner["being_ref"]
        or len(wire(packet)) > MAX_BYTES
        or not isinstance(packet["records"], list)
        or len(packet["records"]) > MAX_RECORDS
        or type(packet["cursor"]) is not int
        or packet["cursor"] < 0
        or type(packet["more"]) is not bool
        or not isinstance(packet["links"], list)
        or not isinstance(packet["omissions"], list)
    ):
        raise ValueError("same-being bounded native packet required")
    if not isinstance(packet["content"], list):
        raise ValueError("bounded native revision content required")
    provided = {}
    for blob in packet["content"]:
        if (
            not isinstance(blob, dict)
            or set(blob) != {"sha256", "bytes", "value"}
            or content_ref(blob["value"]) != {k: blob[k] for k in ("sha256", "bytes")}
            or blob["sha256"] in provided
        ):
            raise ValueError("native revision content hash mismatch")
        provided[blob["sha256"]] = blob["value"]
    seen = set()
    needed = set()
    for entry in packet["records"]:
        if not isinstance(entry, dict) or set(entry) != {"origin_hash", "document"}:
            raise ValueError("closed native origin entry required")
        doc = entry["document"]
        if (
            not isinstance(doc, dict)
            or set(doc)
            != {
                "source_binding",
                "logical_key",
                "record",
                "history",
                "prior_origins",
                "legacy_sources",
                "provenance",
            }
            or digest(doc) != entry["origin_hash"]
            or entry["origin_hash"] in seen
            or source_binding(doc["source_binding"])["being_ref"] != owner["being_ref"]
            or doc["source_binding"]["incarnation_id"] is not None
            or logical_key(doc["source_binding"], doc["record"]) != doc["logical_key"]
            or doc["record"]["book_source_kind"] == "daimon-projection"
            or doc["record"]["shelf_name"] == "daimon-projection"
            or not isinstance(doc["history"], list)
            or not isinstance(doc["legacy_sources"], list)
        ):
            raise ValueError("native origin history/hash mismatch")
        row = doc["record"]
        if (
            not isinstance(doc["prior_origins"], list)
            or doc["prior_origins"] != sorted(set(doc["prior_origins"]))
            or any(
                not re.fullmatch("[0-9a-f]{64}", item) for item in doc["prior_origins"]
            )
        ):
            raise ValueError("exact prior native origins required")
        if doc["provenance"] not in {
            "unsigned-native-record",
            "unsigned-legacy-pool-lineage",
        }:
            raise ValueError("unsigned native provenance required")
        for ref in doc["history"]:
            _reference(ref)
            needed.add(ref["sha256"])
            if (
                not require_closure
                and con is None
                and ref.get("sha256") not in provided
            ):
                continue
            revision = _content(con, ref, provided)
            if not isinstance(revision, dict) or not {
                "snapshot_json",
                "record_uid",
                "revision",
                "reason",
                "archived_at",
            } <= set(revision):
                raise ValueError("complete native revision snapshot required")
            snapshot = json.loads(revision["snapshot_json"])
            if (
                not isinstance(snapshot, dict)
                or not isinstance(snapshot.get("raw"), str)
                or not isinstance(snapshot.get("spr"), str)
                or revision["record_uid"] != row.get("record_uid")
            ):
                raise ValueError("native revision source differs")
        legacy_keys = []
        for source in doc["legacy_sources"]:
            if (
                not isinstance(source, dict)
                or set(source) != {"origin_hash", "pool_lineage", "record_ref"}
                or not isinstance(source["pool_lineage"], str)
                or not 1 <= len(source["pool_lineage"]) <= 256
                or not re.fullmatch("[0-9a-f]{64}", source["origin_hash"])
            ):
                raise ValueError("exact legacy native source required")
            legacy_keys.append(source["origin_hash"])
            ref = _reference(source["record_ref"])
            needed.add(ref["sha256"])
            if not require_closure and con is None and ref["sha256"] not in provided:
                continue
            from legacy_native_sync import original_hash

            original = _content(con, ref, provided)
            if (
                not isinstance(original, dict)
                or original_hash(source["pool_lineage"], original)
                != source["origin_hash"]
            ):
                raise ValueError("legacy source origin differs")
        if legacy_keys != sorted(set(legacy_keys)):
            raise ValueError("unique ordered legacy sources required")
        if (
            not isinstance(row["raw"], str)
            or not isinstance(row["spr"], str)
            or not isinstance(json.loads(row["tags_json"]), list)
            or not isinstance(row["importance"], (int, float))
            or not math.isfinite(row["importance"])
        ):
            raise ValueError("native content is not representable")
        seen.add(entry["origin_hash"])
    if set(provided) - needed:
        raise ValueError("unselected native revision content refused")
    for edge in packet["links"]:
        if not isinstance(edge, dict) or set(edge) != {
            "source_origin",
            "target_origin",
            "original",
        }:
            raise ValueError("closed native edge required")
        for key in ("source_origin", "target_origin"):
            if edge[key] is not None and not re.fullmatch("[0-9a-f]{64}", edge[key]):
                raise ValueError("exact native edge reference required")
    return owner


def _schema(con, owner):
    con.execute("CREATE TABLE IF NOT EXISTS dmk_sync_owner(being_ref TEXT PRIMARY KEY)")
    prior = con.execute("SELECT being_ref FROM dmk_sync_owner").fetchall()
    if prior and (len(prior) != 1 or prior[0][0] != owner["being_ref"]):
        raise ValueError("native pool belongs to another being")
    con.execute("INSERT OR IGNORE INTO dmk_sync_owner VALUES(?)", (owner["being_ref"],))
    con.execute(
        "CREATE TABLE IF NOT EXISTS dmk_sync_content(sha256 TEXT PRIMARY KEY,byte_length INTEGER NOT NULL,value TEXT NOT NULL)"
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS dmk_sync_origins(origin_hash TEXT PRIMARY KEY,"
        "logical_key TEXT NOT NULL,document TEXT NOT NULL)"
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS dmk_sync_bindings(origin_hash TEXT PRIMARY KEY "
        "REFERENCES dmk_sync_origins(origin_hash),target_uid TEXT NOT NULL,applied_hash TEXT NOT NULL,original_native INTEGER NOT NULL)"
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS dmk_sync_operations(operation_id TEXT PRIMARY KEY,"
        "packet_hash TEXT NOT NULL,binding_hash TEXT NOT NULL,result TEXT NOT NULL)"
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS dmk_sync_edges(edge_hash TEXT PRIMARY KEY,"
        "document TEXT NOT NULL,state TEXT NOT NULL)"
    )


def _stands_for(con, record_uid, row):
    """The documents of the origins that a record is now: one, or several that are the same version."""
    return [json.loads(saved[0]) for saved in con.execute(
        "SELECT o.document FROM dmk_sync_bindings b JOIN dmk_sync_origins o ON o.origin_hash=b.origin_hash "
        "WHERE b.target_uid=? AND b.applied_hash=?", (record_uid, digest(row)))]


def _bind(con, origin, doc, row, native):
    """From now on a record stands for this origin, and no more for what it stood for before, also when the two left the
    same bytes here: a correction that undid another is a version of its own, and what comes from the one before it is a
    branch beside it. Two histories of one same version are both it."""
    version, now = _version(doc["record"]), digest(row)
    con.execute(
        "INSERT INTO dmk_sync_origins VALUES(?,?,?)",
        (origin, doc["logical_key"], wire(doc).decode()),
    )
    stands = _stands_for(con, row["record_uid"], row)
    if native and any(_version(other["record"]) != version for other in stands):
        now = SUPERSEDED  # an echo of what the record was before it went on
    elif any(_version(other["record"]) != version for other in stands):
        con.execute("UPDATE dmk_sync_bindings SET applied_hash=? WHERE target_uid=? AND applied_hash=?",
                    (SUPERSEDED, row["record_uid"], now))
    con.execute("INSERT INTO dmk_sync_bindings VALUES(?,?,?,?)", (origin, row["record_uid"], now, native))


def _bound_record(con, origin):
    saved = con.execute(
        "SELECT target_uid,applied_hash FROM dmk_sync_bindings WHERE origin_hash=?",
        (origin,),
    ).fetchone()
    if not saved:
        return None
    row = con.execute(
        "SELECT id FROM chapters WHERE record_uid=?", (saved["target_uid"],)
    ).fetchone()
    if (
        row is None
        or protected(con, row["id"])
        or digest(record(con, row["id"])) != saved["applied_hash"]
    ):
        raise ValueError(
            "imported native record changed; preserve local variant before reconciliation"
        )
    return row["id"]


REVISED = (
    "revision",
    "raw",
    "spr",
    "title",
    "tags_json",
    "importance",
    "engram_type",
    "event_ts",
    "actor",
    "location_json",
    "source_metadata_json",
)


def _version(value):
    """What tells one version of a record from another: its number and all that a revision may change. A live record and
    an archived one name their source apart."""
    if "snapshot_json" in value:
        old = json.loads(value["snapshot_json"])
        source = (old["source_kind"], old["source_path"])
        value = dict(old, revision=value["revision"])
    else:
        source = (value["book_source_kind"], value["book_source_path"])
    return (*(value.get(k) for k in REVISED), *source)


def already_lived(con, doc):
    """Whether this version of a record is one that this memory went through, and not the one it has now.

    Proven by that exact version in the record's own history, if it is of this pool, or in that of a version it received.
    The same UID, text or number alone proves nothing: after a restore, what comes back may be newer than what is here,
    or a branch of it.
    """
    source, lived = doc["record"], []
    if table(con, "dmk_sync_origins"):
        for saved in con.execute(
            "SELECT document FROM dmk_sync_origins WHERE logical_key=?",
            (doc["logical_key"],),
        ).fetchall():
            lived += _history_rows(con, json.loads(saved["document"]))
    row = con.execute(
        "SELECT id FROM chapters WHERE record_uid=?", (source.get("record_uid"),)
    ).fetchone()
    if row:
        here = record(con, row["id"])
        if all(here.get(k) == v for k, v in source.items()):
            return False
        lived.append(here)
        if table(con, "chapter_revisions"):
            lived += con.execute(
                "SELECT revision,snapshot_json FROM chapter_revisions WHERE record_uid=?",
                (source["record_uid"],),
            ).fetchall()
    return _version(source) in map(_version, map(dict, lived))


def _continues(con, doc, previous):
    current, old = doc["record"], previous["record"]
    if (
        not current.get("record_uid")
        or current.get("record_uid") != old.get("record_uid")
        or doc["source_binding"] != previous["source_binding"]
        or current.get("revision", 0) <= old.get("revision", 0)
    ):
        return False
    return _version(old) in map(_version, _history_rows(con, doc))


def _superseded(con, origin):
    """Whether this origin is kept here as what a record was, and no more as what it is."""
    saved = con.execute(
        "SELECT 1 FROM dmk_sync_bindings b JOIN chapters c ON c.record_uid=b.target_uid WHERE b.origin_hash=?", (origin,)
    ).fetchone()
    if saved is None:
        raise ValueError("native origin lost its receiving binding")
    try:
        _bound_record(con, origin)
    except ValueError:
        return True
    return False


def _reconcile(con, entries):
    """The effects of a receipt, as they are now. What it took already as superseded was no effect on a record: of that, only
    that it is kept."""
    for entry in entries:
        if entry.get("superseded"):
            _superseded(con, entry["origin_hash"])
        elif _bound_record(con, entry["origin_hash"]) is None:
            raise ValueError("native origin lost its receiving binding")


def _own_origins(con, owner, legacy=None):
    """{origin: chapter} of what this memory gives now. What was written here has no binding until it returns."""
    found = {}
    for (chapter_id,) in con.execute("SELECT id FROM chapters ORDER BY id").fetchall():
        try:
            doc = _document(con, chapter_id, owner, {}, legacy)
            origin = digest(doc) if doc else None
        except ValueError:  # its provenance cannot be told, or its value cannot be given: nothing is said to come from it
            continue
        if origin:
            found[origin] = chapter_id
    return found


def _corrected(con, doc, owner, legacy, own_origins):
    """The record here that another body corrected, if it is still exactly what that body had before its correction.

    A body that corrects a record it was given writes it as its own, and names the origins that the record was. Whoever has
    one of them as it was goes on in the same record; changed here since, or held here by two records, both stay.
    """
    targets = set()
    for origin in doc["prior_origins"]:
        try:
            target = _bound_record(con, origin)
        except ValueError:  # changed here since
            continue
        if target is None:
            target = own_origins().get(origin)
            if target is not None and digest(_document(con, target, owner, {}, legacy)) != origin:
                continue  # it went on since, by another entry of this same packet
        if target is not None:
            targets.add(target)
    target = targets.pop() if len(targets) == 1 else None
    return None if target is None or protected(con, target) else target


def _import(memory, con, entry, owner, legacy=None, own_origins=dict):
    origin, doc = entry["origin_hash"], entry["document"]
    old = con.execute(
        "SELECT document FROM dmk_sync_origins WHERE origin_hash=?", (origin,)
    ).fetchone()
    if old:
        if json.loads(old["document"]) != doc:
            raise ValueError("native origin bytes changed")
        target = _bound_record(con, origin)
        if target is None:
            raise ValueError("native origin lost its receiving binding")
        return target, False
    source = doc["record"]
    preserve_text = (
        source["spr"] == ""
        or memory.normalize_text(source["raw"]) != source["raw"]
        or memory.normalize_text(source["spr"]) != source["spr"]
    )
    text_options = {"preserve_text": True} if preserve_text else {}
    legacy_target = restored = None
    for alias in doc["legacy_sources"]:
        original = _content(con, alias["record_ref"])
        if {k: v for k, v in original.items() if k not in VOLATILE} == source and alias[
            "pool_lineage"
        ] == doc["source_binding"]["pool_lineage"]:
            # IDs in the old merged pool are not source IDs. Resolve only an
            # unchanged receiving sidecar binding, never a similarity guess.
            if legacy is not None:
                legacy_target = legacy.receiving(
                    con, alias["origin_hash"], owner["pool_lineage"]
                )
            break
    if (not doc["legacy_sources"] or source.get("record_uid")) and doc[
        "source_binding"
    ]["pool_lineage"] == owner["pool_lineage"]:
        own = (
            con.execute(
                "SELECT id FROM chapters WHERE record_uid=?",
                (source.get("record_uid"),),
            ).fetchone()
            if source.get("record_uid")
            else con.execute(
                "SELECT id FROM chapters WHERE id=?", (source["id"],)
            ).fetchone()
        )
        if own:
            actual = record(con, own["id"])
            changed = any(actual.get(k) != v for k, v in source.items())
            if protected(con, own["id"]) or (
                changed and (not source.get("record_uid") or already_lived(con, doc))
            ):
                raise ValueError(
                    "original native record changed; retain its local correction"
                )
            if not changed:
                _bind(con, origin, doc, actual, 1)
                return own["id"], False
            # This pool was restored, or its own version went another way since: one that follows from what is here
            # goes on in the same record, and any other stays beside it. So does one that another body corrected since.
            if _continues(con, doc, dict(doc, record=actual)) and all(
                    other["logical_key"] == doc["logical_key"] for other in _stands_for(con, actual["record_uid"], actual)):
                restored = own["id"]
    title = str(source["title"] or source["book_title"])
    if restored is None:
        title = "Sync " + origin[:16] + " " + RECEIVED.sub("", title)
    if restored is None and con.execute(
        "SELECT 1 FROM books b JOIN shelves s ON s.id=b.shelf_id WHERE s.name=? AND b.slug=?",
        (source["shelf_name"], memory.slugify(title)),
    ).fetchone():
        raise ValueError("native import title collision; existing content preserved")
    metadata = json.loads(source.get("source_metadata_json") or "{}")
    mirrors = con.execute(
        "SELECT b.target_uid,b.applied_hash,o.document FROM dmk_sync_bindings b "
        "JOIN dmk_sync_origins o ON o.origin_hash=b.origin_hash WHERE o.logical_key=? "
        "AND b.original_native=0",
        (doc["logical_key"],),
    ).fetchall()
    continuing = []
    for mirror in mirrors:
        native = con.execute(
            "SELECT id FROM chapters WHERE record_uid=?", (mirror["target_uid"],)
        ).fetchone()
        if (
            not native
            or digest(record(con, native["id"])) != mirror["applied_hash"]
        ):
            continue
        previous = json.loads(mirror["document"])
        if _version(previous["record"]) == _version(source):
            # The same version, reached by another history (it was written again after a restore): it is one.
            _bind(con, origin, doc, record(con, native["id"]), 0)
            return native["id"], False
        if _continues(con, doc, previous):
            continuing.append(native["id"])
    if len(set(continuing)) > 1:
        raise ValueError("ambiguous receiving correction; preserve variants")
    corrected = None
    if restored is None and not continuing and legacy_target is None:
        corrected = _corrected(con, doc, owner, legacy, own_origins)
    if legacy_target is not None and protected(con, legacy_target):
        raise ValueError("signed receiving row is not native memory")
    if restored is not None or continuing or legacy_target is not None or corrected is not None:
        target = (
            restored
            if restored is not None
            else continuing[0]
            if continuing
            else legacy_target
            if legacy_target is not None
            else corrected
        )
        before = record(con, target)
        source_path = source["book_source_path"] if restored is not None else PREFIX + origin
        if (continuing or corrected is not None) and not (before["book_source_path"] or "").startswith(PREFIX):
            # It was written here: it keeps its own title and source, and not the ones that it was received with there.
            title = RECEIVED.sub("", str(source["title"] or source["book_title"]))
            had = str(before["title"] or before["book_title"])
            title = had if RECEIVED.sub("", had) == title else title
            source_path = source["book_source_path"]
            if (source_path or "").startswith(PREFIX):
                source_path = before["book_source_path"]
        elif (continuing or corrected is not None) and RECEIVED.sub("", str(before["title"])) == RECEIVED.sub("", title):
            title = before["title"]  # the name that it was received with: another one is as another text, for who searches
        memory.update_chapter(
            target,
            content=source["raw"],
            title=title,
            tags=json.loads(source["tags_json"]),
            importance=source["importance"],
            source_path=source_path,
            source_kind=source["book_source_kind"],
            engram_type=source.get("engram_type"),
            event_ts=source.get("event_ts"),
            actor=source.get("actor"),
            location=json.loads(source["location_json"])
            if source.get("location_json")
            else None,
            metadata=metadata,
            summary=source["spr"],
            expected_revision=before["revision"],
            _con=con,
            **text_options,
        )
        if restored is not None:  # it is that version, not a new one made here
            con.execute(
                "UPDATE chapters SET revision=? WHERE id=?",
                (source["revision"], target),
            )
    else:
        target = memory.add_text(
            source["shelf_name"],
            title,
            source["raw"],
            tags=json.loads(source["tags_json"]),
            importance=source["importance"],
            source_path=PREFIX + origin,
            source_kind=source["book_source_kind"],
            replace=False,
            engram_type=source.get("engram_type"),
            event_ts=source.get("event_ts"),
            actor=source.get("actor"),
            location=json.loads(source["location_json"])
            if source.get("location_json")
            else None,
            metadata=metadata,
            summary=source["spr"],
            _con=con,
            **text_options,
        )
    copied = record(con, target)
    if copied["raw"] != source["raw"] or copied["spr"] != source["spr"]:
        raise ValueError("native import would normalize original content")
    if source.get("embed_disabled") and not copied.get("embed_disabled"):
        raise ValueError("native import would relax original embedding policy")
    # The canonical native API creates receiving identity/history. Original UID,
    # full fields and revisions stay immutable in the attributed origin ledger.
    _bind(con, origin, doc, copied, 0)
    return target, True


def _edges(memory, con):
    for saved in con.execute(
        "SELECT edge_hash,document,state FROM dmk_sync_edges WHERE state IN ('pending','waiting_for_endpoint')"
    ).fetchall():
        edge = json.loads(saved["document"])
        if edge["source_origin"] is None or edge["target_origin"] is None:
            state = "signed_or_missing_endpoint_retained"
        else:
            try:
                source, target = (
                    _bound_record(con, edge[k])
                    for k in ("source_origin", "target_origin")
                )
            except ValueError:
                state = "conflicting_endpoint_preserved"
            else:
                if source is None or target is None:
                    state = "waiting_for_endpoint"
                else:
                    row = edge["original"]
                    existing = con.execute(
                        "SELECT weight,note FROM chapter_links WHERE src_chapter_id=? "
                        "AND dst_chapter_id=? AND link_type=?",
                        (source, target, row["link_type"]),
                    ).fetchone()
                    if existing and (existing["weight"], existing["note"]) != (
                        row["weight"],
                        row["note"],
                    ):
                        state = "conflicting_edge_preserved"
                    else:
                        if not existing:
                            memory.add_link(
                                source,
                                target,
                                row["link_type"],
                                weight=row["weight"],
                                note=row["note"],
                                _con=con,
                            )
                        state = "applied"
        con.execute(
            "UPDATE dmk_sync_edges SET state=? WHERE edge_hash=?",
            (state, saved["edge_hash"]),
        )


def _link_states(con, packet, *, verify=False):
    counts = dict(applied=0, pending=0, preserved_conflicts=0)
    for edge in packet["links"]:
        saved = con.execute(
            "SELECT state FROM dmk_sync_edges WHERE edge_hash=?", (digest(edge),)
        ).fetchone()
        if saved is None:
            raise ValueError("native edge receipt unavailable")
        state = saved["state"]
        if state == "applied":
            if verify:
                source, target = (
                    _bound_record(con, edge[k])
                    for k in ("source_origin", "target_origin")
                )
                row = edge["original"]
                observed = con.execute(
                    "SELECT weight,note FROM chapter_links WHERE src_chapter_id=? "
                    "AND dst_chapter_id=? AND link_type=?",
                    (source, target, row["link_type"]),
                ).fetchone()
                if observed is None or (observed["weight"], observed["note"]) != (
                    row["weight"],
                    row["note"],
                ):
                    raise ValueError(
                        "native edge effect changed; preserve local relationship"
                    )
            counts["applied"] += 1
        elif state in ("conflicting_endpoint_preserved", "conflicting_edge_preserved"):
            counts["preserved_conflicts"] += 1
        else:
            counts["pending"] += 1
    return counts


def apply(memory, packet, owner, *, operation_id, after_effect=None, legacy=None):
    """Atomic additive write plus receipt; a lost response retries without a duplicate.

    The target must already use a compatible initialized native API. SQLite fences
    only the actual memory resource, not harness/Matrix processes. Unrelated target
    additions and recall/access counters do not invalidate an unchanged selection.
    """
    owner = _validate_packet(packet, owner, require_closure=False)
    path = database(memory.DB_PATH)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as preflight:
        _validate_packet(packet, owner, con=preflight)
        columns = {r[1] for r in preflight.execute("PRAGMA table_info(chapters)")}
        if not {"record_uid", "source_metadata_json", "revision"} <= columns:
            raise ValueError("receiving native schema needs supported upgrade first")
    for method in (memory.add_text, memory.add_link, memory.update_chapter):
        if "_con" not in inspect.signature(method).parameters:
            raise ValueError("receiving native API lacks transactional composition")
    if (any(entry["document"]["record"]["spr"] == "" for entry in packet["records"]) or any(
        memory.normalize_text(entry["document"]["record"][field])
        != entry["document"]["record"][field]
        for entry in packet["records"] for field in ("raw", "spr")
    )) and any("preserve_text" not in inspect.signature(method).parameters
              for method in (memory.add_text, memory.update_chapter)):
        raise ValueError("receiving native API lacks exact-text import support")
    if not isinstance(operation_id, str) or not re.fullmatch(
        "[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", operation_id
    ):
        raise ValueError("stable receiving operation identifier required")
    packet_hash, owner_hash = digest(packet), digest(owner)
    with closing(memory.connect()) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            columns = {r[1] for r in con.execute("PRAGMA table_info(chapters)")}
            if not {"record_uid", "source_metadata_json", "revision"} <= columns:
                raise ValueError(
                    "receiving native schema needs supported upgrade first"
                )
            _schema(con, owner)
            for blob in packet["content"]:
                previous_content = con.execute(
                    "SELECT value FROM dmk_sync_content WHERE sha256=?",
                    (blob["sha256"],),
                ).fetchone()
                if (
                    previous_content is not None
                    and json.loads(previous_content[0]) != blob["value"]
                ):
                    raise ValueError("retained native revision bytes differ")
                con.execute(
                    "INSERT OR IGNORE INTO dmk_sync_content VALUES(?,?,?)",
                    (blob["sha256"], blob["bytes"], wire(blob["value"]).decode()),
                )
            previous = con.execute(
                "SELECT * FROM dmk_sync_operations WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
            if previous:
                if (
                    previous["packet_hash"] != packet_hash
                    or previous["binding_hash"] != owner_hash
                ):
                    raise ValueError("retained operation selection changed")
                result = json.loads(previous["result"])
                _reconcile(con, result["entries"])
                current_links = _link_states(con, packet, verify=True)
                con.rollback()
                return dict(result, reused=True, current_links=current_links)
            result = dict(
                schema="dmk.same-being-native-result/v1",
                operation_id=operation_id,
                packet_hash=packet_hash,
                imported=0,
                reused_origins=0,
                entries=[],
                source_authority="unsigned-native",
                models_started=0,
            )
            written_here = functools.cache(lambda: _own_origins(con, owner, legacy))
            for entry in packet["records"]:
                target, added = _import(memory, con, entry, owner, legacy, written_here)
                result["imported" if added else "reused_origins"] += 1
                variants = con.execute(
                    "SELECT count(*) FROM dmk_sync_origins WHERE logical_key=?",
                    (entry["document"]["logical_key"],),
                ).fetchone()[0]
                result["entries"].append(
                    dict(
                        origin_hash=entry["origin_hash"],
                        target_chapter_id=target,
                        preserved_variants=variants,
                    )
                )
                if after_effect:
                    after_effect(entry["origin_hash"])
            for entry in result["entries"]:  # once all are in: one can follow from another of this same packet
                if _superseded(con, entry["origin_hash"]):
                    entry["superseded"] = True
            for edge in packet["links"]:
                key = digest(edge)
                con.execute(
                    "INSERT OR IGNORE INTO dmk_sync_edges VALUES(?,?,?)",
                    (key, wire(edge).decode(), "pending"),
                )
            _edges(memory, con)
            result["links"] = _link_states(con, packet, verify=True)
            result["current_links"] = result["links"]
            result["reused"] = False
            con.execute(
                "INSERT INTO dmk_sync_operations VALUES(?,?,?,?)",
                (operation_id, packet_hash, owner_hash, wire(result).decode()),
            )
            con.commit()
            return result
        except BaseException:
            con.rollback()
            raise


def source_history(con, chapter_id):
    """Original source versions through the ordinary native history reader.

    Original source UID/revision remain attributed, never renumbered as receiving
    native edits or represented as signed Matrix events.
    """
    if not table(con, "dmk_sync_bindings") or protected(con, chapter_id):
        return []
    rows = con.execute(
        "SELECT o.origin_hash,o.document,b.original_native,b.applied_hash FROM chapters c "
        "JOIN dmk_sync_bindings b ON b.target_uid=c.record_uid "
        "JOIN dmk_sync_origins o ON o.origin_hash=b.origin_hash WHERE c.id=?",
        (chapter_id,),
    ).fetchall()
    if not rows or all(r["original_native"] for r in rows):
        return []
    exact = _represented(rows, record(con, chapter_id))
    # Local later edits retain source originals too; they cannot choose a
    # source version by timestamp. All retained origins remain attributed.
    legacy_versions = {}
    for row in rows:
        doc = json.loads(row["document"])
        for source in doc["legacy_sources"]:
            legacy_versions[source["origin_hash"]] = dict(
                _content(con, source["record_ref"]),
                revision_reason="retained-legacy-original",
                same_being_native_origin=dict(
                    origin_hash=source["origin_hash"],
                    pool_lineage=source["pool_lineage"],
                    body_ref=None,
                    embodiment_id=None,
                    incarnation_id=None,
                    authority="unsigned-legacy-pool-lineage",
                ),
            )
    if not exact:
        versions = list(legacy_versions.values())
        for row in rows:
            doc = json.loads(row["document"])
            versions.append(
                dict(
                    doc["record"],
                    revision_reason="retained-source-variant",
                    same_being_native_origin=dict(
                        origin_hash=row["origin_hash"],
                        source_binding=doc["source_binding"],
                        authority=doc["provenance"],
                    ),
                )
            )
        return versions
    row = exact
    doc = json.loads(row["document"])
    attribution = dict(
        origin_hash=row["origin_hash"],
        source_binding=doc["source_binding"],
        authority=doc["provenance"],
    )
    versions = list(legacy_versions.values()) + [
        dict(
            json.loads(v["snapshot_json"]),
            revision_reason=v["reason"],
            archived_at=v["archived_at"],
            same_being_native_origin=attribution,
        )
        for v in _history_rows(con, doc)
    ]
    versions.append(
        dict(
            doc["record"],
            revision_reason="source-current-at-import",
            same_being_native_origin=attribution,
        )
    )
    return versions


def status(memory, *, operation_id, packet=None, owner=None):
    """Read-only reconciliation of a retained receipt, never a recovery dispatch."""
    path = database(memory.DB_PATH)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as con:
        con.row_factory = sqlite3.Row
        con.execute("BEGIN")
        if not table(con, "dmk_sync_operations"):
            return None
        saved = con.execute(
            "SELECT * FROM dmk_sync_operations WHERE operation_id=?", (operation_id,)
        ).fetchone()
        if saved is None:
            return None
        if packet is not None:
            _validate_packet(packet, owner, con=con)
            if saved["packet_hash"] != digest(packet) or saved[
                "binding_hash"
            ] != digest(binding(owner)):
                raise ValueError("retained operation selection changed")
        result = json.loads(saved["result"])
        _reconcile(con, result["entries"])
        current_links = (
            _link_states(con, packet, verify=True) if packet is not None else None
        )
        return dict(result, reused=True, current_links=current_links)


def inventory(database_path, owner):
    """Known transport closure, not a claim of current adoption or effect health."""
    owner = binding(owner)
    path = database(database_path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as con:
        con.execute("BEGIN")
        if table(con, "dmk_sync_owner"):
            rows = con.execute("SELECT being_ref FROM dmk_sync_owner").fetchall()
            if len(rows) != 1 or rows[0][0] != owner["being_ref"]:
                raise ValueError("native pool belongs to another being")
        result = dict(
            schema="dmk.same-being-native-inventory/v1",
            being_ref=owner["being_ref"],
            origins=sorted(
                r[0] for r in con.execute("SELECT origin_hash FROM dmk_sync_origins")
            )
            if table(con, "dmk_sync_origins")
            else [],
            content=sorted(
                r[0] for r in con.execute("SELECT sha256 FROM dmk_sync_content")
            )
            if table(con, "dmk_sync_content")
            else [],
            models_started=0,
        )
    if len(wire(result)) > MAX_BYTES:
        raise ValueError("native inventory exceeds finite exchange budget")
    return result


def serve(database_path, owner, request, *, legacy=None):
    """One page for another body of this being: `export`, with what that body already has given by the body itself.

    A page that does not fit in a packet is asked for again with half the records. One record that does not fit alone is
    named as omitted, and so is one that this memory cannot give, as one without its provenance. The pages go on after it,
    and it is offered again to the next one who asks from the start.
    """
    if not isinstance(request, dict) or set(request) != {"after", "known", "known_content"}:
        raise ValueError("a page request has after, known and known_content")
    limit = MAX_RECORDS
    while True:
        try:
            return export(database_path, owner, limit=limit, legacy=legacy, omit_refused=True, **request)
        except PacketTooLarge:
            if limit == 1:
                return _without_one(database_path, owner, request["after"])
            limit //= 2


def _without_one(database_path, owner, after):
    path = database(database_path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as con:
        ids = con.execute(
            "SELECT id FROM chapters WHERE id>? ORDER BY id LIMIT 2", (after,)
        ).fetchall()
    return dict(
        schema=SCHEMA,
        being_ref=owner["being_ref"],
        exporter=owner,
        content=[],
        records=[],
        links=[],
        omissions=[dict(chapter_id=ids[0][0], reason=TOO_LARGE)],
        cursor=ids[0][0],
        more=len(ids) > 1,
    )


def write_private(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(wire(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    exporting = commands.add_parser("export")
    exporting.add_argument("--database", type=Path, required=True)
    exporting.add_argument("--binding", type=Path, required=True)
    exporting.add_argument("--after", type=int, default=0)
    exporting.add_argument("--limit", type=int, default=64)
    exporting.add_argument("--known", type=Path)
    exporting.add_argument("--known-content", type=Path)
    exporting.add_argument("--output", type=Path, required=True)
    catalog = commands.add_parser("inventory")
    catalog.add_argument("--database", type=Path, required=True)
    catalog.add_argument("--binding", type=Path, required=True)
    catalog.add_argument("--output", type=Path, required=True)
    serving = commands.add_parser("serve")
    serving.add_argument("--database", type=Path, required=True)
    serving.add_argument("--binding", type=Path, required=True)
    for name in ("apply", "status"):
        command = commands.add_parser(name)
        command.add_argument("--binding", type=Path, required=True)
        command.add_argument("--packet", type=Path, required=True)
        command.add_argument("--packet-sha256", required=True)
        command.add_argument("--operation", required=True)
        if name == "apply":
            command.add_argument("--backup-config", type=Path, required=True)
            command.add_argument("--checkpoint-operation", required=True)
    for command in (exporting, serving, commands.choices["apply"]):
        command.add_argument("--legacy-provenance", type=Path)
        command.add_argument("--legacy-provenance-sha256")
        command.add_argument("--legacy-receiving-lineage")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        owner = binding(json.loads(args.binding.read_text()))
        if args.command == "inventory":
            result = inventory(args.database, owner)
            write_private(args.output, result)
            print(
                json.dumps(
                    dict(
                        origins=len(result["origins"]),
                        content=len(result["content"]),
                        models_started=0,
                    )
                )
            )
            return 0
        legacy = None
        if getattr(args, "legacy_provenance", None) is not None:
            from legacy_native_sync import load

            legacy = load(
                args.legacy_provenance,
                args.legacy_provenance_sha256,
                receiving_lineage=args.legacy_receiving_lineage,
            )
        elif getattr(args, "legacy_provenance_sha256", None) or getattr(
            args, "legacy_receiving_lineage", None
        ):
            raise ValueError("legacy provenance selection needs its local file")
        if args.command == "serve":
            raw = sys.stdin.buffer.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("bounded page request required")
            packet = serve(args.database, owner, json.loads(raw), legacy=legacy)
            sys.stdout.buffer.write(wire(packet) + b"\n")
            return 0
        if args.command == "export":
            known = json.loads(args.known.read_text()) if args.known else []
            packet = export(
                args.database,
                owner,
                after=args.after,
                limit=args.limit,
                known=known,
                known_content=json.loads(args.known_content.read_text())
                if args.known_content
                else [],
                legacy=legacy,
            )
            write_private(args.output, packet)
            print(
                json.dumps(
                    dict(
                        schema=SCHEMA,
                        packet_hash=digest(packet),
                        records=len(packet["records"]),
                        cursor=packet["cursor"],
                        more=packet["more"],
                        models_started=0,
                    )
                )
            )
            return 0
        import memoryctl as memory

        raw = args.packet.read_bytes()
        if len(raw) > MAX_BYTES:
            raise ValueError("bounded native packet required")
        packet = json.loads(raw)
        if digest(packet) != args.packet_sha256:
            raise ValueError("native packet hash mismatch")
        with closing(
            sqlite3.connect(database(memory.DB_PATH).as_uri() + "?mode=ro", uri=True)
        ) as preflight:
            _validate_packet(packet, owner, con=preflight)
        existing = status(
            memory, operation_id=args.operation, packet=packet, owner=owner
        )
        if args.command == "status" or existing is not None:
            print(json.dumps(existing or dict(state="not-observed", models_started=0)))
            return 0
        import backupctl

        backup = json.loads(args.backup_config.read_text())
        if Path(backup["database"]).resolve() != Path(memory.DB_PATH).resolve():
            raise ValueError("checkpoint destination differs from receiving memory")
        backupctl.operate(
            backup,
            "begin",
            operation=args.checkpoint_operation,
            reason="Before selected same-being integration "
            + args.checkpoint_operation,
        )
        result = apply(
            memory, packet, owner, operation_id=args.operation, legacy=legacy
        )
        print(json.dumps(result))
        # The parent integration owns completion of its one shared checkpoint.
        # Do not create/complete a full DB snapshot separately for each page.
        return 0
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        print(
            json.dumps(
                dict(
                    error="same_being_native_operation_unconfirmed",
                    preserve_packet_and_checkpoint=True,
                )
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
