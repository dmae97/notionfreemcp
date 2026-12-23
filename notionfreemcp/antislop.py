"""Bilingual (Korean + English) anti-AI-slop skill engine and 4-axis preservation gate."""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Literal

from .skills import SKILL_ID, SKILL_VERSION

Tier = Literal["S1", "S2", "S3"]
Severity = Literal["high", "medium", "info"]
Dimension = Literal["directness", "rhythm", "trust", "authenticity", "density"]
Lang = Literal["ko", "en", "both"]
Grade = Literal["A", "B", "C", "D"]
PreservationStatus = Literal["pass", "warn", "abort"]

_FENCE_LINE_RE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"https?://[^\s)\]>]+")
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?다요함임됨음])\s+")
_WORD_RE = re.compile(r"[A-Za-z0-9_]+|[\uac00-\ud7a3]+")
_EN_WORD_RE = re.compile(r"[A-Za-z]+")
_HANGUL_CHAR_RE = re.compile(r"[\uac00-\ud7a3]")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
_EVIDENCE_RE = re.compile(r"\d|`[^`\n]+`|\.(?:py|ts|js|json|toml|yml|yaml|md|sh|rs|go|css|html)\b")
_PROSE_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:[.,:/-]\d+)*(?![0-9])")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_QUOTE_SPAN_RE = re.compile(r"“[^”]*”|‘[^’]*’|\"[^\"]*\"|'[^']*'|「[^」]*」|『[^』]*』")

_EMOJI_RE = re.compile("[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f1e6-\U0001f1ff]+")
_STAR_RE = re.compile(r"[★☆]")
_EM_DASH_RE = re.compile(r"—| – ")
_DOUBLE_HYPHEN_DASH_RE = re.compile(r" -- ")
_CURLY_QUOTES_RE = re.compile(r"[\u201c\u201d\u2018\u2019]")
_INLINE_BOLD_HEADER_RE = re.compile(r"(?m)^\s*(?:[-*]|\d+\.)\s+\*\*([^*\n]{1,40}):\*\*\s*")
_MID_COLON_RE = re.compile(r"(?<!https)(?<!http)(?<!\d):\s+\S")
_EXCLAMATION_HYPE_RE = re.compile(r"!(?![=\[])")
_KO_CONNECTIVE_COMMA_RE = re.compile(r"(?:면서|으며|하며|이며|는데|지만|아서|어서|여서|해서|져서),(?=\s)")
_KO_PARTICLE_SPACE_RE = re.compile(
    r"""[A-Za-z0-9%)\]"'] (?:은|는|가|을|를|에|에서|에게|와|과|로|으로|의)(?=[\s,.)]|$)"""
)
_KO_CODE_PARTICLE_SPACE_RE = re.compile(r"(`[^`\n]+`) (은|는|가|을|를|에|에서|에게|와|과|로|으로|의)(?=[\s,.)]|$)")
_KO_OPINION_RE = re.compile(
    r"(?:[다라]고\s*(?:생각(?:한다|합니다|했다|했습니다|해요|된다|됩니다)|본다|봅니다)|"
    r"[다라]는\s*생각이\s*(?:든다|듭니다|들었다|들었습니다))(?!면)"
)
_KO_CONNECTOR_LEAD_RE = re.compile(r"^\s*(?:또한|나아가|더불어|결론적으로|이처럼|이를\s*통해|따라서|그러므로)[,\s]")
_KO_FORMAL_END_RE = re.compile(r"(?:합니다|습니다|입니다|됩니다)[.!?]?(?:\s|$)")
_KO_PLAIN_END_RE = re.compile(r"(?:한다|했다|이다|된다|였다|았다|었다)[.!?]?(?:\s|$)")
_MODALITY_RE = re.compile(
    r"해야\s*(?:한다|합니다|함)|필요가\s*있|필요하다|필요합니다|"
    r"수\s*(?:있다|있습니다)|것으로\s*(?:보인다|보입니다|판단)|판단된다|판단됩니다|"
    r"\b(?:must|should|may|might|could)\b",
    re.IGNORECASE,
)
_FILLER_KICKER_RE = re.compile(r"(?:결국|하는\s*이유다|더\s*이상)")

_UNGROUNDED_CLAIM_RE = re.compile(
    r"(?:개선|최적화|향상|안정화|강화|\b(?:improved|optimized|enhanced|accelerated|hardened|stabilized)\b)",
    re.IGNORECASE,
)

_EN_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "for",
        "nor",
        "of",
        "on",
        "in",
        "to",
        "by",
        "at",
        "with",
        "from",
        "as",
        "vs",
        "into",
        "over",
        "via",
    }
)


@dataclass(frozen=True)
class RuleSpec:
    id: str
    tier: Tier
    severity: Severity
    dimension: Dimension
    lang: Lang
    weight: float
    message: str
    pattern: re.Pattern[str] | None = None
    auto_fixable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tier": self.tier,
            "severity": self.severity,
            "dimension": self.dimension,
            "lang": self.lang,
            "weight": self.weight,
            "auto_fixable": self.auto_fixable,
            "message": self.message,
        }


