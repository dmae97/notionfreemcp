"""Bilingual (Korean + English) anti-AI-slop scorer and deterministic cleaner. Pure functions, no I/O."""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass

_FENCE_LINE_RE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"https?://[^\s)\]>]+")
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?다요함임됨음])\s+")
_WORD_RE = re.compile(r"[A-Za-z0-9_]+|[\uac00-\ud7a3]+")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
_EVIDENCE_RE = re.compile(r"\d|`[^`\n]+`|\.(?:py|ts|js|json|toml|yml|yaml|md|sh|rs|go|css|html)\b")

_EMOJI_RE = re.compile("[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f1e6-\U0001f1ff]+")
_EM_DASH_RE = re.compile(r"—| – ")
_CURLY_QUOTES_RE = re.compile(r"[\u201c\u201d\u2018\u2019]")
_INLINE_BOLD_HEADER_RE = re.compile(r"(?m)^\s*(?:[-*]|\d+\.)\s+\*\*([^*\n]{1,40}):\*\*\s*")
_MID_COLON_RE = re.compile(r"(?<!https)(?<!http)(?<!\d):\s+\S")
_EXCLAMATION_HYPE_RE = re.compile(r"!(?![=\[])")

_HIGH_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("EM_DASH", _EM_DASH_RE, "Remove em-dash or spaced en-dash; use a comma or period."),
    ("DECORATIVE_EMOJI", _EMOJI_RE, "Remove decorative emoji."),
    ("INLINE_BOLD_HEADER", _INLINE_BOLD_HEADER_RE, "Replace bold label colon with a period."),
    (
        "KO_AI_VOCAB",
        re.compile(
            r"(?:획기적|혁신적|시너지|패러다임|극대화|도모(?:하|했|함)|제고(?:하|했|함)|"
            r"기여(?:했|합|할)|원활(?:한|하게|히)|완벽(?:한|하게|히)|매끄럽게|폭넓은|"
            r"선도적|탁월한|유기적|긴밀히|다각적|종합적\s*검토)"
        ),
        "Replace abstract Korean hype word with a concrete fact or metric.",
    ),
    (
        "EN_AI_VOCAB",
        re.compile(
            r"\b(?:delve|crucial|pivotal|showcase|testament|underscore|vibrant|tapestry|"
            r"intricate|garner|interplay|fostering|enduring|enhance|landscape|game-changer|"
            r"unlock(?:s|ed|ing)?|seamless(?:ly)?|robust(?:ly)?|leverage|utilize)\b",
            re.IGNORECASE,
        ),
        "Replace AI-typical vocabulary with a plain concrete word.",
    ),
    (
        "KO_THROAT_CLEARING",
        re.compile(r"(?:^|[.!?]\s*)(?:이번\s*작업에서는|결론부터\s*말씀드리면|주목할\s*점은|핵심은\s*바로)"),
        "Delete throat-clearing opener and state the fact directly.",
    ),
    (
        "EN_THROAT_CLEARING",
        re.compile(
            r"\b(?:here'?s\s+(?:the\s+thing|what|why|how)|it'?s\s+worth\s+noting|"
            r"it\s+is\s+important\s+to\s+note|let\s+me\s+be\s+clear|in\s+today'?s\s+\w+|"
            r"at\s+the\s+end\s+of\s+the\s+day|needless\s+to\s+say)\b",
            re.IGNORECASE,
        ),
        "Delete throat-clearing phrase and state the fact directly.",
    ),
    (
        "KO_BINARY_CONTRAST",
        re.compile(r"단순한\s+[^.\n]{1,30}(?:이|가)\s+아니라|[^.\n]{1,20}(?:뿐만|뿐)\s+아니라"),
        "Drop binary contrast framing and state the point directly.",
    ),
    (
        "EN_BINARY_CONTRAST",
        re.compile(r"\bnot\s+(?:just|only|merely)\s+[^.\n]{1,40}\s+but(?:\s+also)?\b", re.IGNORECASE),
        "Drop binary contrast framing and state the point directly.",
    ),
    (
        "CHATBOT_PHRASE",
        re.compile(
            r"(?:도움이\s*되셨|궁금한\s*점.{0,12}있으시면|언제든\s*말씀해|"
            r"\b(?:I\s+hope\s+this\s+helps|Let\s+me\s+know\s+if|Of\s+course!|Certainly!|"
            r"Great\s+question|You'?re\s+absolutely\s+right)\b)",
            re.IGNORECASE,
        ),
        "Remove chatbot filler phrase.",
    ),
)

