"""Builds a RetrievalTrace from the pipeline's per-stage outputs.

Kept out of the pipeline so the orchestrator stays thin (rules.md §2/§8): the
pipeline just hands over the stage lists, this turns them into the UI payload —
including each reranked chunk's rank movement vs. the hybrid stage.
"""

from dataclasses import replace
from typing import List, Optional, Sequence, Tuple

from core.services.rag.dtos import (
    GraphWalkTrace,
    Grounding,
    QueryPlan,
    RetrievalTrace,
    RetrievedChunk,
    TraceEntry,
)

HYBRID_PREVIEW_LIMIT = 8  # cap the candidate pool shown in the trace
PREVIEW_CHARS = 90


def _key(chunk: RetrievedChunk) -> Tuple[str, int]:
    return (chunk.source_ref, chunk.chunk_index)


def _preview(text: str) -> str:
    return " ".join((text or "").split())[:PREVIEW_CHARS]


def _entries(chunks: List[RetrievedChunk], prev_ranks=None, use_rerank=False):
    entries = []
    for rank, chunk in enumerate(chunks, 1):
        score = (
            chunk.rerank_score
            if use_rerank and chunk.rerank_score is not None
            else chunk.score
        )
        entries.append(
            TraceEntry(
                source_ref=chunk.source_ref,
                chunk_index=chunk.chunk_index,
                score=float(score or 0.0),
                rank=rank,
                prev_rank=prev_ranks.get(_key(chunk)) if prev_ranks else None,
                preview=_preview(chunk.text),
                page_no=chunk.page_start,
                section=chunk.section or "",
                via=chunk.via.raw_text if chunk.via is not None else None,
                via_kind=chunk.via.kind if chunk.via is not None else None,
                path=chunk.via.path if chunk.via is not None else (),
                origin=chunk.origin,
            )
        )
    return entries


def build_trace(
    *,
    query: str,
    plan: Optional[QueryPlan],
    pool: List[RetrievedChunk],
    reranked: List[RetrievedChunk],
    rerank_applied: bool,
    mmr_applied: bool,
    mmr_reason: str,
    grounding: Optional[Grounding],
    grounding_threshold: float,
    final_size: int,
    analysis_error: Optional[str] = None,
    expanded: Optional[List[RetrievedChunk]] = None,
    expand_applied: bool = False,
    final: Optional[List[RetrievedChunk]] = None,
    citation_tags: Sequence[int] = (),
    walk: Optional[GraphWalkTrace] = None,
    stored_facts: int = 0,
) -> RetrievalTrace:
    expanded = expanded or []
    pool_ranks = {_key(c): i for i, c in enumerate([*pool, *expanded], 1)}
    return RetrievalTrace(
        query=query,
        plan=plan,
        pool_size=len(pool),
        hybrid=_entries(pool[:HYBRID_PREVIEW_LIMIT]),
        reranked=_entries(reranked, prev_ranks=pool_ranks, use_rerank=rerank_applied),
        rerank_applied=rerank_applied,
        mmr_applied=mmr_applied,
        mmr_reason=mmr_reason,
        grounding=grounding,
        grounding_threshold=grounding_threshold,
        final_size=final_size,
        analysis_error=analysis_error,
        expand_applied=expand_applied,
        expanded=_entries(expanded),
        walk=walk,
        stored_facts=stored_facts,
        final=[
            replace(entry, citation_id=f"S{tag}")
            for tag, entry in zip(
                citation_tags, _entries(final or [], use_rerank=rerank_applied)
            )
        ],
    )
