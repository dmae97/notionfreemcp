import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from notionfreemcp import server
from notionfreemcp.cdp import unwrap
from notionfreemcp.md import (
    block_to_markdown,
    decode_property,
    encode_property,
    inline,
    markdown_to_specs,
    markdown_to_tree,
    rich_md,
    table_to_markdown,
)

SID = "11111111-1111-4111-8111-111111111111"
UID = "22222222-2222-4222-8222-222222222222"
PAGE, COL, DBB, ROW, DISC, CMT = (f"{i:08d}-0000-4000-8000-000000000000" for i in range(1, 7))


def test_markdown_roundtrip():
    md = "# T\n## S\n### s\n- a\n1. b\n- [ ] todo\n- [x] done\n> q\n---\n```py\nx = 1\n```\npara"
    specs = markdown_to_specs(md)
    assert [k for k, _ in specs] == [
        "header",
        "sub_header",
        "sub_sub_header",
        "bulleted_list",
        "numbered_list",
        "to_do",
        "to_do",
        "quote",
        "divider",
        "code",
        "text",
    ]
    blocks = [{"id": "x", "type": k, "properties": p} for k, p in specs]
    assert "\n".join(block_to_markdown(b) for b in blocks) == md


@pytest.mark.parametrize(
    "md,rich",
    [
        ("plain", [["plain"]]),
        ("a **b** c", [["a "], ["b", [["b"]]], [" c"]]),
        ("*i* and _u_", [["i", [["i"]]], [" and "], ["u", [["i"]]]]),
        ("~~s~~ `x*y`", [["s", [["s"]]], [" "], ["x*y", [["c"]]]]),
        ("[docs](https://x.y/a?b=1)", [["docs", [["a", "https://x.y/a?b=1"]]]]),
        (
            "**bold [link](u) *bi***",
            [["bold ", [["b"]]], ["link", [["b"], ["a", "u"]]], [" ", [["b"]]], ["bi", [["b"], ["i"]]]],
        ),
        ("*a **b** c*", [["a ", [["i"]]], ["b", [["i"], ["b"]]], [" c", [["i"]]]]),
        ("**a** and **b**", [["a", [["b"]]], [" and "], ["b", [["b"]]]]),
        ("***both***", [["both", [["b"], ["i"]]]]),
        (r"literal \*not\* italic", [["literal *not* italic"]]),
        ("snake_case_name and 2 * 3 * 4", [["snake_case_name and 2 * 3 * 4"]]),
    ],
)
def test_inline_markdown(md, rich):
    assert inline(md) == rich


@pytest.mark.parametrize(
    "md",
    [
        "a **b** c",
        "*i* x",
        "~~s~~ `c`",
        "[t](https://x)",
        "**[t](u)**",
        r"lit \*x\*",
        "**b *bi***",
        "*a **b** c*",
        "**a** and **b**",
    ],
)
def test_inline_roundtrip(md):
    assert inline(rich_md(inline(md))) == inline(md)


def test_rich_md_nests_adjacent_marks():
    assert rich_md([["b ", [["b"]]], ["bi", [["b"], ["i"]]]]) == "**b *bi***"
    assert rich_md([["a ", [["b"]]], ["c"]]) == "**a** c"  # fence never follows whitespace


def test_inline_reaches_blocks_and_comments(fake):
    specs = markdown_to_specs("# **H**\n- [ ] *t*\n> [q](u)")
    assert [s[1]["title"] for s in specs] == [[["H", [["b"]]]], [["t", [["i"]]]], [["q", [["a", "u"]]]]]
    new = json.loads(server.notion_comment("see **this**", page_id=PAGE))
    assert fake.db[("comment", new["comment_id"])]["text"] == [["see "], ["this", [["b"]]]]
    assert json.loads(server.notion_list_comments(PAGE))[-1]["comments"][0]["text"] == "see **this**"


