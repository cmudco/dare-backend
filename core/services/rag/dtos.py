"""Typed data objects that flow through the RAG pipeline.

Frozen dataclasses (rules.md) so stages can't mutate each other's data — a
stage that enriches a chunk (e.g. the reranker adding a score) returns a NEW
instance via ``dataclasses.replace``. This replaces the old ``List[Dict[str, Any]]``
candidate-passing (rules.md "Dict[str, Any] everywhere").
"""

from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class QueryPlan:
    """Structured understanding of a raw query (output of QueryAnalyzer)."""

    intent: str = "precise_lookup"  # precise_lookup | exploratory | comparison
    keywords: Tuple[str, ...] = ()
    rewritten_query: str = ""
    hyde_passage: str = ""
    route: str = "direct"  # direct | graph
    query_entities: Tuple[str, ...] = ()
    asks_connection: bool = False  # "how are A and B connected?"

    @property
    def is_exploratory(self) -> bool:
        """Exploratory queries benefit from MMR diversity; precise ones don't."""
        return self.intent == "exploratory"

    @property
    def wants_graph(self) -> bool:
        return self.route == "graph" or self.asks_connection


@dataclass(frozen=True)
class WalkStep:
    """One node of a graph-walk path, as the trace panel shows it."""

    kind: str  # chunk | entity
    label: str
    relation: str = ""  # relationship on the edge arriving at this node
    relation_reversed: bool = False
    mentioned_as: str = ""  # the alias spelling that made this link
    page: Optional[int] = None
    file_id: str = ""
    chunk_index: Optional[int] = None
    entity_id: Optional[int] = None

    def to_payload(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "entityId": self.entity_id,
            "label": self.label,
            "relation": self.relation,
            "relationReversed": self.relation_reversed,
            "mentionedAs": self.mentioned_as,
            "page": self.page,
            "fileId": self.file_id,
            "chunkIndex": self.chunk_index,
        }


@dataclass(frozen=True)
class ReferenceHop:
    """How an expanded chunk got into the pool: the pointer that was followed."""

    source_chunk_index: int
    kind: str
    key: str
    raw_text: str
    source_file_id: str = ""  # file the pointer was found in (entity hops cross files)
    path: Tuple[WalkStep, ...] = ()  # graph-walk hops only


@dataclass(frozen=True)
class RetrievedChunk:
    """One retrieved passage and everything the pipeline learns about it."""

    text: str
    source_ref: str
    score: float
    chunk_index: int = 0
    source_type: str = "library"  # library | document
    file_id: str = ""
    file_name: str = ""
    library: Optional[Any] = None  # SharedLibrary (Any avoids a circular import)
    vector: Optional[List[float]] = None  # populated only when MMR needs it
    rerank_score: Optional[float] = None  # set by the reranker
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    section: str = ""
    via: Optional[ReferenceHop] = None  # set by the expand stage
    graph_score: Optional[float] = None  # PageRank score from the graph walk
    retrieval_text: str = ""  # enriched text used for ranking, never for citation
    bridge: bool = False  # shows how two entities the question names connect
    origin: str = ""  # search | graph_ranked | graph_only, set on final evidence

    @property
    def searchable_text(self) -> str:
        """Text used by relevance stages; ``text`` remains the source passage."""
        return self.retrieval_text or self.text

    @property
    def citation_source(self) -> str:
        library_id = self.library.pk if self.library is not None else None
        return citation_source(self.file_id, library_id, self.source_ref)


def citation_source(file_id: Any, library_id: Any, source_ref: str) -> str:
    """The document a [S#] tag points into; its chunk index completes the key."""
    if library_id:
        return f"library:{library_id}:{source_ref}"
    return f"file:{file_id}"


CITE_INSTRUCTION = "When you use a passage, cite it inline with its [S#] tag"


@dataclass
class CitationLedger:
    """[S#] tags for one conversation: a passage keeps its tag in every turn."""

    tags: Dict[Tuple[str, int], int] = field(default_factory=dict)
    # The highest number the conversation has used.
    last: int = 0
    # Off: the model sees no [S#] labels and is not asked to cite; the numbers
    # are still saved on the snippets for the message trace.
    show_tags: bool = True
    # The seats of a panel search at the same time, each in a thread.
    _numbering: Lock = field(default_factory=Lock, repr=False, compare=False)

    def reset(
        self, earlier: Dict[Tuple[str, int], int], last: int = 0, show_tags: bool = True
    ) -> None:
        self.tags = dict(earlier)
        self.last = max([last, *self.tags.values()])
        self.show_tags = show_tags

    def label(self, number: int) -> str:
        return f"[S{number}] " if self.show_tags else ""

    def context_heading(self, heading: str) -> str:
        if not self.show_tags:
            return f"{heading}:\n"
        return f"{heading}. {CITE_INSTRUCTION}:\n"

    def tag(self, source: str, chunk_index: int) -> int:
        key = (source, int(chunk_index))
        with self._numbering:
            if key not in self.tags:
                self.last += 1
                self.tags[key] = self.last
            return self.tags[key]