RULE_CATALOG: tuple[RuleSpec, ...] = (
    # High / S1 (existing 10)
    RuleSpec(
        "EM_DASH",
        "S1",
        "high",
        "rhythm",
        "both",
        2.5,
        "Remove em-dash or spaced en-dash; use a comma or period.",
        _EM_DASH_RE,
        auto_fixable=True,
    ),
    RuleSpec(
        "DECORATIVE_EMOJI",
        "S1",
        "high",
        "authenticity",
        "both",
        2.0,
        "Remove decorative emoji.",
        _EMOJI_RE,
        auto_fixable=True,
    ),
    RuleSpec(
        "INLINE_BOLD_HEADER",
        "S1",
        "high",
        "directness",
        "both",
        1.5,
        "Replace bold label colon with a period.",
        _INLINE_BOLD_HEADER_RE,
        auto_fixable=True,
    ),
    RuleSpec(
        "KO_AI_VOCAB",
        "S1",
        "high",
        "authenticity",
        "ko",
        2.5,
        "Replace abstract Korean hype word with a concrete fact or metric.",
        re.compile(
            r"(?:획기적|혁신적|시너지|패러다임|극대화|도모(?:하|했|함)|제고(?:하|했|함)|"
            r"기여(?:했|합|할)|원활(?:한|하게|히)|완벽(?:한|하게|히)|매끄럽게|폭넓은|"
            r"선도적|탁월한|유기적|긴밀히|다각적|종합적\s*검토)"
        ),
    ),
    RuleSpec(
        "EN_AI_VOCAB",
        "S1",
        "high",
        "authenticity",
        "en",
        2.5,
        "Replace AI-typical vocabulary with a plain concrete word.",
        re.compile(
            r"\b(?:delve|crucial|pivotal|showcase|testament|underscore|vibrant|tapestry|"
            r"intricate|garner|interplay|fostering|enduring|enhance|landscape|game-changer|"
            r"unlock(?:s|ed|ing)?|seamless(?:ly)?|robust(?:ly)?|leverage|utilize)\b",
            re.IGNORECASE,
        ),
    ),
    RuleSpec(
        "KO_THROAT_CLEARING",
        "S1",
        "high",
        "directness",
        "ko",
        3.0,
        "Delete throat-clearing opener and state the fact directly.",
        re.compile(r"(?:^|[.!?]\s*)(?:이번\s*작업에서는|결론부터\s*말씀드리면|주목할\s*점은|핵심은\s*바로)"),
        auto_fixable=True,
    ),
    RuleSpec(
        "EN_THROAT_CLEARING",
        "S1",
        "high",
        "directness",
        "en",
        3.0,
        "Delete throat-clearing phrase and state the fact directly.",
        re.compile(
            r"\b(?:here'?s\s+(?:the\s+thing|what|why|how)|it'?s\s+worth\s+noting|"
            r"it\s+is\s+important\s+to\s+note|let\s+me\s+be\s+clear|in\s+today'?s\s+\w+|"
            r"at\s+the\s+end\s+of\s+the\s+day|needless\s+to\s+say)\b",
            re.IGNORECASE,
        ),
        auto_fixable=True,
    ),
    RuleSpec(
        "KO_BINARY_CONTRAST",
        "S1",
        "high",
        "directness",
        "ko",
        2.0,
        "Drop binary contrast framing and state the point directly.",
        re.compile(r"단순한\s+[^.\n]{1,30}(?:이|가)\s+아니라|[^.\n]{1,20}(?:뿐만|뿐)\s+아니라"),
    ),
    RuleSpec(
        "EN_BINARY_CONTRAST",
        "S1",
        "high",
        "directness",
        "en",
        2.0,
        "Drop binary contrast framing and state the point directly.",
        re.compile(r"\bnot\s+(?:just|only|merely)\s+[^.\n]{1,40}\s+but(?:\s+also)?\b", re.IGNORECASE),
    ),
    RuleSpec(
        "CHATBOT_PHRASE",
        "S1",
        "high",
        "trust",
        "both",
        2.5,
        "Remove chatbot filler phrase.",
        re.compile(
            r"(?:도움이\s*되셨|궁금한\s*점.{0,12}있으시면|언제든\s*말씀해|"
            r"\b(?:I\s+hope\s+this\s+helps|Let\s+me\s+know\s+if|Of\s+course!|Certainly!|"
            r"Great\s+question|You'?re\s+absolutely\s+right)\b)",
            re.IGNORECASE,
        ),
    ),
    # High / S1 (embedded skill additions)
    RuleSpec(
        "DECORATIVE_STAR",
        "S1",
        "high",
        "authenticity",
        "both",
        2.0,
        "Remove decorative star glyph.",
        _STAR_RE,
        auto_fixable=True,
    ),
    RuleSpec(
        "DOUBLE_HYPHEN_DASH",
        "S1",
        "high",
        "rhythm",
        "both",
        2.0,
        "Replace spaced double hyphen with a comma or period.",
        _DOUBLE_HYPHEN_DASH_RE,
        auto_fixable=True,
    ),
    RuleSpec(
        "KO_DOUBLE_PASSIVE",
        "S1",
        "high",
        "authenticity",
        "ko",
        2.0,
        "Replace double passive with a single passive or active verb.",
        re.compile(r"되어(?:지|진|져|질|짐|집)|(?:어|아|여)지게\s*된다"),
        auto_fixable=True,
    ),
    RuleSpec(
        "KO_ISSEO",
        "S1",
        "high",
        "directness",
        "ko",
        2.0,
        "Replace translationese '~에 있어(서)' with '~에서'.",
        re.compile(r"에\s*있어서?(?=[\s,.])"),
        auto_fixable=True,
    ),
    RuleSpec(
        "KO_SYMMETRIC_ANTITHESIS",
        "S1",
        "high",
        "rhythm",
        "ko",
        2.0,
        "Replace symmetric 'A인가, B인가' framing with a direct statement.",
        re.compile(r"[가-힣]{2,12}(?:인가|일까),\s*[가-힣]{2,12}(?:인가|일까)"),
    ),
    RuleSpec(
        "KO_REPORT_CLICHE",
        "S1",
        "high",
        "directness",
        "ko",
        2.5,
        "Delete report cliche and state the concrete result directly.",
        re.compile(
            r"본\s*(?:보고서|리포트|문서|글)에서는|알아보고자\s*한다|이상으로\s*[^.\n]{0,20}살펴보았|"
            r"시사하는\s*바가\s*(?:크|많)|주목할\s*만하다|괄목할\s*만한|교훈을\s*(?:얻|배)"
        ),
    ),
    RuleSpec(
        "EN_ING_TAIL",
        "S1",
        "high",
        "authenticity",
        "en",
        2.0,
        "Cut superficial trailing participle clause or state the concrete effect.",
        re.compile(
            r",\s+(?:highlighting|reflecting|symbolizing|emphasizing|underscoring|"
            r"showcasing|fostering|cultivating|encompassing|demonstrating|illustrating|signaling)\b",
            re.IGNORECASE,
        ),
    ),
    RuleSpec(
        "EN_SIGNIFICANCE_INFLATION",
        "S1",
        "high",
        "authenticity",
        "en",
        2.5,
        "Replace inflated importance claim with the concrete change or number.",
        re.compile(
            r"\b(?:(?:stands|serves|stood|served)\s+as\s+(?:a|an|the)?\s*"
            r"(?:testament|reminder|symbol|beacon|cornerstone)|"
            r"marks?\s+a\s+(?:turning\s+point|milestone|watershed|new\s+(?:chapter|era))|"
            r"plays?\s+(?:a|an)\s+(?:crucial|pivotal|vital|key)\s+role|"
            r"sets?\s+the\s+stage\s+for)\b",
            re.IGNORECASE,
        ),
    ),
    RuleSpec(
        "EN_SIGNPOSTING",
        "S1",
        "high",
        "directness",
        "en",
        2.5,
        "Remove meta-signposting and state the fact immediately.",
        re.compile(
            r"\b(?:let'?s\s+(?:dive|delve|explore|unpack)|let'?s\s+break\s+(?:this|it)\s+down|"
            r"without\s+further\s+ado|in\s+this\s+(?:section|article|report),?\s+we(?:'ll|\s+will))\b",
            re.IGNORECASE,
        ),
    ),
    RuleSpec(
        "EN_GENERIC_ENDING",
        "S1",
        "high",
        "trust",
        "en",
        2.5,
        "Replace generic optimistic ending with concrete facts or next actions.",
        re.compile(
            r"\b(?:the\s+future\s+looks\s+bright|exciting\s+times\s+lie\s+ahead|"
            r"step\s+in\s+the\s+right\s+direction|journey\s+toward\s+excellence)\b",
            re.IGNORECASE,
        ),
    ),
    # Medium / S2 (existing 7)
    RuleSpec(
        "CURLY_QUOTES",
        "S2",
        "medium",
        "authenticity",
        "both",
        1.0,
        "Use straight ASCII quotes.",
        _CURLY_QUOTES_RE,
        auto_fixable=True,
    ),
    RuleSpec(
        "KO_FILLER_ADVERB",
        "S2",
        "medium",
        "density",
        "ko",
        1.5,
        "Cut filler adverb and report a measured fact instead.",
        re.compile(
            r"(?:^|\s)(?:매우|정말|상당히|대단히|굉장히|사실상|근본적으로|본질적으로|실질적으로|단순히)(?=\s|$)"
        ),
        auto_fixable=True,
    ),
    RuleSpec(
        "EN_FILLER_ADVERB",
        "S2",
        "medium",
        "density",
        "en",
        1.5,
        "Cut filler adverb or wordy phrase.",
        re.compile(
            r"\b(?:really|just|literally|genuinely|honestly|simply|actually|deeply|truly|"
            r"fundamentally|inherently|inevitably|interestingly|importantly|crucially|in\s+order\s+to)\b",
            re.IGNORECASE,
        ),
        auto_fixable=True,
    ),
    RuleSpec(
        "EN_FANCY_IS",
        "S2",
        "medium",
        "authenticity",
        "en",
        1.5,
        "Use 'is' or 'has' instead.",
        re.compile(r"\b(?:serves\s+as|stands\s+as|boasts)\b", re.IGNORECASE),
    ),
    RuleSpec(
        "EXCLAMATION_HYPE",
        "S2",
        "medium",
        "trust",
        "both",
        1.5,
        "Replace exclamation mark with a period.",
        _EXCLAMATION_HYPE_RE,
        auto_fixable=True,
    ),
    RuleSpec(
        "MID_SENTENCE_COLON",
        "S2",
        "medium",
        "directness",
        "both",
        1.0,
        "Avoid mid-sentence colons; split into a sentence or use a comma.",
    ),
    RuleSpec(
        "UNGROUNDED_CLAIM",
        "S2",
        "medium",
        "trust",
        "both",
        1.5,
        "Attach a concrete number, file name, or identifier to this claim.",
    ),
    # Medium / S2 (embedded skill additions)
    RuleSpec(
        "KO_CONNECTIVE_COMMA",
        "S2",
        "medium",
        "rhythm",
        "ko",
        1.0,
        "Remove unnatural comma immediately after a Korean connective ending.",
    ),
    RuleSpec(
        "KO_PARTICLE_SPACE",
        "S2",
        "medium",
        "authenticity",
        "ko",
        1.0,
        "Remove space between token and Korean particle.",
        _KO_PARTICLE_SPACE_RE,
        auto_fixable=True,
    ),
    RuleSpec(
        "KO_TONGHAYEO",
        "S2",
        "medium",
        "density",
        "ko",
        1.0,
        "Replace wordy '~을/를 통하여' with '~로' or '~으로'.",
        re.compile(r"[을를]\s*통하여"),
    ),
    RuleSpec(
        "KO_CLEFT_FRAME",
        "S2",
        "medium",
        "directness",
        "ko",
        1.5,
        "Remove cleft framing and place the subject and verb directly.",
        re.compile(r"(?:중요한|필요한|주목할)\s*것은\s*[^.\n]{1,40}(?:이다|입니다)|(?:문제는|핵심은|관건은)\s*바로"),
    ),
    RuleSpec(
        "KO_GENERATIVE_METAPHOR",
        "S2",
        "medium",
        "authenticity",
        "ko",
        1.5,
        "Replace abstract Korean metaphor with literal technical language.",
        re.compile(
            r"(?:청사진|적신호|경고등|신호탄|잠식하|짓누르|초석을\s*다지|발판을\s*마련|토대를\s*마련|지평을\s*열)"
        ),
    ),
    RuleSpec(
        "KO_MIDDOT_LIST",
        "S2",
        "medium",
        "rhythm",
        "ko",
        1.0,
        "Replace repeated spaced middot separators with commas or slashes.",
        re.compile(r" · .* · "),
    ),
    RuleSpec(
        "EN_VAGUE_ATTRIBUTION",
        "S2",
        "medium",
        "trust",
        "en",
        1.5,
        "Name a concrete source or delete the vague attribution.",
        re.compile(
            r"\b(?:experts\s+(?:argue|believe|say|claim|suggest)|"
            r"industry\s+(?:reports|observers|analysts)|"
            r"studies\s+suggest|it\s+is\s+widely\s+believed|some\s+critics\s+argue)\b",
            re.IGNORECASE,
        ),
    ),
    RuleSpec(
        "EN_JARGON_METAPHOR",
        "S2",
        "medium",
        "authenticity",
        "en",
        1.5,
        "Replace buzzword metaphor with concrete behavior or a metric.",
        re.compile(
            r"\b(?:game-changer|cutting-edge|world-class|state-of-the-art|mission-critical|"
            r"bleeding-edge|best-in-class|north\s+star|flywheel|paradigm\s+shift)\b",
            re.IGNORECASE,
        ),
    ),
    RuleSpec(
        "EN_TITLE_CASE_HEADING",
        "S2",
        "medium",
        "rhythm",
        "en",
        1.0,
        "Use sentence case for English headings.",
    ),
    RuleSpec(
        "KO_OPINION_DENSITY",
        "S2",
        "medium",
        "directness",
        "ko",
        2.0,
        "Reduce repeated '~라고 생각한다' endings; state facts directly.",
    ),
    RuleSpec(
        "KO_CONNECTOR_DENSITY",
        "S2",
        "medium",
        "density",
        "ko",
        1.5,
        "Reduce paragraph-leading connectors across prose paragraphs.",
    ),
    # Info / S3 (advisory, zero penalty)
    RuleSpec(
        "KO_REGISTER_MIX",
        "S3",
        "info",
        "rhythm",
        "ko",
        0.0,
        "Mixed formal ('~합니다') and plain ('~한다') endings detected; advisory only.",
    ),
)

