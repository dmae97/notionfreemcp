"""Block-tree LCS diff and minimal Notion transaction patch planner. Pure functions, no I/O."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from .md import BlockSpec

_PROTECTED_TYPES = frozenset({"page", "collection_view", "collection_view_page"})
_COMPATIBLE_TEXT_TYPES = frozenset(
    {"text", "bulleted_list", "numbered_list", "to_do", "quote", "header", "sub_header", "sub_sub_header"}
)


@dataclass(frozen=True)
class ExistingBlock:
    """Minimal snapshot of an existing Notion block tree."""

    id: str
    type: str
    properties: dict[str, Any]
    format: dict[str, Any] | None = None
    children: tuple[ExistingBlock, ...] = ()


@dataclass(frozen=True)
class DiffStats:
    kept: int
    updated: int
    inserted: int
    deleted: int


@dataclass(frozen=True)
class PatchPlan:
    ops: list[dict[str, Any]]
    stats: DiffStats


def _make_op(
    space_id: str,
    table: str,
    rid: str,
    path: list[str],
    command: str,
    args: Any,
) -> dict[str, Any]:
    return {
        "pointer": {"table": table, "id": rid, "spaceId": space_id},
        "path": path,
        "command": command,
        "args": args,
    }


def _relevant_format(kind: str, fmt: dict[str, Any] | None) -> dict[str, Any]:
    if not fmt:
        return {}
    if kind == "table":
        return {
            "table_block_column_order": list(fmt.get("table_block_column_order") or []),
            "table_block_column_header": bool(fmt.get("table_block_column_header", False)),
        }
    if kind == "callout":
        icon = fmt.get("page_icon")
        return {"page_icon": icon} if icon is not None else {}
    return {}


def block_signature(kind: str, props: dict[str, Any] | None, fmt: dict[str, Any] | None = None) -> str:
    """Deterministic digest over content-bearing block fields."""
    payload = {
        "type": kind,
        # Clearing a property writes None, which must hash the same as an absent property.
        "properties": {k: v for k, v in (props or {}).items() if v is not None},
        "format": _relevant_format(kind, fmt),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def _can_update_in_place(old_type: str, new_type: str) -> bool:
    if old_type in _PROTECTED_TYPES or new_type in _PROTECTED_TYPES:
        return False
    if old_type == "table" or new_type == "table":
        return old_type == new_type
    if old_type == "table_row" or new_type == "table_row":
        return old_type == new_type
    if old_type == new_type:
        return True
    return old_type in _COMPATIBLE_TEXT_TYPES and new_type in _COMPATIBLE_TEXT_TYPES


def _bigrams(props: dict[str, Any] | None) -> frozenset[str]:
    text = json.dumps([v for v in (props or {}).values() if v is not None], ensure_ascii=False)
    return frozenset(text[i : i + 2] for i in range(len(text) - 1))


def _align_gap(old_gap: list[ExistingBlock], new_gap: list[BlockSpec]) -> list[tuple[int, int]]:
    """Order-preserving pairs for in-place updates: most pairs first, then most similar text.

    Pair count dominates, so similarity never costs an extra insert or delete. It decides
    which old block (with its ID and comments) each edited line keeps.
    """
    m, n = len(old_gap), len(new_gap)
    if m == 0 or n == 0:
        return []
    old_grams = [_bigrams(b.properties) for b in old_gap]
    new_grams = [_bigrams(s.properties) for s in new_gap]
    pair_weight = 1000 * min(m, n) + 1
    below = [0] * (n + 1)
    moves = [bytearray(n) for _ in range(m)]  # 0: skip old, 1: skip new, 2: pair
    for i in range(m - 1, -1, -1):
        row = [0] * (n + 1)
        for j in range(n - 1, -1, -1):
            score, move = (below[j], 0) if below[j] >= row[j + 1] else (row[j + 1], 1)
            if _can_update_in_place(old_gap[i].type, new_gap[j].type):
                a, b = old_grams[i], new_grams[j]
                similarity = 2000 * len(a & b) // (len(a) + len(b))
                with_pair = pair_weight + similarity + below[j + 1]
                if with_pair >= score:
                    score, move = with_pair, 2
            row[j] = score
            moves[i][j] = move
        below = row
    pairs: list[tuple[int, int]] = []
    i = j = 0
    while i < m and j < n:
        move = moves[i][j]
        if move == 2:
            pairs.append((i, j))
        i += move != 1
        j += move != 0
    return pairs


def _lcs_pairs(old_sigs: list[str], new_sigs: list[str]) -> list[tuple[int, int]]:
    m, n = len(old_sigs), len(new_sigs)
    if m == 0 or n == 0:
        return []
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        oi = old_sigs[i]
        row = dp[i]
        next_row = dp[i + 1]
        for j in range(n - 1, -1, -1):
            if oi == new_sigs[j]:
                row[j] = 1 + next_row[j + 1]
            else:
                row[j] = max(next_row[j], row[j + 1])
    pairs: list[tuple[int, int]] = []
    i = j = 0
    while i < m and j < n:
        if old_sigs[i] == new_sigs[j]:
            pairs.append((i, j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def _build_new_subtree_ops(
    space_id: str,
    parent_id: str,
    spec: BlockSpec,
    meta: dict[str, Any],
    *,
    after_id: str | None = None,
    before_id: str | None = None,
) -> tuple[str, list[dict[str, Any]], int]:
    bid = str(uuid.uuid4())
    rec: dict[str, Any] = {
        "type": spec.type,
        "id": bid,
        "version": 1,
        "alive": True,
        "parent_id": parent_id,
        "parent_table": "block",
        "space_id": space_id,
        **meta,
    }
    if spec.properties:
        rec["properties"] = spec.properties
    if spec.format:
        rec["format"] = dict(spec.format)

    ops = [_make_op(space_id, "block", bid, [], "set", rec)]
    if after_id is not None:
        ops.append(_make_op(space_id, "block", parent_id, ["content"], "listAfter", {"after": after_id, "id": bid}))
    elif before_id is not None:
        ops.append(_make_op(space_id, "block", parent_id, ["content"], "listBefore", {"before": before_id, "id": bid}))
    else:
        ops.append(_make_op(space_id, "block", parent_id, ["content"], "listAfter", {"id": bid}))

    count = 1
    prev_child: str | None = None
    for child in spec.children:
        child_id, child_ops, child_count = _build_new_subtree_ops(
            space_id,
            bid,
            child,
            meta,
            after_id=prev_child,
        )
        ops.extend(child_ops)
        prev_child = child_id
        count += child_count
    return bid, ops, count


class _StatsAcc:
    __slots__ = ("deleted", "inserted", "kept", "updated")

    def __init__(self) -> None:
        self.kept = 0
        self.updated = 0
        self.inserted = 0
        self.deleted = 0

    def freeze(self) -> DiffStats:
        return DiffStats(self.kept, self.updated, self.inserted, self.deleted)


def _sync_level(
    space_id: str,
    parent_id: str,
    existing: list[ExistingBlock],
    target: list[BlockSpec],
    meta: dict[str, Any],
    edit_meta: dict[str, Any],
    *,
    preserve_subpages: bool,
    ops: list[dict[str, Any]],
    stats: _StatsAcc,
) -> None:
    managed_old: list[ExistingBlock] = []
    for blk in existing:
        if preserve_subpages and blk.type in _PROTECTED_TYPES:
            continue
        managed_old.append(blk)

    old_sigs = [block_signature(b.type, b.properties, b.format) for b in managed_old]
    new_sigs = [block_signature(s.type, s.properties, s.format) for s in target]

    prefix = 0
    while prefix < len(managed_old) and prefix < len(target) and old_sigs[prefix] == new_sigs[prefix]:
        prefix += 1

    old_end = len(managed_old)
    new_end = len(target)
    while old_end > prefix and new_end > prefix and old_sigs[old_end - 1] == new_sigs[new_end - 1]:
        old_end -= 1
        new_end -= 1

    matched_pairs: list[tuple[int, int]] = [(k, k) for k in range(prefix)]
    mid_pairs = _lcs_pairs(old_sigs[prefix:old_end], new_sigs[prefix:new_end])
    matched_pairs.extend((prefix + oi, prefix + nj) for oi, nj in mid_pairs)
    suffix_len = len(managed_old) - old_end
    matched_pairs.extend((old_end + k, new_end + k) for k in range(suffix_len))

    anchors: list[tuple[int, int]] = [*matched_pairs, (len(managed_old), len(target))]
    prev_id: str | None = None
    old_cursor = 0
    new_cursor = 0

    for old_anchor, new_anchor in anchors:
        old_gap = managed_old[old_cursor:old_anchor]
        new_gap = target[new_cursor:new_anchor]

        paired_old: set[int] = set()
        paired_new: set[int] = set()
        new_for_old_idx: dict[int, int] = {}

        for oi, nj in _align_gap(old_gap, new_gap):
            paired_old.add(oi)
            paired_new.add(nj)
            new_for_old_idx[nj] = oi

        # Delete unpaired old blocks first (leaves surviving anchors intact).
        for oi, ob in enumerate(old_gap):
            if oi in paired_old:
                continue
            ops.append(_make_op(space_id, "block", ob.id, [], "update", {"alive": False, **edit_meta}))
            ops.append(_make_op(space_id, "block", parent_id, ["content"], "listRemove", {"id": ob.id}))
            stats.deleted += 1

        # Apply in-place updates and insert unmatched new blocks in target order.
        for nj, ns in enumerate(new_gap):
            if nj in paired_new:
                ob = old_gap[new_for_old_idx[nj]]
                update_fields: dict[str, Any] = {**edit_meta}
                if ob.type != ns.type:
                    update_fields["type"] = ns.type
                ops.append(_make_op(space_id, "block", ob.id, [], "update", update_fields))
                if ob.properties != ns.properties:
                    # Emit per-key property ops because Notion rejects bulk `set` at path ["properties"].
                    for prop_key, prop_val in ns.properties.items():
                        if ob.properties.get(prop_key) != prop_val:
                            ops.append(_make_op(space_id, "block", ob.id, ["properties", prop_key], "set", prop_val))
                    for old_key in ob.properties:
                        if old_key not in ns.properties:
                            ops.append(_make_op(space_id, "block", ob.id, ["properties", old_key], "set", None))
                new_fmt = _relevant_format(ns.type, ns.format)
                old_fmt = _relevant_format(ob.type, ob.format)
                if new_fmt != old_fmt and ns.format is not None:
                    ops.append(_make_op(space_id, "block", ob.id, ["format"], "set", dict(ns.format)))
                stats.updated += 1
                _sync_level(
                    space_id,
                    ob.id,
                    list(ob.children),
                    list(ns.children),
                    meta,
                    edit_meta,
                    preserve_subpages=preserve_subpages,
                    ops=ops,
                    stats=stats,
                )
                prev_id = ob.id
            else:
                before_id: str | None = None
                if prev_id is None:
                    next_paired = next(
                        (old_gap[new_for_old_idx[k]].id for k in range(nj + 1, len(new_gap)) if k in paired_new), None
                    )
                    if next_paired is not None:
                        before_id = next_paired
                    elif old_anchor < len(managed_old):
                        before_id = managed_old[old_anchor].id
                new_id, sub_ops, sub_count = _build_new_subtree_ops(
                    space_id,
                    parent_id,
                    ns,
                    meta,
                    after_id=prev_id,
                    before_id=before_id,
                )
                ops.extend(sub_ops)
                stats.inserted += sub_count
                prev_id = new_id

        if old_anchor < len(managed_old):
            anchor_old = managed_old[old_anchor]
            anchor_new = target[new_anchor]
            stats.kept += 1
            _sync_level(
                space_id,
                anchor_old.id,
                list(anchor_old.children),
                list(anchor_new.children),
                meta,
                edit_meta,
                preserve_subpages=preserve_subpages,
                ops=ops,
                stats=stats,
            )
            prev_id = anchor_old.id
            old_cursor = old_anchor + 1
            new_cursor = new_anchor + 1
        else:
            break


def plan_block_sync(
    space_id: str,
    parent_id: str,
    existing: list[ExistingBlock],
    target: list[BlockSpec],
    meta: dict[str, Any],
    edit_meta: dict[str, Any],
    *,
    preserve_subpages: bool = True,
) -> PatchPlan:
    """Compute a minimal, idempotent Notion operation list transforming existing into target."""
    ops: list[dict[str, Any]] = []
    stats = _StatsAcc()
    _sync_level(
        space_id,
        parent_id,
        existing,
        target,
        meta,
        edit_meta,
        preserve_subpages=preserve_subpages,
        ops=ops,
        stats=stats,
    )
    return PatchPlan(ops=ops, stats=stats.freeze())


def chunk_operations(ops: list[dict[str, Any]], max_ops: int = 120) -> list[list[dict[str, Any]]]:
    """Split an operation list into bounded transaction chunks."""
    if max_ops <= 0:
        raise ValueError(f"max_ops must be positive: {max_ops!r}")
    if not ops:
        return []
    return [ops[i : i + max_ops] for i in range(0, len(ops), max_ops)]
