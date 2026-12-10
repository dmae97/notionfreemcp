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
    rich_md,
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
                "view_ids": ["v1"],
                "parent_id": PAGE,
                "parent_table": "block",
                **meta,
            },
            ("collection", COL): {
                "id": COL,
                "parent_id": DBB,
                "name": [["Tasks"]],
                **meta,
                "schema": {
                    "title": {"name": "Name", "type": "title"},
                    "tg01": {"name": "Tags", "type": "multi_select", "options": [{"id": "o1", "value": "old"}]},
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
            node.setdefault(last, []).append(args["id"])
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
