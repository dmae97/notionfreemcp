"""Notion workspace MCP over the user's own browser session (no token, no integration).

Requests run inside a logged-in app.notion.com or www.notion.so tab through Chrome
DevTools Protocol, using the same /api/v3 calls the Notion web app makes.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Literal, Protocol

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import antislop
from .cdp import ChromeConfig, NotionError, Tab, unwrap
from .diff import ExistingBlock, chunk_operations, plan_block_sync
from .md import (
    BlockSpec,
    block_to_markdown,
    decode_property,
    encode_property,
    inline,
    markdown_to_tree,
    plain,
    rich_md,
    table_to_markdown,
)
from .search import rerank_hits
from .skills import (
    RULES_RESOURCE_URI,
    SKILL_RESOURCE_URI,
    antislop_skill_metadata,
    build_report_prompt,
    load_antislop_skill,
)


class Transport(Protocol):
    def api(self, endpoint: str, body: dict[str, Any]) -> dict[str, Any]: ...


mcp = MCPServer(
    "notionfreemcp",
    instructions=(
        "Notion via the user's logged-in Chrome session. Start with notion_workspaces, then "
        "notion_search (titles and body text) and notion_read_page to drill into child pages "
        "and databases by id. Ids and full Notion URLs are both accepted. "
        "For reports, load the embedded anti-AI-slop skill via skill://notionfreemcp/anti-ai-slop, "
        "notion_antislop_skill, or the notion_antislop_report prompt before calling notion_write_journal."
    ),
)

READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
EDIT = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True)

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}")
TAG_COLORS = ["default", "gray", "brown", "orange", "yellow", "green", "blue", "purple", "pink", "red"]
_READ_ONLY_PROP_TYPES = frozenset(
    {"formula", "created_time", "created_by", "last_edited_time", "last_edited_by", "rollup"}
)


def _cache_ttl_from_env() -> float:
    raw = os.environ.get("NOTION_CACHE_TTL", "15").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 15.0


class RecordCache:
    """Short-TTL cache for low-churn metadata (spaces, collections, views)."""

    def __init__(self, ttl: float | None = None) -> None:
        self.ttl = _cache_ttl_from_env() if ttl is None else max(0.0, ttl)
        self._entries: dict[tuple[str, str], tuple[float, Any]] = {}

    def get(self, namespace: str, key: str) -> Any | None:
        if self.ttl <= 0:
            return None
        item = self._entries.get((namespace, key))
        if not item:
            return None
        expires_at, value = item
        if time.monotonic() >= expires_at:
            self._entries.pop((namespace, key), None)
            return None
        return value

    def set(self, namespace: str, key: str, value: Any) -> None:
        if self.ttl <= 0:
            return
        self._entries[(namespace, key)] = (time.monotonic() + self.ttl, value)

    def invalidate(self) -> None:
        self._entries.clear()


def normalize_id(ref: str | None) -> str:
    """Accept a 32-hex id, dashed UUID, or Notion URL."""
    s = (ref or "").split("?")[0].split("#")[0]
    m = UUID_RE.findall(s)
    if not m:
        raise ToolError(f"Not a Notion id or URL: {ref!r}")
    h = m[-1].replace("-", "").lower()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


class Notion:
    """Thin record layer over /api/v3: read records, write operation lists."""

    def __init__(self, tab: Transport | None = None, *, config: ChromeConfig | None = None) -> None:
        self.tab: Transport = tab or Tab(config)
        self._user: str | None = None
        self.cache = RecordCache()

    def close(self) -> None:
        closer = getattr(self.tab, "close", None)
        if callable(closer):
            closer()

    def api(self, endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.tab.api(endpoint, body)
        except NotionError as e:
            raise ToolError(str(e)) from e

    @property
    def user_id(self) -> str:
        if self._user is None:
            users = self.api("loadUserContent", {})["recordMap"].get("notion_user", {})
            if not users:
                raise ToolError("No logged-in Notion user in this browser session.")
            self._user = next(iter(users))
        return self._user

    def get(self, table: str, ids: list[str], space_id: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        cacheable = table in {"collection", "collection_view"}
        for x in ids:
            if cacheable:
                cached = self.cache.get(table, x)
                if cached is not None:
                    out[x] = cached
                    continue
            missing.append(x)

        for i in range(0, len(missing), 100):
            batch = missing[i : i + 100]
            reqs = [
                {"pointer": {"table": table, "id": x, **({"spaceId": space_id} if space_id else {})}, "version": -1}
                for x in batch
            ]
            rm = self.api("syncRecordValuesMain", {"requests": reqs}).get("recordMap", {})
            for x in batch:
                rec = unwrap(rm.get(table, {}).get(x))
                if rec:
                    out[x] = rec
                    if cacheable:
                        self.cache.set(table, x, rec)
        return out

    def one(self, table: str, rid: str) -> dict[str, Any]:
        rec = self.get(table, [rid]).get(rid)
        if not rec or rec.get("alive") is False:
            raise ToolError(f"{table} {rid} not found, deleted, or not visible to your account.")
        return rec

    def save(self, space_id: str, ops: list[dict[str, Any]]) -> None:
        for chunk in chunk_operations(ops, max_ops=120):
            tx = {
                "id": str(uuid.uuid4()),
                "spaceId": space_id,
                "debug": {"userAction": "notionfreemcp"},
                "operations": chunk,
            }
            self.api("saveTransactionsFanout", {"requestId": str(uuid.uuid4()), "transactions": [tx]})
        self.cache.invalidate()

    def meta(self, created: bool = True) -> dict[str, Any]:
        now = int(time.time() * 1000)
        m = {"last_edited_time": now, "last_edited_by_id": self.user_id, "last_edited_by_table": "notion_user"}
        if created:
            m |= {"created_time": now, "created_by_id": self.user_id, "created_by_table": "notion_user"}
        return m


def op(space_id: str, table: str, rid: str, path: list[str], command: str, args: Any) -> dict[str, Any]:
    return {"pointer": {"table": table, "id": rid, "spaceId": space_id}, "path": path, "command": command, "args": args}


_notion: Notion | None = None


def n() -> Notion:
    global _notion
    if _notion is None:
        _notion = Notion()
    return _notion


def out(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1)


def title_of(rec: dict[str, Any]) -> str:
    if "schema" in rec:  # collection
        return plain(rec.get("name"))
    return plain((rec.get("properties") or {}).get("title"))


def collection_of(block: dict[str, Any]) -> dict[str, Any] | None:
    """Row page -> its collection record (rows are pages whose parent_table is 'collection')."""
    if block.get("parent_table") != "collection":
        return None
    return n().one("collection", block["parent_id"])


def row_properties(block: dict[str, Any], col: dict[str, Any]) -> dict[str, Any]:
    props = block.get("properties") or {}
    return {p["name"]: decode_property(p["type"], props.get(k)) for k, p in col["schema"].items()}


def database_ids(ref: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Accept a database block id/URL or collection id -> (container block, collection)."""
    rid = normalize_id(ref)
    blk = n().get("block", [rid]).get(rid)
    if blk and blk.get("collection_id"):
        return blk, n().one("collection", blk["collection_id"])
    col = n().get("collection", [rid]).get(rid)
    if col:
        return n().one("block", col["parent_id"]), col
    if blk and blk.get("parent_table") == "collection":
        col = n().one("collection", blk["parent_id"])
        return n().one("block", col["parent_id"]), col
    raise ToolError(f"{ref} is not a database (or not visible to your account).")