_MEDIUM_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("CURLY_QUOTES", _CURLY_QUOTES_RE, "Use straight ASCII quotes."),
    (
        "KO_FILLER_ADVERB",
        re.compile(
            r"(?:^|\s)(?:매우|정말|상당히|대단히|굉장히|사실상|근본적으로|본질적으로|실질적으로|단순히)(?=\s|$)"
        ),
        "Cut filler adverb and report a measured fact instead.",
    ),
    (
        "EN_FILLER_ADVERB",
        re.compile(
            r"\b(?:really|just|literally|genuinely|honestly|simply|actually|deeply|truly|"
            r"fundamentally|inherently|inevitably|interestingly|importantly|crucially|in\s+order\s+to)\b",
            re.IGNORECASE,
        ),
        "Cut filler adverb or wordy phrase.",
    ),
    (
        "EN_FANCY_IS",
        re.compile(r"\b(?:serves\s+as|stands\s+as|boasts)\b", re.IGNORECASE),
        "Use 'is' or 'has' instead.",
    ),
    ("EXCLAMATION_HYPE", _EXCLAMATION_HYPE_RE, "Replace exclamation mark with a period."),
)

_UNGROUNDED_CLAIM_RE = re.compile(
    r"(?:개선|최적화|향상|안정화|강화|\b(?:improved|optimized|enhanced|accelerated|hardened|stabilized)\b)",
    re.IGNORECASE,
)

_CLEAN_REPLACEMENTS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("em_dash", _EM_DASH_RE, ", "),
    ("emoji", _EMOJI_RE, ""),
    ("inline_bold_header", _INLINE_BOLD_HEADER_RE, lambda m: m.group(0).replace(":**", ".**")),  # type: ignore[arg-type]
    ("en_throat_in_order_to", re.compile(r"\bIn order to\b"), "To"),
    ("en_throat_in_order_to_lc", re.compile(r"\bin order to\b"), "to"),
    ("en_throat_important", re.compile(r"\bIt is important to note that\s+", re.IGNORECASE), ""),
    ("en_throat_heres", re.compile(r"\bHere'?s the thing:\s*", re.IGNORECASE), ""),
    ("en_throat_worth", re.compile(r"\bIt'?s worth noting(?: that)?\s*", re.IGNORECASE), ""),
    ("ko_throat_work", re.compile(r"(?m)(^|\.\s+)이번\s*작업에서는\s+"), r"\1"),
    ("ko_throat_note", re.compile(r"(?m)(^|\.\s+)주목할\s*점은\s+"), r"\1"),
    ("ko_filler_adverb", re.compile(r"(?<!\S)(?:매우|정말|상당히|대단히|굉장히|단순히)\s+"), ""),
    ("exclamation", re.compile(r"(?<![\[=!])!+(?!\[)"), "."),
)


class SlopGateError(ValueError):
    """Raised when prose fails the anti-AI-slop threshold."""

    def __init__(self, score: SlopScore) -> None:
        self.score = score
        top = "; ".join(f"L{v.line} {v.rule}" for v in score.violations[:6])
        super().__init__(f"Anti-AI-slop gate failed: {score.total}/50 (high={score.high_count}). {top}")


@dataclass(frozen=True)
class SlopViolation:
    line: int
    rule: str
    severity: str
    match: str
    message: str


@dataclass(frozen=True)
class SlopMetrics:
    sentence_count: int
    length_cv: float
    monotone_runs: int
    lexical_diversity: float
    opener_repetition: float


@dataclass(frozen=True)
class SlopScore:
    directness: int
    rhythm: int
    trust: int
    authenticity: int
    density: int
    total: int
    min_score: int
    high_count: int
    passed: bool
    violations: tuple[SlopViolation, ...]
    metrics: SlopMetrics


@dataclass(frozen=True)
class CleanResult:
    original: str
    cleaned: str
    before_score: SlopScore
    after_score: SlopScore
    edits_applied: tuple[str, ...]


def _mask_line_preserve_len(line: str) -> str:
    """Replace inline code and URLs with whitespace placeholders of matching structure."""
    line = _MARKDOWN_LINK_RE.sub(lambda m: m.group(1), line)
    line = _INLINE_CODE_RE.sub(" CODE ", line)
    return _URL_RE.sub(" URL ", line)


