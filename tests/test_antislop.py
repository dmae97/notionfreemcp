import pytest

from notionfreemcp.antislop import (
    SlopGateError,
    clean_slop,
    enforce_antislop,
    list_rules,
    score_text,
    verify_preservation,
)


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


def test_new_korean_rules_and_preservations():
    text = (
        "API 에서 작업하며, 성능·품질 지표가 판단되어진다.\n"
        "본 보고서에서는 전략에 있어 성공인가, 실패인가를 다룬다 ★\n"
        "중요한 것은 초석을 다지며 청사진을 제시하는 것이다.\n"
        "항목 A · 항목 B · 항목 C를 나열한다.\n"
        "검증을 통하여 결과를 모았다.\n"
    )
    res = score_text(text, min_score=40)
    rules = {v.rule for v in res.violations}
    for expected in (
        "KO_PARTICLE_SPACE",
        "KO_CONNECTIVE_COMMA",
        "KO_DOUBLE_PASSIVE",
        "KO_REPORT_CLICHE",
        "KO_ISSEO",
        "KO_SYMMETRIC_ANTITHESIS",
        "DECORATIVE_STAR",
        "KO_CLEFT_FRAME",
        "KO_GENERATIVE_METAPHOR",
        "KO_MIDDOT_LIST",
        "KO_TONGHAYEO",
    ):
        assert expected in rules, f"missing {expected}"

    clean_compound = "지표는 `cdp.py`는 성능·품질 항목을 2건 검증했다.\n"
    clean_res = score_text(clean_compound, min_score=40)
    clean_rules = {v.rule for v in clean_res.violations}
    assert "KO_PARTICLE_SPACE" not in clean_rules
    assert "KO_MIDDOT_LIST" not in clean_rules

    spaced_code = "`cdp.py` 는 2건 통과했다.\n"
    spaced_res = clean_slop(spaced_code, min_score=40)
    assert any(v.rule == "KO_PARTICLE_SPACE" for v in spaced_res.before_score.violations)
    assert "`cdp.py`는" in spaced_res.cleaned

    determiner_ok = "버전 2 이 기능은 3개 테스트를 통과했다.\n"
    assert not any(v.rule == "KO_PARTICLE_SPACE" for v in score_text(determiner_ok).violations)


def test_korean_document_level_density_and_register_mix():
    opinion_doc = (
        "첫 문장에서 수치가 맞다고 생각한다. 두번째 문장에서도 기록이 정확하다고 생각한다. "
        "세번째 문장에서도 절차가 맞다고 본다.\n"
    )
    assert any(v.rule == "KO_OPINION_DENSITY" for v in score_text(opinion_doc).violations)

    connector_doc = (
        "또한 첫 문단은 파일 2개를 수정했다.\n\n"
        "따라서 둘째 문단은 테스트 3건을 통과했다.\n\n"
        "그러므로 셋째 문단은 오류 0건이다.\n\n"
        "넷째 문단은 2026-12-23 기준 로그를 확인했다."
    )
    assert any(v.rule == "KO_CONNECTOR_DENSITY" for v in score_text(connector_doc).violations)

    mixed = "테스트 4건이 통과합니다. 로그를 확인합니다. 커밋 2건을 반영했다. 파일 3개를 수정했다.\n"
    res = score_text(mixed, min_score=40)
    mix_hits = [v for v in res.violations if v.rule == "KO_REGISTER_MIX"]
    assert len(mix_hits) == 1
    assert mix_hits[0].severity == "info"
    assert res.passed
    assert res.info_count == 1


def test_new_english_rules_and_title_case():
    text = (
        "## Strategic Negotiations And Global Partnerships\n"
        "The release marks a turning point, highlighting our north star strategy -- honestly.\n"
        "Let's dive into the data. Experts argue that the future looks bright.\n"
    )
    res = score_text(text, min_score=40)
    rules = {v.rule for v in res.violations}
    for expected in (
        "EN_TITLE_CASE_HEADING",
        "EN_SIGNIFICANCE_INFLATION",
        "EN_ING_TAIL",
        "EN_JARGON_METAPHOR",
        "DOUBLE_HYPHEN_DASH",
        "EN_SIGNPOSTING",
        "EN_VAGUE_ATTRIBUTION",
        "EN_GENERIC_ENDING",
    ):
        assert expected in rules, f"missing {expected}"

    cleaned = clean_slop("alpha -- beta ★")
    assert " -- " not in cleaned.cleaned
    assert "★" not in cleaned.cleaned


def test_grades_to_dict_and_yaml_frontmatter_skip():
    fm = "---\nname: sample-skill\ndescription: A: B value\n---\n\n커밋 2건에서 파일 3개를 수정했다.\n"
    res = score_text(fm, min_score=40)
    assert not any(v.rule == "MID_SENTENCE_COLON" for v in res.violations)
    assert res.grade == "A"
    payload = res.to_dict()
    assert payload["grade"] == "A"
    assert payload["skill_id"] == "notionfreemcp/anti-ai-slop"
    assert payload["skill_version"] == "1.0.0"

    assert score_text("매우 정말 대단히 사실상 근본적으로 본질적으로 실질적으로 2건 통과했다!").grade in {"B", "C"}
    assert score_text("획기적 혁신적 1건.").grade == "D"
    assert len(list_rules("ko")) > 0
    assert len(list_rules("en")) > 0


def test_four_axis_preservation_gate():
    before = "커밋 3건에서 `app.py`와 https://example.com/a 를 수정했고 테스트 12건이 통과했다."
    ok = verify_preservation(before, before)
    assert ok.passed and ok.status == "pass"

    dropped = verify_preservation(before, "커밋 3건에서 수정했고 테스트 12건이 통과했다.")
    assert not dropped.passed and dropped.status == "abort"
    assert "`app.py`" in dropped.dropped_facts

    invented = verify_preservation(before, before + " 지연은 99ms.")
    assert not invented.passed and invented.status == "abort"
    assert "99" in invented.invented_numbers

    rev = verify_preservation("작업을 진행하고 확인했다.", "작업을 진행하며, 결국 확인했다.")
    assert not rev.passed and rev.status == "abort"
    assert "KO_CONNECTIVE_COMMA" in rev.reverse_injected
    assert "FILLER_KICKER" in rev.reverse_injected

    mod_drop = verify_preservation("반드시 검증해야 한다. 오류는 0건일 수 있다.", "검증했다. 오류는 0건이다.")
    assert mod_drop.passed and mod_drop.status == "warn"
    assert mod_drop.modality_dropped >= 1

    long_before = ("테스트 검증 기록이다. " * 25).strip()
    long_after = ("다른 내용으로 전면 재작성했다. " * 25).strip()
    changed = verify_preservation(long_before, long_after)
    assert not changed.passed and changed.status == "abort"
    assert changed.change_rate >= 0.5