def render(block_id: str, depth: int, budget: list[int], indent: int = 0) -> list[str]:
    parent = n().get("block", [block_id]).get(block_id) or {}
    ids = parent.get("content") or []
    lines: list[str] = []
    kids = n().get("block", ids) if ids else {}
    for cid in ids:
        b = kids.get(cid)
        if not b or b.get("alive") is False:
            continue
        if budget[0] <= 0:
            lines.append("  " * indent + "... (truncated, raise max_blocks)")
            break
        budget[0] -= 1
        if b.get("type") == "table":
            row_ids = b.get("content") or []
            row_map = n().get("block", row_ids) if row_ids else {}
            row_blocks = [row_map[rid] for rid in row_ids if rid in row_map and row_map[rid].get("alive") is not False]
            lines.append(table_to_markdown(b, row_blocks, indent))
            continue
        lines.append(block_to_markdown(b, indent))
        if b.get("content") and depth > 1 and b["type"] not in ("page", "collection_view", "collection_view_page"):
            lines += render(cid, depth - 1, budget, indent + 1)
    return lines


def _snapshot_children(parent_id: str, max_depth: int = 5) -> list[ExistingBlock]:
    if max_depth <= 0:
        return []
    parent = n().get("block", [parent_id]).get(parent_id) or {}
    ids = parent.get("content") or []
    if not ids:
        return []
    kids = n().get("block", ids)
    result: list[ExistingBlock] = []
    for cid in ids:
        b = kids.get(cid)
        if not b or b.get("alive") is False:
            continue
        btype = b.get("type", "")
        children: tuple[ExistingBlock, ...] = ()
        if b.get("content") and btype not in ("page", "collection_view", "collection_view_page"):
            children = tuple(_snapshot_children(cid, max_depth - 1))
        result.append(
            ExistingBlock(
                id=cid,
                type=btype,
                properties=dict(b.get("properties") or {}),
                format=dict(b["format"]) if isinstance(b.get("format"), dict) else None,
                children=children,
            )
        )
    return result


