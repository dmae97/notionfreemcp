from notionfreemcp.diff import ExistingBlock, chunk_operations, plan_block_sync
from notionfreemcp.md import BlockSpec, markdown_to_tree

SID = "11111111-1111-4111-8111-111111111111"
PARENT = "00000001-0000-4000-8000-000000000000"
META = {"created_time": 1, "last_edited_time": 1}
EDIT = {"last_edited_time": 2}


def _apply_ops(store: dict[str, dict], ops: list[dict]) -> None:
    for o in ops:
        rid = o["pointer"]["id"]
        cmd, args, path = o["command"], o["args"], o["path"]
        if not path and cmd == "set":
            store[rid] = dict(args)
            continue
        node = store[rid]
        if not path and cmd == "update":
            node.update(args)
            continue
        for part in path[:-1]:
            node = node.setdefault(part, {})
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
        else:
            raise AssertionError(cmd)


def _snapshot(store: dict[str, dict], parent_id: str) -> list[ExistingBlock]:
    out: list[ExistingBlock] = []
    for cid in store[parent_id].get("content") or []:
        rec = store.get(cid)
        if not rec or rec.get("alive") is False:
            continue
        out.append(
            ExistingBlock(
                id=cid,
                type=rec["type"],
                properties=dict(rec.get("properties") or {}),
                format=dict(rec["format"]) if rec.get("format") else None,
                children=tuple(_snapshot(store, cid)),
            )
        )
    return out


def test_identical_sync_produces_zero_ops():
    target = markdown_to_tree("# Title\n- item 1\n- item 2")
    store = {PARENT: {"id": PARENT, "type": "page", "alive": True, "content": []}}
    first = plan_block_sync(SID, PARENT, [], target, META, EDIT)
    _apply_ops(store, first.ops)
    snap = _snapshot(store, PARENT)
    second = plan_block_sync(SID, PARENT, snap, target, META, EDIT)
    assert second.ops == []
    assert second.stats.kept == 3
    assert second.stats.updated == 0
    assert second.stats.inserted == 0
    assert second.stats.deleted == 0


def test_append_preserves_existing_block_ids():
    store = {PARENT: {"id": PARENT, "type": "page", "alive": True, "content": []}}
    t1 = markdown_to_tree("# Head\nfirst")
    _apply_ops(store, plan_block_sync(SID, PARENT, [], t1, META, EDIT).ops)
    orig_ids = list(store[PARENT]["content"])

    t2 = markdown_to_tree("# Head\nfirst\nsecond")
    plan = plan_block_sync(SID, PARENT, _snapshot(store, PARENT), t2, META, EDIT)
    assert plan.stats.kept == 2 and plan.stats.inserted == 1 and plan.stats.deleted == 0
    _apply_ops(store, plan.ops)
    assert store[PARENT]["content"][:2] == orig_ids
    assert len(store[PARENT]["content"]) == 3


def test_middle_edit_updates_in_place_preserving_id():
    store = {PARENT: {"id": PARENT, "type": "page", "alive": True, "content": []}}
    _apply_ops(store, plan_block_sync(SID, PARENT, [], markdown_to_tree("a\nb\nc"), META, EDIT).ops)
    orig_ids = list(store[PARENT]["content"])

    plan = plan_block_sync(SID, PARENT, _snapshot(store, PARENT), markdown_to_tree("a\nB2\nc"), META, EDIT)
    assert plan.stats.kept == 2 and plan.stats.updated == 1 and plan.stats.inserted == 0 and plan.stats.deleted == 0
    _apply_ops(store, plan.ops)
    assert store[PARENT]["content"] == orig_ids
    assert store[orig_ids[1]]["properties"]["title"] == [["B2"]]


def test_nested_list_and_table_sync_idempotent():
    md = "- parent\n  - child\n| A | B |\n| --- | --- |\n| 1 | 2 |"
    store = {PARENT: {"id": PARENT, "type": "page", "alive": True, "content": []}}
    tree = markdown_to_tree(md)
    first = plan_block_sync(SID, PARENT, [], tree, META, EDIT)
    _apply_ops(store, first.ops)
    second = plan_block_sync(SID, PARENT, _snapshot(store, PARENT), tree, META, EDIT)
    assert second.ops == []


def test_preserve_subpages_skips_protected_children():
    subpage = "00000002-0000-4000-8000-000000000000"
    child_db = "00000003-0000-4000-8000-000000000000"
    store = {
        PARENT: {"id": PARENT, "type": "page", "alive": True, "content": [subpage, child_db]},
        subpage: {"id": subpage, "type": "page", "alive": True, "properties": {"title": [["Sub"]]}},
        child_db: {"id": child_db, "type": "collection_view", "alive": True},
    }
    plan = plan_block_sync(
        SID,
        PARENT,
        _snapshot(store, PARENT),
        [BlockSpec("text", {"title": [["intro"]]})],
        META,
        EDIT,
        preserve_subpages=True,
    )
    assert plan.stats.deleted == 0
    _apply_ops(store, plan.ops)
    assert store[subpage]["alive"] is True
    assert store[child_db]["alive"] is True
    assert subpage in store[PARENT]["content"] and child_db in store[PARENT]["content"]


def test_chunk_operations():
    ops = [{"i": i} for i in range(250)]
    chunks = chunk_operations(ops, max_ops=100)
    assert [len(c) for c in chunks] == [100, 100, 50]
    assert chunk_operations([]) == []


def test_resync_is_noop_after_type_change_clears_a_property():
    store = {PARENT: {"id": PARENT, "type": "page", "alive": True, "content": []}}
    for markdown in ("- [x] a", "# d"):
        plan = plan_block_sync(SID, PARENT, _snapshot(store, PARENT), markdown_to_tree(markdown), META, EDIT)
        _apply_ops(store, plan.ops)
    again = plan_block_sync(SID, PARENT, _snapshot(store, PARENT), markdown_to_tree("# d"), META, EDIT)
    assert again.ops == []
    assert again.stats.kept == 1


def test_edited_line_keeps_its_block_id_when_a_line_is_inserted_above():
    store = {PARENT: {"id": PARENT, "type": "page", "alive": True, "content": []}}
    old = markdown_to_tree("- deploy the api server\n- rotate the backup tapes")
    _apply_ops(store, plan_block_sync(SID, PARENT, [], old, META, EDIT).ops)
    deploy_id, rotate_id = store[PARENT]["content"]
    new = markdown_to_tree("- call the customer\n- deploy the web server\n- rotate the backup disks")
    plan = plan_block_sync(SID, PARENT, _snapshot(store, PARENT), new, META, EDIT)
    _apply_ops(store, plan.ops)
    assert store[PARENT]["content"][1:] == [deploy_id, rotate_id]
    assert (plan.stats.updated, plan.stats.inserted, plan.stats.deleted) == (2, 1, 0)


def test_gap_alignment_pairs_as_many_blocks_as_possible():
    store = {PARENT: {"id": PARENT, "type": "page", "alive": True, "content": []}}
    old = markdown_to_tree("```python\na\n```\n- b\n- c")
    _apply_ops(store, plan_block_sync(SID, PARENT, [], old, META, EDIT).ops)
    new = markdown_to_tree("- x\n- y\n```python\nz\n```")
    plan = plan_block_sync(SID, PARENT, _snapshot(store, PARENT), new, META, EDIT)
    assert (plan.stats.updated, plan.stats.inserted, plan.stats.deleted) == (2, 1, 1)
