"""Notion workspace MCP over the user's own browser session (no token, no integration).

Requests run inside a logged-in notion.so tab through Chrome DevTools Protocol,
using the same /api/v3 calls the Notion web app makes.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Literal, Protocol

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from .cdp import NotionError, Tab, unwrap
from .md import (
    block_to_markdown,
    decode_property,
    encode_property,
    inline,
    markdown_to_specs,
    plain,
    rich_md,
)


class Transport(Protocol):
    def api(self, endpoint: str, body: dict[str, Any]) -> dict[str, Any]: ...


mcp = MCPServer(
    "notionfreemcp",
    instructions=(
        "Notion via the user's logged-in Chrome session. Start with notion_workspaces, then "
        "notion_search (titles and body text) and notion_read_page to drill into child pages "
        "and databases by id. Ids and full Notion URLs are both accepted."
    ),
)

READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
EDIT = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True)

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}")
TAG_COLORS = ["default", "gray", "brown", "orange", "yellow", "green", "blue", "purple", "pink", "red"]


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

    def __init__(self, tab: Transport | None = None) -> None:
        self.tab: Transport = tab or Tab()
        self._user: str | None = None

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
        for i in range(0, len(ids), 100):
            reqs = [
                {"pointer": {"table": table, "id": x, **({"spaceId": space_id} if space_id else {})}, "version": -1}
                for x in ids[i : i + 100]
            ]
            rm = self.api("syncRecordValuesMain", {"requests": reqs}).get("recordMap", {})
            for x in ids[i : i + 100]:
                rec = unwrap(rm.get(table, {}).get(x))
                if rec:
                    out[x] = rec
        return out

    def one(self, table: str, rid: str) -> dict[str, Any]:
        rec = self.get(table, [rid]).get(rid)
        if not rec or rec.get("alive") is False:
            raise ToolError(f"{table} {rid} not found, deleted, or not visible to your account.")
        return rec

    def save(self, space_id: str, ops: list[dict[str, Any]]) -> None:
        tx = {"id": str(uuid.uuid4()), "spaceId": space_id, "debug": {"userAction": "notionfreemcp"}, "operations": ops}
        self.api("saveTransactionsFanout", {"requestId": str(uuid.uuid4()), "transactions": [tx]})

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
        lines.append(block_to_markdown(b, indent))
        if b.get("content") and depth > 1 and b["type"] not in ("page", "collection_view", "collection_view_page"):
            lines += render(cid, depth - 1, budget, indent + 1)
    return lines


# ---------- browse / find ----------


@mcp.tool(annotations=READ)
def notion_workspaces() -> str:
    """List the workspaces (spaces) your logged-in account can see, with their ids."""
    data = n().api("getSpaces", {})
    spaces = {}
    for user_data in data.values():
        for sid, e in (user_data.get("space") or {}).items():
            rec = unwrap(e)
            if rec:
                spaces[sid] = {"id": sid, "name": rec.get("name"), "top_pages": len(rec.get("pages") or [])}
    return out(list(spaces.values()))


@mcp.tool(annotations=READ)
def notion_search(
    query: str = "",
    workspace_id: str | None = None,
    limit: int = 20,
    sort: Literal["relevance", "lastEdited"] = "relevance",
) -> str:
    """Search page titles AND body text in a workspace, like Notion's Quick Find.

    Empty query lists recently edited pages. workspace_id defaults to every workspace.
    Each hit shows the matching snippet and the page it lives in.
    """
    sids = [normalize_id(workspace_id)] if workspace_id else [s["id"] for s in json.loads(notion_workspaces())]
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
    """Database schema: property names, types, and select/multi_select/status options (tags)."""
    blk, col = database_ids(database_id)
    schema = {}
    for key, p in col["schema"].items():
        info: dict[str, Any] = {"type": p["type"], "key": key}
        if p.get("options"):
            info["options"] = [o["value"] for o in p["options"]]
        schema[p["name"]] = info
    return out(
        {
            "database_id": blk["id"],
            "collection_id": col["id"],
            "title": title_of(col),
            "views": blk.get("view_ids", []),
            "properties": schema,
        }
    )


@mcp.tool(annotations=READ)
def notion_query_database(
    database_id: str, search: str = "", where: dict[str, Any] | None = None, limit: int = 100
) -> str:
    """List database rows with flattened properties.

    `search` matches row text; `where` filters client-side by property name, e.g.
    {"Tags": "AI"} (contains for multi_select) or {"Status": "Done"} (equality).
    """
    blk, col = database_ids(database_id)
    sid = col["space_id"]
    views = blk.get("view_ids") or []
    if not views:
        raise ToolError("Database has no views to query.")
    body = {
        "collectionView": {"id": views[0], "spaceId": sid},
        "collectionViewBlock": {"id": blk["id"], "spaceId": sid},
        "clientType": "notion_app",
        "supportsResultPagination": False,
        "userTimeZone": "UTC",
        "isFullScreen": True,
        "isMobile": False,
    }
    if search:
        body["searchQuery"] = search
    r = n().api("queryCollection?src=initial_load", body)
    ids: list[str] = []
    for red in (r.get("result", {}).get("reducerResults") or {}).values():
        ids += [i for i in red.get("blockIds", []) if i not in ids]
    rm = r.get("recordMap", {}).get("block", {})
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
        if where and not all(
            (v in props.get(k) if isinstance(props.get(k), list) else props.get(k) == v) for k, v in where.items()
        ):
            continue
        rows.append({"id": i, **props})
        if len(rows) >= limit:
            break
    return out(rows)


# ---------- write ----------


def _block_ops(
    sid: str, parent: str, parent_table: str, specs: list[tuple[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    ops = []
    meta = n().meta()
    for kind, props in specs:
        bid = str(uuid.uuid4())
        rec = {
            "type": kind,
            "id": bid,
            "version": 1,
            "alive": True,
            "parent_id": parent,
            "parent_table": parent_table,
            "space_id": sid,
            **meta,
        }
        if props:
            rec["properties"] = props
        ops += [op(sid, "block", bid, [], "set", rec), op(sid, "block", parent, ["content"], "listAfter", {"id": bid})]
    return ops


@mcp.tool(annotations=WRITE)
def notion_create_page(
    parent_id: str,
    title: str,
    markdown: str = "",
    properties: dict[str, Any] | None = None,
) -> str:
    """Create a sub-page under a page, or a row when parent_id is a database.

    For rows, `properties` maps property names to plain values: strings, numbers,
    booleans for checkboxes, lists for multi_select tags. New tag names are added to the schema.
    """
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
    ops += _block_ops(sid, new, "block", markdown_to_specs(markdown))
    n().save(sid, ops)
    return out({"id": new, "url": f"https://www.notion.so/{new.replace('-', '')}"})


@mcp.tool(annotations=WRITE)
def notion_append(page_id: str, markdown: str) -> str:
    """Append Markdown (headings, lists, to-dos, quotes, code, ---) to the end of a page."""
    pid = normalize_id(page_id)
    page = n().one("block", pid)
    specs = markdown_to_specs(markdown)
    if not specs:
        raise ToolError("markdown produced no blocks")
    n().save(page["space_id"], _block_ops(page["space_id"], pid, "block", specs))
    return f"Appended {len(specs)} blocks to {pid}."


def _schema_key(col: dict[str, Any], name: str) -> tuple[str, dict[str, Any]]:
    for k, p in col["schema"].items():
        if p["name"] == name or k == name:
            return k, p
    raise ToolError(f"No property {name!r}. Available: {[p['name'] for p in col['schema'].values()]}")


def _property_ops(col: dict[str, Any], row_id: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    sid, ops = col["space_id"], []
    for name, value in values.items():
        key, p = _schema_key(col, name)
        if p["type"] in ("select", "multi_select", "status"):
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
        enc = encode_property(p["type"], value)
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