_RULE_MAP: dict[str, RuleSpec] = {r.id: r for r in RULE_CATALOG}
_PATTERN_RULES: tuple[RuleSpec, ...] = tuple(r for r in RULE_CATALOG if r.pattern is not None)


def list_rules(lang: Literal["all", "ko", "en"] = "all") -> list[dict[str, Any]]:
    """Return serialized rule metadata filtered by language."""
    if lang == "all":
        return [r.to_dict() for r in RULE_CATALOG]
    return [r.to_dict() for r in RULE_CATALOG if r.lang in (lang, "both")]


_CLEAN_REPLACEMENTS: tuple[tuple[str, re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = (
    ("em_dash", _EM_DASH_RE, ", "),
    ("double_hyphen_dash", _DOUBLE_HYPHEN_DASH_RE, ", "),
    ("emoji", _EMOJI_RE, ""),
    ("decorative_star", _STAR_RE, ""),
    ("inline_bold_header", _INLINE_BOLD_HEADER_RE, lambda m: m.group(0).replace(":**", ".**")),
    ("ko_isseo", re.compile(r"에\s*있어서?(?=[\s,.])"), "에서"),
    ("ko_double_passive_da", re.compile(r"되어진다"), "된다"),
    ("ko_double_passive_n", re.compile(r"되어진"), "된"),
    ("ko_double_passive_yeo", re.compile(r"되어져"), "돼"),
    (
        "ko_particle_space",
        re.compile(r"""([A-Za-z0-9%)\]"']) (은|는|가|을|를|에|에서|에게|와|과|로|으로|의)(?=[\s,.)]|$)"""),
        r"\1\2",
    ),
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


@dataclass(frozen=True)
class PreservationCheck:
    passed: bool
    status: PreservationStatus
    change_rate: float
    dropped_facts: tuple[str, ...]
    invented_numbers: tuple[str, ...]
    modality_dropped: int
    reverse_injected: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "status": self.status,
            "change_rate": self.change_rate,
            "dropped_facts": list(self.dropped_facts),
            "invented_numbers": list(self.invented_numbers),
            "modality_dropped": self.modality_dropped,
            "reverse_injected": list(self.reverse_injected),
        }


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
    grade: Grade = "D"
    skill_id: str = SKILL_ID
    skill_version: str = SKILL_VERSION
    medium_count: int = 0
    info_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "directness": self.directness,
            "rhythm": self.rhythm,
            "trust": self.trust,
            "authenticity": self.authenticity,
            "density": self.density,
            "total": self.total,
            "min_score": self.min_score,
            "grade": self.grade,
            "high_count": self.high_count,
            "medium_count": self.medium_count,
            "info_count": self.info_count,
            "passed": self.passed,
            "skill_id": self.skill_id,
            "skill_version": self.skill_version,
            "metrics": self.metrics.__dict__,
            "violations": [v.__dict__ for v in self.violations],
        }


@dataclass(frozen=True)
class CleanResult:
    original: str
    cleaned: str
    before_score: SlopScore
    after_score: SlopScore
    edits_applied: tuple[str, ...]
    preservation: PreservationCheck


class SlopGateError(ValueError):
    """Raised when prose fails the anti-AI-slop score or preservation gate."""

    def __init__(self, score: SlopScore, *, preservation: PreservationCheck | None = None) -> None:
        self.score = score
        self.preservation = preservation
        parts: list[str] = []
        if not score.passed:
            top = "; ".join(f"L{v.line} {v.rule}" for v in score.violations[:6])
            parts.append(
                f"Anti-AI-slop gate failed: {score.total}/50 (grade={score.grade}, high={score.high_count}). {top}".strip()
            )
        if preservation is not None and not preservation.passed:
            reasons: list[str] = []
            if preservation.dropped_facts:
                reasons.append(f"dropped_facts={list(preservation.dropped_facts[:5])}")
            if preservation.invented_numbers:
                reasons.append(f"invented_numbers={list(preservation.invented_numbers[:5])}")
            if preservation.reverse_injected:
                reasons.append(f"reverse_injected={list(preservation.reverse_injected)}")
            if preservation.change_rate >= 0.5:
                reasons.append(f"change_rate={preservation.change_rate:.2f}")
            parts.append(f"Preservation gate aborted ({', '.join(reasons)}).")
        super().__init__(" ".join(parts) or "Anti-AI-slop gate failed.")


def _frontmatter_end_line(lines: list[str]) -> int:
    """Return 1-indexed closing line number of leading YAML frontmatter, or 0 if absent."""
    if not lines or lines[0].strip() != "---":
        return 0
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return idx + 1
    return 0


def _mask_line_preserve_len(line: str) -> str:
    """Replace inline code and URLs with placeholders without adding synthetic spaces."""
    line = _MARKDOWN_LINK_RE.sub(lambda m: m.group(1), line)
    line = _INLINE_CODE_RE.sub("CODE", line)
    return _URL_RE.sub("URL", line)


def _iter_prose_lines(text: str) -> list[tuple[int, str, str]]:
    """Return (1-indexed line_no, raw_line, masked_line) for non-code, non-table, non-frontmatter lines."""
    raw_lines = text.splitlines()
    fm_end = _frontmatter_end_line(raw_lines)
    rows: list[tuple[int, str, str]] = []
    in_fence = False
    for idx, raw in enumerate(raw_lines, start=1):
        if idx <= fm_end:
            continue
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


def _iter_heading_lines(text: str) -> list[tuple[int, str]]:
    """Return (1-indexed line_no, heading_text) outside frontmatter and fenced code."""
    raw_lines = text.splitlines()
    fm_end = _frontmatter_end_line(raw_lines)
    out: list[tuple[int, str]] = []
    in_fence = False
    for idx, raw in enumerate(raw_lines, start=1):
        if idx <= fm_end:
            continue
        if _FENCE_LINE_RE.match(raw):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING_RE.match(raw.strip())
        if m:
            out.append((idx, _mask_line_preserve_len(m.group(2))))
    return out


def _iter_prose_paragraphs(text: str) -> list[str]:
    """Group consecutive plain prose lines into paragraphs (excluding headings, lists, tables, code)."""
    raw_lines = text.splitlines()
    fm_end = _frontmatter_end_line(raw_lines)
    paragraphs: list[str] = []
    buf: list[str] = []
    in_fence = False
    for idx, raw in enumerate(raw_lines, start=1):
        if idx <= fm_end:
            continue
        if _FENCE_LINE_RE.match(raw):
            in_fence = not in_fence
            if buf:
                paragraphs.append(" ".join(buf))
                buf = []
            continue
        if in_fence:
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith(("|", "#")) or _LIST_ITEM_RE.match(raw):
            if buf:
                paragraphs.append(" ".join(buf))
                buf = []
            continue
        if stripped.startswith("<") and stripped.endswith(">"):
            continue
        buf.append(_mask_line_preserve_len(stripped))
    if buf:
        paragraphs.append(" ".join(buf))
    return paragraphs


def _strip_quoted_spans(text: str) -> str:
    return _QUOTE_SPAN_RE.sub(" ", text)


def _is_mid_sentence_colon(masked: str) -> bool:
    if masked.rstrip().endswith(":"):
        return False
    cleaned = _TIME_RE.sub("TIME", masked)
    if _INLINE_BOLD_HEADER_RE.match(masked):
        return False
    return bool(_MID_COLON_RE.search(cleaned))


def _is_en_title_case_heading(heading_text: str) -> bool:
    if _HANGUL_CHAR_RE.search(heading_text):
        return False
    words = [w for w in _EN_WORD_RE.findall(heading_text) if w not in {"CODE", "URL"}]
    if len(words) < 4:
        return False
    titled = 0
    for word in words[1:]:
        if word.lower() in _EN_STOPWORDS or word.isupper():
            continue
        if word[0].isupper() and any(ch.islower() for ch in word[1:]):
            titled += 1
    return titled >= 3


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

    all_tokens = [w.lower() for _, _, m in prose_rows for w in _WORD_RE.findall(m) if w.lower() not in {"code", "url"}]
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


def _grade_score(total: int, high_count: int) -> Grade:
    if high_count > 0 or total < 35:
        return "D"
    if total >= 45:
        return "A"
    if total >= 40:
        return "B"
    return "C"


def score_text(text: str, min_score: int = 35) -> SlopScore:
    """Evaluate Markdown/prose text on the embedded 5-dimension anti-AI-slop rubric (0-50)."""
    prose_rows = _iter_prose_lines(text)
    violations: list[SlopViolation] = []

    for line_no, raw, masked in prose_rows:
        for rule in _PATTERN_RULES:
            assert rule.pattern is not None
            for mt in rule.pattern.finditer(masked):
                violations.append(
                    SlopViolation(line_no, rule.id, rule.severity, mt.group(0).strip()[:60], rule.message)
                )
        unquoted = _strip_quoted_spans(masked)
        cc_rule = _RULE_MAP["KO_CONNECTIVE_COMMA"]
        for mt in _KO_CONNECTIVE_COMMA_RE.finditer(unquoted):
            violations.append(
                SlopViolation(line_no, cc_rule.id, cc_rule.severity, mt.group(0).strip()[:60], cc_rule.message)
            )
        if _is_mid_sentence_colon(masked):
            mc_rule = _RULE_MAP["MID_SENTENCE_COLON"]
            violations.append(SlopViolation(line_no, mc_rule.id, mc_rule.severity, ":", mc_rule.message))
        if _UNGROUNDED_CLAIM_RE.search(masked) and not _EVIDENCE_RE.search(raw):
            hit = _UNGROUNDED_CLAIM_RE.search(masked)
            uc_rule = _RULE_MAP["UNGROUNDED_CLAIM"]
            violations.append(
                SlopViolation(
                    line_no,
                    uc_rule.id,
                    uc_rule.severity,
                    hit.group(0) if hit else "",
                    uc_rule.message,
                )
            )

    tc_rule = _RULE_MAP["EN_TITLE_CASE_HEADING"]
    for line_no, heading_text in _iter_heading_lines(text):
        if _is_en_title_case_heading(heading_text):
            violations.append(SlopViolation(line_no, tc_rule.id, tc_rule.severity, heading_text[:60], tc_rule.message))

    # Document-level Korean checks.
    joined_prose = "\n".join(m for _, _, m in prose_rows)
    ko_chars = len(_HANGUL_CHAR_RE.findall(joined_prose))
    if ko_chars > 0:
        opinion_hits = _KO_OPINION_RE.findall(joined_prose)
        if len(opinion_hits) >= 3 and len(opinion_hits) * 1000 >= ko_chars:
            od_rule = _RULE_MAP["KO_OPINION_DENSITY"]
            violations.append(
                SlopViolation(
                    0,
                    od_rule.id,
                    od_rule.severity,
                    f"{len(opinion_hits)} opinion endings / {ko_chars} chars",
                    od_rule.message,
                )
            )
        paragraphs = _iter_prose_paragraphs(text)
        if len(paragraphs) >= 3:
            conn_count = sum(1 for p in paragraphs if _KO_CONNECTOR_LEAD_RE.search(p))
            if conn_count >= 3 and conn_count >= 0.25 * len(paragraphs):
                cd_rule = _RULE_MAP["KO_CONNECTOR_DENSITY"]
                violations.append(
                    SlopViolation(
                        0,
                        cd_rule.id,
                        cd_rule.severity,
                        f"{conn_count}/{len(paragraphs)} paragraphs",
                        cd_rule.message,
                    )
                )
        formal_count = len(_KO_FORMAL_END_RE.findall(joined_prose))
        plain_count = len(_KO_PLAIN_END_RE.findall(joined_prose))
        if formal_count >= 2 and plain_count >= 2:
            rm_rule = _RULE_MAP["KO_REGISTER_MIX"]
            violations.append(
                SlopViolation(
                    0,
                    rm_rule.id,
                    rm_rule.severity,
                    f"formal={formal_count}, plain={plain_count}",
                    rm_rule.message,
                )
            )

    metrics = _compute_metrics(prose_rows)
    counts = Counter(v.rule for v in violations)
    high_count = sum(1 for v in violations if v.severity == "high")
    medium_count = sum(1 for v in violations if v.severity == "medium")
    info_count = sum(1 for v in violations if v.severity == "info")

    penalties: dict[str, float] = {
        "directness": 0.0,
        "rhythm": 0.0,
        "trust": 0.0,
        "authenticity": 0.0,
        "density": 0.0,
    }
    for rule in RULE_CATALOG:
        n_hits = counts[rule.id]
        if n_hits and rule.weight > 0:
            penalties[rule.dimension] += n_hits * rule.weight

    penalties["rhythm"] += 1.5 * metrics.monotone_runs
    if metrics.sentence_count >= 4 and metrics.length_cv < 0.15:
        penalties["rhythm"] += 1.5
    if metrics.opener_repetition >= 0.5:
        penalties["rhythm"] += 2.0
    if metrics.sentence_count >= 5 and metrics.lexical_diversity < 0.35:
        penalties["density"] += 1.5

    directness = _clamp10(10 - penalties["directness"])
    rhythm = _clamp10(10 - penalties["rhythm"])
    trust = _clamp10(10 - penalties["trust"])
    authenticity = _clamp10(10 - penalties["authenticity"])
    density = _clamp10(10 - penalties["density"])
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
        grade=_grade_score(total, high_count),
        skill_id=SKILL_ID,
        skill_version=SKILL_VERSION,
        medium_count=medium_count,
        info_count=info_count,
    )