def test_rich_text_mentions():
    b = {
        "type": "text",
        "properties": {
            "title": [
                ["see "],
                ["‣", [["p", "abc"]]],
                [" by "],
                ["‣", [["u", "u1"]]],
                [" "],
                ["docs", [["a", "https://x.y"]]],
            ]
        },
    }
    assert block_to_markdown(b) == "see [page:abc] by @u1 [docs](https://x.y)"


def test_properties_codec():
    assert decode_property("multi_select", [["AI,연구"]]) == ["AI", "연구"]
    assert decode_property("multi_select", None) == []
    assert decode_property("checkbox", [["Yes"]]) is True
    assert decode_property("number", [["42"]]) == 42
    assert encode_property("multi_select", ["AI", "a,b"]) == [["AI,a b"]]
    assert encode_property("multi_select", []) == []
    assert encode_property("checkbox", False) == [["No"]]


def test_unwrap_handles_both_shapes_and_no_access():
    rec = {"id": "x"}
    assert unwrap({"value": {"value": rec, "role": "editor"}}) == rec
    assert unwrap({"value": rec, "role": "editor"}) == rec
    assert unwrap({"value": {"role": "none"}}) is None
    assert unwrap(None) is None


@pytest.mark.parametrize(
    "ref",
    [
        "https://www.notion.so/ws/My-Page-1a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6?pvs=4",
        "1a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6",
        "1a2b3c4d-5e6f-47a8-b9c0-d1e2f3a4b5c6",
    ],
)
def test_normalize_id(ref):
    assert server.normalize_id(ref) == "1a2b3c4d-5e6f-47a8-b9c0-d1e2f3a4b5c6"


