"""Bundled anti-AI-slop skill loader, metadata, exporter, and report prompt builder."""

from __future__ import annotations

import functools
import hashlib
from importlib import resources
from pathlib import Path
from typing import Any, Literal

SKILL_ID = "notionfreemcp/anti-ai-slop"
SKILL_NAME = "notionfreemcp-anti-ai-slop"
SKILL_VERSION = "1.0.0"
SKILL_RESOURCE_URI = "skill://notionfreemcp/anti-ai-slop"
RULES_RESOURCE_URI = "skill://notionfreemcp/anti-ai-slop/rules.json"

_DIMENSIONS = ("directness", "rhythm", "trust", "authenticity", "density")
_GRADES = {
    "A": ">=45, high=0",
    "B": ">=40, high=0",
    "C": ">=35, high=0",
    "D": "<35 or high>0",
}


@functools.lru_cache(maxsize=1)
def load_antislop_skill() -> str:
    """Load the bundled SKILL.md document from package resources."""
    return resources.files("notionfreemcp.skills.anti_ai_slop").joinpath("SKILL.md").read_text(encoding="utf-8")


def antislop_skill_metadata() -> dict[str, Any]:
    """Return identity, digest, rubric dimensions, and grade thresholds for the embedded skill."""
    content = load_antislop_skill()
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return {
        "id": SKILL_ID,
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "uri": SKILL_RESOURCE_URI,
        "rules_uri": RULES_RESOURCE_URI,
        "sha256": digest,
        "dimensions": list(_DIMENSIONS),
        "grades": dict(_GRADES),
    }


def export_antislop_skill(dest_dir: Path, *, overwrite: bool = False) -> Path:
    """Write the bundled SKILL.md into dest_dir."""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / "SKILL.md"
    if target.exists() and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing file: {target}")
    target.write_text(load_antislop_skill(), encoding="utf-8")
    return target


def build_report_prompt(
    topic: str = "",
    lang: Literal["ko", "en"] = "ko",
    min_score: int = 40,
) -> str:
    """Build a report-drafting prompt embedding the full anti-AI-slop SKILL.md."""
    skill_md = load_antislop_skill().strip()
    if lang == "en":
        focus = (
            f"Report topic: {topic.strip()}" if topic.strip() else "Report topic: derive from verified repository logs."
        )
        return (
            f"Draft a factual English Notion report using the embedded anti-AI-slop skill below.\n"
            f"{focus}\n"
            f"Target score: at least {min_score}/50 with 0 high violations.\n"
            f"Preserve all numbers, SHAs, paths, URLs, and code spans verbatim. Never invent missing metrics.\n\n"
            f"{skill_md}\n"
        )
    focus = f"보고서 주제: {topic.strip()}" if topic.strip() else "보고서 주제: 검증된 저장소 로그에서 직접 추출."
    return (
        f"아래 내장 anti-AI-slop 스킬 규칙을 지켜 사실 중심의 한국어 Notion 보고서를 작성하라.\n"
        f"{focus}\n"
        f"목표 점수: {min_score}/50점 이상, 고위험 위반 0건.\n"
        f"숫자, 커밋 SHA, 파일 경로, URL, 인라인 코드는 원문 그대로 보존하고 없는 수치를 지어내지 마라.\n\n"
        f"{skill_md}\n"
    )