# ---------- browse / find ----------


def _get_spaces_list() -> list[dict[str, Any]]:
    cached = n().cache.get("spaces", "all")
    if cached is not None:
        return cached
    data = n().api("getSpaces", {})
    spaces = {}
    for user_data in data.values():
        for sid, e in (user_data.get("space") or {}).items():
            rec = unwrap(e)
            if rec:
                spaces[sid] = {"id": sid, "name": rec.get("name"), "top_pages": len(rec.get("pages") or [])}
    result = list(spaces.values())
    n().cache.set("spaces", "all", result)
    return result


@mcp.tool(annotations=READ)
def notion_workspaces() -> str:
    """List the workspaces (spaces) your logged-in account can see, with their ids."""
    return out(_get_spaces_list())


@mcp.tool(annotations=READ)
def notion_search(
    query: str = "",
    workspace_id: str | None = None,
    limit: int = 20,
    sort: Literal["relevance", "lastEdited"] = "relevance",
) -> str:
    """Search page titles AND body text in a workspace, like Notion's Quick Find.

    Empty query lists recently edited pages. workspace_id defaults to every workspace.
    Non-empty relevance queries are deduplicated and reranked with BM25F + RRF.
    """
    sids = [normalize_id(workspace_id)] if workspace_id else [s["id"] for s in _get_spaces_list()]
    filters = {
        "isDeletedOnly": False,
        "excludeTemplates": False,
        "navigableBlockContentOnly": False,
        "requireEditPermissions": False,
        "includePublicPagesWithoutExplicitAccess": False,
        "ancestors": [],
        "createdBy": [],
        "editedBy": [],
        "lastEditedTime": {},
        "createdTime": {},
        "inTeams": [],
    }
    order = {"field": "relevance"} if sort == "relevance" and query else {"field": "lastEdited", "direction": "desc"}
    hits = []
    for sid in sids:
        r = n().api(
            "search",
            {
                "type": "BlocksInSpace",
                "query": query,
                "spaceId": sid,
                "limit": max(1, min(limit, 100)),
                "filters": filters,
                "sort": order,
                "source": "quick_find",
            },
        )
        blocks = r.get("recordMap", {}).get("block", {})
        for x in r.get("results", []):
            b = unwrap(blocks.get(x["id"])) or {}
            hl = x.get("highlight") or {}
            hits.append(
                {
                    "id": x["id"],
                    "workspace_id": sid,
                    "type": b.get("type"),
                    "title": title_of(b) or re.sub(r"</?gzkNfoUU>", "", hl.get("title", "")),
                    "snippet": re.sub(r"</?gzkNfoUU>", "**", hl.get("text", ""))[:300] or None,
                    "in_page": x.get("pathText") or None,
                }
            )
    if sort == "relevance" and query:
        hits = rerank_hits(query, hits)
    return out(hits[:limit]) if hits else f"No results for {query!r}."


@mcp.tool(annotations=READ)
def notion_read_page(page_id: str, depth: int = 3, max_blocks: int = 500) -> str:
    """Read a page: title, properties (tags etc. for database rows), body as Markdown, and comments.

    Child pages/databases appear as `[page] Title (id: ...)` so you can drill down.
    """
    pid = normalize_id(page_id)
    page = n().one("block", pid)
    col = collection_of(page)
    head = [
        f"# {title_of(page) or '(untitled)'}",
        f"id: {pid}",
        f"type: {page.get('type')}",
        f"workspace_id: {page.get('space_id')}",
    ]
    if col:
        head.append(f"database: {title_of(col)} (collection_id: {col['id']})")
        head.append("properties: " + out(row_properties(page, col)))
    if page.get("type") in ("collection_view", "collection_view_page"):
        head.append("This is a database; use notion_get_database / notion_query_database.")
    body = "\n".join(render(pid, max(1, depth), [max_blocks]))
    comments = _comments(page)
    tail = f"\n\ncomments: {out(comments)}" if comments else ""
    return "\n".join(head) + "\n\n" + body + tail


