"""Opt-in stdio MCP access to an owner's existing DMK pools; no writer/learner."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import threading
from typing import Literal

import local_time
import memoryctl
from deep_recall import Reader

BINDING = "hmk.deep-recall.binding/v1"
# Each conversation has its own server, open for as long as the conversation: the model of the
# last search is kept this long, for the ones that follow it, and then its memory is given back.
MODEL_IDLE_SECONDS = 60
INSTRUCTIONS = (
    "DaimonMemoryKit (DMK) is this being's durable memory. Consult dmk_recall when past encounters, "
    "relationships, projects, decisions or lessons would help the current human task, "
    "without waiting for an explicit memory-search request. Skip self-contained tasks. "
    "Search returns candidates, not relevance verdicts: read originals and all pages "
    "before factual claims. Search without pool unless narrowing to a configured name "
    "returned by search; shelves/tags are not pool selectors. Read/history/checkpoint "
    "use the returned pool and record UID; further read pages need expected_revision. "
    "Use only evidence relevant to the question; if support is "
    "missing, say what is missing without retelling unrelated memories. "
    "Distinguish event/report dates from later receipt or memory-write dates. "
    "Say when something happened as `event_time` gives it, with its place when it has one. "
    "Preserve source attribution, corrections, dates, uncertainty and failed outcomes. "
    "Use the latest revision; remember that historical abilities are not current capabilities. "
    "No matches are not proof of absence; unavailable memory is not forgotten memory. "
    "This tool reads existing owner-bound live pools, including new records. "
    "It does not import private sessions, generate learning, grant authority or write memory."
)


def load_binding(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("binding must be a regular owner-local file")
    st = path.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise ValueError("binding must be owned by caller and not writable by others")
    binding = json.loads(path.read_text())
    if (
        binding.get("schema") != BINDING
        or not all(
            isinstance(binding.get(k), str) and binding[k]
            for k in ("being_ref", "body_ref")
        )
        or not isinstance(binding.get("pools"), list)
        or not 1 <= len(binding["pools"]) <= 8
    ):
        raise ValueError("explicit versioned being/body/pool binding required")
    if binding.get('retrieval', 'lexical') not in {'lexical','hybrid'}:
        raise ValueError('unsupported receiving retrieval mode')
    profile = binding.get('harvest_profile')
    if profile is not None and not (isinstance(profile, str) and Path(profile).is_absolute()):
        raise ValueError('harvest_profile must be an absolute path')
    names, paths = set(), set()
    for pool in binding["pools"]:
        name, database = pool.get("name"), pool.get("database")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name)
            or name in names
        ):
            raise ValueError("unique short pool name required")
        if (
            not isinstance(database, str)
            or not Path(database).is_absolute()
            or database in paths
        ):
            raise ValueError("unique absolute owner-selected database path required")
        names.add(name)
        paths.add(database)
    return binding


def usual_zone(binding):
    """Where the being's person lives, from the one place that says it. Without it the recall goes on, in UTC, and says so."""
    try:
        name = json.loads(Path(binding['harvest_profile']).read_text()).get('timezone')
        local_time.zone(name)
        return name
    except (KeyError, TypeError, OSError, ValueError, AttributeError):  # also `null`, which is as not there
        return None