class FakeTab:
    """In-memory /api/v3: records keyed by (table, id); applies the ops the server sends."""

    def __init__(self):
        meta = {"alive": True, "space_id": SID}
        self.db = {
            ("block", PAGE): {
                "id": PAGE,
                "type": "page",
                "parent_id": "root",
                "parent_table": "space",
                "content": [DBB],
                "properties": {"title": [["Home"]]},
                "discussions": [DISC],
                **meta,
            },
            ("block", DBB): {
                "id": DBB,
                "type": "collection_view",
                "collection_id": COL,
                "view_ids": ["v1", "v2"],
                "parent_id": PAGE,
                "parent_table": "block",
                **meta,
            },
            ("collection_view", "v1"): {"id": "v1", "name": "Default", "type": "table", **meta},
            ("collection_view", "v2"): {"id": "v2", "name": "Auto", "type": "table", **meta},
            ("collection", COL): {
                "id": COL,
                "parent_id": DBB,
                "name": [["Tasks"]],
                **meta,
                "schema": {
                    "title": {"name": "Name", "type": "title"},
                    "tg01": {"name": "Tags", "type": "multi_select", "options": [{"id": "o1", "value": "old"}]},
                    "dt01": {"name": "Date", "type": "date"},
                    "ur01": {"name": "URL", "type": "url"},
                    "ps01": {"name": "Owner", "type": "person"},
                    "nm01": {"name": "Commits", "type": "number"},
                },
            },
            ("block", ROW): {
                "id": ROW,
                "type": "page",
                "parent_id": COL,
                "parent_table": "collection",
                "properties": {"title": [["row"]], "tg01": [["old,keep"]]},
                **meta,
            },
            ("discussion", DISC): {"id": DISC, "parent_id": PAGE, "comments": [CMT], **meta},
            ("comment", CMT): {"id": CMT, "text": [["hi"]], "created_by_id": UID, **meta},
        }
        self.saved = []

    def api(self, endpoint, body):
        if endpoint == "loadUserContent":
            return {"recordMap": {"notion_user": {UID: {}}}}
        if endpoint == "getSpaces":
            return {
                "u1": {
                    "space": {
                        SID: {"value": {"value": {"id": SID, "name": "Test WS", "pages": [PAGE]}, "role": "editor"}}
                    }
                }
            }
        if endpoint == "search":
            return {
                "results": [
                    {"id": PAGE, "highlight": {"title": "Home", "text": "snippet"}, "pathText": "Root"},
                ],
                "recordMap": {"block": {PAGE: {"value": {"value": self.db[("block", PAGE)], "role": "editor"}}}},
            }
        if endpoint == "syncRecordValuesMain":
            rm = {}
            for r in body["requests"]:
                p = r["pointer"]
                rec = self.db.get((p["table"], p["id"]))
                rm.setdefault(p["table"], {})[p["id"]] = {
                    "value": {"value": rec, "role": "editor"} if rec else {"role": "none"}
                }
            return {"recordMap": rm}
        if endpoint.startswith("queryCollection"):
            vid = body["collectionView"]["id"]
            if vid == "v2":
                extra = [
                    rid
                    for (tbl, rid), rec in self.db.items()
                    if tbl == "block" and rec.get("parent_id") == COL and rec.get("alive") is not False and rid != ROW
                ]
                return {
                    "result": {"reducerResults": {"collection_group_results": {"blockIds": extra}}},
                    "recordMap": {},
                }
            return {"result": {"reducerResults": {"collection_group_results": {"blockIds": [ROW]}}}, "recordMap": {}}
        if endpoint == "saveTransactionsFanout":
            for o in body["transactions"][0]["operations"]:
                self.saved.append(o)
                self.apply(o)
            return {}
        raise AssertionError(endpoint)

    def apply(self, o):
        key = (o["pointer"]["table"], o["pointer"]["id"])
        cmd, args, path = o["command"], o["args"], o["path"]
        if cmd in ("updateBlockPropertyValue", "updateCollectionPropertySchema"):
            cmd, args = args["primitiveOp"]["command"], args["primitiveOp"]["args"]
        if not path and cmd == "set":
            self.db[key] = dict(args)
            return
        node = self.db[key]
        if not path and cmd == "update":
            node.update(args)
            return
        for p in path[:-1]:
            node = node.setdefault(p, {})
        last = path[-1]
        if cmd == "set":
            node[last] = args
        elif cmd == "listAfter":
            lst = node.setdefault(last, [])
            if "after" in args and args["after"] in lst:
                lst.insert(lst.index(args["after"]) + 1, args["id"])
            else:
                lst.append(args["id"])
        elif cmd == "listBefore":
            lst = node.setdefault(last, [])
            if "before" in args and args["before"] in lst:
                lst.insert(lst.index(args["before"]), args["id"])
            else:
                lst.insert(0, args["id"])
        elif cmd == "listRemove":
            node[last].remove(args["id"])
        elif cmd == "keyedObjectListAfter":
            node.setdefault(last, []).append(args["value"])
        else:
            raise AssertionError(cmd)


@pytest.fixture
def fake(monkeypatch):
    tab = FakeTab()
    monkeypatch.setattr(server, "_notion", server.Notion(tab))
    return tab


def test_tag_add_remove_creates_schema_option(fake):
    res = json.loads(server.notion_tag(ROW, add=["new", "keep"], remove=["old"]))
    assert res["Tags"] == ["keep", "new"]
    assert fake.db[("block", ROW)]["properties"]["tg01"] == [["keep,new"]]
    options = [o["value"] for o in fake.db[("collection", COL)]["schema"]["tg01"]["options"]]
    assert options == ["old", "keep", "new"]  # unknown tags are added to the schema


def test_create_row_and_query(fake):
    res = json.loads(server.notion_create_page(DBB, "r2", markdown="- a", properties={"Tags": ["x"]}))
    row = fake.db[("block", res["id"])]
    assert row["parent_table"] == "collection" and row["properties"]["tg01"] == [["x"]]
    assert fake.db[("block", row["content"][0])]["type"] == "bulleted_list"
    rows = json.loads(server.notion_query_database(DBB, where={"Tags": "old"}))
    assert [r["id"] for r in rows] == [ROW]


