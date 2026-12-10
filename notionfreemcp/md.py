"""Notion internal (/api/v3) records <-> Markdown. Pure functions, no I/O."""

from __future__ import annotations

import re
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

Spec = tuple[str, dict[str, Any]]  # (block type, properties)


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
                text = val.get("start_date", "") + (f" -> {val['end_date']}" if val.get("end_date") else "")
            elif kind == "a" and text != "‣":
                text = f"[{text}]({val})"
        out.append(text)
    return "".join(out)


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


def markdown_to_specs(md: str) -> list[Spec]:
    specs: list[Spec] = []
    lines = md.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.startswith("```"):
            lang = line[3:].strip() or "Plain Text"
            body: list[str] = []
            while i < len(lines) and not lines[i].startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1
            specs.append(("code", {"title": [["\n".join(body)]], "language": [[lang]]}))
            continue
        if not line.strip():
            continue
        if line.strip() in ("---", "***"):
            specs.append(("divider", {}))
            continue
        for pattern, kind in LINE_RULES:
            m = pattern.match(line)
            if m:
                if kind.startswith("to_do"):
                    checked = "Yes" if kind == "to_do_checked" else "No"
                    specs.append(("to_do", {"title": inline(m.group(1)), "checked": [[checked]]}))
                else:
                    specs.append((kind, {"title": inline(m.group(1))}))
                break
        else:
            specs.append(("text", {"title": inline(line)}))
    return specs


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


def decode_property(ptype: str, value: list[Any] | None) -> Any:
    """Row property value -> plain JSON value, using the schema type."""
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


def encode_property(ptype: str, value: Any) -> list[Any]:
    """Plain JSON value -> Notion internal property value."""
    if ptype == "multi_select":
        items = value if isinstance(value, list) else [value]
        return [[",".join(str(v).replace(",", " ") for v in items)]] if items else []
    if ptype == "checkbox":
        return [["Yes" if value else "No"]]
    if value is None or value == "":
        return []
    return [[str(value)]]