def _extract_fact_tokens(text: str) -> tuple[Counter[str], Counter[str]]:
    """Return (code_and_url_counter, prose_number_counter) excluding frontmatter and fenced code."""
    raw_lines = text.splitlines()
    fm_end = _frontmatter_end_line(raw_lines)
    code_and_url: Counter[str] = Counter()
    prose_nums: Counter[str] = Counter()
    in_fence = False
    for idx, raw in enumerate(raw_lines, start=1):
        if idx <= fm_end:
            continue
        if _FENCE_LINE_RE.match(raw):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for code in _INLINE_CODE_RE.findall(raw):
            code_and_url[code] += 1
        no_code = _INLINE_CODE_RE.sub(" ", raw)
        for url in _URL_RE.findall(no_code):
            code_and_url[url] += 1
        no_url = _URL_RE.sub(" ", no_code)
        for num in _PROSE_NUMBER_RE.findall(no_url):
            prose_nums[num] += 1
    return code_and_url, prose_nums


def _count_reverse_injection_markers(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for _, _, masked in _iter_prose_lines(text):
        unquoted = _strip_quoted_spans(masked)
        cc = len(_KO_CONNECTIVE_COMMA_RE.findall(unquoted))
        if cc:
            counts["KO_CONNECTIVE_COMMA"] += cc
        fk = len(_FILLER_KICKER_RE.findall(unquoted))
        if fk:
            counts["FILLER_KICKER"] += fk
    return counts


def verify_preservation(before: str, after: str) -> PreservationCheck:
    """Verify facts, change rate, modality retention, and zero reverse injection."""
    before_cu, before_nums = _extract_fact_tokens(before)
    after_cu, after_nums = _extract_fact_tokens(after)

    dropped: list[str] = []
    for tok, cnt in before_cu.items():
        if after_cu[tok] < cnt:
            dropped.append(tok)
    for num, cnt in before_nums.items():
        if after_nums[num] < cnt:
            dropped.append(num)

    invented = sorted(num for num, cnt in after_nums.items() if cnt > before_nums[num])

    change_rate = round(1.0 - SequenceMatcher(None, before, after).ratio(), 4) if (before or after) else 0.0
    before_prose = "\n".join(m for _, _, m in _iter_prose_lines(before))
    after_prose = "\n".join(m for _, _, m in _iter_prose_lines(after))
    prose_len = len(before_prose.strip())

    before_mod = len(_MODALITY_RE.findall(before_prose))
    after_mod = len(_MODALITY_RE.findall(after_prose))
    modality_dropped = max(0, before_mod - after_mod)

    before_rev = _count_reverse_injection_markers(before)
    after_rev = _count_reverse_injection_markers(after)
    reverse_injected = tuple(sorted(k for k, cnt in after_rev.items() if cnt > before_rev[k]))

    change_abort = prose_len >= 200 and change_rate >= 0.50
    change_warn = prose_len >= 200 and change_rate > 0.30

    if dropped or invented or reverse_injected or change_abort:
        status: PreservationStatus = "abort"
    elif modality_dropped > 0 or change_warn:
        status = "warn"
    else:
        status = "pass"

    return PreservationCheck(
        passed=status != "abort",
        status=status,
        change_rate=change_rate,
        dropped_facts=tuple(sorted(dropped)),
        invented_numbers=tuple(invented),
        modality_dropped=modality_dropped,
        reverse_injected=reverse_injected,
    )


def _apply_clean_to_prose(segment: str, edits: list[str]) -> str:
    """Clean one non-code prose segment while preserving inline code, URLs, and leading indent."""
    leading_len = len(segment) - len(segment.lstrip(" \t"))
    leading = segment[:leading_len]
    work = segment[leading_len:]

    work, n_cp = _KO_CODE_PARTICLE_SPACE_RE.subn(r"\1\2", work)
    if n_cp and "ko_particle_space" not in edits:
        edits.append("ko_particle_space")

    placeholders: dict[str, str] = {}

    def stash(mt: re.Match[str]) -> str:
        key = f"\x00PH{len(placeholders)}\x00"
        placeholders[key] = mt.group(0)
        return key

    work = _URL_RE.sub(stash, _INLINE_CODE_RE.sub(stash, work))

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
    return leading + work


def clean_slop(text: str, min_score: int = 35) -> CleanResult:
    """Deterministically clean common AI-slop tells while preserving code, URLs, and frontmatter."""
    before = score_text(text, min_score=min_score)
    raw_lines = text.splitlines(keepends=True)
    fm_end = _frontmatter_end_line([ln.rstrip("\r\n") for ln in raw_lines])
    edits: list[str] = []
    out_lines: list[str] = []
    in_fence = False
    for idx, raw in enumerate(raw_lines, start=1):
        if idx <= fm_end:
            out_lines.append(raw)
            continue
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
    preservation = verify_preservation(text, cleaned)
    return CleanResult(
        original=text,
        cleaned=cleaned,
        before_score=before,
        after_score=after,
        edits_applied=tuple(edits),
        preservation=preservation,
    )


def enforce_antislop(text: str, min_score: int = 40) -> tuple[str, SlopScore]:
    """Clean text and fail closed if the resulting score or preservation check fails."""
    result = clean_slop(text, min_score=min_score)
    if not result.after_score.passed or not result.preservation.passed:
        raise SlopGateError(result.after_score, preservation=result.preservation)
    return result.cleaned, result.after_score