@dataclass(frozen=True)
class RetrievalRequest:
    """Everything the pipeline needs for one retrieval."""

    query: str
    top_k: int = 6
    library_ids: Tuple[int, ...] = ()
    file_ids: Tuple[int, ...] = ()
    graph_ids: Tuple[int, ...] = ()  # only these graphs' relationships are used
    user_id: Optional[int] = None  # document/vector ownership boundary
    payer_user_id: Optional[int] = None  # wallet owner for query analysis
    payer_bot_id: Optional[int] = None  # public bot whose owner funds analysis
    similarity_threshold: float = 0.0
    trace: bool = False  # capture a per-stage RetrievalTrace for the UI
    citations: Optional[CitationLedger] = None
    recent_turns: Tuple[str, ...] = ()  # lets a follow-up's "them" be resolved
    force_graph: bool = False  # Graph mode: walk the graph whatever the route


@dataclass(frozen=True)
class Grounding:
    """Confidence signal: did retrieval actually find something on-topic?"""

    answer_found: bool
    top_score: float


# ---------------------------------------------------------------------------
# Trace — a per-stage record of how an answer was retrieved, for the UI.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TraceEntry:
    """One chunk as it appeared at one pipeline stage."""

    source_ref: str
    chunk_index: int
    score: float
    rank: int
    prev_rank: Optional[int] = None  # rank in the previous stage (rank movement)
    preview: str = ""
    page_no: Optional[int] = None
    section: str = ""
    via: Optional[str] = None  # raw pointer text for expanded entries
    via_kind: Optional[str] = None  # "entity", or the followed pointer's kind
    citation_id: Optional[str] = None
    path: Tuple[WalkStep, ...] = ()
    origin: str = ""

    def to_payload(self) -> Dict[str, Any]:
        return {
            "sourceRef": self.source_ref,
            "chunkIndex": self.chunk_index,
            "score": round(self.score, 4),
            "rank": self.rank,
            "prevRank": self.prev_rank,
            "preview": self.preview,
            "pageNo": self.page_no,
            "section": self.section,
            "via": self.via,
            "viaKind": self.via_kind,
            "citationId": self.citation_id,
            "path": [step.to_payload() for step in self.path],
            "origin": self.origin,
        }


@dataclass(frozen=True)
class GraphWalkTrace:
    """What the walk had to work with, shown on the graph step of the trace."""

    nodes: int
    edges: int
    milliseconds: int
    query_entities: Dict[str, str] = field(default_factory=dict)
    error: str = ""
    connections: Tuple[Dict[str, Any], ...] = ()

    def to_payload(self) -> Dict[str, Any]:
        return {
            "connections": list(self.connections),
            "nodes": self.nodes,
            "edges": self.edges,
            "milliseconds": self.milliseconds,
            "queryEntities": [
                {"name": name, "entity": entity}
                for name, entity in self.query_entities.items()
            ],
            "error": self.error,
        }


@dataclass(frozen=True)
class RetrievalTrace:
    """How an answer was retrieved, stage by stage — for the frontend trace view."""

    query: str
    plan: Optional[QueryPlan]
    pool_size: int
    hybrid: List[TraceEntry]  # top fused candidates
    reranked: List[TraceEntry]  # after rerank (carries prev_rank from hybrid)
    rerank_applied: bool
    mmr_applied: bool
    mmr_reason: str
    grounding: Optional[Grounding]
    grounding_threshold: float
    final_size: int
    analysis_error: Optional[str] = None
    expand_applied: bool = False
    expanded: List[TraceEntry] = field(default_factory=list)
    final: List[TraceEntry] = field(default_factory=list)
    walk: Optional[GraphWalkTrace] = None
    stored_facts: int = 0  # connections handed to the model as context

    def to_payload(self) -> Dict[str, Any]:
        """Camelized payload for the frontend (rules.md: typed, no FE parsing)."""
        return {
            "query": self.query,
            "queryAnalysis": (
                {
                    "intent": self.plan.intent,
                    "keywords": list(self.plan.keywords),
                    "rewrittenQuery": self.plan.rewritten_query,
                    "hydePassage": self.plan.hyde_passage,
                    "route": self.plan.route,
                    "queryEntities": list(self.plan.query_entities),
                }
                if self.plan
                else None
            ),
            # Set only when the stage broke. A null queryAnalysis with a null
            # error means it simply had nothing to analyse.
            "queryAnalysisError": self.analysis_error,
            "hybrid": {
                "poolSize": self.pool_size,
                "topCandidates": [e.to_payload() for e in self.hybrid],
            },
            "rerank": {
                "applied": self.rerank_applied,
                "results": [e.to_payload() for e in self.reranked],
            },
            "expand": {
                "applied": self.expand_applied,
                "added": [e.to_payload() for e in self.expanded],
                "walk": self.walk.to_payload() if self.walk else None,
                "storedFacts": self.stored_facts,
            },
            "mmr": {"applied": self.mmr_applied, "reason": self.mmr_reason},
            "grounding": (
                {
                    "answerFound": self.grounding.answer_found,
                    "topScore": round(self.grounding.top_score, 4),
                    "threshold": self.grounding_threshold,
                }
                if self.grounding
                else None
            ),
            "finalSize": self.final_size,
            "finalEvidence": [e.to_payload() for e in self.final],
        }


@dataclass(frozen=True)
class RetrievalResult:
    """Final output of the pipeline."""

    chunks: List[RetrievedChunk] = field(default_factory=list)
    blocks: List[str] = field(default_factory=list)  # formatted, [S#]-cited context
    grounding: Optional[Grounding] = None
    plan: Optional[QueryPlan] = None
    trace: Optional[RetrievalTrace] = None