def recall(
    binding,
    *,
    action,
    query="",
    record_uid="",
    pool="",
    offset=0,
    expected_revision=None,
):
    pools = binding["pools"]
    if pool:
        pools = [p for p in pools if p["name"] == pool]
    if not pools:
        return dict(
            status="invalid_request",
            detail="Unknown configured pool. Search without pool to discover its name; shelves/tags are not pool selectors.",
        )
    if action != "search" and len(pools) != 1:
        return dict(
            status="invalid_request",
            detail="Read/history/checkpoint needs one configured pool returned by search.",
        )
    if expected_revision is not None and (
        type(expected_revision) is not int or expected_revision < 1
    ):
        return dict(
            status="invalid_request",
            detail="expected_revision must be a positive integer or null",
        )
    if action == "read" and offset > 0 and expected_revision is None:
        return dict(
            status="invalid_request",
            detail="Further pages require the first page revision.",
        )
    budget, zone = max(2000, (24000 - 1500) // len(pools)), usual_zone(binding)
    responses = []
    for selected in pools:
        reader = Reader.live_pool(
            selected["database"],
            being_ref=binding["being_ref"],
            body_ref=binding["body_ref"],
            max_bytes=budget,
            retrieval=binding.get('retrieval','lexical'),
            timezone=zone,
        )
        result = reader.call(
            dict(action=action, query=query, record_uid=record_uid, offset=offset)
        )
        current = (
            result.get("record")
            if action == "read"
            else result.get("current_reference")
        )
        if (
            expected_revision is not None
            and current
            and current["revision"] != expected_revision
        ):
            result = dict(
                status="revision_changed",
                current_revision=current["revision"],
                detail="Restart the read from offset zero; do not join pages from different revisions.",
            )
        responses.append(dict(pool=selected["name"], result=result))
    result = dict(
        being_ref=binding["being_ref"], body_ref=binding["body_ref"], pools=responses
    )
    if len(json.dumps(result, ensure_ascii=False).encode()) > 24000:
        return dict(
            status="budget_exceeded",
            detail="Query one named pool; no evidence was truncated.",
        )
    return result


class IdleRelease:
    """Releases the embedding models once `seconds` pass with no search."""

    def __init__(self, seconds=MODEL_IDLE_SECONDS, release=memoryctl.release_models):
        self.seconds, self.release, self.timer = seconds, release, None

    def __enter__(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def __exit__(self, *_):
        if memoryctl.MODEL2VEC_CACHE or memoryctl.LOCAL_MODEL_CACHE:
            self.timer = threading.Timer(self.seconds, self.release)
            self.timer.daemon = True
            self.timer.start()


def server(binding):
    # Optional dependency; ordinary DMK commands remain stdlib-only.
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
    from pydantic import Field

    app = FastMCP("DaimonMemoryKit durable recall", instructions=INSTRUCTIONS, log_level="WARNING")
    models = IdleRelease()

    @app.tool(
        name="dmk_recall",
        description=INSTRUCTIONS,
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def dmk_recall(
        action: Literal["search", "read", "history", "checkpoint"],
        query: str = "",
        record_uid: str = "",
        pool: str = Field(default="", description=(
            "Configured pool name returned by search, not a shelf/tag. "
            "Omit for search across bound pools; use the returned name for record navigation."
        )),
        offset: int = 0,
        expected_revision: int | None = None,
    ) -> dict:
        """Search all pools or one named pool; read/history use its name and UID.

        Search with concrete words, names or places; refinement is lexical.
        Pass expected_revision from search/first page when reading more pages.
        A search with a record_uid and no words lists the records set aside for
        that one; its next_offset goes on with the list.
        Unknown applicability remains unknown. Matrix-origin history is external.
        """
        with models:
            return recall(
                binding,
                action=action,
                query=query,
                record_uid=record_uid,
                pool=pool,
                offset=offset,
                expected_revision=expected_revision,
            )

    app.tool(
        name="hmk_recall",
        description="Compatibility alias for dmk_recall; the same owner-bound DMK memory.",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                    idempotentHint=True, openWorldHint=False),
    )(dmk_recall)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", required=True)
    parser.add_argument('--request-stdin',action='store_true',help='One bounded foreground recall/checkpoint request; no MCP dependency or server')
    args = parser.parse_args()
    binding=load_binding(args.binding)
    if args.request_stdin:
        request=sys.stdin.buffer.read(16385)
        if len(request)>16384:parser.error('Foreground request exceeds its bounded size')
        try:
            request=json.loads(request)
            if not isinstance(request,dict) or set(request)-{'action','query','record_uid','pool','offset','expected_revision'}:
                raise ValueError('Use supported recall request fields only')
            print(json.dumps(recall(binding,**request),ensure_ascii=False))
        except (ValueError,TypeError):parser.error('Invalid foreground recall request')
    else:server(binding).run(transport="stdio")


if __name__ == "__main__":
    main()
