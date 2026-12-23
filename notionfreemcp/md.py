"""Notion internal (/api/v3) records <-> Markdown. Pure functions, no I/O."""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass, field
from typing import Any

# block type -> markdown prefix for single-line text blocks
PREFIX = {
    "text": "",
    "header": "# ",
    "sub_header": "## ",
    "sub_sub_header": "### ",
    "bulleted_list": "- ",
    "numbered_list": "1. ",
    "quote": "> ",
    "callout": "> ",
    "toggle": "- ",
}

LINE_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^### (.*)"), "sub_sub_header"),
    (re.compile(r"^## (.*)"), "sub_header"),
    (re.compile(r"^# (.*)"), "header"),
    (re.compile(r"^[-*] \[ \] (.*)"), "to_do"),
    (re.compile(r"^[-*] \[[xX]\] (.*)"), "to_do_checked"),
    (re.compile(r"^[-*] (.*)"), "bulleted_list"),
    (re.compile(r"^\d+[.)] (.*)"), "numbered_list"),
    (re.compile(r"^> ?(.*)"), "quote"),
]

_NESTABLE_LIST_KINDS = frozenset({"bulleted_list", "numbered_list", "to_do"})
_CALLOUT_RE = re.compile(r"^> \[!(NOTE|TIP|IMPORTANT|WARNING)\]\s*(.*)", re.IGNORECASE)
_CALLOUT_ICONS = {
    "NOTE": "i",
    "TIP": "*",
    "IMPORTANT": "!",
    "WARNING": "!",
}
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)(.*)$")
_DIVIDER_RE = re.compile(r"^(?:---|[*]{3}|___)$")

Spec = tuple[str, dict[str, Any]]  # (block type, properties)


@dataclass(frozen=True)
class BlockSpec:
    """Tree representation of a Notion block before persistence."""

    type: str
    properties: dict[str, Any] = field(default_factory=dict)
    children: tuple[BlockSpec, ...] = ()
    format: dict[str, Any] | None = None


def plain(title: list[Any] | None) -> str:
    """Rich text [[text, [annotations]], ...] -> plain text; mentions become readable markers."""
    out = []
    for seg in title or []:
        text = seg[0] if seg else ""
        for ann in seg[1] if len(seg) > 1 else []:
            kind, val = ann[0], ann[1] if len(ann) > 1 else None
            if kind == "p":
                text = f"[page:{val}]"
            elif kind == "u":
                text = f"@{val}"
            elif kind == "d" and isinstance(val, dict):
                text = _format_date_obj(val)
            elif kind == "a" and text != "‣":
                text = f"[{text}]({val})"
        out.append(text)
    return "".join(out)


def _format_date_obj(val: dict[str, Any]) -> str:
    start = str(val.get("start_date") or "")
    start_time = str(val.get("start_time") or "")
    end = str(val.get("end_date") or "")
    end_time = str(val.get("end_time") or "")
    left = f"{start}T{start_time}" if start and start_time else start
    if end:
        right = f"{end}T{end_time}" if end_time else end
        return f"{left} -> {right}"
    return left


# Each body is "non-delimiter chars, escapes, or a complete inner run", so **a *b*** and *a **b** c* nest correctly.
_ITALIC_RUN = r"\*(?=\S)(?:\\.|[^*])+?(?<=\S)\*"
_BOLD_RUN = r"\*\*(?=\S)(?:\\.|[^*]|" + _ITALIC_RUN + r")+?(?<=\S)\*\*"
INLINE = re.compile(
    r"\\(?P<esc>[\\`*_\[\]~])"
    r"|`(?P<code>[^`]+)`"
    r"|\[(?P<ltext>[^\]]+)\]\((?P<url>[^)\s]+)\)"
    r"|\*\*\*(?P<bi>(?=\S)(?:\\.|[^*])+?(?<=\S))\*\*\*"
    r"|\*\*(?P<b>(?=\S)(?:\\.|[^*]|" + _ITALIC_RUN + r")+?(?<=\S))\*\*"
    r"|~~(?P<s>(?=\S).+?(?<=\S))~~"
    r"|\*(?P<i>(?=\S)(?:\\.|[^*]|" + _BOLD_RUN + r")+?(?<=\S))\*"
    r"|(?<!\w)_(?P<u>(?=\S)[^_]+?(?<=\S))_(?!\w)"
)


