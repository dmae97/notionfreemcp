import pytest

from notionfreemcp.antislop import SlopGateError, clean_slop, enforce_antislop, score_text


def test_korean_slop_text_fails():
    slop = (
        "이번 작업에서는 획기적인 시너지를 극대화했습니다!\n"
        "- **성과:** 매우 원활하게 패러다임을 개선했습니다 — 놀라운 결과입니다!\n"
        "단순한 리팩토링이 아니라 혁신적인 변화입니다.\n"
        "궁금한 점이 있으시면 언제든 말씀해 주세요."
    )
    res = score_text(slop, min_score=35)
    assert not res.passed
    assert res.total < 35
    rules = {v.rule for v in res.violations}
    assert "KO_AI_VOCAB" in rules
    assert "EM_DASH" in rules
    assert "INLINE_BOLD_HEADER" in rules
    assert "CHATBOT_PHRASE" in rules
    assert "KO_BINARY_CONTRAST" in rules


def test_clean_korean_and_english_reports_pass():
    ko = (
        "## 작업 요약\n"
        "2026-12-23 기준 `notionfreemcp`의 `main` 브랜치에 커밋 3건을 반영했다.\n"
        "변경 파일은 총 6개이며 추가 140줄, 삭제 22줄이다. `cdp.py`는 `app.notion.com` 경로를 우선 선택한다.\n"
        "- 핵심 코드 3개 (`notionfreemcp/cdp.py`, `notionfreemcp/md.py`, `notionfreemcp/diff.py`)\n"
        "- 테스트 3개에서 48건 모두 통과했다.\n"
    )
    en = (
        "## Summary\n"
        "Three commits landed on `main` touching 6 files (+140/-22).\n"
        "`cdp.py` now prefers `app.notion.com` before falling back to `www.notion.so`, and retries 429 responses using `Retry-After`.\n"
        "All 48 unit tests passed in 0.4s.\n"
    )
    assert score_text(ko, min_score=40).passed
    assert score_text(en, min_score=40).passed


def test_code_blocks_and_inline_code_are_exempt():
    text = (
        "함수 `delve_landscape`와 `showcase_robust` 이름을 테스트한다.\n"
        "```python\n"
        "# Here's the thing: crucial synergy — seamless!\n"
        "x = 'delve'\n"
        "```\n"
    )
    res = score_text(text, min_score=40)
    assert res.passed
    assert res.violations == ()


def test_ungrounded_claim_flagged_while_metric_claim_passes():
    bad = "검색 성능을 최적화했다.\n"
    good = "검색 응답을 최적화해 평균 지연을 42ms로 줄였다.\n"
    assert any(v.rule == "UNGROUNDED_CLAIM" for v in score_text(bad).violations)
    assert not any(v.rule == "UNGROUNDED_CLAIM" for v in score_text(good).violations)


def test_monotone_sentence_rhythm_detected():
    text = "Alpha beta gamma delta epsilon.\nAlpha beta gamma delta epsilon.\nAlpha beta gamma delta epsilon.\n"
    res = score_text(text)
    assert res.metrics.monotone_runs >= 1


def test_clean_slop_improves_score_and_preserves_code():
    dirty = (
        "Here's the thing: In order to build `foo—bar`, we updated the parser — cleanly!\n"
        "- **Result:** It is important to note that tests pass!\n"
    )
    cleaned = clean_slop(dirty)
    assert "`foo—bar`" in cleaned.cleaned
    assert " — " not in cleaned.cleaned
    assert "— cleanly" not in cleaned.cleaned
    assert "**Result.**" in cleaned.cleaned
    assert cleaned.after_score.total > cleaned.before_score.total


def test_enforce_antislop_raises_on_unfixable_slop():
    with pytest.raises(SlopGateError):
        enforce_antislop("획기적 혁신적 패러다임 시너지 도모했습니다.", min_score=40)
