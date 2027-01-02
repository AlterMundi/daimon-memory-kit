"""Bounded, selected HMK reads for client-hosted harness tools.

The host supplies the database and selection; model arguments cannot change them.
No native learner, capture, admission, migration or access-counter writes occur.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import sqlite3
import time

import codex_projection as projection
import local_time
import memoryctl as memory
import memory_navigation
import set_aside

TOOL = "hmk_recall"
ROUTE = "hmk.deep-recall.route/v1"
RESULT = "hmk.deep-recall.result/v1"
SET_ASIDE_PAGE = 8


def tool_spec():
    return dict(
        name=TOOL,
        description=(
            "Read selected durable being memory beyond the bounded native view. "
            "Use for relevant past encounters, project contributions, outcomes or lessons "
            "when the view is insufficient. Search returns navigation, not complete evidence; "
            "Candidates may be unrelated; read originals and assess relevance before factual claims. "
            "Do not recite unrelated memories when the question lacks support. "
            "No matches do not establish canon absence. "
            "Remembered abilities do not grant current tools. Unrelated tasks need no recall."
        ),
        inputSchema=dict(
            type="object",
            properties={
                "action": dict(type="string", enum=["search", "read", "history", "checkpoint"]),
                "query": dict(
                    type="string", description="Search words; empty for read/history and to list what is set aside for a UID."
                ),
                "record_uid": dict(
                    type="string",
                    description="Stable UID from search; empty for search, or with no words: the records set aside for that one.",
                ),
                "offset": dict(
                    type="integer",
                    minimum=0,
                    description="Raw-text character offset for read; revision index for history; zero for search, or next_offset of a list.",
                ),
            },
            required=["action", "query", "record_uid", "offset"],
            additionalProperties=False,
        ),
    )


def route_descriptor():
    return dict(schema=ROUTE, tool=TOOL)


def navigation(route):
    if route != route_descriptor():
        raise ValueError("unsupported deep recall route")
    return (
        "\nThe native files are a bounded selection, not the whole canon. "
        "When a relevant memory question needs more evidence, use hmk_recall "
        "to search deeper and read current originals or their history. A native "
        "miss does not establish canonical absence. Search results and links are "
        "navigation; read complete evidence, including corrections. An unavailable "
        "route means unknown availability, not forgotten experience. Skip recall "
        "for tasks where past experience adds nothing.\n"
    )


def event_time(record, usual=None):
    """When what a record tells happened, as who lived it says it: in the zone of its place, or in the one where its person
    lives, and no finer than what is known of it. Without either zone it is in UTC, and says so."""
    at = record.get("event_ts")
    if type(at) is not int:
        return None
    try:  # an earlier revision has its own metadata as it was kept, and no origin
        metadata = (record.get("origin") or {}).get("source") or json.loads(record.get("source_metadata_json") or "{}")
        where = json.loads(record.get("location_json") or "{}")
        zone = where.get("timezone") or usual
        end = metadata.get("event_end_ts")
        said = [local_time.stamp(datetime.fromtimestamp(one, timezone.utc), zone) for one in (at, end) if type(one) is int]
    except (AttributeError, OverflowError, OSError, ValueError):
        return None
    precision = metadata.get("date_precision")
    if precision in ("day", "month", "year", "unknown"):  # of an hour that nobody knows, its day is what there is
        said = [one[:dict(month=7, year=4).get(precision, 10)] for one in said]
    elif precision == "hour":
        said = [one[:13] + "h" + one[16:] for one in said]
    return dict(at=said[0], **(dict(until=said[1]) if len(said) > 1 else {}), timezone=zone or "UTC", **({"place": where["place"]} if where.get("place") else {}))


class Reader:
    """One host-bound selection, checked against current revisions on every call.

    Lexical navigation is the default. The host may explicitly select hybrid
    retrieval using the configured embedding space and ranking services.
    """

    def __init__(self, database, selection, *, max_bytes=12000, retrieval='lexical'):
        if type(max_bytes) is not int or not 2000 <= max_bytes <= 32000:
            raise ValueError("max_bytes must be 2000..32000")
        # Reuse the projection's authority, applicability and source validation.
        projection.load_sources(database, selection)
        self.database = database
        self.selection = copy.deepcopy(selection)
        self.entries = {r["record_uid"]: r for r in self.selection["records"]}
        self.max_bytes = max_bytes
        if retrieval not in {'lexical','hybrid'}:
            raise ValueError('unsupported retrieval mode')
        self.retrieval = retrieval

    @classmethod
    def live_pool(cls, database, *, being_ref, body_ref, max_bytes=12000, retrieval='lexical', backend=None, timezone=None):
        """One request against an owner-selected live pool, including later writes.

        Applicability stays unknown unless retained explicitly. Matrix rows keep
        their projection origin and do not become HMK-native canonical records.
        """
        if type(max_bytes) is not int or not 2000 <= max_bytes <= 32000:
            raise ValueError("max_bytes must be 2000..32000")
        if not all(isinstance(x, str) and x for x in (being_ref, body_ref)):
            raise ValueError("explicit owner/body binding required")
        result = cls.__new__(cls)
        # The owning launcher may select a separately configured provider/space.
        # Reuse that same backend for navigation and indexing; an import-time
        # default must not silently select another credential environment.
        result.backend = backend if backend is not None else memory
        result.database = database
        result.selection = dict(being_ref=being_ref, body_ref=body_ref)
        result.entries = {}
        result.max_bytes = max_bytes
        if retrieval not in {'lexical','hybrid'}:
            raise ValueError('unsupported retrieval mode')
        result.retrieval = retrieval
        result.live = True
        result.timezone = timezone
        return result

    def _result(self, status, **fields):
        return dict(
            schema=RESULT,
            status=status,
            being_ref=self.selection["being_ref"],
            body_ref=self.selection["body_ref"],
            retrieval=self.retrieval,
            coverage="owner-selected-live-pool"
            if getattr(self, "live", False)
            else "host-selected-records-only",
            **fields,
        )

    def _navigation(self, row):
        result = dict(
            record_uid=row["record_uid"],
            revision=row["revision"],
            title=row["title"],
            relevance='unassessed; candidate navigation is not factual support',
            reference=f"mem:{row['record_uid']}@{row['revision']}",
            applicability=self.entries.get(row["record_uid"], {}).get("applicability",
                row.get('applicability', {"kind":"unknown","targets":[]})),
        )
        if row.get('historical'):
            result.update(historical=True, current_revision=row.get('current_revision'))
        if row.get('source_excerpt'):
            result['source_excerpt'] = row['source_excerpt']
        return result

    def _over(self, result):
        return self._bytes(result) > self.max_bytes - 200

    @staticmethod
    def _bytes(result):
        """With the same room for any revision of what a search gives: a new one that says the same takes nothing out."""
        wide = sum(2 * max(0, 5 - len(str(item["revision"]))) for item in result.get("items", []))
        wide += sum(max(0, 5 - len(str(item["current_revision"]))) for item in result.get("historical_matches", []))
        return len(json.dumps(result, ensure_ascii=False).encode()) + wide

    def _budget_exceeded(self):
        return self._result("budget_exceeded",
                            detail="No truncated evidence returned. Host must select a larger bounded budget.")

    def _dates(self, result):
        if isinstance(result.get("record"), dict):
            # Preserve original epoch fields and supply their exact calendar
            # representation; these are local storage times, not event dates.
            record = result["record"]
            storage = {}
            for field in ("created_at", "updated_at", "changed_at"):
                value = record.get(field)
                if type(value) in {int, float}:
                    try:
                        storage[field] = datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")
                    except (OverflowError, OSError, ValueError):
                        pass
            result["local_storage_time_utc"] = storage
            happened = event_time(record, getattr(self, 'timezone', None))
            if happened:
                result["event_time"] = happened

    def call(self, arguments):
        started = time.monotonic()
        memory = getattr(self, 'backend', globals()['memory'])
        try:
            if (
                not isinstance(arguments, dict)
                or set(arguments) != {"action", "query", "record_uid", "offset"}
                or arguments["action"] not in {"search", "read", "history", "checkpoint"}
                or any(
                    not isinstance(arguments[k], str) for k in ("query", "record_uid")
                )
                or len(arguments["query"]) > 1000
                or type(arguments["offset"]) is not int
                or arguments["offset"] < 0
            ):
                raise ValueError("invalid read request")
            with memory.read_scope(self.database):
                con = memory.connect()
                live = getattr(self, "live", False)
                if arguments['action']=='checkpoint':
                    uid=arguments['record_uid']
                    if not uid or arguments['query'] or arguments['offset']:
                        raise ValueError('checkpoint requires one UID, empty query and offset zero')
                    if not live and uid not in self.entries:return self._result('not_in_selection')
                    # Deliberately select no text, title, source metadata or neighbors.
                    row=con.execute("SELECT c.record_uid,c.revision,(p.chapter_id IS NOT NULL OR b.source_kind='daimon-projection') AS projected FROM chapters c "
                        'LEFT JOIN books b ON b.id=c.book_id '
                        'LEFT JOIN daimon_projections p ON p.chapter_id=c.id '
                        'WHERE c.record_uid=? AND (p.active IS NULL OR p.active=1)',(uid,)).fetchone()
                    if row is None:return self._result('not_in_selection')
                    if not live and row['revision']!=self.entries[uid]['revision']:
                        return self._result('stale_binding',detail='Refresh the host selection before use.')
                    return self._result('ok',current_reference={'record_uid':row['record_uid'],'revision':row['revision']},
                        metadata_only=True,content_loaded=False,
                        projection_ledger_freshness='unverified' if row['projected'] else 'not_applicable',
                        seconds=round(time.monotonic()-started,6))
                ids = {}
                # A live read checks only its requested record. A search ranks
                # over the bound pool without loading its full metadata into RAM.
                if live:
                    uid = arguments['record_uid']
                    if uid:
                        row = con.execute("SELECT c.id,c.revision,c.source_metadata_json FROM chapters c "
                            "LEFT JOIN daimon_projections p ON p.chapter_id=c.id "
                            "WHERE c.record_uid=? AND (p.active IS NULL OR p.active=1)",(uid,)).fetchone()
                        if row:
                            ids[uid] = row['id']
                            self.entries[uid] = dict(revision=row['revision'],applicability=
                                json.loads(row['source_metadata_json'] or '{}').get('applicability',{'kind':'unknown','targets':[]}))
                else:
                    for uid, entry in self.entries.items():
                        row = con.execute('SELECT id,revision FROM chapters WHERE record_uid=?',(uid,)).fetchone()
                        if row is None or row['revision'] != entry['revision']:
                            return self._result('stale_binding', detail='Refresh the host selection before use.')
                        ids[uid] = row['id']
                action = arguments["action"]
                if action == "search" and arguments["record_uid"] and not arguments["query"].strip():
                    # The ones set aside for this one. The offset is the last one given: undoing one skips none.
                    uid = arguments["record_uid"]
                    count, page, after = memory.set_aside_for(
                        ids[uid], None if live else set(ids), arguments["offset"], SET_ASIDE_PAGE) if uid in ids else (0, [], None)
                    result = self._result("ok" if page else "no_matches", items=[self._navigation(row) for row in page],
                                          navigation_only=True, count=count, next_offset=after)
                    while self._over(result) and len(page) > 1:
                        page.pop()
                        result["items"].pop()
                        result["next_offset"] = page[-1]["id"]
                elif action == "search":
                    if (
                        not memory.tokenize_query(arguments["query"])
                        or arguments["offset"]
                    ):
                        raise ValueError("search requires words and offset zero")
                    found = memory_navigation.search(memory, arguments['query'], mode=self.retrieval,
                        record_uids=None if live else list(ids), limit=8)
                    selected = [self._navigation(r) for r in found['items']]
                    history = [self._navigation(r) for r in found['historical_matches']]
                    result = self._result('ok' if selected or history else
                        'unavailable' if found['retrieval_status']=='unavailable' else 'no_matches',
                        items=selected, historical_matches=history, navigation_only=True,
                        retrieval_status=found['retrieval_status'],backend_errors=found['backend_errors'],
                        detail=found['coverage'])
                else:
                    uid = arguments["record_uid"]
                    if uid not in ids:
                        return self._result("not_in_selection")
                    current = memory._read_chapter(ids[uid])
                    projected = current["origin"]["kind"] == "daimon-projection"
                    if projected and not getattr(self, "live", False):
                        return self._result(
                            "unavailable",
                            detail="Requires the verified owning Matrix adapter.",
                        )
                    if action == "history":
                        if projected:
                            return self._result(
                                "external_history",
                                origin=current["origin"],
                                detail="Accepted Matrix history belongs to its owning adapter; no native preimages or ledger freshness are asserted.",
                            )
                        history = memory.history(ids[uid])
                        index = arguments["offset"]
                        if index >= len(history):
                            result = self._result(
                                "end_of_available_history",
                                current_reference=self._navigation(current),
                                detail="Only available HMK-native preimages; no claim that unavailable history never existed.",
                            )
                        else:
                            result = self._result(
                                "ok",
                                current_reference=self._navigation(current),
                                historical=True,
                                record=history[index],
                                next_offset=index + 1
                                if index + 1 < len(history)
                                else None,
                            )
                    else:
                        offset = arguments["offset"]
                        raw = current.pop("raw")
                        if offset > len(raw):
                            raise ValueError("offset exceeds original")
                        # Page only raw text and explicitly mark incompleteness. Metadata stays whole.
                        current.pop("spr", None)
                        current.pop("last_access", None)
                        current.pop("access_count", None)
                        neighbors = [
                            self._navigation(r)
                            for r in memory.recall_neighbors(ids[uid], record_uids=None if live else list(ids))
                        ]
                        # The mark is said apart, and only while there is room for it.
                        if current.get("set_aside"):
                            current["source_metadata_json"] = json.dumps(
                                set_aside.without(json.loads(current["source_metadata_json"])), ensure_ascii=False)
                        result = self._result(
                            "ok",
                            record=current,
                            applicability=self.entries[uid]["applicability"],
                            neighbors=neighbors,
                            raw_offset=offset,
                            raw=raw[offset:],
                            next_offset=None,
                            complete=offset == 0,
                        )
                        kept_for = 0 if offset else memory.set_aside_for(ids[uid], None if live else set(ids))[0]
                        if kept_for:
                            result["set_aside_for_it"] = dict(count=kept_for, how=dict(action="search", record_uid=uid))
                        if projected:
                            result["authority_note"] = (
                                "Existing Matrix retrieval projection; origin retained, no ledger freshness verification or new admission."
                            )
                        self._dates(result)
                        text = result["raw"]
                        # What only helps to go on leaves before a page that gives nothing of the text.
                        for extra in ((), (result, "set_aside_for_it"), (result, "neighbors"), (current, "set_aside")):
                            if extra:
                                extra[0].pop(extra[1], None)
                            result.update(raw=text, next_offset=None, complete=offset == 0)
                            while self._over(result) and result["raw"]:
                                result["raw"] = result["raw"][: len(result["raw"]) // 2]
                                result["next_offset"] = offset + len(result["raw"])
                                result["complete"] = False
                            if not self._over(result) and (result["raw"] or not text):
                                break
                        else:
                            return self._budget_exceeded()
            self._dates(result)
            result["seconds"] = round(time.monotonic() - started, 6)
            # Optional navigation quotes must not turn a previously fitting
            # search into a budget failure. Full evidence remains paginated.
            if self._bytes(result) > self.max_bytes:
                for item in result.get('items', []):
                    item.pop('source_excerpt', None)
            if self._bytes(result) > self.max_bytes:
                return self._budget_exceeded()
            return result
        except (sqlite3.Error, OSError):
            return self._result(
                "unavailable",
                detail="Canon cannot currently be read; this is not absence.",
            )
        except ValueError as exc:
            # Missing canon and invalid model requests are distinct states.
            if str(exc).startswith("read scope needs"):
                return self._result(
                    "unavailable",
                    detail="Canon cannot currently be read; this is not absence.",
                )
            return self._result("invalid_request", detail=str(exc))

    def app_server_response(self, arguments):
        result = self.call(arguments)
        return dict(
            contentItems=[
                dict(type="inputText", text=json.dumps(result, ensure_ascii=False))
            ],
            success=result["status"]
            in {"ok", "no_matches", "end_of_available_history", "not_in_selection"},
        )
