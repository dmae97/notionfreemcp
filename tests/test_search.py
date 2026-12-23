from notionfreemcp.search import rerank_hits, tokenize


def test_tokenize_korean_bigrams_and_camel_snake():
    toks = tokenize("일지작성 NotionSyncEngine sync_page")
    assert "일지작성" in toks
    assert "일지" in toks
    assert "지작" in toks
    assert "notion" in toks
    assert "sync" in toks
    assert "engine" in toks
    assert "page" in toks


def test_title_match_ranks_above_snippet_match():
    hits = [
        {"id": "a", "title": "Weekly notes", "snippet": "일지 작성 가이드", "in_page": "Docs"},
        {"id": "b", "title": "일지 작성", "snippet": None, "in_page": "Team"},
    ]
    ranked = rerank_hits("일지 작성", hits)
    assert [h["id"] for h in ranked] == ["b", "a"]
    assert ranked[0]["score"] > ranked[1]["score"]


def test_deduplicates_hits_and_merges_fields():
    hits = [
        {"id": "x", "title": "Deploy guide", "snippet": None, "in_page": None},
        {"id": "x", "title": "Deploy guide", "snippet": "rollback steps", "in_page": "Ops"},
    ]
    ranked = rerank_hits("deploy", hits)
    assert len(ranked) == 1
    assert ranked[0]["snippet"] == "rollback steps"
    assert ranked[0]["in_page"] == "Ops"


def test_empty_query_preserves_native_order():
    hits = [{"id": "2", "title": "B"}, {"id": "1", "title": "A"}]
    ranked = rerank_hits("", hits)
    assert [h["id"] for h in ranked] == ["2", "1"]