def test_create_subpage_append_read_trash(fake):
    pid = json.loads(server.notion_create_page(PAGE, "child", "# H"))["id"]
    assert pid in fake.db[("block", PAGE)]["content"]
    server.notion_append(pid, "para\n- [x] done")
    text = server.notion_read_page(pid)
    assert "# child" in text and "# H\npara\n- [x] done" in text
    server.notion_trash_page(pid)
    assert fake.db[("block", pid)]["alive"] is False and pid not in fake.db[("block", PAGE)]["content"]


def test_comment_and_reply(fake):
    threads = json.loads(server.notion_list_comments(PAGE))
    assert threads[0]["comments"][0]["text"] == "hi"
    new = json.loads(server.notion_comment("first", page_id=PAGE))
    server.notion_comment("reply", discussion_id=new["discussion_id"])
    threads = json.loads(server.notion_list_comments(PAGE))
    assert [c["text"] for c in threads[-1]["comments"]] == ["first", "reply"]
    with pytest.raises(ToolError):
        server.notion_comment("x")


def test_properties_on_plain_page_rejected(fake):
    with pytest.raises(ToolError, match="database rows"):
        server.notion_update_page(PAGE, properties={"Tags": ["a"]})


def test_markdown_tree_nested_lists_callout_equation():
    md = "- parent\n  - child\n    - [x] grandchild\n> [!WARNING] watch out\n$$\nx^2 + 1\n$$"
    tree = markdown_to_tree(md)
    assert len(tree) == 3
    parent = tree[0]
    assert parent.type == "bulleted_list" and len(parent.children) == 1
    child = parent.children[0]
    assert child.type == "bulleted_list" and len(child.children) == 1
    assert child.children[0].type == "to_do" and child.children[0].properties["checked"] == [["Yes"]]
    callout = tree[1]
    assert callout.type == "callout" and callout.format == {"page_icon": "!"}
    assert tree[2].type == "equation" and tree[2].properties["title"] == [["x^2 + 1"]]


def test_gfm_table_roundtrip():
    md = "| Col A | Col B |\n| --- | :---: |\n| **1** | `a\\|b` |\n| 2 | x |"
    tree = markdown_to_tree(md)
    assert len(tree) == 1
    tbl = tree[0]
    assert tbl.type == "table"
    assert tbl.format == {"table_block_column_order": ["col0", "col1"], "table_block_column_header": True}
    assert len(tbl.children) == 3
    table_block = {"type": "table", "format": tbl.format}
    row_blocks = [{"type": "table_row", "properties": r.properties} for r in tbl.children]
    rendered = table_to_markdown(table_block, row_blocks)
    assert rendered == "| Col A | Col B |\n| --- | --- |\n| **1** | `a\\|b` |\n| 2 | x |"


def test_extended_property_codecs():
    enc_date = encode_property("date", "2026-12-23")
    assert enc_date == [["‣", [["d", {"type": "date", "start_date": "2026-12-23"}]]]]
    assert decode_property("date", enc_date) == "2026-12-23"

    enc_range = encode_property("date", "2026-12-01 -> 2026-12-23")
    assert decode_property("date", enc_range) == "2026-12-01 -> 2026-12-23"

    enc_dt = encode_property("date", "2026-12-23T09:30")
    assert enc_dt == [["‣", [["d", {"type": "datetime", "start_date": "2026-12-23", "start_time": "09:30"}]]]]
    assert decode_property("date", enc_dt) == "2026-12-23T09:30"

    enc_url = encode_property("url", "https://example.com/a")
    assert enc_url == [["https://example.com/a", [["a", "https://example.com/a"]]]]
    assert decode_property("url", enc_url) == "https://example.com/a"

    enc_person = encode_property("person", [UID, "u-2"])
    assert decode_property("person", enc_person) == [UID, "u-2"]

    enc_rel = encode_property("relation", PAGE, space_id=SID)
    assert enc_rel == [["‣", [["p", PAGE, SID]]]]
    assert decode_property("relation", enc_rel) == [PAGE]

    assert encode_property("number", 3.5) == [["3.5"]]
    with pytest.raises(ValueError, match="ISO date"):
        encode_property("date", "2026-99-99")
    with pytest.raises(ValueError, match="Boolean"):
        encode_property("number", True)
    with pytest.raises(ValueError, match="Non-finite"):
        encode_property("number", float("nan"))