@mcp.tool(annotations=READ)
def notion_get_database(database_id: str) -> str:
    """Database schema: property names, types, select/status options, and views."""
    blk, col = database_ids(database_id)
    schema = {}
    for key, p in col["schema"].items():
        info: dict[str, Any] = {"type": p["type"], "key": key}
        if p.get("options"):
            info["options"] = [o["value"] for o in p["options"]]
        schema[p["name"]] = info
    view_ids = list(blk.get("view_ids") or [])
    view_recs = n().get("collection_view", view_ids) if view_ids else {}
    views = [
        {
            "id": vid,
            "name": view_recs[vid].get("name") if vid in view_recs else None,
            "type": view_recs[vid].get("type") if vid in view_recs else None,
        }
        for vid in view_ids
    ]
    return out(
        {
            "database_id": blk["id"],
            "collection_id": col["id"],
            "title": title_of(col),
            "views": views,
            "properties": schema,
        }
    )


def _select_view_ids(blk: dict[str, Any], view: str | None) -> list[str]:
    view_ids = list(blk.get("view_ids") or [])
    if not view_ids:
        raise ToolError("Database has no views to query.")
    if view is None:
        return [view_ids[0]]
    if view == "all":
        return view_ids
    if view in view_ids:
        return [view]
    view_recs = n().get("collection_view", view_ids)
    target_lower = view.strip().lower()
    for vid in view_ids:
        rec = view_recs.get(vid) or {}
        if str(rec.get("name") or "").strip().lower() == target_lower:
            return [vid]
    raise ToolError(f"View {view!r} not found in database.")