def _iter_prose_lines(text: str) -> list[tuple[int, str, str]]:
    """Return (1-indexed line_no, raw_line, masked_line) for non-code, non-table lines."""
    rows: list[tuple[int, str, str]] = []
    in_fence = False
    for idx, raw in enumerate(text.splitlines(), start=1):
        if _FENCE_LINE_RE.match(raw):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith(("|", "#")):
            continue
        if stripped.startswith("<") and stripped.endswith(">"):
            continue
        rows.append((idx, raw, _mask_line_preserve_len(raw)))
    return rows


def _is_mid_sentence_colon(masked: str) -> bool:
    if masked.rstrip().endswith(":"):
        return False
    cleaned = _TIME_RE.sub("TIME", masked)
    # Ignore URLs and markdown bold-header colon handled by its own rule.
    if _INLINE_BOLD_HEADER_RE.match(masked):
        return False
    return bool(_MID_COLON_RE.search(cleaned))


def _compute_metrics(prose_rows: list[tuple[int, str, str]]) -> SlopMetrics:
    sentences: list[str] = []
    openers: list[str] = []
    for _, _, masked in prose_rows:
        body = re.sub(r"^\s*(?:[-*]|\d+\.)\s+(?:\[[ xX]\]\s+)?", "", masked).strip()
        if not body:
            continue
        parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(body) if p.strip()]
        for part in parts:
            words = _WORD_RE.findall(part)
            if len(words) >= 3:
                sentences.append(part)
                openers.append(" ".join(w.lower() for w in words[:2]))

    lengths = [len(_WORD_RE.findall(s)) for s in sentences]
    if len(lengths) >= 2:
        mean_len = statistics.mean(lengths)
        cv = statistics.pstdev(lengths) / mean_len if mean_len > 0 else 0.0
    else:
        cv = 0.35

    monotone_runs = 0
    run_len = 1
    for i in range(1, len(lengths)):
        prev = lengths[i - 1]
        cur = lengths[i]
        if prev > 0 and abs(cur - prev) / prev <= 0.15:
            run_len += 1
            if run_len == 3:
                monotone_runs += 1
        else:
            run_len = 1

    all_tokens = [w.lower() for _, _, m in prose_rows for w in _WORD_RE.findall(m) if w not in {"CODE", "URL"}]
    diversity = len(set(all_tokens)) / len(all_tokens) if all_tokens else 1.0

    if len(openers) >= 4:
        top_count = Counter(openers).most_common(1)[0][1]
        opener_rep = top_count / len(openers)
    else:
        opener_rep = 0.0

    return SlopMetrics(
        sentence_count=len(sentences),
        length_cv=round(cv, 3),
        monotone_runs=monotone_runs,
        lexical_diversity=round(diversity, 3),
        opener_repetition=round(opener_rep, 3),
    )


def _clamp10(value: float) -> int:
    return max(0, min(10, round(value)))