def test_sync_page_and_table_rendering(fake):
    pid = json.loads(
        server.notion_create_page(PAGE, "sync-target", "# Title\n- a\n| K | V |\n| --- | --- |\n| x | 1 |")
    )["id"]
    res1 = json.loads(server.notion_sync_page(pid, "# Title\n- a\n| K | V |\n| --- | --- |\n| x | 1 |"))
    assert res1["ops"] == 0 and res1["kept"] == 5
    res2 = json.loads(server.notion_sync_page(pid, "# Title\n- a2\n| K | V |\n| --- | --- |\n| x | 2 |"))
    assert res2["updated"] >= 1
    body = server.notion_read_page(pid)
    assert "| K | V |\n| --- | --- |\n| x | 2 |" in body
    assert "- a2" in body


def test_multiview_query_and_person_me(fake):
    created = json.loads(
        server.notion_create_page(
            DBB,
            "daily-row",
            properties={"Date": "2026-12-23", "URL": "https://example.com/r", "Owner": "me", "Commits": 4},
        )
    )
    info = json.loads(server.notion_get_database(DBB))
    assert [v["name"] for v in info["views"]] == ["Default", "Auto"]
    rows_auto = json.loads(server.notion_query_database(DBB, view="Auto"))
    assert [r["id"] for r in rows_auto] == [created["id"]]
    assert rows_auto[0]["Owner"] == [UID]
    assert rows_auto[0]["Date"] == "2026-12-23"
    assert rows_auto[0]["URL"] == "https://example.com/r"
    rows_all = json.loads(server.notion_query_database(DBB, view="all", where={"Commits": {"gte": 2}}))
    assert [r["id"] for r in rows_all] == [created["id"]]


def test_check_antislop_tool_and_search_rerank(fake):
    res = json.loads(server.notion_check_antislop("획기적인 시너지 — 정말 대단합니다!", clean=True))
    assert res["after_total"] >= res["before_total"]
    assert "grade" in res and "preservation" in res
    hits = json.loads(server.notion_search("Home"))
    assert hits[0]["id"] == PAGE and "score" in hits[0]


def test_create_and_sync_page_antislop_modes(fake):
    from mcp.server.mcpserver.exceptions import ToolError

    default_res = json.loads(server.notion_create_page(PAGE, "default-mode", "plain line"))
    assert "antislop_score" not in default_res

    clean_res = json.loads(
        server.notion_create_page(PAGE, "clean-mode", "alpha -- beta ★", antislop_mode="clean", min_antislop_score=40)
    )
    assert clean_res["antislop_score"]["passed"] is True
    assert clean_res["preservation"]["passed"] is True
    body = server.notion_read_page(clean_res["id"])
    assert " -- " not in body and "★" not in body

    with pytest.raises(ToolError, match="Anti-AI-slop gate failed"):
        server.notion_create_page(
            PAGE,
            "enforce-fail",
            "획기적 혁신적 시너지 패러다임 도모했습니다.",
            antislop_mode="enforce",
            min_antislop_score=40,
        )

    sync_res = json.loads(
        server.notion_sync_page(
            clean_res["id"],
            "커밋 2건에서 파일 3개를 수정했다.",
            antislop_mode="enforce",
            min_antislop_score=40,
        )
    )
    assert sync_res["antislop_score"]["grade"] == "A"

    with pytest.raises(ToolError, match="Anti-AI-slop gate failed"):
        server.notion_sync_page(
            clean_res["id"],
            "획기적 혁신적 시너지 패러다임 도모했습니다.",
            antislop_mode="enforce",
            min_antislop_score=40,
        )
