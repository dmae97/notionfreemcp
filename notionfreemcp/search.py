"""CJK/Korean-aware BM25F + Reciprocal Rank Fusion search reranker. Pure functions, no I/O."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_CJK_RUN_RE = re.compile(r"[\uac00-\ud7a3\u3040-\u30ff\u4e00-\u9fff]+")

_FIELD_WEIGHTS = {
    "title": 3.0,
    "in_page": 1.5,
    "snippet": 1.0,
}


def tokenize(text: str | None) -> list[str]:
    """Tokenize mixed Korean/CJK and ASCII text (splitting snake_case and camelCase)."""
    if not text:
        return []
    tokens: list[str] = []
    # Split camelCase before extracting ASCII word runs.
    expanded = _CAMEL_SPLIT_RE.sub(r"\1 \2", text)
    for word in _ASCII_WORD_RE.findall(expanded):
        tokens.append(word.lower())
    for run in _CJK_RUN_RE.findall(text):
        tokens.append(run)
        if len(run) >= 2:
            for idx in range(len(run) - 1):
                tokens.append(run[idx : idx + 2])
    return tokens


def _dedupe_hits(hits: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    """Deduplicate hits by id, keeping earliest native rank and richest metadata."""
    by_id: dict[str, tuple[int, dict[str, Any]]] = {}
    for rank, hit in enumerate(hits):
        hid = str(hit.get("id") or "")
        if not hid:
            continue
        if hid not in by_id:
            by_id[hid] = (rank, dict(hit))
            continue
        orig_rank, existing = by_id[hid]
        for field_name in ("title", "snippet", "in_page", "type"):
            if not existing.get(field_name) and hit.get(field_name):
                existing[field_name] = hit[field_name]
        by_id[hid] = (min(orig_rank, rank), existing)
    return list(by_id.values())


def rerank_hits(
    query: str,
    hits: list[dict[str, Any]],
    *,
    k1: float = 1.2,
    b: float = 0.75,
    rrf_k: int = 60,
) -> list[dict[str, Any]]:
    """Rerank Quick Find hits by fusing native rank with field-weighted BM25F via RRF."""
    deduped = _dedupe_hits(hits)
    if not deduped:
        return []
    q_tokens = tokenize(query)
    if not q_tokens:
        deduped.sort(key=lambda item: (item[0], str(item[1].get("id") or "")))
        return [item[1] for item in deduped]

    query_lower = query.strip().lower()
    doc_fields: list[dict[str, Counter[str]]] = []
    doc_lengths: list[float] = []
    doc_freq: Counter[str] = Counter()

    for _, hit in deduped:
        fields: dict[str, Counter[str]] = {}
        weighted_len = 0.0
        seen_terms: set[str] = set()
        for fname, weight in _FIELD_WEIGHTS.items():
            toks = tokenize(str(hit.get(fname) or ""))
            counts = Counter(toks)
            fields[fname] = counts
            weighted_len += weight * len(toks)
            seen_terms.update(counts.keys())
        doc_fields.append(fields)
        doc_lengths.append(weighted_len)
        for term in seen_terms:
            doc_freq[term] += 1

    n_docs = len(deduped)
    avgdl = sum(doc_lengths) / n_docs if n_docs else 1.0
    if avgdl <= 0.0:
        avgdl = 1.0

    q_counts = Counter(q_tokens)
    bm25_scores: list[float] = []
    for idx, (_, hit) in enumerate(deduped):
        score = 0.0
        fields = doc_fields[idx]
        norm = k1 * (1.0 - b + b * (doc_lengths[idx] / avgdl))
        for term, qtf in q_counts.items():
            df = doc_freq.get(term, 0)
            if df == 0:
                continue
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            weighted_tf = sum(_FIELD_WEIGHTS[fn] * fields[fn].get(term, 0) for fn in _FIELD_WEIGHTS)
            if weighted_tf > 0.0:
                score += idf * ((weighted_tf * (k1 + 1.0)) / (weighted_tf + norm)) * (1.0 + 0.1 * (qtf - 1))
        title_lower = str(hit.get("title") or "").strip().lower()
        if title_lower and query_lower:
            if title_lower == query_lower:
                score += 4.0
            elif title_lower.startswith(query_lower):
                score += 1.5
        bm25_scores.append(score)

    bm25_order = sorted(range(n_docs), key=lambda i: (-bm25_scores[i], deduped[i][0], str(deduped[i][1].get("id"))))
    bm25_rank = {doc_idx: r for r, doc_idx in enumerate(bm25_order)}
    max_bm25 = max(bm25_scores) if bm25_scores else 0.0

    ranked: list[tuple[float, float, int, str, dict[str, Any]]] = []
    for doc_idx, (native_rank, hit) in enumerate(deduped):
        # Fuse native and BM25F ranks with RRF, adding a tiny normalized BM25F tie-breaker
        # so stronger field matches (e.g. exact title) beat symmetric rank swaps (0+1 vs 1+0).
        rrf_score = (1.0 / (rrf_k + native_rank)) + (1.0 / (rrf_k + bm25_rank[doc_idx]))
        bm25_tie = (bm25_scores[doc_idx] / max_bm25) if max_bm25 > 0.0 else 0.0
        enriched = dict(hit)
        enriched["score"] = round(rrf_score + bm25_tie * 1e-4, 6)
        hid = str(hit.get("id") or "")
        ranked.append((rrf_score, bm25_tie, native_rank, hid, enriched))

    ranked.sort(key=lambda item: (-item[0], -item[1], item[2], item[3]))
    return [item[4] for item in ranked]