def inline(text: str, marks: tuple[list[str], ...] = ()) -> list[list[Any]]:
    """Inline Markdown -> Notion rich text. **b**, *i* / _i_, ~~s~~, `c`, [t](url), nesting, \\* escapes."""
    segs: list[list[Any]] = []

    def emit(t: str, m: tuple[list[str], ...]) -> None:
        if not t:
            return
        if segs and (segs[-1][1] if len(segs[-1]) > 1 else []) == list(m):
            segs[-1][0] += t
        else:
            segs.append([t, list(m)] if m else [t])

    pos = 0
    for mt in INLINE.finditer(text):
        emit(text[pos : mt.start()], marks)
        pos = mt.end()
        g = mt.groupdict()
        if g["esc"] is not None:
            emit(g["esc"], marks)
        elif g["code"] is not None:
            emit(g["code"], (*marks, ["c"]))
        else:
            inner, extra = next(
                (g[k], add)
                for k, add in (
                    ("ltext", (["a", g["url"]],)),
                    ("bi", (["b"], ["i"])),
                    ("b", (["b"],)),
                    ("s", (["s"],)),
                    ("i", (["i"],)),
                    ("u", (["i"],)),
                )
                if g[k] is not None
            )
            for seg in inline(inner, (*marks, *extra)):
                emit(seg[0], tuple(seg[1]) if len(seg) > 1 else ())
    emit(text[pos:], marks)
    return segs


FENCES = {"b": "**", "i": "*", "s": "~~"}