def score_text(text: str, min_score: int = 35) -> SlopScore:
    """Evaluate Markdown/prose text on the 5-dimension anti-AI-slop rubric (0-50)."""
    prose_rows = _iter_prose_lines(text)
    violations: list[SlopViolation] = []

    for line_no, raw, masked in prose_rows:
        for rule_name, pattern, message in _HIGH_RULES:
            for mt in pattern.finditer(masked):
                violations.append(SlopViolation(line_no, rule_name, "high", mt.group(0).strip()[:60], message))
        for rule_name, pattern, message in _MEDIUM_RULES:
            for mt in pattern.finditer(masked):
                violations.append(SlopViolation(line_no, rule_name, "medium", mt.group(0).strip()[:60], message))
        if _is_mid_sentence_colon(masked):
            violations.append(
                SlopViolation(
                    line_no,
                    "MID_SENTENCE_COLON",
                    "medium",
                    ":",
                    "Avoid mid-sentence colons; split into a sentence or use a comma.",
                )
            )
        if _UNGROUNDED_CLAIM_RE.search(masked) and not _EVIDENCE_RE.search(raw):
            hit = _UNGROUNDED_CLAIM_RE.search(masked)
            violations.append(
                SlopViolation(
                    line_no,
                    "UNGROUNDED_CLAIM",
                    "medium",
                    hit.group(0) if hit else "",
                    "Attach a concrete number, file name, or identifier to this claim.",
                )
            )

    metrics = _compute_metrics(prose_rows)
    counts = Counter(v.rule for v in violations)
    high_count = sum(1 for v in violations if v.severity == "high")

    directness = _clamp10(
        10
        - 3 * (counts["KO_THROAT_CLEARING"] + counts["EN_THROAT_CLEARING"])
        - 2 * (counts["KO_BINARY_CONTRAST"] + counts["EN_BINARY_CONTRAST"])
        - 1.5 * counts["INLINE_BOLD_HEADER"]
        - 1 * counts["MID_SENTENCE_COLON"]
    )
    rhythm = _clamp10(
        10
        - 2.5 * counts["EM_DASH"]
        - 1.5 * metrics.monotone_runs
        - (1.5 if metrics.sentence_count >= 4 and metrics.length_cv < 0.15 else 0.0)
        - (2.0 if metrics.opener_repetition >= 0.5 else 0.0)
    )
    trust = _clamp10(
        10 - 2.5 * counts["CHATBOT_PHRASE"] - 1.5 * counts["EXCLAMATION_HYPE"] - 1.5 * counts["UNGROUNDED_CLAIM"]
    )
    authenticity = _clamp10(
        10
        - 2.5 * (counts["KO_AI_VOCAB"] + counts["EN_AI_VOCAB"])
        - 2.0 * counts["DECORATIVE_EMOJI"]
        - 1.0 * counts["CURLY_QUOTES"]
        - 1.5 * counts["EN_FANCY_IS"]
    )
    density = _clamp10(
        10
        - 1.5 * (counts["KO_FILLER_ADVERB"] + counts["EN_FILLER_ADVERB"])
        - (1.5 if metrics.sentence_count >= 5 and metrics.lexical_diversity < 0.35 else 0.0)
    )
    total = directness + rhythm + trust + authenticity + density
    passed = total >= min_score and high_count == 0
    return SlopScore(
        directness=directness,
        rhythm=rhythm,
        trust=trust,
        authenticity=authenticity,
        density=density,
        total=total,
        min_score=min_score,
        high_count=high_count,
        passed=passed,
        violations=tuple(violations),
        metrics=metrics,
    )


def _apply_clean_to_prose(segment: str, edits: list[str]) -> str:
    """Clean one non-code prose segment while preserving inline code and URLs."""
    placeholders: dict[str, str] = {}

    def stash(mt: re.Match[str]) -> str:
        key = f"\x00PH{len(placeholders)}\x00"
        placeholders[key] = mt.group(0)
        return key

    work = _URL_RE.sub(stash, _INLINE_CODE_RE.sub(stash, segment))

    for quote_char, straight in (("\u201c", '"'), ("\u201d", '"'), ("\u2018", "'"), ("\u2019", "'")):
        if quote_char in work:
            work = work.replace(quote_char, straight)
            if "curly_quotes" not in edits:
                edits.append("curly_quotes")

    for name, pattern, repl in _CLEAN_REPLACEMENTS:
        new_work, n_subs = pattern.subn(repl, work)
        if n_subs:
            work = new_work
            if name not in edits:
                edits.append(name)

    work = re.sub(r"  +", " ", work)
    work = re.sub(r" ,", ",", work)
    for key, val in placeholders.items():
        work = work.replace(key, val)
    return work


def clean_slop(text: str, min_score: int = 35) -> CleanResult:
    """Deterministically clean common AI-slop tells while preserving code blocks and URLs."""
    before = score_text(text, min_score=min_score)
    edits: list[str] = []
    out_lines: list[str] = []
    in_fence = False
    for raw in text.splitlines(keepends=True):
        if _FENCE_LINE_RE.match(raw):
            in_fence = not in_fence
            out_lines.append(raw)
            continue
        if in_fence:
            out_lines.append(raw)
            continue
        eol = ""
        body = raw
        if raw.endswith("\r\n"):
            body, eol = raw[:-2], "\r\n"
        elif raw.endswith("\n"):
            body, eol = raw[:-1], "\n"
        out_lines.append(_apply_clean_to_prose(body, edits) + eol)
    cleaned = "".join(out_lines)
    after = score_text(cleaned, min_score=min_score)
    return CleanResult(
        original=text,
        cleaned=cleaned,
        before_score=before,
        after_score=after,
        edits_applied=tuple(edits),
    )


def enforce_antislop(text: str, min_score: int = 40) -> tuple[str, SlopScore]:
    """Clean text and fail closed if the resulting score fails min_score or has high violations."""
    result = clean_slop(text, min_score=min_score)
    if not result.after_score.passed:
        raise SlopGateError(result.after_score)
    return result.cleaned, result.after_score