def _matches_condition(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        for op_name, val in expected.items():
            if op_name == "contains":
                if isinstance(actual, list):
                    if val not in actual:
                        return False
                elif actual is None or str(val).lower() not in str(actual).lower():
                    return False
            elif op_name == "in":
                if not isinstance(val, (list, tuple, set)):
                    return False
                if isinstance(actual, list):
                    if not any(item in val for item in actual):
                        return False
                elif actual not in val:
                    return False
            elif op_name == "neq":
                if actual == val:
                    return False
            elif op_name == "is_empty":
                empty = actual is None or actual == "" or actual == []
                if bool(val) != empty:
                    return False
            elif op_name in {"gte", "lte", "gt", "lt"}:
                if actual is None:
                    return False
                try:
                    if op_name == "gte" and not (actual >= val):
                        return False
                    if op_name == "lte" and not (actual <= val):
                        return False
                    if op_name == "gt" and not (actual > val):
                        return False
                    if op_name == "lt" and not (actual < val):
                        return False
                except TypeError:
                    return False
            else:
                raise ToolError(f"Unsupported where operator: {op_name!r}")
        return True
    if isinstance(actual, list):
        return expected in actual
    return actual == expected


@mcp.tool(annotations=READ)
def notion_query_database(
    database_id: str,
    search: str = "",
    where: dict[str, Any] | None = None,
    limit: int = 100,
    view: str | None = None,
    sort_by: str | None = None,
    descending: bool = True,
    timezone: str = "UTC",
) -> str:
    """List database rows with flattened properties.

    `view` selects a view by id, name, or "all" (default: first view).
    `where` supports exact scalars or operator dicts: contains, in, neq, gte, lte, gt, lt, is_empty.
    """
    blk, col = database_ids(database_id)
    sid = col["space_id"]
    selected_views = _select_view_ids(blk, view)
    ids: list[str] = []
    rm: dict[str, Any] = {}
    for vid in selected_views:
        body: dict[str, Any] = {
            "collectionView": {"id": vid, "spaceId": sid},
            "collectionViewBlock": {"id": blk["id"], "spaceId": sid},
            "clientType": "notion_app",
            "supportsResultPagination": False,
            "userTimeZone": timezone,
            "isFullScreen": True,
            "isMobile": False,
        }
        if search:
            body["searchQuery"] = search
        r = n().api("queryCollection?src=initial_load", body)
        for red in (r.get("result", {}).get("reducerResults") or {}).values():
            ids += [i for i in red.get("blockIds", []) if i not in ids]
        rm.update(r.get("recordMap", {}).get("block", {}))

    missing = [i for i in ids if i not in rm]
    fetched = n().get("block", missing) if missing else {}
    rows = []
    for i in ids:
        b = unwrap(rm.get(i)) or fetched.get(i)
        if not b or b.get("alive") is False:
            continue
        props = row_properties(b, col)
        if search and search.lower() not in json.dumps(props, ensure_ascii=False).lower():
            continue
        if where and not all(_matches_condition(props.get(k), v) for k, v in where.items()):
            continue
        rows.append({"id": i, **props})

    if sort_by:
        present = [row for row in rows if row.get(sort_by) is not None]
        absent = [row for row in rows if row.get(sort_by) is None]
        present.sort(key=lambda row: str(row[sort_by]), reverse=descending)
        rows = present + absent
    return out(rows[:limit])


# ---------- write ----------


def _block_ops(
    sid: str,
    parent: str,
    parent_table: str,
    specs: list[BlockSpec],
) -> list[dict[str, Any]]:
    ops: list[dict[str, Any]] = []
    meta = n().meta()
    for spec in specs:
        bid = str(uuid.uuid4())
        rec: dict[str, Any] = {
            "type": spec.type,
            "id": bid,
            "version": 1,
            "alive": True,
            "parent_id": parent,
            "parent_table": parent_table,
            "space_id": sid,
            **meta,
        }
        if spec.properties:
            rec["properties"] = spec.properties
        if spec.format:
            rec["format"] = dict(spec.format)
        ops += [op(sid, "block", bid, [], "set", rec), op(sid, "block", parent, ["content"], "listAfter", {"id": bid})]
        if spec.children:
            ops += _block_ops(sid, bid, "block", list(spec.children))
    return ops


def _prepare_markdown_with_antislop(
    markdown: str,
    mode: Literal["off", "clean", "enforce"],
    min_score: int,
) -> tuple[str, dict[str, Any] | None]:
    if mode == "off":
        return markdown, None
    if mode == "clean":
        res = antislop.clean_slop(markdown, min_score=min_score)
        return res.cleaned, {
            "antislop_score": res.after_score.to_dict(),
            "preservation": res.preservation.to_dict(),
        }
    try:
        cleaned, score = antislop.enforce_antislop(markdown, min_score=min_score)
    except antislop.SlopGateError as e:
        raise ToolError(str(e)) from e
    return cleaned, {"antislop_score": score.to_dict()}


@mcp.tool(annotations=WRITE)
def notion_create_page(
    parent_id: str,
    title: str,
    markdown: str = "",
    properties: dict[str, Any] | None = None,
    antislop_mode: Literal["off", "clean", "enforce"] = "off",
    min_antislop_score: int = 40,
) -> str:
    """Create a sub-page under a page, or a row when parent_id is a database.

    For rows, `properties` maps property names to plain values: strings, numbers,
    booleans for checkboxes, lists for multi_select/person/relation, ISO dates for date.
    Set `antislop_mode` to "clean" or "enforce" to apply the embedded anti-AI-slop skill.
    """
    markdown, slop_meta = _prepare_markdown_with_antislop(markdown, antislop_mode, min_antislop_score)
    pid = normalize_id(parent_id)
    parent = n().get("block", [pid]).get(pid)
    new = str(uuid.uuid4())
    if (
        parent is None
        or parent.get("collection_id")
        or parent.get("type") in ("collection_view", "collection_view_page")
    ):
        _, col = database_ids(pid)
        sid = col["space_id"]
        rec = {
            "type": "page",
            "id": new,
            "version": 1,
            "alive": True,
            "parent_id": col["id"],
            "parent_table": "collection",
            "space_id": sid,
            **n().meta(),
            "properties": {"title": [[title]]},
        }
        ops = [op(sid, "block", new, [], "set", rec)] + _property_ops(col, new, properties or {})
    else:
        if properties:
            raise ToolError("properties only apply to database rows; parent is a plain page.")
        sid = parent["space_id"]
        rec = {
            "type": "page",
            "id": new,
            "version": 1,
            "alive": True,
            "parent_id": pid,
            "parent_table": "block",
            "space_id": sid,
            **n().meta(),
            "properties": {"title": [[title]]},
        }
        ops = [op(sid, "block", new, [], "set", rec), op(sid, "block", pid, ["content"], "listAfter", {"id": new})]
    ops += _block_ops(sid, new, "block", markdown_to_tree(markdown))
    n().save(sid, ops)
    payload: dict[str, Any] = {"id": new, "url": f"https://app.notion.com/p/{new.replace('-', '')}"}
    if slop_meta is not None:
        payload.update(slop_meta)
    return out(payload)


@mcp.tool(annotations=WRITE)
def notion_append(page_id: str, markdown: str) -> str:
    """Append Markdown (headings, nested lists, to-dos, quotes, callouts, tables, code, ---)."""
    pid = normalize_id(page_id)
    page = n().one("block", pid)
    specs = markdown_to_tree(markdown)
    if not specs:
        raise ToolError("markdown produced no blocks")
    n().save(page["space_id"], _block_ops(page["space_id"], pid, "block", specs))
    return f"Appended {len(specs)} blocks to {pid}."


@mcp.tool(annotations=EDIT)
def notion_sync_page(
    page_id: str,
    markdown: str,
    preserve_subpages: bool = True,
    antislop_mode: Literal["off", "clean", "enforce"] = "off",
    min_antislop_score: int = 40,
) -> str:
    """Synchronize a page body to match Markdown using minimal block-tree LCS diff.

    Preserves unchanged block IDs (and inline comments). By default leaves child
    pages and embedded databases untouched. Set `antislop_mode` to "clean" or
    "enforce" to apply the embedded anti-AI-slop skill.
    """
    markdown, slop_meta = _prepare_markdown_with_antislop(markdown, antislop_mode, min_antislop_score)
    pid = normalize_id(page_id)
    page = n().one("block", pid)
    sid = page["space_id"]
    existing = _snapshot_children(pid)
    target = markdown_to_tree(markdown)
    plan = plan_block_sync(
        sid,
        pid,
        existing,
        target,
        n().meta(created=True),
        n().meta(created=False),
        preserve_subpages=preserve_subpages,
    )
    if plan.ops:
        n().save(sid, plan.ops)
    payload: dict[str, Any] = {
        "page_id": pid,
        "kept": plan.stats.kept,
        "updated": plan.stats.updated,
        "inserted": plan.stats.inserted,
        "deleted": plan.stats.deleted,
        "ops": len(plan.ops),
    }
    if slop_meta is not None:
        payload.update(slop_meta)
    return out(payload)


def _schema_key(col: dict[str, Any], name: str) -> tuple[str, dict[str, Any]]:
    for k, p in col["schema"].items():
        if p["name"] == name or k == name:
            return k, p
    raise ToolError(f"No property {name!r}. Available: {[p['name'] for p in col['schema'].values()]}")


def _resolve_person_value(value: Any) -> Any:
    if value == "me":
        return n().user_id
    if isinstance(value, list):
        return [n().user_id if v == "me" else v for v in value]
    return value


def _property_ops(col: dict[str, Any], row_id: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    sid, ops = col["space_id"], []
    for name, value in values.items():
        key, p = _schema_key(col, name)
        ptype = p["type"]
        if ptype in _READ_ONLY_PROP_TYPES:
            raise ToolError(f"Property {name!r} is read-only ({ptype}).")
        if ptype == "person":
            value = _resolve_person_value(value)
        if ptype in ("select", "multi_select", "status"):
            known = {o["value"] for o in p.get("options") or []}
            for tag in value if isinstance(value, list) else [value]:
                if tag is not None and str(tag) not in known:
                    known.add(str(tag))
                    opt = {
                        "id": str(uuid.uuid4()),
                        "value": str(tag),
                        "color": TAG_COLORS[len(known) % len(TAG_COLORS)],
                    }
                    ops.append(
                        op(
                            sid,
                            "collection",
                            col["id"],
                            ["schema", key, "options"],
                            "updateCollectionPropertySchema",
                            {"primitiveOp": {"command": "keyedObjectListAfter", "args": {"value": opt}}},
                        )
                    )
        try:
            enc = encode_property(ptype, value, space_id=sid)
        except ValueError as e:
            raise ToolError(f"Invalid value for {name!r} ({ptype}): {e}") from e
        ops.append(
            op(
                sid,
                "block",
                row_id,
                ["properties", key],
                "updateBlockPropertyValue",
                {"primitiveOp": {"command": "set", "args": enc}},
            )
        )
    return ops


@mcp.tool(annotations=EDIT)
def notion_update_page(page_id: str, title: str | None = None, properties: dict[str, Any] | None = None) -> str:
    """Rename a page and/or set database-row properties by name (plain values; lists for tags)."""
    pid = normalize_id(page_id)
    page = n().one("block", pid)
    sid = page["space_id"]
    ops = []
    if title is not None:
        ops.append(op(sid, "block", pid, ["properties", "title"], "set", [[title]]))
    if properties:
        col = collection_of(page)
        if not col:
            raise ToolError("properties only apply to database rows.")
        ops += _property_ops(col, pid, properties)
    if not ops:
        raise ToolError("Nothing to update: pass title or properties.")
    ops.append(op(sid, "block", pid, [], "update", n().meta(created=False)))
    n().save(sid, ops)
    page = n().one("block", pid)
    col = collection_of(page)
    return out({"title": title_of(page), **(row_properties(page, col) if col else {})})


@mcp.tool(annotations=EDIT)
def notion_tag(
    page_id: str, property: str = "Tags", add: list[str] | None = None, remove: list[str] | None = None
) -> str:
    """Add/remove tags on a multi_select property of a database row (or set a select/status).

    Unknown tag names are created in the database schema automatically.
    """
    pid = normalize_id(page_id)
    page = n().one("block", pid)
    col = collection_of(page)
    if not col:
        raise ToolError("Tags live on database rows; this page is not in a database.")
    key, p = _schema_key(col, property)
    current = decode_property(p["type"], (page.get("properties") or {}).get(key))
    if p["type"] == "multi_select":
        drop = set(remove or [])
        value: Any = [t for t in current if t not in drop] + [t for t in add or [] if t not in current]
    elif p["type"] in ("select", "status"):
        if remove and not add:
            value = None
        elif add and len(add) == 1:
            value = add[0]
        else:
            raise ToolError(f"{property!r} is {p['type']}: pass exactly one value in add.")
    else:
        raise ToolError(f"{property!r} is {p['type']}, not multi_select/select/status.")
    return notion_update_page(pid, properties={p["name"]: value})


# ---------- anti-AI-slop & journal ----------


@mcp.resource(
    SKILL_RESOURCE_URI,
    name="anti-ai-slop-skill",
    description="Embedded bilingual anti-AI-slop skill (SKILL.md) for Notion reports.",
    mime_type="text/markdown",
)
def anti_ai_slop_skill_resource() -> str:
    return load_antislop_skill()


@mcp.resource(
    RULES_RESOURCE_URI,
    name="anti-ai-slop-rules",
    description="Structured rule catalog and metadata for the embedded anti-AI-slop skill.",
    mime_type="application/json",
)
def anti_ai_slop_rules_resource() -> str:
    return out({**antislop_skill_metadata(), "rules": antislop.list_rules()})


@mcp.prompt(
    name="notion_antislop_report",
    description="Draft a Notion report following the embedded bilingual anti-AI-slop skill.",
)
def notion_antislop_report(topic: str = "", lang: str = "ko", min_score: int = 40) -> str:
    return build_report_prompt(topic=topic, lang="en" if lang == "en" else "ko", min_score=min_score)


@mcp.tool(annotations=READ)
def notion_antislop_skill(format: Literal["markdown", "json", "rules"] = "markdown") -> str:
    """Return the embedded anti-AI-slop skill instructions, metadata, or structured rule catalog."""
    if format == "json":
        return out({**antislop_skill_metadata(), "skill_markdown": load_antislop_skill()})
    if format == "rules":
        return out({**antislop_skill_metadata(), "rules": antislop.list_rules()})
    return load_antislop_skill()


@mcp.tool(annotations=READ)
def notion_check_antislop(text: str, min_score: int = 35, clean: bool = False) -> str:
    """Score Korean/English prose against anti-AI-slop rules (0-50) and optionally clean it."""
    if clean:
        res = antislop.clean_slop(text, min_score=min_score)
        return out(
            {
                "before_total": res.before_score.total,
                "after_total": res.after_score.total,
                "grade": res.after_score.grade,
                "skill_id": res.after_score.skill_id,
                "skill_version": res.after_score.skill_version,
                "passed": res.after_score.passed,
                "high_count": res.after_score.high_count,
                "edits_applied": list(res.edits_applied),
                "cleaned": res.cleaned,
                "preservation": res.preservation.to_dict(),
                "violations": [v.__dict__ for v in res.after_score.violations],
            }
        )
    score = antislop.score_text(text, min_score=min_score)
    return out(score.to_dict())


@mcp.tool(annotations=WRITE)
def notion_write_journal(
    target_id: str,
    repo_path: str = ".",
    date: str | None = None,
    lang: Literal["ko", "en"] = "ko",
    source: str | None = None,
    role: str | None = None,
    author: str | None = None,
    test_summary: str | None = None,
    min_score: int = 40,
    dry_run: bool = False,
    notes: str | None = None,
    report_markdown: str | None = None,
    include_antislop_audit: bool = True,
) -> str:
    """Generate and upsert a daily anti-AI-slop Git work report into a Notion page or database."""
    from .journal import JournalConfig, publish_journal

    cfg = JournalConfig(
        target_id=target_id,
        date=date,
        lang=lang,
        source=source,
        role=role,
        author=author,
        min_antislop_score=min_score,
        test_summary=test_summary,
        extra_notes=notes,
        report_markdown=report_markdown,
        include_antislop_audit=include_antislop_audit,
    )
    try:
        result = publish_journal(n(), Path(repo_path), cfg, dry_run=dry_run)
    except Exception as e:
        raise ToolError(str(e)) from e
    return out(result)


# ---------- comments ----------


def _comments(page: dict[str, Any]) -> list[dict[str, Any]]:
    dids = list(page.get("discussions") or [])
    if not dids:
        return []
    discussions = n().get("discussion", dids)
    cids = [c for d in discussions.values() for c in d.get("comments") or []]
    comments = n().get("comment", cids) if cids else {}
    threads = []
    for did in dids:
        d = discussions.get(did)
        if not d:
            continue
        msgs = [
            {"id": c, "by": comments[c].get("created_by_id"), "text": rich_md(comments[c].get("text"))}
            for c in d.get("comments") or []
            if c in comments and comments[c].get("alive") is not False
        ]
        threads.append(
            {
                "discussion_id": did,
                "resolved": d.get("resolved", False),
                "on_block": d.get("parent_id"),
                "comments": msgs,
            }
        )
    return threads


@mcp.tool(annotations=READ)
def notion_list_comments(page_id: str) -> str:
    """List comment threads on a page (discussion_id, resolved flag, messages)."""
    return out(_comments(n().one("block", normalize_id(page_id))))


@mcp.tool(annotations=WRITE)
def notion_comment(text: str, page_id: str | None = None, discussion_id: str | None = None) -> str:
    """Start a comment thread on a page (page_id) or reply to a thread (discussion_id)."""
    if bool(page_id) == bool(discussion_id):
        raise ToolError("Pass exactly one of page_id or discussion_id.")
    meta = n().meta()
    meta.pop("last_edited_by_id")
    meta.pop("last_edited_by_table")
    cid = str(uuid.uuid4())
    if discussion_id:
        did = normalize_id(discussion_id)
        d = n().one("discussion", did)
        sid = d["space_id"]
        ops = [
            op(
                sid,
                "comment",
                cid,
                [],
                "set",
                {
                    "id": cid,
                    "version": 1,
                    "alive": True,
                    "parent_id": did,
                    "parent_table": "discussion",
                    "space_id": sid,
                    "text": inline(text),
                    **meta,
                },
            ),
            op(sid, "discussion", did, ["comments"], "listAfter", {"id": cid}),
        ]
    else:
        pid = normalize_id(page_id)
        sid = n().one("block", pid)["space_id"]
        did = str(uuid.uuid4())
        ops = [
            op(
                sid,
                "discussion",
                did,
                [],
                "set",
                {
                    "id": did,
                    "version": 1,
                    "parent_id": pid,
                    "parent_table": "block",
                    "space_id": sid,
                    "resolved": False,
                    "comments": [cid],
                },
            ),
            op(
                sid,
                "comment",
                cid,
                [],
                "set",
                {
                    "id": cid,
                    "version": 1,
                    "alive": True,
                    "parent_id": did,
                    "parent_table": "discussion",
                    "space_id": sid,
                    "text": inline(text),
                    **meta,
                },
            ),
            op(sid, "block", pid, ["discussions"], "listAfter", {"id": did}),
        ]
    n().save(sid, ops)
    return out({"comment_id": cid, "discussion_id": did})


# ---------- delete ----------


@mcp.tool(annotations=EDIT)
def notion_trash_page(page_id: str) -> str:
    """Move a page or database row to Notion's trash (restorable from Trash for 30 days)."""
    pid = normalize_id(page_id)
    page = n().one("block", pid)
    sid = page["space_id"]
    ops = [op(sid, "block", pid, [], "update", {"alive": False, **n().meta(created=False)})]
    if page.get("parent_table") == "block":
        ops.append(op(sid, "block", page["parent_id"], ["content"], "listRemove", {"id": pid}))
    n().save(sid, ops)
    return f"Moved {pid} to trash."


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