def rich_md(rich: list[Any] | None) -> str:
    """Notion rich text -> inline Markdown (inverse of `inline`); mentions as in `plain`.

    b/i/s fences open and close only where the mark changes, so adjacent segments nest
    (`**b *bi***`) instead of colliding (`**b *****bi***`).
    """
    out: list[str] = []
    stack: list[str] = []  # open b/i/s marks, outermost first

    def close_to(keep: set[str]) -> None:
        while stack and not set(stack) <= keep:
            text = "".join(out).rstrip()
            trail = "".join(out)[len(text) :]  # a fence cannot follow whitespace: put it before
            out[:] = [text, FENCES[stack.pop()], trail]

    for seg in rich or []:
        kinds = {m[0]: (m[1] if len(m) > 1 else None) for m in (seg[1] if len(seg) > 1 else [])}
        if kinds.keys() & {"p", "u", "d"}:
            close_to(set())
            out.append(plain([seg]))
            continue
        text = seg[0] if seg else ""
        text = f"`{text}`" if "c" in kinds else re.sub(r"([\\*`~\[])", r"\\\1", text)
        if "a" in kinds:
            text = f"[{text}]({kinds['a']})"
        want = [m for m in FENCES if m in kinds]
        close_to(set(want))
        opening = [m for m in want if m not in stack]
        if opening:
            body = text.lstrip()
            out.append(text[: len(text) - len(body)])  # likewise, no whitespace right after an opening fence
            text = body
        for m in opening:
            out.append(FENCES[m])
            stack.append(m)
        out.append(text)
    close_to(set())
    return "".join(out)


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    stripped = stripped.removeprefix("|")
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(stripped):
        ch = stripped[i]
        if ch == "\\" and i + 1 < len(stripped) and stripped[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _leading_indent(line: str) -> tuple[int, str]:
    expanded = line.expandtabs(2)
    stripped = expanded.lstrip(" ")
    return len(expanded) - len(stripped), stripped


class _MutableSpec:
    __slots__ = ("children", "format", "properties", "type")

    def __init__(
        self,
        kind: str,
        properties: dict[str, Any] | None = None,
        fmt: dict[str, Any] | None = None,
    ) -> None:
        self.type = kind
        self.properties = properties or {}
        self.format = fmt
        self.children: list[_MutableSpec] = []

    def freeze(self) -> BlockSpec:
        return BlockSpec(
            type=self.type,
            properties=self.properties,
            children=tuple(c.freeze() for c in self.children),
            format=self.format,
        )


def _build_table_node(header_cells: list[str], body_rows: list[list[str]]) -> _MutableSpec:
    width = max([len(header_cells), *(len(r) for r in body_rows)])
    col_order = [f"col{idx}" for idx in range(width)]
    node = _MutableSpec(
        "table",
        properties={},
        fmt={"table_block_column_order": col_order, "table_block_column_header": True},
    )
    for row_cells in (header_cells, *body_rows):
        props: dict[str, Any] = {}
        for idx, col_key in enumerate(col_order):
            val = row_cells[idx] if idx < len(row_cells) else ""
            if val:
                props[col_key] = inline(val)
        node.children.append(_MutableSpec("table_row", properties=props))
    return node


def markdown_to_tree(md: str) -> list[BlockSpec]:
    """Parse Markdown into a nested tree of BlockSpec nodes."""
    roots: list[_MutableSpec] = []
    list_stack: list[tuple[int, _MutableSpec]] = []
    lines = md.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        raw = lines[i]
        indent, stripped = _leading_indent(raw)
        i += 1

        fence_match = _FENCE_RE.match(raw)
        if fence_match:
            fence, rest = fence_match.group(1), fence_match.group(2)
            lang = rest.strip() or "Plain Text"
            body: list[str] = []
            while i < len(lines):
                cand = lines[i].lstrip(" ")
                if cand.startswith(fence) and not cand[len(fence) :].strip():
                    i += 1
                    break
                body.append(lines[i])
                i += 1
            list_stack.clear()
            roots.append(_MutableSpec("code", {"title": [["\n".join(body)]], "language": [[lang]]}))
            continue

        if not stripped:
            list_stack.clear()
            continue

        if stripped.startswith("$$"):
            list_stack.clear()
            if len(stripped) >= 4 and stripped.endswith("$$"):
                expr = stripped[2:-2].strip()
            else:
                eq_lines = [stripped[2:].lstrip()] if stripped[2:].strip() else []
                while i < len(lines):
                    eq_raw = lines[i]
                    i += 1
                    if eq_raw.strip().endswith("$$"):
                        tail = eq_raw.strip()[:-2].strip()
                        if tail:
                            eq_lines.append(tail)
                        break
                    eq_lines.append(eq_raw)
                expr = "\n".join(eq_lines).strip()
            roots.append(_MutableSpec("equation", {"title": [[expr]]}))
            continue

        if "|" in stripped and i < len(lines) and _TABLE_SEP_RE.match(lines[i]):
            header_cells = _split_table_row(stripped)
            i += 1
            body_rows: list[list[str]] = []
            while i < len(lines):
                row_indent, row_stripped = _leading_indent(lines[i])
                if not row_stripped or "|" not in row_stripped or row_indent > indent + 2:
                    break
                body_rows.append(_split_table_row(row_stripped))
                i += 1
            list_stack.clear()
            roots.append(_build_table_node(header_cells, body_rows))
            continue

        if _DIVIDER_RE.match(stripped):
            list_stack.clear()
            roots.append(_MutableSpec("divider", {}))
            continue

        callout_match = _CALLOUT_RE.match(stripped)
        if callout_match:
            label = callout_match.group(1).upper()
            text = callout_match.group(2)
            list_stack.clear()
            roots.append(
                _MutableSpec(
                    "callout",
                    {"title": inline(text)},
                    fmt={"page_icon": _CALLOUT_ICONS[label]},
                )
            )
            continue

        for pattern, kind in LINE_RULES:
            m = pattern.match(stripped)
            if not m:
                continue
            if kind.startswith("to_do"):
                checked = "Yes" if kind == "to_do_checked" else "No"
                node = _MutableSpec("to_do", {"title": inline(m.group(1)), "checked": [[checked]]})
            else:
                node = _MutableSpec(kind, {"title": inline(m.group(1))})
            if node.type in _NESTABLE_LIST_KINDS:
                while list_stack and list_stack[-1][0] >= indent:
                    list_stack.pop()
                if list_stack:
                    list_stack[-1][1].children.append(node)
                else:
                    roots.append(node)
                list_stack.append((indent, node))
            else:
                list_stack.clear()
                roots.append(node)
            break
        else:
            list_stack.clear()
            roots.append(_MutableSpec("text", {"title": inline(stripped)}))

    return [node.freeze() for node in roots]


def markdown_to_specs(md: str) -> list[Spec]:
    """Flat (block type, properties) view over markdown_to_tree for legacy callers."""
    return [(spec.type, spec.properties) for spec in markdown_to_tree(md)]


def _escape_table_cell(text: str) -> str:
    return text.replace("|", r"\|").replace("\n", " ")


def table_to_markdown(
    table_block: dict[str, Any],
    child_rows: list[dict[str, Any]],
    indent: int = 0,
) -> str:
    """Render a Notion table block and its table_row children as a GFM table."""
    pad = "  " * indent
    fmt = table_block.get("format") or {}
    col_order: list[str] = list(fmt.get("table_block_column_order") or [])
    if not col_order:
        keys: list[str] = []
        for row in child_rows:
            for k in sorted((row.get("properties") or {}).keys()):
                if k not in keys:
                    keys.append(k)
        col_order = keys
    if not col_order:
        return f"{pad}[table]"

    rendered_rows: list[list[str]] = []
    for row in child_rows:
        props = row.get("properties") or {}
        rendered_rows.append([_escape_table_cell(rich_md(props.get(k))) for k in col_order])

    if not rendered_rows:
        rendered_rows = [["" for _ in col_order]]

    lines = [f"{pad}| " + " | ".join(rendered_rows[0]) + " |"]
    lines.append(f"{pad}| " + " | ".join("---" for _ in col_order) + " |")
    for row_cells in rendered_rows[1:]:
        lines.append(f"{pad}| " + " | ".join(row_cells) + " |")
    return "\n".join(lines)


def block_to_markdown(block: dict[str, Any], indent: int = 0) -> str:
    kind = block.get("type", "")
    props = block.get("properties") or {}
    pad = "  " * indent
    text = plain(props.get("title"))
    rich = rich_md(props.get("title"))
    if kind in PREFIX:
        return f"{pad}{PREFIX[kind]}{rich}"
    if kind == "to_do":
        return f"{pad}- [{'x' if plain(props.get('checked')) == 'Yes' else ' '}] {rich}"
    if kind == "code":
        return f"{pad}```{plain(props.get('language'))}\n{text}\n{pad}```"
    if kind == "divider":
        return f"{pad}---"
    if kind == "page":
        return f"{pad}[page] {text} (id: {block['id']})"
    if kind in ("collection_view", "collection_view_page"):
        return f"{pad}[database] (id: {block['id']})"
    if kind in ("bookmark", "embed", "image", "file", "pdf", "video"):
        return f"{pad}[{kind}] {plain(props.get('source')) or plain(props.get('link'))} {text}".rstrip()
    if kind == "equation":
        return f"{pad}$${text}$$"
    return f"{pad}[{kind}]" + (f" {text}" if text else "")


def _decode_mentions(value: list[Any] | None, marker: str) -> list[str]:
    ids: list[str] = []
    for seg in value or []:
        anns = seg[1] if len(seg) > 1 else []
        for ann in anns:
            if ann and ann[0] == marker and len(ann) > 1 and ann[1]:
                ids.append(str(ann[1]))
    return ids


def _decode_url(value: list[Any] | None) -> str | None:
    if not value:
        return None
    for seg in value:
        if not seg:
            continue
        anns = seg[1] if len(seg) > 1 else []
        for ann in anns:
            if ann and ann[0] == "a" and len(ann) > 1 and ann[1]:
                return str(ann[1])
        text = str(seg[0] or "").strip()
        if text and text != "‣":
            return text
    return None


def _decode_date(value: list[Any] | None) -> str | None:
    for seg in value or []:
        anns = seg[1] if len(seg) > 1 else []
        for ann in anns:
            if ann and ann[0] == "d" and len(ann) > 1 and isinstance(ann[1], dict):
                formatted = _format_date_obj(ann[1])
                return formatted or None
    text = plain(value).strip()
    return text or None


def decode_property(ptype: str, value: list[Any] | None) -> Any:
    """Row property value -> plain JSON value, using the schema type."""
    if ptype == "url":
        return _decode_url(value)
    if ptype == "date":
        return _decode_date(value)
    if ptype == "person":
        return _decode_mentions(value, "u")
    if ptype == "relation":
        return _decode_mentions(value, "p")
    text = plain(value)
    if ptype == "multi_select":
        return [t for t in text.split(",") if t] if text else []
    if ptype == "checkbox":
        return text == "Yes"
    if ptype == "number":
        try:
            return float(text) if "." in text else int(text)
        except ValueError:
            return text or None
    return text or None


def _validate_iso_date(raw: str) -> str:
    try:
        dt.date.fromisoformat(raw)
    except ValueError as e:
        raise ValueError(f"Invalid ISO date (expected YYYY-MM-DD): {raw!r}") from e
    return raw


def _parse_date_part(part: str) -> tuple[str, str | None]:
    trimmed = part.strip()
    if "T" in trimmed:
        date_str, time_str = trimmed.split("T", 1)
        _validate_iso_date(date_str)
        time_hm = time_str[:5]
        return date_str, time_hm or None
    return _validate_iso_date(trimmed), None


def _encode_date(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, dict):
        if "start_date" not in value or not value["start_date"]:
            raise ValueError(f"date dict requires 'start_date': {value!r}")
        start_date = _validate_iso_date(str(value["start_date"]))
        spec: dict[str, Any] = {"start_date": start_date}
        has_time = bool(value.get("start_time"))
        if has_time:
            spec["start_time"] = str(value["start_time"])
        if value.get("end_date"):
            spec["end_date"] = _validate_iso_date(str(value["end_date"]))
            if value.get("end_time"):
                spec["end_time"] = str(value["end_time"])
                has_time = True
            spec["type"] = "datetimerange" if has_time else "daterange"
        else:
            spec["type"] = "datetime" if has_time else "date"
        if value.get("time_zone"):
            spec["time_zone"] = str(value["time_zone"])
        return [["‣", [["d", spec]]]]
    if isinstance(value, str):
        if "->" in value:
            left, right = value.split("->", 1)
            s_date, s_time = _parse_date_part(left)
            e_date, e_time = _parse_date_part(right)
            spec = {
                "type": "datetimerange" if (s_time or e_time) else "daterange",
                "start_date": s_date,
                "end_date": e_date,
            }
            if s_time:
                spec["start_time"] = s_time
            if e_time:
                spec["end_time"] = e_time
            return [["‣", [["d", spec]]]]
        s_date, s_time = _parse_date_part(value)
        spec = {"type": "datetime" if s_time else "date", "start_date": s_date}
        if s_time:
            spec["start_time"] = s_time
        return [["‣", [["d", spec]]]]
    raise ValueError(f"Unsupported date value: {value!r}")


def _encode_mention_list(items: list[str], marker: str, space_id: str | None = None) -> list[Any]:
    out: list[Any] = []
    for idx, rid in enumerate(items):
        if idx > 0:
            out.append([","])
        ann: list[Any] = [marker, rid]
        if marker == "p" and space_id:
            ann.append(space_id)
        out.append(["‣", [ann]])
    return out


def _encode_number(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, bool):
        raise ValueError(f"Boolean is not a valid number property value: {value!r}")  # noqa: TRY004
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"Non-finite number is not allowed: {value!r}")
        return [[str(value)]]
    if isinstance(value, str):
        trimmed = value.strip()
        if not trimmed:
            return []
        try:
            num = float(trimmed)
        except ValueError as e:
            raise ValueError(f"Invalid number property value: {value!r}") from e
        if not math.isfinite(num):
            raise ValueError(f"Non-finite number is not allowed: {value!r}")
        return [[trimmed]]
    raise ValueError(f"Unsupported number property value: {value!r}")


def encode_property(ptype: str, value: Any, *, space_id: str | None = None) -> list[Any]:
    """Plain JSON value -> Notion internal property value."""
    if ptype == "multi_select":
        items = value if isinstance(value, list) else [value]
        return [[",".join(str(v).replace(",", " ") for v in items)]] if items else []
    if ptype == "checkbox":
        return [["Yes" if value else "No"]]
    if ptype == "date":
        return _encode_date(value)
    if ptype == "url":
        if value is None or value == "":
            return []
        url = str(value).strip()
        return [[url, [["a", url]]]]
    if ptype == "person":
        if value is None or value == "" or value == []:
            return []
        items = [str(v) for v in value] if isinstance(value, list) else [str(value)]
        return _encode_mention_list(items, "u")
    if ptype == "relation":
        if value is None or value == "" or value == []:
            return []
        items = [str(v) for v in value] if isinstance(value, list) else [str(value)]
        return _encode_mention_list(items, "p", space_id=space_id)
    if ptype == "number":
        return _encode_number(value)
    if value is None or value == "":
        return []
    return [[str(value)]]
